//! Registro rígido de dos tomas por correlación multiescala.
//! La posición de B se expresa en el sistema de la primera toma.
use crate::scan::check;
use anyhow::{Result, ensure};
use image::{
    DynamicImage as Img, GenericImageView, GrayImage, ImageBuffer, Rgb,
    imageops::{FilterType, interpolate_bilinear},
};
#[derive(Clone, Copy, Debug, Default)]
struct Pose {
    x: f32,
    y: f32,
    angle: f32,
}
impl Pose {
    fn cs(self) -> (f32, f32) {
        self.angle.to_radians().sin_cos()
    }
    fn forward(self, x: f32, y: f32) -> (f32, f32) {
        let (s, c) = self.cs();
        (self.x + c * x - s * y, self.y + s * x + c * y)
    }
}
fn reduced(img: &Img, step: u32) -> GrayImage {
    let (w, h) = img.dimensions();
    img.resize_exact((w / step).max(1), (h / step).max(1), FilterType::Triangle)
        .into_luma8()
}

// Correlación normalizada: no premiar coincidencias en márgenes blancos.
fn score(a: &GrayImage, b: &GrayImage, p: Pose, samples: u32) -> f32 {
    let (s, c) = p.cs();
    let (mut n, mut av, mut bv, mut aa, mut bb, mut ab) = (0., 0., 0., 0., 0., 0.);
    let step = (b.height() / samples).max(1) as usize;
    let left = (a.width() as f32 - p.x + s.max(0.) * b.height() as f32).max(0.);
    let limit = b.width().min((left / c).ceil() as u32);
    let dx = (limit / samples).max(1) as usize;
    for j in (0..b.height()).step_by(step) {
        let u = p.x - s * j as f32;
        let v = p.y + c * j as f32;
        for i in (0..limit).step_by(dx) {
            let x = u + c * i as f32;
            let y = v + s * i as f32;
            if x < 0. || y < 0. || x >= a.width() as f32 - 1. || y >= a.height() as f32 - 1. {
                continue;
            }
            let (ix, iy) = (x as u32, y as u32);
            let (fx, fy) = (x - ix as f32, y - iy as f32);
            let interp = |k| (1. - fx) * a[(ix, k)][0] as f32 + fx * a[(ix + 1, k)][0] as f32;
            let l = interp(iy) * (1. - fy) + interp(iy + 1) * fy;
            let r = b[(i, j)][0] as f32;
            n += 1.;
            av += l;
            bv += r;
            aa += l * l;
            bb += r * r;
            ab += l * r;
        }
    }
    let var_a = n * aa - av * av;
    let var_b = n * bb - bv * bv;
    if n < 30. || var_a < n * n * 4. || var_b < n * n * 4. {
        return -1.;
    }
    (n * ab - av * bv) / (var_a * var_b).sqrt()
}
fn register(a: &Img, b: &Img) -> Result<Pose> {
    let (w, h) = a.dimensions();
    let (bw, bh) = b.dimensions();
    ensure!(
        w.min(h).min(bw).min(bh) >= 48,
        "Las tomas deben medir al menos 48 px por lado"
    );
    let mut step = (w.max(h).max(bw).max(bh) / 100).max(1).next_power_of_two();
    let mut seeds = vec![];
    let mut best_score = -1.;
    loop {
        let (aa, bb) = (reduced(a, step), reduced(b, step));
        let (aw, ah) = (aa.width() as i32, aa.height() as i32);
        let mut candidates = vec![];
        if seeds.is_empty() {
            let width = aa.width().min(bb.width()) as i32;
            for x in aw - width * 8 / 10..=aw - width / 8 {
                for y in -ah / 4..=ah / 4 {
                    for angle in [-6., -4., -2., 0., 2., 4., 6.] {
                        let pose = Pose {
                            x: x as f32,
                            y: y as f32,
                            angle,
                        };
                        candidates.push((score(&aa, &bb, pose, 13), pose));
                    }
                }
            }
        } else {
            let delta = (100. / ah.max(1) as f32).min(1.0);
            for seed in seeds.drain(..) {
                let seed: Pose = seed;
                for dx in -3..=3 {
                    for dy in -3..=3 {
                        for k in -3..=3 {
                            let pose = Pose {
                                x: 2. * seed.x + dx as f32,
                                y: 2. * seed.y + dy as f32,
                                angle: seed.angle + k as f32 * delta,
                            };
                            candidates.push((score(&aa, &bb, pose, 25), pose));
                        }
                    }
                }
            }
        }
        candidates.sort_unstable_by(|a, b| b.0.total_cmp(&a.0));
        for (_, p) in candidates {
            if seeds
                .iter()
                .all(|q| (q.x - p.x).abs() + (q.y - p.y).abs() + (q.angle - p.angle).abs() > 1.5)
            {
                seeds.push(p);
            }
            if seeds.len() == 5 {
                break;
            }
        }
        let mut best = seeds[0];
        if step == 1 {
            for delta in [1., 0.5, 0.25, 0.125] {
                let start = best;
                best_score = score(&aa, &bb, best, 50);
                for dx in -1..=1 {
                    for dy in -1..=1 {
                        for k in -2..=2 {
                            let p = Pose {
                                x: start.x + dx as f32 * delta,
                                y: start.y + dy as f32 * delta,
                                angle: start.angle + k as f32 * delta * 60. / ah as f32,
                            };
                            let corr = score(&aa, &bb, p, 50);
                            if corr > best_score {
                                best = p;
                                best_score = corr;
                            }
                        }
                    }
                }
            }
            ensure!(
                best_score > 0.67 && best.x > 0. && best.x < w as f32,
                "Sin coincidencia fiable. Revise el orden y deje al menos 30 % de solapamiento con detalle."
            );
            return Ok(best);
        }
        step /= 2;
    }
}
pub fn join(a: &Img, b: &Img, vertical: bool) -> Result<Img> {
    if vertical {
        return Ok(join(&a.rotate270(), &b.rotate270(), false)?.rotate90());
    }
    let p = register(a, b)?;
    let (w, h) = a.dimensions();
    let (bw, bh) = b.dimensions();
    let (mut left, mut top, mut right, mut bottom) = (0f32, 0f32, w as f32, h as f32);
    for x in [0., bw as f32] {
        for y in [0., bh as f32] {
            let (u, v) = p.forward(x, y);
            left = left.min(u.floor());
            top = top.min(v.floor());
            right = right.max(u.ceil());
            bottom = bottom.max(v.ceil());
        }
    }
    let (ow, oh) = ((right - left) as u32, (bottom - top) as u32);
    check(ow, oh)?;
    let deep = [a, b]
        .iter()
        .any(|im| im.color().bits_per_pixel() > 8 * im.color().channel_count() as u16);
    let (a, b) = (a.to_rgb16(), b.to_rgb16());
    let mut diffs = Vec::new();
    for j in (0..bh).step_by((bh / 120).max(1) as usize) {
        for i in (0..bw).step_by((bw / 120).max(1) as usize) {
            let (x, y) = p.forward(i as f32, j as f32);
            if let Some(pixel) = interpolate_bilinear(&a, x, y) {
                let other = b[(i, j)];
                if (3000..62000).contains(&pixel[1]) && (3000..62000).contains(&other[1]) {
                    diffs.push(pixel[1] as i32 - other[1] as i32);
                }
            }
        }
    }
    diffs.sort_unstable();
    let shift = diffs
        .get(diffs.len() / 2)
        .copied()
        .unwrap_or(0)
        .clamp(-10000, 10000) as f32;
    let (s, c) = p.cs();
    let out = Img::ImageRgb16(ImageBuffer::from_fn(ow, oh, |i, j| {
        let (x, y) = (left + i as f32, top + j as f32);
        let (u, v) = (
            c * (x - p.x) + s * (y - p.y),
            -s * (x - p.x) + c * (y - p.y),
        );
        let orig = if x >= 0. && x < w as f32 && y >= 0. && y < h as f32 {
            Some(a[(x as u32, y as u32)])
        } else {
            None
        };
        let Some(extra) = interpolate_bilinear(&b, u, v) else {
            return orig.unwrap_or(Rgb([65535; 3]));
        };
        let gain = if orig.is_some() {
            let da = (w as f32 - x).min(y + 1.).min(h as f32 - y);
            let db = (u + 1.).min(v + 1.).min(bh as f32 - v);
            db / (da + db)
        } else {
            1.
        };
        Rgb(std::array::from_fn(|k| {
            ((1. - gain) * orig.map_or(0, |p| p[k]) as f32 + gain * (extra[k] as f32 + shift))
                .round() as u16
        }))
    }));
    Ok(if deep { out } else { out.into_rgb8().into() })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn rotated_exposure() -> Result<()> {
        let src = image::GrayImage::from_fn(500, 220, |x, y| {
            let value = ((x / 7 * 107) ^ (y / 8 * 83) ^ (x * y / 15)) % 180;
            image::Luma([(value + 30) as u8])
        });
        let a = Img::ImageLuma8(image::imageops::crop_imm(&src, 0, 0, 300, 200).to_image());
        let known = Pose {
            x: 176.,
            y: 7.,
            angle: 3.,
        };
        let b = Img::ImageLuma8(image::GrayImage::from_fn(280, 180, |x, y| {
            let (u, v) = known.forward(x as f32, y as f32);
            image::Luma([interpolate_bilinear(&src, u, v).unwrap()[0] + 12])
        }));
        let pose = register(&a, &b)?;
        assert!(
            (pose.x - known.x).abs() < 1.
                && (pose.y - known.y).abs() < 1.
                && (pose.angle - known.angle).abs() < 0.3,
            "{pose:?}"
        );
        let out = join(&a, &b, false)?;
        assert!(out.width().abs_diff(456) <= 1);
        Ok(())
    }
    #[test]
    fn blank() {
        let im = Img::new_luma8(64, 64);
        assert!(join(&im, &im, false).is_err());
    }
}
