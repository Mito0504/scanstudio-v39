//! Corrección de renglones curvos y separación de pliegos.
use anyhow::{Result, ensure};
use image::{DynamicImage as Img, GenericImageView, ImageBuffer, Rgb};
const B: usize = 24;
const Z: usize = 5;

fn shift(a: &[f32], b: &[f32], limit: i32) -> Option<f32> {
    // La búsqueda parte del cero para evitar saltos a renglones vecinos.
    let score = |d: i32| {
        let start = (-d).max(0) as usize;
        let end = a.len() - d.max(0) as usize;
        let mut sum = 0.;
        for (x, y) in a[start..end].iter().zip(&b[d.max(0) as usize..]) {
            sum += x * y;
        }
        sum
    };
    let mut best = (score(0), 0);
    for i in 1..=limit {
        for d in [-i, i] {
            let s = score(d);
            if s > best.0 {
                best = (s, d);
            }
        }
    }
    let (s, d) = best;
    if s < 0.25 || d.abs() == limit {
        return None;
    }
    let (l, r) = (score(d - 1), score(d + 1));
    Some(d as f32 + 0.5 * (r - l) / (2. * s - l - r).max(1e-6))
}
fn zone(gray: &image::GrayImage, z: usize) -> Option<[f32; B]> {
    let (w, h) = (gray.width() as usize, gray.height() as usize);
    let rows = z * h / Z..(z + 1) * h / Z;
    let mut profiles = vec![vec![0.; rows.len()]; B];
    let mut anchor = (0., 0);
    for (i, p) in profiles.iter_mut().enumerate() {
        for (v, y) in p.iter_mut().zip(rows.clone()) {
            *v = gray.as_raw()[y * w + i * w / B..y * w + (i + 1) * w / B]
                .iter()
                .filter(|&&x| x < 155)
                .count() as f32;
        }
        let avg = p.iter().sum::<f32>() / p.len() as f32;
        for v in p.iter_mut() {
            *v -= avg;
        }
        let norm = p.iter().map(|x| x * x).sum::<f32>().sqrt();
        if norm > anchor.0 {
            anchor = (norm, i);
        }
        for v in p {
            *v /= norm.max(1.);
        }
    }
    if anchor.0 < 4. {
        return None;
    }
    let mut offsets = [0f32; B];
    let mut count = 1;
    for step in [-1, 1] {
        let mut prev = anchor.1;
        let mut pos = prev as i32 + step;
        while (0..B as i32).contains(&pos) {
            let i = pos as usize;
            offsets[i] = offsets[prev];
            if let Some(d) = shift(&profiles[prev], &profiles[i], (h as i32 / 110).clamp(3, 14)) {
                let next = offsets[prev] + d;
                if next.abs() <= h as f32 * 0.06 {
                    offsets[i] = next;
                    count += 1;
                }
            }
            prev = i;
            pos += step;
        }
    }
    if count < 6 {
        return None;
    }
    let center = offsets.iter().sum::<f32>() / B as f32;
    Some(std::array::from_fn(|i| {
        (offsets[i.saturating_sub(1)] + 2. * offsets[i] + offsets[(i + 1).min(B - 1)]) / 4. - center
    }))
}
fn lerp(a: f32, b: f32, t: f32) -> f32 {
    a + (b - a) * t
}
fn index(x: u32, size: u32, n: usize) -> (usize, f32) {
    let v = (((x as f32 + 0.5) * n as f32 / size as f32) - 0.5).clamp(0., (n - 1) as f32);
    let i = (v as usize).min(n - 2);
    (i, v - i as f32)
}
pub fn flatten(im: Img) -> Img {
    let (w, h) = im.dimensions();
    let small = if w.max(h) > 1600 {
        im.thumbnail(1600, 1600).into_luma8()
    } else {
        im.to_luma8()
    };
    if small.width() < B as u32 * 8 || small.height() < Z as u32 * 40 {
        return im;
    }
    let density = small.iter().filter(|&&x| x < 155).count() as f32 / small.len() as f32;
    if !(0.008..0.47).contains(&density) {
        return im;
    }
    let fits: Vec<_> = (0..Z)
        .filter_map(|z| zone(&small, z).map(|v| (z, v)))
        .collect();
    if fits.is_empty() {
        return im;
    }
    let scale = h as f32 / small.height() as f32;
    if fits
        .iter()
        .all(|(_, v)| v.iter().all(|d| d.abs() * scale < 1.))
    {
        return im;
    }
    let field: Vec<Vec<_>> = (0..Z)
        .map(|z| {
            let row = &fits.iter().min_by_key(|(i, _)| i.abs_diff(z)).unwrap().1;
            (0..w)
                .map(|x| {
                    let (i, t) = index(x, w, B);
                    lerp(row[i], row[i + 1], t) * scale
                })
                .collect()
        })
        .collect();
    let src = im.into_rgb16();
    ImageBuffer::from_fn(w, h, |x, y| {
        let (i, t) = index(y, h, Z);
        let v = (y as f32 + lerp(field[i][x as usize], field[i + 1][x as usize], t))
            .clamp(0., (h - 1) as f32);
        let a = src[(x, v as u32)];
        let b = src[(x, (v as u32 + 1).min(h - 1))];
        Rgb(std::array::from_fn(|c| {
            lerp(a[c] as f32, b[c] as f32, v.fract()).round() as u16
        }))
    })
    .into()
}
pub fn split(im: &Img, horizontal: bool, percent: u32) -> Result<Vec<Img>> {
    let (w, h) = im.dimensions();
    let n = if horizontal { h } else { w };
    ensure!(
        n >= 2 && (1..100).contains(&percent),
        "Lomo fuera de la página"
    );
    let p = ((n as u64 * percent as u64 + 50) / 100).clamp(1, n as u64 - 1) as u32;
    Ok(if horizontal {
        vec![im.crop_imm(0, 0, w, p), im.crop_imm(0, p, w, h - p)]
    } else {
        vec![im.crop_imm(0, 0, p, h), im.crop_imm(p, 0, w - p, h)]
    })
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn curved_lines() {
        let im = Img::ImageRgb16(ImageBuffer::from_fn(600, 500, |x, y| {
            let curve = (((x as f32 - 300.) / 300.).powi(2) * 12.).round() as u32;
            Rgb([if (y + 20 - curve) % 20 < 4 {
                4123
            } else {
                65000
            }; 3])
        }));
        let flat = flatten(im);
        let line = flat.as_rgb16().unwrap();
        let ys: Vec<_> = (15..585)
            .map(|x| (180..200).find(|&y| line[(x, y)][0] < 30000).unwrap())
            .collect();
        assert!(ys.iter().max().unwrap() - ys.iter().min().unwrap() <= 3);
    }
    #[test]
    fn blank_and_horizontal() {
        let im = Img::new_rgb8(400, 500);
        assert_eq!(flatten(im.clone()), im);
        let p = split(&im, true, 38).unwrap();
        assert_eq!(p[0].dimensions(), (400, 190));
        assert_eq!(p[1].height(), 310);
        assert!(split(&im, false, 0).is_err());
    }
}
