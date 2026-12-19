//! Inferencia local. Los modelos están incluidos en el ejecutable.
use crate::ocr::Word;
use anyhow::{Context, Result, ensure};
use image::{DynamicImage as Img, RgbImage, imageops::FilterType};
use rten::Model;
use rten_tensor::{NdTensor, prelude::*};
use serde::{Deserialize, Serialize};
use std::sync::OnceLock;

// Cada modelo se carga una vez en el proceso, sin extraer DLL ni ficheros temporales.
macro_rules! model {
    ($file:literal) => {{
        static INSTANCE: OnceLock<Result<Model, String>> = OnceLock::new();
        INSTANCE
            .get_or_init(|| {
                Model::load_static_slice(include_bytes!(concat!("../assets/ai/", $file)))
                    .map_err(|err| format!("{}: {err}", $file))
            })
            .as_ref()
            .map_err(|msg| anyhow::anyhow!("{msg}"))?
    }};
}
fn run(model: &Model, data: NdTensor<f32, 4>) -> Result<(Vec<usize>, Vec<f32>)> {
    let tensor = model
        .run_one(data.into(), None)?
        .into_tensor::<f32>()
        .context("Se esperaba una salida de punto flotante")?;
    Ok((tensor.shape().to_vec(), tensor.into_data()))
}
fn input(img: &RgbImage, bgr: bool, norm: impl Fn(usize, f32) -> f32) -> NdTensor<f32, 4> {
    let (w, h) = (img.width() as usize, img.height() as usize);
    let mut data = vec![0f32; w * h * 3];
    for (i, p) in img.pixels().enumerate() {
        for c in 0..3 {
            data[i + w * h * c] = norm(c, p[if bgr { 2 - c } else { c }] as f32);
        }
    }
    NdTensor::from_data([1, 3, h, w], data)
}

fn lines(mut data: Vec<bool>, w: usize, h: usize) -> Vec<[usize; 4]> {
    let mut boxes = vec![];
    for i in 0..data.len() {
        if !data[i] {
            continue;
        }
        let mut queue = vec![i];
        data[i] = false;
        let (mut l, mut r, mut t, mut b) = (w, 0, h, 0);
        while let Some(index) = queue.pop() {
            let (x, y) = (index % w, index / w);
            l = l.min(x);
            t = t.min(y);
            r = r.max(x);
            b = b.max(y);
            for j in y.saturating_sub(1)..=(y + 1).min(h - 1) {
                for k in x.saturating_sub(1)..=(x + 1).min(w - 1) {
                    if std::mem::take(&mut data[j * w + k]) {
                        queue.push(j * w + k);
                    }
                }
            }
        }
        if b - t < 2 || r - l < 3 {
            continue;
        }
        let pad = ((b - t) * 3 / 4).max(3);
        boxes.push([
            l.saturating_sub(pad),
            t.saturating_sub(pad),
            (r + pad + 1).min(w),
            (b + pad + 1).min(h),
        ]);
    }
    boxes.sort_by_key(|p| p[0]);
    let mut rows = Vec::<[usize; 4]>::new();
    for rect in boxes {
        let cy = (rect[1] + rect[3]) / 2;
        let height = rect[3] - rect[1];
        if let Some(prev) = rows.iter_mut().rev().find(|q| {
            let size = (q[3] - q[1]).min(height);
            ((q[1] + q[3]) / 2).abs_diff(cy) < size / 3
                && rect[0] <= q[2] + size / 3
                && rect[2].saturating_sub(q[0]) < size * 28
        }) {
            prev[2] = prev[2].max(rect[2]);
            prev[1] = prev[1].min(rect[1]);
            prev[3] = prev[3].max(rect[3]);
        } else {
            rows.push(rect)
        }
    }
    rows.sort_by_key(|p| (p[1] + p[3]) / 2);
    rows
}
pub fn paddle(im: &Img) -> Result<Vec<Word>> {
    let det = model!("ch_PP-OCRv5_det_mobile.onnx");
    let rec = model!("latin_PP-OCRv5_rec_mobile.onnx");
    let dict = rec
        .metadata()
        .fields()
        .find_map(|(k, v)| (k == "character").then_some(v))
        .context("Sin diccionario latino")?;
    let alphabet: Vec<&str> = std::iter::once("")
        .chain(dict.lines())
        .chain([" "])
        .collect();
    let factor = (1536. / im.width().max(im.height()) as f32).min(2.);
    let dim = |x: u32| ((x as f32 * factor / 32.).round() as u32).max(1) * 32;
    let (w, h) = (dim(im.width()), dim(im.height()));
    let small = im.resize_exact(w, h, FilterType::Triangle).into_rgb8();
    let data = input(&small, true, |i, v| {
        (v / 255. - [0.485, 0.456, 0.406][i]) / [0.229, 0.224, 0.225][i]
    });
    let (_, scores) = run(det, data)?;
    ensure!(
        scores.len() == (w * h) as usize,
        "Mapa de detección inesperado"
    );
    let rects = lines(
        scores.iter().map(|&v| v > 0.3).collect(),
        w as usize,
        h as usize,
    );
    ensure!(rects.len() <= 4000, "Demasiadas regiones de texto");
    let mut words = vec![];
    let mut line = 0;
    let mut last_y = 0.;
    for [left, top, right, bottom] in rects {
        let (x, y, r, b) = (
            left as f32 / w as f32,
            top as f32 / h as f32,
            right as f32 / w as f32,
            bottom as f32 / h as f32,
        );
        let (iw, ih) = (im.width() as f32, im.height() as f32);
        let (x0, y0) = ((x * iw) as u32, (y * ih) as u32);
        let (cw, ch) = (
            ((r * iw).ceil() as u32).min(im.width()) - x0,
            ((b * ih).ceil() as u32).min(im.height()) - y0,
        );
        if cw < 2 || ch < 2 {
            continue;
        }
        let cols = (48. * cw as f32 / ch as f32).round().clamp(16., 2048.) as u32;
        let row = im
            .crop_imm(x0, y0, cw, ch)
            .resize_exact(cols, 48, FilterType::Triangle)
            .into_rgb8();
        let tensor = input(&row, true, |_, v| v / 127.5 - 1.);
        let (shape, p) = run(rec, tensor)?;
        ensure!(
            shape.last().copied() == Some(alphabet.len()),
            "Diccionario incompatible"
        );
        let steps = p.len() / alphabet.len();
        let mut prev = 0;
        let mut value = String::new();
        let (mut start, mut sum, mut count) = (0, 0., 0);
        let cy = (y + b) * 0.5;
        if line == 0 || cy - last_y > (b - y) * 0.45 {
            line += 1;
            last_y = cy;
        }
        for i in 0..=steps {
            let (idx, prob) = if i == steps {
                (alphabet.len() - 1, 1.)
            } else {
                p[i * alphabet.len()..(i + 1) * alphabet.len()]
                    .iter()
                    .copied()
                    .enumerate()
                    .max_by(|a, b| a.1.total_cmp(&b.1))
                    .unwrap()
            };
            let repeated = idx == prev;
            prev = idx;
            if idx == 0 || repeated {
                continue;
            }
            if alphabet[idx].trim().is_empty() {
                if count > 0 {
                    let confidence = sum * 100. / count as f32;
                    if confidence >= 40. {
                        words.push(Word {
                            value: std::mem::take(&mut value),
                            confidence,
                            line,
                            rect: [
                                x + (r - x) * start as f32 / steps as f32,
                                y,
                                (r - x) * (i - start) as f32 / steps as f32,
                                b - y,
                            ],
                        });
                    }
                    value.clear();
                    sum = 0.;
                    count = 0;
                }
            } else {
                if count == 0 {
                    start = i.saturating_sub(1)
                }
                value += alphabet[idx];
                sum += prob;
                count += 1;
            }
        }
    }
    words.sort_by(|a, b| a.line.cmp(&b.line).then(a.rect[0].total_cmp(&b.rect[0])));
    Ok(words)
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Face {
    pub rect: [f32; 4],
    pub vector: Vec<f32>,
    pub name: String,
}
impl Face {
    pub fn similarity(&self, other: &Self) -> f32 {
        self.vector
            .iter()
            .zip(&other.vector)
            .map(|(a, b)| a * b)
            .sum()
    }
}
fn align(src: &RgbImage, kp: [[f32; 2]; 5]) -> Result<RgbImage> {
    let target = [
        [38.2946, 51.6963],
        [73.5318, 51.5014],
        [56.0252, 71.7366],
        [41.5493, 92.3655],
        [70.7299, 92.2041],
    ];
    let center = |a: &[[f32; 2]; 5]| {
        (
            a.iter().map(|p| p[0]).sum::<f32>() / 5.,
            a.iter().map(|p| p[1]).sum::<f32>() / 5.,
        )
    };
    let (x, y) = center(&target);
    let (u, v) = center(&kp);
    let (mut c, mut s, mut d) = (0., 0., 0.);
    for (a, b) in target.iter().zip(kp) {
        let (dx, dy) = (a[0] - x, a[1] - y);
        let (du, dv) = (b[0] - u, b[1] - v);
        c += dx * du + dy * dv;
        s += dx * dv - dy * du;
        d += dx * dx + dy * dy;
    }
    c /= d;
    s /= d;
    ensure!(c.is_finite() && s.is_finite(), "Rostro inválido");
    Ok(RgbImage::from_fn(112, 112, |i, j| {
        let (dx, dy) = (i as f32 - x, j as f32 - y);
        image::imageops::interpolate_bilinear(src, u + c * dx - s * dy, v + s * dx + c * dy)
            .unwrap_or(image::Rgb([0; 3]))
    }))
}
fn iou(a: [f32; 4], b: [f32; 4]) -> f32 {
    let w = ((a[0] + a[2]).min(b[0] + b[2]) - a[0].max(b[0])).max(0.);
    let h = ((a[1] + a[3]).min(b[1] + b[3]) - a[1].max(b[1])).max(0.);
    w * h / (a[2] * a[3] + b[2] * b[3] - w * h)
}
pub fn faces(im: &Img) -> Result<Vec<Face>> {
    let det = model!("face_detection_yunet_2023mar.onnx");
    let src = im.resize(1600, 1600, FilterType::Triangle).into_rgb8();
    let small = image::imageops::thumbnail(
        &src,
        (src.width() * 640 / src.width().max(src.height())).max(1),
        (src.height() * 640 / src.width().max(src.height())).max(1),
    );
    let mut frame = RgbImage::new(640, 640);
    image::imageops::replace(&mut frame, &small, 0, 0);
    let (w, h) = (small.width() as f32, small.height() as f32);
    let tensor = input(&frame, true, |_, v| v);
    let outputs = det.run(
        vec![(det.input_ids()[0], tensor.into())],
        det.output_ids(),
        None,
    )?;
    let mut candidates = vec![];
    for stride in [8, 16, 32] {
        let cells = (640 / stride) * (640 / stride);
        let channel = |name: &str, n: usize| -> Result<Vec<f32>> {
            let id = det.node_id(&format!("{name}_{stride}"))?;
            let index = det
                .output_ids()
                .iter()
                .position(|o| *o == id)
                .context("Salida de YuNet ausente")?;
            let view = outputs[index]
                .as_tensor_view::<f32>()
                .context("Salida de YuNet inválida")?;
            ensure!(
                view.len() == n * cells,
                "Tamaño de salida de YuNet inválido"
            );
            Ok(view.to_vec())
        };
        let cls = channel("cls", 1)?;
        let obj = channel("obj", 1)?;
        let bbox = channel("bbox", 4)?;
        let kps = channel("kps", 10)?;
        for i in 0..cls.len() {
            let score = (cls[i] * obj[i]).sqrt();
            if score < 0.8 {
                continue;
            }
            let (cx, cy) = ((i % (640 / stride)) as f32, (i / (640 / stride)) as f32);
            let unit = stride as f32;
            let (u, v) = ((cx + bbox[4 * i]) * unit, (cy + bbox[4 * i + 1]) * unit);
            let (bw, bh) = (bbox[4 * i + 2].exp() * unit, bbox[4 * i + 3].exp() * unit);
            if bw.min(bh) < 14. || u >= w || v >= h {
                continue;
            }
            let l = (u - bw / 2.).max(0.);
            let t = (v - bh / 2.).max(0.);
            let rect = [
                l / w,
                t / h,
                ((u + bw / 2.).min(w) - l) / w,
                ((v + bh / 2.).min(h) - t) / h,
            ];
            let landmarks = std::array::from_fn(|j| {
                [
                    (cx + kps[i * 10 + 2 * j]) * unit * src.width() as f32 / w,
                    (cy + kps[i * 10 + 2 * j + 1]) * unit * src.height() as f32 / h,
                ]
            });
            candidates.push((score, rect, landmarks));
        }
    }
    candidates.sort_by(|a, b| b.0.total_cmp(&a.0));
    let mut faces = Vec::<Face>::new();
    for (_, rect, kp) in candidates {
        if faces.iter().any(|f| iou(rect, f.rect) > 0.3) {
            continue;
        }
        let pixels = align(&src, kp)?;
        let params = input(&pixels, false, |_, v| v);
        let rec = model!("face_recognition_sface_2021dec.onnx");
        let (_, raw) = run(rec, params)?;
        let norm = raw.iter().map(|v| v * v).sum::<f32>().sqrt();
        if norm > 0. && raw.len() == 128 {
            faces.push(Face {
                rect,
                vector: raw.iter().map(|v| v / norm).collect(),
                name: String::new(),
            })
        }
    }
    Ok(faces)
}

/// Evita girar por una sola palabra o cuando dos lecturas son parecidas.
pub fn orientation(im: &Img) -> Result<u16> {
    let mut sample = im.thumbnail(1600, 1600);
    let mut scores = [(0f32, 0u16); 4];
    for (i, score) in scores.iter_mut().enumerate() {
        if i != 0 {
            sample = sample.rotate90();
        }
        let reading = paddle(&sample)?;
        let value = reading
            .iter()
            .map(|w| {
                let n = w.value.chars().filter(|c| c.is_alphabetic()).count();
                if n < 2 {
                    return 0.;
                }
                n as f32 * ((w.confidence - 60.) / 40.).clamp(0., 1.).powi(2)
            })
            .sum();
        *score = (value, i as u16 * 90);
    }
    scores.sort_by(|a, b| b.0.total_cmp(&a.0));
    ensure!(
        scores[0].0 >= 6. && scores[0].0 > scores[1].0 * 1.25,
        "No hay suficiente texto para confirmar la orientación"
    );
    Ok(scores[0].1)
}
