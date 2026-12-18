//! Lectura por franjas y procesamiento de imágenes que no caben en el editor.
use crate::{
    files,
    process::{self, Adjust, Bounds},
};
use anyhow::{Result, bail, ensure};
use image::{DynamicImage as Img, ImageBuffer, RgbImage};
use std::{
    fs::File,
    io::{BufReader, BufWriter, Write},
    path::Path,
};
use tiff::decoder::{ChunkType, Decoder, DecodingResult};

struct Source {
    w: u32,
    h: u32,
    deep: bool,
    decoder: SourceReader,
}
enum SourceReader {
    Png(Box<png::Reader<BufReader<File>>>),
    Tiff(Box<Decoder<BufReader<File>>>),
}
impl Source {
    fn open(path: &Path) -> Result<Self> {
        let input = BufReader::new(File::open(path)?);
        let (w, h, deep, decoder) = match files::ext(path).as_str() {
            "png" => {
                let r = png::Decoder::new(input).read_info()?;
                let info = r.info();
                ensure!(
                    !info.interlaced && info.color_type == png::ColorType::Rgb,
                    "Use un PNG RGB sin entrelazar."
                );
                (
                    info.width,
                    info.height,
                    info.bit_depth == png::BitDepth::Sixteen,
                    SourceReader::Png(Box::new(r)),
                )
            }
            "tif" | "tiff" => {
                let mut r = Decoder::new(input)?;
                let (w, h) = r.dimensions()?;
                let color = r.colortype()?;
                ensure!(
                    matches!(color, tiff::ColorType::RGB(8 | 16))
                        && r.get_chunk_type() == ChunkType::Strip
                        && !r.more_images(),
                    "Use un TIFF RGB de una página organizado en franjas."
                );
                (
                    w,
                    h,
                    matches!(color, tiff::ColorType::RGB(16)),
                    SourceReader::Tiff(Box::new(r)),
                )
            }
            _ => bail!("Se requiere PNG o TIFF"),
        };
        ensure!(
            w > 0 && h > 0 && w <= 120000 && h <= 120000,
            "Dimensiones no admitidas"
        );
        Ok(Self {
            w,
            h,
            deep,
            decoder,
        })
    }
    fn rows(mut self, mut f: impl FnMut(u32, &[u8]) -> Result<()>) -> Result<()> {
        let size = self.w as usize * if self.deep { 6 } else { 3 };
        let mut y = 0;
        let mut write = |line: &[u8]| -> Result<()> {
            ensure!(
                line.len() == size && y < self.h,
                "Longitud de fila inválida"
            );
            f(y, line)?;
            y += 1;
            Ok(())
        };
        match &mut self.decoder {
            SourceReader::Png(r) => {
                while let Some(row) = r.next_row()? {
                    write(row.data())?;
                }
                r.finish()?;
            }
            SourceReader::Tiff(r) => {
                for i in 0..r.strip_count()? {
                    match r.read_chunk(i)? {
                        DecodingResult::U8(data) => {
                            for row in data.chunks(size) {
                                write(row)?;
                            }
                        }
                        DecodingResult::U16(data) => {
                            let mut line = Vec::with_capacity(size);
                            for row in data.chunks(size / 2) {
                                line.clear();
                                line.extend(row.iter().flat_map(|v| v.to_be_bytes()));
                                write(&line)?;
                            }
                        }
                        _ => bail!("Se requieren enteros de 8 o 16 bits"),
                    }
                }
            }
        }
        ensure!(y == self.h, "Archivo incompleto");
        Ok(())
    }
}
pub fn preview(path: &Path) -> Result<Img> {
    let src = Source::open(path)?;
    let step = src.w.max(src.h).div_ceil(1800);
    let mut out = RgbImage::new(src.w.div_ceil(step), src.h.div_ceil(step));
    let spacing = if src.deep { 2 } else { 1 };
    src.rows(|y, row| {
        if y % step == 0 {
            for (x, p) in row
                .chunks_exact(3 * spacing)
                .step_by(step as usize)
                .enumerate()
            {
                out[(x as u32, y / step)] = image::Rgb([p[0], p[spacing], p[2 * spacing]]);
            }
        }
        Ok(())
    })?;
    Ok(out.into())
}
pub fn render(
    input: &Path,
    destination: &Path,
    dpi: u32,
    a: Adjust,
    mut reference: Option<Bounds>,
) -> Result<()> {
    ensure!(
        a.angle == 0. && !a.deskew && !a.gutter && !a.adaptive && !a.dewarp,
        "Para procesar por franjas desactive giros, lomo, B/N adaptativo y enderezado."
    );
    if (a.levels || a.balance) && reference.is_none() {
        reference = Some(process::levels(&preview(input)?, a.balance));
    }
    let src = Source::open(input)?;
    let (w, h, deep) = (src.w, src.h, src.deep);
    ensure!(dpi > 0, "Resolución no válida");
    let produce = |send: &mut dyn FnMut(&[u8]) -> Result<()>| -> Result<()> {
        let stride = w as usize * if deep { 6 } else { 3 };
        let block = (8_000_000 / w).clamp(24, 512);
        let mut data = Vec::new();
        let mut skip = 0usize;
        src.rows(|y, line| {
            if a == Adjust::default() {
                send(line)?;
                return Ok(());
            }
            data.extend_from_slice(line);
            let rows = data.len() / stride;
            if rows >= block as usize + skip + 8 || y + 1 == h {
                let end = if y + 1 == h { rows } else { rows - 8 };
                let im = if deep {
                    Img::ImageRgb16(
                        ImageBuffer::from_raw(
                            w,
                            rows as u32,
                            data.chunks_exact(2)
                                .map(|v| u16::from_be_bytes([v[0], v[1]]))
                                .collect(),
                        )
                        .unwrap(),
                    )
                } else {
                    Img::ImageRgb8(ImageBuffer::from_raw(w, rows as u32, data.clone()).unwrap())
                };
                let edited = process::apply(im, a, reference);
                if deep {
                    let edited = edited.into_rgb16();
                    let mut buf = Vec::with_capacity(stride);
                    for row in edited.as_raw()[skip * stride / 2..end * stride / 2]
                        .chunks_exact(stride / 2)
                    {
                        buf.clear();
                        buf.extend(row.iter().flat_map(|v| v.to_be_bytes()));
                        send(&buf)?;
                    }
                } else {
                    send(&edited.as_bytes()[skip * stride..end * stride])?;
                }
                if y + 1 < h {
                    data.drain(..(end - 8) * stride);
                    skip = 8;
                }
            }
            Ok(())
        })?;
        Ok(())
    };
    match files::ext(destination).as_str() {
        "tif" | "tiff" => {
            return files::atomic(destination, false, |file| {
                let size = w as usize * if deep { 6 } else { 3 } * 32;
                let mut buffer = Vec::with_capacity(size);
                crate::large::write_tiff(file, w, h, dpi, deep, |emit| {
                    produce(&mut |mut bytes| {
                        while !bytes.is_empty() {
                            let n = (size - buffer.len()).min(bytes.len());
                            buffer.extend_from_slice(&bytes[..n]);
                            bytes = &bytes[n..];
                            if buffer.len() == size {
                                emit(&buffer)?;
                                buffer.clear();
                            }
                        }
                        Ok(())
                    })?;
                    if !buffer.is_empty() {
                        emit(&buffer)?;
                    }
                    Ok(())
                })
            });
        }
        "pdf" => {
            return files::atomic(destination, false, |file| {
                crate::strip_pdf::write(file, w, h, dpi, deep, produce)
            });
        }
        "png" => {}
        _ => bail!("Elija un PNG, TIFF o PDF"),
    }
    files::atomic(destination, false, |file| {
        let mut out = BufWriter::new(file);
        let mut encoder = files::png_rgb(&mut out, w, h)?;
        encoder.set_depth(if deep {
            png::BitDepth::Sixteen
        } else {
            png::BitDepth::Eight
        });
        let ppm = (dpi as f32 / 0.0254).round() as u32;
        encoder.set_pixel_dims(Some(png::PixelDimensions {
            xppu: ppm,
            yppu: ppm,
            unit: png::Unit::Meter,
        }));
        encoder.set_compression(png::Compression::Fast);
        let mut writer = encoder.write_header()?;
        let mut stream = writer.stream_writer_with_size(1 << 20)?;
        produce(&mut |bytes| Ok(stream.write_all(bytes)?))?;
        stream.finish()?;
        writer.finish()?;
        out.flush()?;
        Ok(())
    })
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn across_strips() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let page = files::Page {
            dpi: 600,
            ..Default::default()
        };
        let im = Img::ImageRgb16(ImageBuffer::from_fn(30, 1055, |x, y| {
            image::Rgb([x as u16 * 50, y as u16 * 27, 5000])
        }));
        let a = Adjust {
            brightness: 9,
            contrast: 3.,
            ..Default::default()
        };
        for format in ["png", "tiff"] {
            let input = dir.path().join(format!("image.{format}"));
            for target in ["png", "tiff", "pdf"] {
                let out = dir.path().join(format!("out-{format}.{target}"));
                if !input.exists() {
                    files::export(&input, &im, &page, 92, false)?;
                }
                render(&input, &out, 600, a, None)?;
                if target == "pdf" {
                    let pdf = lopdf::Document::load(&out)?;
                    assert_eq!(pdf.get_pages().len(), 1);
                    assert_eq!(
                        pdf.get_page_images(*pdf.get_pages().get(&1).unwrap())?
                            .len(),
                        5
                    );
                    continue;
                }
                assert_eq!(
                    files::read(&out)?.as_bytes(),
                    process::apply(im.clone(), a, None).as_bytes()
                );
            }
        }
        Ok(())
    }
}
