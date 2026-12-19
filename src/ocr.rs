//! Palabras en coordenadas normalizadas. La lectura principal fija el orden
//! y las lecturas alternativas votan sólo sobre cajas coincidentes.
use anyhow::{Result, ensure};
use serde::{Deserialize, Serialize};
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Word {
    pub value: String,
    pub rect: [f32; 4],
    pub confidence: f32,
    pub line: u32,
}
pub fn parse_tsv(tsv: &str, width: u32, height: u32) -> Result<Vec<Word>> {
    ensure!(
        width > 0 && height > 0 && tsv.starts_with("level\tpage_num\t"),
        "Encabezado TSV inválido"
    );
    let mut words = vec![];
    let mut last = String::new();
    let mut line = 0;
    for row in tsv.lines().skip(1) {
        let f: Vec<_> = row.splitn(12, '\t').collect();
        if f[0] != "5" {
            continue;
        }
        ensure!(f.len() == 12, "Fila TSV incompleta");
        let value = f[11].trim();
        if value.is_empty() {
            continue;
        }
        let id = f[1..5].join(":");
        if last != id {
            line += 1;
            last = id;
        }
        let mut rect = [0f32; 4];
        for i in 0..4 {
            let side = if i % 2 == 0 { width } else { height };
            rect[i] = f[6 + i].parse::<u32>()? as f32 / side as f32;
        }
        let confidence = f[10].parse::<f32>()?;
        if rect[2] > 0. && rect[3] > 0. && confidence.is_finite() {
            words.push(Word {
                value: value.into(),
                confidence,
                rect,
                line,
            });
        }
    }
    Ok(words)
}
fn overlap(a: [f32; 4], b: [f32; 4]) -> f32 {
    let w = (a[0] + a[2]).min(b[0] + b[2]) - a[0].max(b[0]);
    let h = (a[1] + a[3]).min(b[1] + b[3]) - a[1].max(b[1]);
    if w <= 0. || h <= 0. {
        return 0.;
    }
    w * h / (a[2] * a[3] + b[2] * b[3] - w * h)
}
fn fold(value: &str) -> String {
    value
        .to_lowercase()
        .chars()
        .map(|ch| match ch {
            'á' | 'à' | 'ä' => 'a',
            'é' | 'è' | 'ë' => 'e',
            'í' | 'ï' => 'i',
            'ó' | 'ö' => 'o',
            'ú' | 'ü' => 'u',
            c => c,
        })
        .collect()
}
pub fn combine(mut sources: Vec<Vec<Word>>) -> Result<Vec<Word>> {
    sources.retain(|s| !s.is_empty());
    ensure!(
        !sources.is_empty(),
        "No se detectó texto con los motores disponibles."
    );
    let mut main = sources.remove(0);
    for alt in &mut sources {
        alt.sort_by(|a, b| a.rect[1].total_cmp(&b.rect[1]));
    }
    for word in &mut main {
        let mut votes = vec![&*word];
        for alt in &sources {
            let [_, y, _, h] = word.rect;
            let start = alt.partition_point(|c| c.rect[1] < y - 2. * h);
            let candidate = alt[start..]
                .iter()
                .take_while(|c| c.rect[1] < y + h)
                .map(|c| (c, overlap(word.rect, c.rect)))
                .filter(|p| p.1 > 0.42)
                .max_by(|a, b| a.1.total_cmp(&b.1));
            if let Some((c, _)) = candidate {
                votes.push(c);
            }
        }
        let score = |v: &Word| {
            let exact = v.value.to_lowercase();
            let base = fold(&exact);
            let mut value = v.confidence.clamp(0., 100.);
            for other in &votes {
                if other.value.to_lowercase() == exact {
                    value += 110.;
                } else if fold(&other.value) == base {
                    value += 90.;
                }
            }
            if exact != base {
                value += 15.;
            }
            value
        };
        let winner = votes
            .iter()
            .copied()
            .reduce(|a, b| if score(b) > score(a) { b } else { a })
            .unwrap();
        let (value, confidence) = (winner.value.clone(), winner.confidence);
        word.value = value;
        word.confidence = confidence;
    }
    Ok(main)
}
pub fn text(words: &[Word]) -> String {
    let mut out = String::new();
    let mut line = None;
    for w in words {
        if let Some(last) = line {
            out.push(if last == w.line { ' ' } else { '\n' });
        }
        out += &w.value;
        line = Some(w.line);
    }
    out
}
pub fn hex(value: &str) -> String {
    let (encoded, _, _) = encoding_rs::WINDOWS_1252.encode(value);
    encoded.iter().map(|v| format!("{v:02X}")).collect()
}
pub fn layer(words: &[Word], w: f32, h: f32) -> String {
    let mut out = String::from("BT /F 1 Tf 3 Tr\n");
    for (index, word) in words.iter().enumerate() {
        let [x, y, ww, hh] = word.rect;
        let size = hh * h;
        // Escribir un espacio explícito cuando dos palabras pertenecen a la
        // misma línea. Los lectores PDF pueden unir cajas de texto contiguas.
        let next = words.get(index + 1).filter(|n| n.line == word.line);
        let mut value = word.value.clone();
        let mut width = ww;
        if let Some(n) = next {
            value.push(' ');
            if n.rect[0] > x {
                width = (n.rect[0] - x).min(ww + hh * 0.35);
            }
        }
        let sx = width * w / (value.chars().count().max(1) as f32 * 0.54);
        let px = x * w;
        let py = (1. - y - 0.84 * hh) * h;
        out += &format!(
            "{sx:.4} 0 0 {size:.4} {px:.4} {py:.4} Tm <{}> Tj\n",
            hex(&value)
        );
    }
    out += "ET\n";
    out
}
#[cfg(test)]
mod tests {
    use super::*;
    fn source(s: &str, confidence: u32) -> Vec<Word> {
        parse_tsv(&format!("level\tpage_num\t...\n5\t1\t1\t1\t1\t1\t10\t12\t40\t15\t{confidence}\t{s}\n5\t1\t1\t1\t2\t1\t10\t60\t50\t20\t87\tpágina"),100,100).unwrap()
    }
    #[test]
    fn consensus() -> Result<()> {
        let result = combine(vec![
            source("arbol", 55),
            source("árbol", 94),
            source("árbol", 89),
        ])?;
        assert_eq!(text(&result), "árbol\npágina");
        assert!(layer(&result, 100., 100.).contains("10.0000 75.4000"));
        Ok(())
    }
    #[test]
    fn different_regions() -> Result<()> {
        let mut alternative = source("otro", 95);
        alternative[0].rect[0] = 0.58;
        let words = combine(vec![source("uno", 45), alternative])?;
        assert_eq!(words[0].value, "uno");
        assert!(parse_tsv("level\tpage_num\t\n5\t1", 12, 12).is_err());
        Ok(())
    }
}

/// La exportación y la lectura manual usan los mismos motores. Una página sin
/// texto es válida en un PDF, incluso si otras páginas sí contienen texto.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Engine {
    Latin,
    Enhanced,
    Windows(&'static str),
    Combined(&'static str),
}
impl Engine {
    pub fn read(self, im: &image::DynamicImage) -> Result<(Vec<Word>, String)> {
        let mut readings = vec![];
        let mut names = vec![];
        let mut failures = vec![];
        let mut completed = false;
        let mut collect = |name: &str, result: Result<Vec<Word>>| match result {
            Ok(words) => {
                completed = true;
                if !words.is_empty() {
                    readings.push(words);
                    names.push(name.to_owned());
                }
            }
            Err(err) => failures.push(format!("{name} · {err:#}")),
        };
        if !matches!(self, Self::Windows(_)) {
            collect("PaddleOCR v5", crate::vision::paddle(im));
        }
        if self == Self::Enhanced {
            let mut gray = if im.width().max(im.height()) > 3200 {
                im.thumbnail(3200, 3200).into_luma8()
            } else {
                im.to_luma8()
            };
            stretch(&mut gray);
            collect(
                "Contraste",
                crate::vision::paddle(&image::DynamicImage::ImageLuma8(gray)),
            );
        }
        if let Self::Windows(code) | Self::Combined(code) = self {
            #[cfg(windows)]
            let result =
                crate::platform::Apartment::new().and_then(|_apt| crate::platform::ocr(im, code));
            #[cfg(not(windows))]
            let result = Err(anyhow::anyhow!(
                "OCR de Windows no disponible en este sistema"
            ));
            collect(&format!("Windows {code}"), result);
        }
        ensure!(completed, "{}", failures.join(" · "));
        if readings.is_empty() {
            return Ok((Vec::new(), String::new()));
        }
        Ok((combine(readings)?, names.join(" + ")))
    }
}

// Estirar el rango entre los percentiles 1 y 99 para documentos desvaídos.
// Mantener páginas uniformes intactas para evitar amplificar el ruido.
fn stretch(gray: &mut image::GrayImage) {
    let mut hist = [0usize; 256];
    for &v in gray.iter() {
        hist[v as usize] += 1;
    }
    let quantile = |rank: usize| {
        let mut sum = 0;
        hist.iter()
            .position(|n| {
                sum += n;
                sum > rank
            })
            .unwrap_or(255) as u16
    };
    let low = quantile(gray.len() / 100);
    let high = quantile(gray.len() * 99 / 100);
    if high <= low + 8 {
        return;
    }
    for v in gray.iter_mut() {
        *v = ((u16::from(*v).clamp(low, high) - low) * 255 / (high - low)) as u8;
    }
}

#[test]
fn faint_text() {
    let mut g = image::GrayImage::from_vec(3, 1, vec![177, 197, 217]).unwrap();
    stretch(&mut g);
    assert_eq!(g.as_raw(), &[0, 127, 255]);
    let mut g = image::GrayImage::from_vec(3, 1, vec![228, 230, 229]).unwrap();
    stretch(&mut g);
    assert_eq!(g.as_raw(), &[228, 230, 229]);
}

#[test]
fn pdf_preserves_spaces() {
    let word = |s: &str, x, line| Word {
        value: s.into(),
        line,
        confidence: 99.,
        rect: [x, 0., 0.4, 0.1],
    };
    let words = [
        word("número", 0., 1),
        word("tres", 0.4, 1),
        word("fin", 0., 2),
    ];
    let ops = layer(&words, 300., 200.);
    assert!(ops.contains(&format!("<{}>", hex("número "))));
    assert!(ops.contains(&format!("<{}>", hex("tres"))));
}
