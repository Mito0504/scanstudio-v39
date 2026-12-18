//! Captura con memoria acotada y reanudación por zona.
//! Cada zona se confirma por separado. El destino sólo se publica al finalizar.
use crate::{
    capture::Job,
    files,
    scan::{Area, pixels},
};
use anyhow::{Context, Result, ensure};
use image::{DynamicImage as Img, GenericImageView};
use serde::{Deserialize, Serialize};
use std::{
    fs::{self, File},
    io::{BufReader, BufWriter, Write},
    path::{Path, PathBuf},
    sync::atomic::{AtomicBool, AtomicUsize, Ordering::Relaxed},
};
use tiff::encoder::{Rational, TiffEncoder, colortype};
use tiff::tags::ResolutionUnit;

#[derive(Default)]
pub struct Progress {
    pub count: AtomicUsize,
    pub total: AtomicUsize,
    pub pause: AtomicBool,
}
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Grid {
    pub job: Job,
    pub width: u32,
    pub height: u32,
    pub cols: u32,
    pub rows: u32,
}
impl Grid {
    pub fn new(job: Job) -> Result<Self> {
        let [x, _, w, h] = job.request.region()?;
        let w = w.min(215.9 - x);
        ensure!(w >= 1., "Se requiere al menos 1 mm dentro del ancho óptico");
        let dpi = job.request.dpi;
        let width = pixels(w, dpi);
        let height = pixels(h, dpi);
        let side = if job.deep { 6400 } else { 7200 };
        let native = job.hardware().dpi;
        let cols = pixels(w, native).div_ceil(side);
        let rows = pixels(h, native).div_ceil(side);
        ensure!(cols != 0 && rows != 0, "Zona vacía");
        Ok(Self {
            job,
            width,
            height,
            cols,
            rows,
        })
    }
    fn bounds(&self, x: u32, y: u32) -> [u32; 4] {
        let l = x * self.width / self.cols;
        let t = y * self.height / self.rows;
        [
            l,
            t,
            (x + 1) * self.width / self.cols - l,
            (y + 1) * self.height / self.rows - t,
        ]
    }
    fn request(&self, x: u32, y: u32) -> Job {
        let mut job = self.job;
        let [l, t, w, h] = self.bounds(x, y);
        let [ox, oy, _, _] = job.request.region().unwrap();
        let mm = |n: u32| n as f32 * 25.4 / job.request.dpi as f32;
        let (u, v) = (ox + mm(l), oy + mm(t));
        job.request.rect = [u, v, mm(w).min(215.9 - u), mm(h).min(297. - v)];
        job.request.area = Area::Seleccion;
        job
    }
    fn tile(&self, x: u32, y: u32) -> Result<Img> {
        let [l, t, w, h] = self.bounds(x, y);
        if self.job.sim {
            return self
                .job
                .request
                .simulate_zone([l, t, w, h], self.width, self.height);
        }
        let (img, partial) = self.request(x, y).run()?;
        ensure!(
            !partial,
            "Captura interrumpida. Vuelva a elegir el mismo destino para repetir esta zona."
        );
        if img.dimensions() == (w, h) {
            return Ok(img);
        }
        ensure!(
            img.width().abs_diff(w) <= 10 && img.height().abs_diff(h) <= 10,
            "El controlador cambió el tamaño de una zona"
        );
        // El controlador puede redondear o reservar el último píxel del cristal.
        Ok(img.resize_exact(w, h, image::imageops::FilterType::Triangle))
    }
    fn path(dir: &Path, x: u32, y: u32) -> PathBuf {
        dir.join(format!("tile-{y}-{x}.png"))
    }
    pub fn capture(&self, path: &Path, progress: &Progress) -> Result<()> {
        ensure!(!path.try_exists()?, "El destino ya existe");
        let mut suffix = path.as_os_str().to_owned();
        suffix.push(".scanstudio");
        let dir = PathBuf::from(suffix);
        let manifest = dir.join("capture.json");
        if dir.try_exists()? {
            ensure!(
                !dir.is_symlink() && manifest.is_file(),
                "Carpeta de captura no válida"
            );
            let prev: Grid = serde_json::from_reader(File::open(&manifest)?)?;
            ensure!(
                prev == *self,
                "Las opciones no coinciden con la captura pendiente. Restablezca las opciones originales o elija otro nombre."
            );
        } else {
            fs::create_dir(&dir)?;
            files::atomic(&manifest, false, |f| {
                serde_json::to_writer_pretty(f, self)?;
                Ok(())
            })?;
        }
        progress
            .total
            .store((self.cols * self.rows) as usize, Relaxed);
        let mut created = Vec::new();
        for y in 0..self.rows {
            for x in 0..self.cols {
                ensure!(
                    !progress.pause.load(Relaxed),
                    "En pausa. Elija el mismo destino para continuar."
                );
                let file = Self::path(&dir, x, y);
                if !file.try_exists()? {
                    let mut img = self
                        .tile(x, y)
                        .with_context(|| format!("Zona {}, {}", x + 1, y + 1))?;
                    img = if self.job.deep {
                        img.into_rgb16().into()
                    } else {
                        img.into_rgb8().into()
                    };
                    let page = files::Page {
                        dpi: self.job.request.dpi,
                        title: format!("Zona {}, {}", x + 1, y + 1),
                        ..Default::default()
                    };
                    files::export(&file, &img, &page, 95, false)?;
                }
                created.push(file);
                progress.count.fetch_add(1, Relaxed);
            }
        }
        self.assemble(&dir, path)?;
        for file in created {
            let _ = fs::remove_file(file);
        }
        let _ = fs::remove_file(manifest);
        let _ = fs::remove_dir(dir);
        Ok(())
    }
    fn strips(&self, dir: &Path, mut emit: impl FnMut(&[u8]) -> Result<()>) -> Result<()> {
        let pixel = if self.job.deep { 6 } else { 3 };
        let row = self.width as usize * pixel;
        let mut buffer = Vec::with_capacity(row * 32);
        for y in 0..self.rows {
            let mut readers = vec![];
            for x in 0..self.cols {
                let decoder = png::Decoder::new(BufReader::new(File::open(Self::path(dir, x, y))?));
                let reader = decoder.read_info()?;
                let [_, _, w, h] = self.bounds(x, y);
                let info = reader.info();
                ensure!(
                    (info.width, info.height) == (w, h)
                        && info.color_type == png::ColorType::Rgb
                        && !info.interlaced
                        && info.bit_depth
                            == if self.job.deep {
                                png::BitDepth::Sixteen
                            } else {
                                png::BitDepth::Eight
                            },
                    "Zona incompatible"
                );
                readers.push(reader);
            }
            for _ in 0..self.bounds(0, y)[3] {
                for reader in &mut readers {
                    let line = reader.next_row()?.context("Zona incompleta")?;
                    buffer.extend_from_slice(line.data());
                }
                if buffer.len() == row * 32 {
                    emit(&buffer)?;
                    buffer.clear();
                }
            }
            for mut reader in readers {
                reader.finish()?;
            }
        }
        if !buffer.is_empty() {
            emit(&buffer)?;
        }
        Ok(())
    }
    fn assemble(&self, dir: &Path, path: &Path) -> Result<()> {
        let dpi = self.job.request.dpi;
        files::atomic(path, false, |file| {
            match files::ext(path).as_str() {
                "png" => {
                    let mut out = BufWriter::new(file);
                    let mut encoder = files::png_rgb(&mut out, self.width, self.height)?;
                    encoder.set_color(png::ColorType::Rgb);
                    encoder.set_depth(if self.job.deep {
                        png::BitDepth::Sixteen
                    } else {
                        png::BitDepth::Eight
                    });
                    encoder.set_compression(png::Compression::Fast);
                    let ppm = (dpi as f32 / 0.0254).round() as u32;
                    encoder.set_pixel_dims(Some(png::PixelDimensions {
                        xppu: ppm,
                        yppu: ppm,
                        unit: png::Unit::Meter,
                    }));
                    let mut writer = encoder.write_header()?;
                    let mut stream = writer.stream_writer_with_size(1 << 20)?;
                    self.strips(dir, |bytes| Ok(stream.write_all(bytes)?))?;
                    stream.finish()?;
                    writer.finish()?;
                    out.flush()?;
                }
                "tif" | "tiff" => {
                    macro_rules! encode {
                        ($encoder:expr) => {{
                            // write_strip de tiff 0.10 no inicia la compresión.
                            let mut enc = $encoder;
                            macro_rules! setup {
                                ($kind:ty) => {{
                                    let mut frame =
                                        enc.new_image::<$kind>(self.width, self.height)?;
                                    frame.rows_per_strip(32)?;
                                    frame
                                        .encoder()
                                        .write_tag(tiff::tags::Tag::Unknown(34675), files::SRGB)?;
                                    frame.resolution(
                                        ResolutionUnit::Inch,
                                        Rational { n: dpi, d: 1 },
                                    );
                                    frame
                                }};
                            }
                            if self.job.deep {
                                let mut frame = setup!(colortype::RGB16);
                                self.strips(dir, |buf| {
                                    let words = buf
                                        .chunks_exact(2)
                                        .map(|v| u16::from_be_bytes([v[0], v[1]]))
                                        .collect::<Vec<_>>();
                                    Ok(frame.write_strip(&words)?)
                                })?;
                                frame.finish()?;
                            } else {
                                let mut frame = setup!(colortype::RGB8);
                                self.strips(dir, |buf| Ok(frame.write_strip(buf)?))?;
                                frame.finish()?;
                            }
                        }};
                    }
                    let max =
                        self.width as u64 * self.height as u64 * if self.job.deep { 9 } else { 5 };
                    if max > 4_000_000_000 {
                        encode!(TiffEncoder::new_big(file)?)
                    } else {
                        encode!(TiffEncoder::new(file)?)
                    }
                }
                _ => anyhow::bail!("Elija PNG o TIFF"),
            }
            Ok(())
        })
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn resumption() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let mut job = Job::new(&Default::default(), true);
        job.request.dpi = 75;
        let expected = job.request.simulate()?;
        for format in ["png", "tiff"] {
            for deep in [false, true] {
                job.deep = deep;
                let mut grid = Grid::new(job)?;
                grid.cols = 3;
                grid.rows = 2;
                let path = dir.path().join(format!("result-{deep}.{format}"));
                let progress = Progress::default();
                progress.pause.store(true, Relaxed);
                assert!(grid.capture(&path, &progress).is_err());
                assert!(!path.exists());
                progress.pause.store(false, Relaxed);
                grid.capture(&path, &progress)?;
                let got = files::read(&path)?;
                assert_eq!(got.as_rgb16().is_some(), deep);
                assert_eq!(got.to_rgb8(), expected.to_rgb8());
            }
        }
        Ok(())
    }
    #[test]
    fn full_bed() -> Result<()> {
        let mut job = Job::new(&Default::default(), false);
        job.request.dpi = 4800;
        job.twain = true;
        job.deep = true;
        let grid = Grid::new(job)?;
        assert_eq!(grid.width, 40800);
        assert!(grid.height > 56000);
        for y in 0..grid.rows {
            for x in 0..grid.cols {
                grid.request(x, y).estimate()?;
            }
        }
        Ok(())
    }
}
