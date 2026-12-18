//! Epson V39 II. Las dimensiones se expresan en milímetros, también en WinRT.
use anyhow::{Result, ensure};
use image::{DynamicImage, Rgb, RgbImage};
use serde::{Deserialize, Serialize};

#[derive(Debug, Copy, Clone, PartialEq, Serialize, Deserialize)]
pub enum Mode {
    Color,
    Gris,
    Binario,
}
#[derive(Debug, Copy, Clone, PartialEq, Serialize, Deserialize)]
pub enum Area {
    Cama,
    Carta,
    A4,
    A5,
    Foto,
    Libro,
    Varias,
    Auto,
    Seleccion,
}
pub const RESOLUTIONS: [u32; 12] = [
    75, 100, 150, 200, 300, 400, 600, 800, 1200, 2400, 3200, 4800,
];
pub const PROFILES: [(&str, u32, Mode, Area); 10] = [
    ("Texto OCR", 300, Mode::Gris, Area::Carta),
    ("Texto B/N", 300, Mode::Binario, Area::Carta),
    ("Documento a color", 300, Mode::Color, Area::Carta),
    ("Revista", 600, Mode::Color, Area::Cama),
    ("Fotografía", 600, Mode::Color, Area::Auto),
    ("Archivo", 1200, Mode::Color, Area::Auto),
    ("Restaurar foto", 600, Mode::Color, Area::Auto),
    ("Libro abierto", 400, Mode::Color, Area::Libro),
    ("Varias fotos", 600, Mode::Color, Area::Varias),
    ("Ampliación", 2400, Mode::Color, Area::Seleccion),
];
#[derive(Debug, PartialEq, Clone, Copy, Serialize, Deserialize)]
pub struct Request {
    pub dpi: u32,
    pub mode: Mode,
    pub area: Area,
    pub rect: [f32; 4],
}
impl Default for Request {
    fn default() -> Self {
        Self {
            dpi: 300,
            mode: Mode::Color,
            area: Area::Cama,
            rect: [0., 0., 50., 75.],
        }
    }
}
pub fn pixels(mm: f32, dpi: u32) -> u32 {
    (mm * dpi as f32 / 25.4).round() as u32
}
pub const MAX_PIXELS: u64 = 150_000_000;
pub fn check(w: u32, h: u32) -> Result<()> {
    ensure!(
        w > 0 && h > 0 && w as u64 * h as u64 <= MAX_PIXELS,
        "Tamaño {w} × {h} fuera de rango. Reduzca la zona o los ppp (máximo 150 MP)."
    );
    Ok(())
}
impl Request {
    pub fn region(self) -> Result<[f32; 4]> {
        ensure!(RESOLUTIONS.contains(&self.dpi), "Resolución no válida");
        let r = match self.area {
            Area::Seleccion => self.rect,
            Area::Carta => [0., 0., 215.9, 279.4],
            Area::A4 => [0., 0., 210., 297.],
            Area::A5 => [0., 0., 148., 210.],
            Area::Foto => [0., 0., 102., 152.],
            _ => [0., 0., 216., 297.],
        };
        let [x, y, w, h] = r;
        ensure!(
            x >= 0. && y >= 0. && w >= 1. && h >= 1. && x + w <= 216. && y + h <= 297.,
            "La selección sale del cristal o es menor a 1 mm"
        );
        Ok(r)
    }
    pub fn size(self) -> Result<(u32, u32)> {
        let [_, _, w, h] = self.region()?;
        let (w, h) = (pixels(w, self.dpi), pixels(h, self.dpi));
        check(w, h)?;
        Ok((w, h))
    }
    pub fn estimate(self) -> Result<(u64, f32)> {
        let (w, h) = self.size()?;
        let color = self.mode == Mode::Color;
        let times = if color {
            [0.6, 1.4, 8.4, 15.2, 27.7]
        } else {
            [0.4, 0.8, 2.9, 5.5, 9.2]
        };
        let points = [75f32, 300., 1200., 2400., 4800.];
        let d = self.dpi as f32;
        let i = (0..4).find(|i| points[i + 1] >= d).unwrap();
        let t = (d / points[i]).ln() / (points[i + 1] / points[i]).ln();
        Ok((
            w as u64 * h as u64 * if color { 3 } else { 1 },
            8. + h as f32 * (times[i] + (times[i + 1] - times[i]) * t) / 1000.,
        ))
    }
    pub fn simulate(self) -> Result<DynamicImage> {
        let (w, h) = self.size()?;
        self.simulate_zone([0, 0, w, h], w, h)
    }
    pub fn simulate_zone(
        self,
        [l, t, w, h]: [u32; 4],
        full_width: u32,
        full_height: u32,
    ) -> Result<DynamicImage> {
        check(w, h)?;
        ensure!(
            full_width > 0
                && full_height > 0
                && l as u64 + w as u64 <= full_width as u64
                && t as u64 + h as u64 <= full_height as u64,
            "Zona inválida"
        );
        let img = RgbImage::from_fn(w, h, |x, y| {
            let (u, v) = (
                ((l + x) as u64 * 1000 / full_width as u64) as u32,
                ((t + y) as u64 * 1000 / full_height as u64) as u32,
            );
            let mut rgb = if self.area == Area::Libro {
                if !(30..970).contains(&v) || !(30..970).contains(&u) || u.abs_diff(500) < 9 {
                    [45; 3]
                } else if (120..900).contains(&v) && (70..430).contains(&(u % 500)) && v % 28 < 5 {
                    [65; 3]
                } else {
                    [252, 242, 222]
                }
            } else if (70..900).contains(&u) && (65..440).contains(&v) {
                [20, (u / 5) as u8, (v / 2) as u8]
            } else if (180..930).contains(&u) && (550..950).contains(&v) {
                [225, (v / 5) as u8, (u / 6) as u8]
            } else {
                [255; 3]
            };
            if self.mode != Mode::Color {
                let gray = (rgb.iter().map(|&v| v as u16).sum::<u16>() / 3) as u8;
                rgb = [if self.mode == Mode::Binario {
                    if gray < 160 { 0 } else { 255 }
                } else {
                    gray
                }; 3]
            }
            Rgb(rgb)
        });
        Ok(img.into())
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn full_glass() {
        for area in [Area::Auto, Area::Libro, Area::Varias] {
            let r = Request {
                area,
                ..Default::default()
            };
            assert_eq!(r.size().unwrap(), (2551, 3508));
        }
    }
    #[test]
    fn limits() {
        let mut r = Request {
            dpi: 4800,
            ..Default::default()
        };
        assert!(r.size().is_err());
        r.area = Area::Seleccion;
        r.rect = [170., 0., 50., 60.];
        assert!(r.size().is_err());
        r.rect = [10., 0., 25.4, 25.4];
        assert_eq!(r.size().unwrap(), (4800, 4800));
    }
    #[test]
    fn simulation() {
        let r = Request {
            dpi: 75,
            ..Default::default()
        };
        assert_eq!(r.simulate().unwrap().width(), 638);
        assert_eq!(r.estimate().unwrap().0, 638 * 877 * 3);
    }
}
