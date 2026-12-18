use crate::scan::{Area, Mode, Request};
use anyhow::{Result, ensure};
use image::{DynamicImage as Img, GenericImageView, Rgb, RgbImage, imageops::FilterType};
use serde::{Deserialize, Serialize};

#[derive(Clone, Copy, Debug, Serialize, Deserialize, PartialEq)]
pub struct Job {
    pub request: Request,
    pub sim: bool,
    pub direct: bool,
    pub twain: bool,
    pub deep: bool,
    pub fast: bool,
}
impl Job {
    pub fn new(l: &crate::files::Library, sim: bool) -> Self {
        let fast = l.fast && l.request.mode == Mode::Color && l.request.dpi >= 600;
        Self {
            request: l.request,
            sim,
            direct: l.direct,
            twain: l.twain && !l.direct,
            deep: l.twain && !l.direct && l.deep && !fast && l.request.mode != Mode::Binario,
            fast,
        }
    }
    pub fn hardware(self) -> Request {
        let mut req = self.request;
        if self.direct {
            req.dpi = [300, 600, 1200, 2400, 4800]
                .into_iter()
                .find(|d| *d >= req.dpi)
                .unwrap_or(4800);
        }
        req
    }
    fn chroma(self) -> Request {
        let mut r = self.request;
        r.dpi = match r.dpi {
            0..=799 => 150,
            800..=1199 => 200,
            1200..=2399 => 300,
            2400..=3199 => 600,
            3200..=4799 => 800,
            _ => 1200,
        };
        r
    }
    pub fn estimate(self) -> Result<(u64, f32)> {
        let r = self.hardware();
        let (bytes, t) = r.estimate()?;
        if self.twain || self.direct {
            crate::transfer::Plan::new(r, self.deep)?;
        }
        let time = if self.fast {
            Request {
                mode: Mode::Gris,
                ..r
            }
            .estimate()?
            .1 + Self {
                request: self.chroma(),
                ..self
            }
            .hardware()
            .estimate()?
            .1
        } else {
            t
        };
        Ok((bytes * if self.deep { 2 } else { 1 }, time))
    }
    fn single(self) -> Result<(Img, bool)> {
        self.estimate()?;
        let req = self.request;
        if self.sim {
            let im = req.simulate()?;
            return Ok((
                if self.deep {
                    im.into_rgb16().into()
                } else {
                    im
                },
                false,
            ));
        }
        #[cfg(windows)]
        {
            if self.twain || self.direct {
                let native = self.hardware();
                let (im, partial) = crate::twain::capture(native, self.deep, self.direct)?;
                if native.dpi != req.dpi {
                    let (w, h) = req.size()?;
                    let height = if partial {
                        (im.height() as f32 * req.dpi as f32 / native.dpi as f32).round() as u32
                    } else {
                        h
                    };
                    return Ok((
                        im.resize_exact(w, height.max(1), FilterType::Lanczos3),
                        partial,
                    ));
                }
                Ok((im, partial))
            } else {
                let _apt = crate::platform::Apartment::new()?;
                Ok((crate::platform::capture(req)?, false))
            }
        }
        #[cfg(not(windows))]
        anyhow::bail!("El escáner físico requiere Windows")
    }
    pub fn run(self) -> Result<(Img, bool)> {
        if !self.fast {
            return self.single();
        }
        let gray = Self {
            fast: false,
            deep: false,
            request: Request {
                mode: Mode::Gris,
                ..self.request
            },
            ..self
        };
        let (detail, partial) = gray.single()?;
        if partial {
            return Ok((detail, true));
        }
        let color = Self {
            fast: false,
            deep: false,
            request: self.chroma(),
            ..self
        };
        let Ok((rgb, false)) = color.single() else {
            return Ok((detail, true));
        };
        Ok((fuse(detail, rgb), false))
    }
    pub fn resume(self, first: Img) -> Result<(Img, bool)> {
        ensure!(
            !self.fast,
            "La captura de dos pasadas requiere repetir la toma"
        );
        let [x, y, w, h] = self.request.region()?;
        let offset = first.height() as f32 * 25.4 / self.request.dpi as f32;
        ensure!(offset < h, "La zona está completa");
        // Recapturar como mínimo el último milímetro para selecciones muy cortas.
        let start = offset.min((h - 1.).max(0.));
        let mut next = self;
        next.request.area = Area::Seleccion;
        next.request.rect = [x, y + start, w, (h - start).min(297. - (y + start))];
        let (tail, partial) = next.run()?;
        let skip = first.height() - crate::scan::pixels(start, self.request.dpi);
        ensure!(tail.height() > skip, "No se recibieron filas nuevas");
        let new_h = first.height() + tail.height() - skip;
        let width = first.width().min(tail.width());
        ensure!(
            first.width().abs_diff(tail.width()) <= 10,
            "Anchos incompatibles"
        );
        crate::scan::check(width, new_h)?;
        macro_rules! append {
            ($method:ident) => {{
                let mut out = image::ImageBuffer::new(width, new_h);
                let pos = first.height() as i64;
                image::imageops::replace(&mut out, &first.$method(), 0, 0);
                let extra = tail.$method();
                image::imageops::replace(
                    &mut out,
                    &extra.view(0, skip, width, extra.height() - skip).to_image(),
                    0,
                    pos,
                );
                Img::from(out)
            }};
        }
        Ok((
            if self.deep {
                append!(into_rgb16)
            } else {
                append!(into_rgb8)
            },
            partial,
        ))
    }
}
// Inyectar la luminancia de la pasada de detalle en el color ampliado.
fn fuse(detail: Img, chroma: Img) -> Img {
    let (w, h) = detail.dimensions();
    let rgb = chroma.resize_exact(w, h, FilterType::Triangle).into_rgb8();
    let gray = detail.into_luma8();
    RgbImage::from_fn(w, h, |x, y| {
        let pixel = rgb[(x, y)].0;
        let [r, g, b] = pixel.map(f32::from);
        let y0 = 0.299 * r + 0.587 * g + 0.114 * b;
        let l = gray[(x, y)][0] as f32;
        let scale = pixel.iter().fold(1f32, |s, &v| {
            let d = v as f32 - y0;
            if d > 0. {
                s.min((255. - l) / d)
            } else if d < 0. {
                s.min(-l / d)
            } else {
                s
            }
        });
        Rgb(pixel.map(|v| (l + scale * (v as f32 - y0)).round() as u8))
    })
    .into()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn chroma_detail() {
        let gray = Img::ImageLuma8(image::GrayImage::from_fn(256, 1, |x, _| {
            image::Luma([x as u8])
        }));
        let im = fuse(
            gray,
            Img::ImageRgb8(RgbImage::from_pixel(1, 1, Rgb([180, 70, 40]))),
        );
        for x in 0..256 {
            let [r, g, b] = im.as_rgb8().unwrap()[(x, 0)].0.map(f32::from);
            assert!((0.299 * r + 0.587 * g + 0.114 * b - x as f32).abs() < 1.);
        }
    }
    #[test]
    fn continuation() -> Result<()> {
        let mut job = Job::new(&Default::default(), true);
        job.request.dpi = 75;
        let first = Img::new_rgb8(638, 300);
        let (im, incomplete) = job.resume(first)?;
        assert!(!incomplete);
        assert_eq!(im.dimensions(), (638, 877));
        assert_eq!(im.get_pixel(0, 299)[0], 0);
        assert_eq!(im.get_pixel(0, 300)[0], 255);
        Ok(())
    }
}
