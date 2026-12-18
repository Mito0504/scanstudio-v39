type Rgb16Image = image::ImageBuffer<image::Rgb<u16>, Vec<u16>>;
use crate::scan::{Area, check};
use anyhow::{Result, ensure};
use image::{DynamicImage as Img, GenericImageView, GrayImage, Rgb};
use serde::{Deserialize, Serialize};

#[derive(Clone, Copy, Serialize, Deserialize, PartialEq, Debug)]
#[serde(default)]
pub struct Adjust {
    pub dust: bool,
    pub dewarp: bool,
    pub adaptive: bool,
    pub brightness: i32,
    pub contrast: f32,
    pub gamma: f32,
    pub saturation: f32,
    pub levels: bool,
    pub balance: bool,
    pub clean: bool,
    pub descreen: bool,
    pub sharp: bool,
    pub noise: bool,
    pub mono: bool,
    pub threshold: u8,
    pub deskew: bool,
    pub angle: f32,
    pub gutter: bool,
}
impl Default for Adjust {
    fn default() -> Self {
        Self {
            brightness: 0,
            dust: false,
            dewarp: false,
            adaptive: false,
            contrast: 0.,
            gamma: 1.,
            saturation: 1.,
            levels: false,
            balance: false,
            clean: false,
            descreen: false,
            sharp: false,
            noise: false,
            mono: false,
            threshold: 0,
            deskew: false,
            angle: 0.,
            gutter: false,
        }
    }
}
impl Adjust {
    pub fn preset(index: usize) -> Self {
        Self {
            levels: matches!(index, 3 | 4 | 6 | 8),
            balance: index == 6,
            noise: index == 6,
            dust: index == 6,
            adaptive: index == 1,
            sharp: matches!(index, 0 | 2 | 3 | 4 | 6 | 8 | 9),
            clean: index < 3,
            deskew: index < 3,
            descreen: index == 3,
            ..Default::default()
        }
    }
}
pub type Bounds = [[u16; 2]; 3];
pub fn levels(im: &Img, individual: bool) -> Bounds {
    let small = im.thumbnail(800, 800).into_rgb16();
    let mut hist = [[0u32; 1024]; 3];
    for p in small.pixels() {
        for (i, c) in p.0.iter().enumerate() {
            hist[i][(*c >> 6) as usize] += 1;
        }
    }
    let n = small.width() * small.height();
    let mut result = [[0, 65535]; 3];
    for (out, h) in result.iter_mut().zip(hist) {
        let mut total = 0;
        let mut lo = None;
        for (i, c) in h.iter().enumerate() {
            total += c;
            if total > n / 200 {
                lo.get_or_insert(i as u16 * 64);
            }
            if total >= n - n / 200 {
                let end = i as u16 * 64 + 63;
                if let Some(start) = lo
                    && end - start > 2048
                {
                    *out = [start, end];
                }
                break;
            }
        }
    }
    if !individual {
        result = [[
            result.iter().map(|r| r[0]).min().unwrap(),
            result.iter().map(|r| r[1]).max().unwrap(),
        ]; 3]
    }
    result
}
fn rotate(im: Img, deg: f32) -> Img {
    if deg.abs() < 0.01 {
        return im;
    }
    let (w, h) = im.dimensions();
    let (s, c) = deg.to_radians().sin_cos();
    let (cx, cy) = ((w - 1) as f32 / 2., (h - 1) as f32 / 2.);
    let src = im.into_rgb16();
    image::ImageBuffer::from_fn(w, h, |x, y| {
        let (u, v) = (x as f32 - cx, y as f32 - cy);
        image::imageops::interpolate_bilinear(&src, c * u + s * v + cx, -s * u + c * v + cy)
            .unwrap_or(Rgb([65535; 3]))
    })
    .into()
}
// Buscar el ángulo que concentra la tinta en el menor número de renglones.
fn skew(im: &Img) -> f32 {
    let small = im.thumbnail(800, 800).into_luma8();
    let pts: Vec<_> = small
        .enumerate_pixels()
        .filter(|(_, _, p)| p[0] < 135)
        .step_by(3)
        .map(|(x, y, _)| (x as f32, y as f32))
        .collect();
    if pts.len() < 50 || pts.len() * 6 > small.len() {
        return 0.;
    }
    let mut best = (0, 0f32);
    for i in -40..=40 {
        let angle = i as f32 / 5.;
        let t = angle.to_radians().tan();
        let mut bins = [0u32; 1200];
        for &(x, y) in &pts {
            bins[(y + t * x + 180.).round() as usize] += 1;
        }
        let score = bins.iter().map(|n| (*n as u64).pow(2)).sum::<u64>();
        if score > best.0 || score == best.0 && angle.abs() < best.1.abs() {
            best = (score, angle)
        }
    }
    best.1
}
// Filtro de mediana selectivo. Corrige puntos aislados y conserva trazos y bordes.
fn dust(im: &mut Rgb16Image) {
    let (w, h) = im.dimensions();
    if w < 3 || h < 3 {
        return;
    }
    let mut above = im.rows().next().unwrap().copied().collect::<Vec<_>>();
    for y in 1..h - 1 {
        let mut left = im[(0, y)];
        for x in 1..w - 1 {
            let i = x as usize;
            let center = im[(x, y)];
            let around = [
                above[i - 1],
                above[i],
                above[i + 1],
                left,
                im[(x + 1, y)],
                im[(x - 1, y + 1)],
                im[(x, y + 1)],
                im[(x + 1, y + 1)],
            ];
            for c in 0..3 {
                let mut values = around.map(|p| p[c]);
                values.sort_unstable();
                if center[c].abs_diff(values[4]) > 8500 && values[6] - values[1] < 5500 {
                    im[(x, y)][c] = values[4];
                }
            }
            above[i - 1] = left;
            left = center;
        }
        above[w as usize - 2] = left;
        above[w as usize - 1] = im[(w - 1, y)];
    }
}

// Umbral local con ventana deslizante. Memoria auxiliar proporcional al ancho.
fn adaptive(im: &mut Rgb16Image) {
    let (w, h) = im.dimensions();
    let r = (w / 60).clamp(4, 64);
    let mut columns = vec![0u64; w as usize];
    let mut original = std::collections::VecDeque::<Vec<u16>>::new();
    let mut bottom = 0;
    for y in 0..h {
        if y > r {
            for (c, v) in columns.iter_mut().zip(original.pop_front().unwrap()) {
                *c -= v as u64;
            }
        }
        while bottom < (y + r + 1).min(h) {
            let row = (0..w).map(|x| im[(x, bottom)][0]).collect::<Vec<_>>();
            for (c, &v) in columns.iter_mut().zip(&row) {
                *c += v as u64;
            }
            original.push_back(row);
            bottom += 1;
        }
        let mut sum = 0;
        for x in 0..w {
            if x == 0 {
                sum = columns[..(r + 1).min(w) as usize].iter().sum();
            } else if x + r < w {
                sum += columns[(x + r) as usize];
            }
            if x > r {
                sum -= columns[(x - r - 1) as usize];
            }
            let count = original.len() as u64 * ((x + r + 1).min(w) - x.saturating_sub(r)) as u64;
            let v = im[(x, y)][0] as u64;
            im[(x, y)] = Rgb([if v > 4000 && v * 100 * count >= sum * 88 {
                65535
            } else {
                0
            }; 3]);
        }
    }
}

pub fn apply(mut im: Img, a: Adjust, reference: Option<Bounds>) -> Img {
    if a == Adjust::default() {
        return im;
    }
    let deep = im.color().bits_per_pixel() / im.color().channel_count() as u16 > 8;
    let angle = a.angle + if a.deskew { skew(&im) } else { 0. };
    im = rotate(im, angle);
    if a.dewarp {
        im = crate::book::flatten(im);
    }
    if a.descreen || a.noise {
        im = im.blur(if a.noise { 1.1 } else { 0.75 });
    }
    if a.sharp {
        im = im.unsharpen(1., 3);
    }
    let bounds = if a.levels || a.balance {
        reference.unwrap_or_else(|| levels(&im, a.balance))
    } else {
        [[0, 65535]; 3]
    };
    let mut data = im.into_rgb16();
    if a.dust {
        dust(&mut data);
    }
    let tables: Vec<Vec<f32>> = bounds
        .into_iter()
        .map(|[lo, hi]| {
            (0..=65535)
                .map(|v| {
                    let x =
                        ((v as f32 - lo as f32) / (hi as f32 - lo as f32).max(1.)).clamp(0., 1.);
                    (x.powf(1. / a.gamma.max(0.1)) - 0.5) * (1. + a.contrast / 100.)
                        + 0.5
                        + a.brightness as f32 / 255.
                })
                .collect()
        })
        .collect();
    let mut shade = vec![1f32; data.width() as usize];
    if a.gutter {
        for (x, gain) in shade.iter_mut().enumerate() {
            let col = (0..data.height()).map(|y| data[(x as u32, y)]);
            let mut h = [0; 256];
            for p in col {
                h[(p[1] >> 8) as usize] += 1;
            }
            let mut sum = 0;
            for i in (0..256).rev() {
                sum += h[i];
                if sum > data.height() / 10 {
                    *gain = (245. / (i as f32 + 1.)).clamp(1., 2.);
                    break;
                }
            }
        }
    }
    for (x, _, p) in data.enumerate_pixels_mut() {
        let rgb: [f32; 3] = std::array::from_fn(|i| tables[i][p[i] as usize] * shade[x as usize]);
        let y = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2];
        for i in 0..3 {
            let v = if a.adaptive {
                y
            } else if a.threshold > 0 {
                if y * 255. >= a.threshold as f32 {
                    1.
                } else {
                    0.
                }
            } else if a.clean && y > 0.88 {
                1.
            } else if a.mono {
                y
            } else {
                y + (rgb[i] - y) * a.saturation
            };
            p[i] = (v * 65535.).round() as u16;
        }
    }
    if a.adaptive {
        adaptive(&mut data);
    }
    let out = Img::ImageRgb16(data);
    if deep { out } else { out.into_rgb8().into() }
}

pub fn crop(im: &Img, [x, y, w, h]: [u32; 4]) -> Result<Img> {
    ensure!(
        x < im.width()
            && y < im.height()
            && w > 0
            && h > 0
            && w <= im.width() - x
            && h <= im.height() - y,
        "Recorte fuera de la imagen"
    );
    Ok(im.crop_imm(x, y, w, h))
}
// Estimar el rectángulo de menor área sobre los extremos de cada fila.
// Si no hay una mejora clara se conservan los píxeles sin interpolar.
fn orient(im: Img, background: Rgb<u8>) -> Result<Img> {
    let small = im.thumbnail(600, 600).into_rgb8();
    let (w, h) = small.dimensions();
    if w.min(h) < 20 {
        return Ok(im);
    }
    let mut points = vec![];
    for (y, row) in small.rows().enumerate() {
        let mut fg = row
            .enumerate()
            .filter(|(_, p)| (0..3).any(|c| p[c].abs_diff(background[c]) > 28))
            .map(|(x, _)| x);
        if let Some(l) = fg.next() {
            points.push((l as f32, y as f32));
            points.push((fg.next_back().unwrap_or(l) as f32, y as f32));
        }
    }
    if points.len() < 24 {
        return Ok(im);
    }
    let original = (w * h) as f32;
    let mut best = (original, 0., 0., 0., 0., 0.);
    for i in -100..=100 {
        let angle = (i as f32 * 0.25).to_radians();
        let (s, c) = angle.sin_cos();
        let (mut x0, mut y0, mut x1, mut y1) = (f32::MAX, f32::MAX, f32::MIN, f32::MIN);
        for &(x, y) in &points {
            let (u, v) = (x * c + y * s, y * c - x * s);
            x0 = x0.min(u);
            y0 = y0.min(v);
            x1 = x1.max(u);
            y1 = y1.max(v);
        }
        let area = (x1 - x0 + 1.) * (y1 - y0 + 1.);
        if area < best.0 {
            best = (area, angle, x0, y0, x1, y1);
        }
    }
    let (area, angle, x0, y0, x1, y1) = best;
    if area > 0.96 * original || angle.abs() < 0.01 {
        return Ok(im);
    }
    let (s, c) = angle.sin_cos();
    let scale = im.width() as f32 / w as f32;
    let ow = ((x1 - x0 + 1.) * scale).round() as u32;
    let oh = ((y1 - y0 + 1.) * scale).round() as u32;
    check(ow, oh)?;
    let deep = im.color().bits_per_pixel() > im.color().channel_count() as u16 * 8;
    let src = im.into_rgb16();
    let out = Img::ImageRgb16(image::ImageBuffer::from_fn(ow, oh, |x, y| {
        let (u, v) = (x as f32 + x0 * scale, y as f32 + y0 * scale);
        image::imageops::interpolate_bilinear(&src, u * c - v * s, u * s + v * c)
            .unwrap_or(Rgb(background.0.map(|n| n as u16 * 257)))
    }));
    Ok(if deep { out } else { out.into_rgb8().into() })
}

// Componentes conexos sobre una copia pequeña; recortar siempre el original.
pub fn split(im: &Img, area: Area) -> Result<Vec<Img>> {
    let (w, h) = im.dimensions();
    if area == Area::Libro {
        ensure!(w >= 2, "Página demasiado estrecha");
        let gray = im.thumbnail(600, 600).into_luma8();
        let n = gray.width();
        let center = (n * 4 / 10..=n * 6 / 10)
            .map(|x| {
                let sum = gray
                    .rows()
                    .map(|mut row| row.nth(x as usize).unwrap()[0] as u64)
                    .sum::<u64>();
                (sum + u64::from(x.abs_diff(n / 2)) * gray.height() as u64, x)
            })
            .min()
            .unwrap()
            .1;
        let x = ((center as u64 * w as u64 / n as u64) as u32).clamp(1, w - 1);
        return Ok(vec![im.crop_imm(0, 0, x, h), im.crop_imm(x, 0, w - x, h)]);
    }
    if !matches!(area, Area::Auto | Area::Varias) {
        return Ok(vec![im.clone()]);
    }
    let mask = im.thumbnail(900, 900).into_rgb8();
    let (mw, mh) = mask.dimensions();
    let corners = [(0, 0), (mw - 1, 0), (0, mh - 1), (mw - 1, mh - 1)];
    let bg = Rgb(std::array::from_fn(|i| {
        let mut values = corners.map(|xy| mask[xy][i]);
        values.sort_unstable();
        values[1]
    }));
    let mut active: Vec<_> = mask
        .pixels()
        .map(|p| (0..3).any(|i| p[i].abs_diff(bg[i]) > 28))
        .collect();
    let mut boxes = Vec::new();
    for y in 0..mh {
        for x in 0..mw {
            if !active[(y * mw + x) as usize] {
                continue;
            }
            let mut queue = vec![(x, y)];
            let mut count = 0;
            let (mut l, mut t, mut r, mut b) = (x, y, x, y);
            while let Some((u, v)) = queue.pop() {
                if u >= mw || v >= mh || !std::mem::take(&mut active[(v * mw + u) as usize]) {
                    continue;
                }
                l = l.min(u);
                t = t.min(v);
                r = r.max(u);
                b = b.max(v);
                count += 1;
                queue.extend([
                    (u.wrapping_sub(1), v),
                    (u + 1, v),
                    (u, v.wrapping_sub(1)),
                    (u, v + 1),
                ]);
            }
            if count > mw * mh / 200 {
                boxes.push((l, t, r + 1, b + 1));
            }
        }
    }
    if boxes.is_empty() {
        return Ok(vec![im.clone()]);
    }
    if area == Area::Auto {
        boxes = vec![
            boxes
                .into_iter()
                .reduce(|a, b| (a.0.min(b.0), a.1.min(b.1), a.2.max(b.2), a.3.max(b.3)))
                .unwrap(),
        ];
    }
    boxes
        .into_iter()
        .map(|(l, t, r, b)| {
            let scale = |x: u32, n: u32, m: u32| (x as u64 * n as u64 / m as u64) as u32;
            let x = scale(l, w, mw);
            let y = scale(t, h, mh);
            let piece = crop(im, [x, y, scale(r, w, mw) - x, scale(b, h, mh) - y])?;
            if area == Area::Varias {
                orient(piece, bg)
            } else {
                Ok(piece)
            }
        })
        .collect()
}

// Traslación horizontal con solapamiento automático o manual. Fundido lineal.
fn overlap(a: &GrayImage, b: &GrayImage) -> Result<u32> {
    let n = a.width().min(b.width());
    ensure!(n >= 10, "Tomas demasiado pequeñas");
    let mut best = (f64::INFINITY, 0);
    for k in n / 10..=n * 4 / 5 {
        let (mut error, mut count) = (0., 0.);
        for y in (0..a.height()).step_by((a.height() / 60).max(1) as usize) {
            for x in (0..k).step_by((k / 60).max(1) as usize) {
                error += a[(a.width() - k + x, y)][0].abs_diff(b[(x, y)][0]) as f64;
                count += 1.;
            }
        }
        if error / count < best.0 {
            best = (error / count, k);
        }
    }
    ensure!(
        best.0 < 36.,
        "Sin coincidencia fiable. Alinee las tomas y deje un 30 % de solapamiento."
    );
    Ok(best.1)
}
pub fn join(a: &Img, b: &Img, vertical: bool, percent: u32) -> Result<Img> {
    if vertical {
        return Ok(join(&a.rotate270(), &b.rotate270(), false, percent)?.rotate90());
    }
    ensure!(a.height() == b.height(), "Iguale las alturas de las tomas");
    let k = if percent == 0 {
        overlap(&a.to_luma8(), &b.to_luma8())?
    } else {
        ensure!(percent <= 90, "Solapamiento no válido");
        (a.width().min(b.width()) as u64 * percent as u64 / 100) as u32
    };
    let start = a.width() - k;
    let width = start
        .checked_add(b.width())
        .ok_or_else(|| anyhow::anyhow!("Ancho excesivo"))?;
    check(width, a.height())?;
    let deep = [a, b]
        .iter()
        .any(|p| p.color().bits_per_pixel() > p.color().channel_count() as u16 * 8);
    let (a, b) = (a.to_rgb16(), b.to_rgb16());
    let im = Img::ImageRgb16(image::ImageBuffer::from_fn(width, a.height(), |x, y| {
        if x < start {
            return a[(x, y)];
        }
        if x >= a.width() {
            return b[(x - start, y)];
        }
        let f = (x - start) as f32 / k as f32;
        Rgb(std::array::from_fn(|i| {
            ((1. - f) * a[(x, y)][i] as f32 + f * b[(x - start, y)][i] as f32).round() as u16
        }))
    }));
    Ok(if deep { im } else { im.into_rgb8().into() })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::scan::Request;
    #[test]
    fn photos() {
        let im = Request {
            dpi: 75,
            ..Default::default()
        }
        .simulate()
        .unwrap();
        assert_eq!(split(&im, Area::Varias).unwrap().len(), 2);
        assert_eq!(split(&im, Area::Auto).unwrap().len(), 1);
    }
    #[test]
    fn book() {
        let im = Request {
            dpi: 75,
            area: Area::Libro,
            ..Default::default()
        }
        .simulate()
        .unwrap();
        let p = split(&im, Area::Libro).unwrap();
        assert!(p[0].width().abs_diff(319) < 8);
        assert_eq!(p[0].width() + p[1].width(), 638);
    }
    #[test]
    fn precision() {
        let im = Img::new_rgb16(7, 7);
        let out = apply(
            im,
            Adjust {
                brightness: 1,
                ..Default::default()
            },
            None,
        );
        assert_eq!(out.as_rgb16().unwrap()[(1, 1)][0], 257);
        assert!(crop(&out, [1, 0, u32::MAX, 4]).is_err());
    }
    #[test]
    fn mosaic() {
        let im = Img::ImageRgb16(image::ImageBuffer::from_fn(150, 80, |x, y| {
            Rgb([((x * 3491 + y * 1281) % 65536) as u16; 3])
        }));
        let a = im.crop_imm(0, 0, 100, 80);
        let b = im.crop_imm(50, 0, 100, 80);
        assert_eq!(join(&a, &b, false, 0).unwrap(), im);
        assert_eq!(
            join(&a.rotate90(), &b.rotate90(), true, 50).unwrap(),
            im.rotate90()
        );
    }
}

#[test]
fn restoration() {
    let mut image = Rgb16Image::from_pixel(32, 40, Rgb([50000; 3]));
    image[(7, 7)] = Rgb([0; 3]);
    dust(&mut image);
    assert_eq!(image[(7, 7)][0], 50000);
    for y in 1..39 {
        image[(7, y)] = Rgb([9000; 3]);
    }
    adaptive(&mut image);
    assert_eq!(image[(7, 25)][0], 0);
    assert_eq!(image[(20, 25)][0], 65535);
}

#[test]
fn tilted_photo() -> Result<()> {
    let im = Img::ImageRgb8(image::RgbImage::from_fn(350, 300, |x, y| {
        let (x, y) = (x as f32 - 170., y as f32 - 150.);
        let (s, c) = 14f32.to_radians().sin_cos();
        if (x * c + y * s).abs() < 100. && (y * c - x * s).abs() < 50. {
            Rgb([32, 40, 60])
        } else {
            Rgb([255; 3])
        }
    }));
    let photos = split(&im, Area::Varias)?;
    assert_eq!(photos.len(), 1);
    assert!(photos[0].width().abs_diff(200) < 3 && photos[0].height().abs_diff(100) < 3);
    Ok(())
}
