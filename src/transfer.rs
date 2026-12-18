//! Contrato entre el proceso TWAIN y el proceso de escritorio.
//! Cabecera de cuatro enteros LE, seguida de filas contiguas sin relleno.
use crate::scan::{Mode, Request, check, pixels};
use anyhow::{Context, Result, ensure};
use image::{DynamicImage as Img, ImageBuffer};
use std::io::{Read, Write};

#[derive(Clone, Copy, Debug)]
pub struct Plan {
    pub area: [f32; 4],
    pub crop: [u32; 4],
    pub dpi: u32,
    pub channels: u32,
    pub bits: u32,
}
impl Plan {
    pub fn new(req: Request, deep: bool) -> Result<Self> {
        let (tw, th) = req.size()?;
        let [x, y, w, h] = req.region()?;
        let width = w.clamp(25.4, 215.9);
        let height = h.max(25.4);
        let left = x.min(215.9 - width);
        let top = y.min(297. - height);
        let dpi = req.dpi;
        let sw = pixels(width, dpi);
        check(sw, pixels(height, dpi))?;
        ensure!(
            sw <= 31200,
            "La zona supera 31 200 px de ancho por TWAIN. Reduzca el ancho."
        );
        ensure!(x < 215.9, "Zona fuera del ancho óptico");
        Ok(Self {
            area: [left, top, width, height],
            crop: [pixels(x - left, dpi), pixels(y - top, dpi), tw, th],
            dpi,
            channels: if req.mode == Mode::Color { 3 } else { 1 },
            bits: if deep && req.mode != Mode::Binario {
                16
            } else {
                8
            },
        })
    }
    pub fn validate(self, w: u32, h: u32) -> Result<()> {
        check(w, h)?;
        let tol = (self.dpi / 32).max(12);
        ensure!(
            w.abs_diff(pixels(self.area[2], self.dpi)) <= tol
                && h.abs_diff(pixels(self.area[3], self.dpi)) <= tol,
            "El controlador ignoró la selección ({w} × {h} px)"
        );
        Ok(())
    }
}
pub struct Rows<W> {
    out: W,
    row: usize,
    h: u32,
    y: u32,
}
impl<W: Write> Rows<W> {
    pub fn new(mut out: W, plan: Plan, w: u32, h: u32) -> Result<Self> {
        plan.validate(w, h)?;
        for v in [w, h, plan.channels, plan.bits] {
            out.write_all(&v.to_le_bytes())?;
        }
        Ok(Self {
            out,
            row: (w * plan.channels * (plan.bits / 8)) as usize,
            h,
            y: 0,
        })
    }
    pub fn push(&mut self, y: u32, n: u32, stride: u32, bytes: &[u8]) -> Result<()> {
        ensure!(
            y == self.y && n > 0 && n <= self.h - self.y,
            "Bloque fuera de secuencia"
        );
        ensure!(
            stride as usize >= self.row && u64::from(n) * u64::from(stride) <= bytes.len() as u64,
            "Bloque truncado"
        );
        for line in bytes.chunks_exact(stride as usize).take(n as usize) {
            self.out.write_all(&line[..self.row])?;
        }
        self.out.flush()?;
        self.y += n;
        Ok(())
    }
    pub fn done(&self) -> bool {
        self.y == self.h
    }
}
pub fn recover(mut input: impl Read, plan: Plan, binary: bool) -> Result<(Img, bool)> {
    let mut header = [0u8; 16];
    input
        .read_exact(&mut header)
        .context("Sin filas de imagen")?;
    let [w, h, ch, bits] =
        std::array::from_fn(|i| u32::from_le_bytes(header[i * 4..i * 4 + 4].try_into().unwrap()));
    plan.validate(w, h)?;
    ensure!(
        ch == plan.channels && bits == plan.bits,
        "Formato inesperado"
    );
    let stride = (w * ch * (bits / 8)) as usize;
    let mut raw = Vec::new();
    input.take(stride as u64 * h as u64).read_to_end(&mut raw)?;
    let rows = (raw.len() / stride) as u32;
    let [x, y, cw, ct] = plan.crop;
    ensure!(y < rows && x < w, "La toma se detuvo antes de la selección");
    raw.truncate(rows as usize * stride);
    let words = |bytes: &[u8]| {
        bytes
            .chunks_exact(2)
            .map(|v| u16::from_le_bytes([v[0], v[1]]))
            .collect::<Vec<_>>()
    };
    macro_rules! img {
        ($name:ident,$data:expr) => {
            Img::$name(ImageBuffer::from_raw(w, rows, $data).context("Filas inválidas")?)
        };
    }
    let mut im = match (ch, bits) {
        (1, 8) => img!(ImageLuma8, raw),
        (3, 8) => img!(ImageRgb8, raw),
        (1, 16) => img!(ImageLuma16, words(&raw)),
        (3, 16) => img!(ImageRgb16, words(&raw)),
        _ => anyhow::bail!("Formato no compatible"),
    };
    if x != 0 || y != 0 || w > cw || rows > ct {
        im = im.crop_imm(x, y, cw.min(w - x), ct.min(rows - y));
    }
    if binary {
        let mut g = im.into_luma8();
        for v in g.as_mut() {
            *v = if *v < 150 { 0 } else { 255 };
        }
        im = g.into();
    }
    Ok((im, rows != h))
}
#[cfg(test)]
mod tests {
    use super::*;
    use crate::scan::Area;
    #[test]
    fn padded_48_bit() -> Result<()> {
        let req = Request {
            area: Area::Seleccion,
            rect: [210., 290., 4., 4.],
            dpi: 100,
            ..Default::default()
        };
        let plan = Plan::new(req, true)?;
        let mut file = Vec::new();
        let mut sink = Rows::new(&mut file, plan, 100, 100)?;
        let line = [&[0x34, 0x12, 1, 0, 0, 255].repeat(100)[..], &[99, 88]].concat();
        sink.push(0, 100, 602, &line.repeat(100))?;
        assert!(sink.done());
        let (im, partial) = recover(&file[..], plan, false)?;
        assert!(!partial);
        assert_eq!(im.width(), 16);
        assert_eq!(im.as_rgb16().unwrap()[(0, 0)].0, [0x1234, 1, 0xff00]);
        Ok(())
    }
    #[test]
    fn truncated() -> Result<()> {
        let plan = Plan::new(
            Request {
                dpi: 75,
                ..Default::default()
            },
            false,
        )?;
        let mut file = Vec::new();
        let mut sink = Rows::new(&mut file, plan, 638, 877)?;
        assert!(sink.push(1, 1, 1914, &[0; 1914]).is_err());
        assert!(sink.push(0, 1, 1914, &[0; 1]).is_err());
        sink.push(0, 2, 1914, &[0; 3828])?;
        file.push(42);
        let (im, partial) = recover(&file[..], plan, false)?;
        assert_eq!(im.height(), 2);
        assert!(partial);
        Ok(())
    }
}
