//! PDF de una página. Solo se conserva una franja JPEG y su índice de objetos.
use anyhow::{Result, ensure};
use image::{ExtendedColorType, codecs::jpeg::JpegEncoder};
use std::{
    fs::File,
    io::{Seek, Write},
};

fn object(file: &mut File, offsets: &mut Vec<u64>, id: usize) -> Result<()> {
    let pos = file.stream_position()?;
    ensure!(pos < 10_000_000_000, "El PDF supera el tamaño admitido");
    if id >= offsets.len() {
        offsets.resize(id + 1, 0);
    }
    offsets[id] = pos;
    writeln!(file, "{id} 0 obj")?;
    Ok(())
}
pub fn write(
    file: &mut File,
    w: u32,
    h: u32,
    dpi: u32,
    deep: bool,
    produce: impl FnOnce(&mut dyn FnMut(&[u8]) -> Result<()>) -> Result<()>,
) -> Result<()> {
    use std::fmt::Write as _;
    ensure!(
        w <= 65535,
        "El ancho de una franja JPEG no puede superar 65535 píxeles"
    );
    let pt = 72. / dpi as f64;
    let (width, height) = (w as f64 * pt, h as f64 * pt);
    ensure!(
        width.max(height) <= 14400.,
        "Aumente la resolución en ppp para el tamaño de página PDF"
    );
    let mut offsets = vec![0];
    file.write_all(b"%PDF-1.5\n%\xe2\xe3\xcf\xd3\n")?;
    object(file, &mut offsets, 1)?;
    writeln!(file, "<< /Type /Catalog /Pages 2 0 R >>\nendobj")?;
    object(file, &mut offsets, 2)?;
    writeln!(file, "<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj")?;
    object(file, &mut offsets, 5)?;
    writeln!(
        file,
        "<< /N 3 /Alternate /DeviceRGB /Length {} >>\nstream",
        crate::files::SRGB.len()
    )?;
    file.write_all(crate::files::SRGB)?;
    writeln!(file, "\nendstream\nendobj")?;
    let mut refs = String::new();
    let mut commands = String::new();
    let mut y = 0;
    let mut data = Vec::new();
    let stride = w as usize * 3;
    let rows = (8_000_000 / stride).clamp(8, 256);
    let mut id = 6;
    produce(&mut |chunk| {
        let bytes = stride * if deep { 2 } else { 1 };
        ensure!(chunk.len() % bytes == 0, "Fila PDF incompleta");
        for line in chunk.chunks_exact(bytes) {
            if deep {
                data.extend(line.iter().step_by(2).copied());
            } else {
                data.extend_from_slice(line);
            }
            y += 1;
            if data.len() < rows * stride && y != h {
                continue;
            }
            let n = (data.len() / stride) as u32;
            let mut jpeg = Vec::new();
            JpegEncoder::new_with_quality(&mut jpeg, 94).encode(
                &data,
                w,
                n,
                ExtendedColorType::Rgb8,
            )?;
            object(file, &mut offsets, id)?;
            writeln!(
                file,
                "<< /Type /XObject /Subtype /Image /Width {w} /Height {n} /ColorSpace [/ICCBased 5 0 R] /BitsPerComponent 8 /Filter /DCTDecode /Length {} >>\nstream",
                jpeg.len()
            )?;
            file.write_all(&jpeg)?;
            writeln!(file, "\nendstream\nendobj")?;
            writeln!(refs, "/I{id} {id} 0 R")?;
            writeln!(
                commands,
                "q {width:.7} 0 0 {:.7} 0 {:.7} cm /I{id} Do Q",
                n as f64 * pt,
                (h - y) as f64 * pt
            )?;
            data.clear();
            id += 1;
        }
        Ok(())
    })?;
    ensure!(y == h, "Faltan filas en el PDF");
    object(file, &mut offsets, 3)?;
    writeln!(
        file,
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width:.7} {height:.7}] /Resources << /XObject << {refs} >> >> /Contents 4 0 R >>\nendobj"
    )?;
    object(file, &mut offsets, 4)?;
    writeln!(
        file,
        "<< /Length {} >>\nstream\n{commands}endstream\nendobj",
        commands.len()
    )?;
    let xref = file.stream_position()?;
    writeln!(file, "xref\n0 {}\n0000000000 65535 f ", offsets.len())?;
    for pos in &offsets[1..] {
        writeln!(file, "{pos:010} 00000 n ")?;
    }
    writeln!(
        file,
        "trailer\n<< /Size {} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF",
        offsets.len()
    )?;
    Ok(())
}
