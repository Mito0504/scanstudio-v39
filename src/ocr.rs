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
        "Tesseract no generó TSV"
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
    for word in words {
        let [x, y, ww, hh] = word.rect;
        let size = hh * h;
        let sx = ww * w / (word.value.chars().count().max(1) as f32 * 0.52);
        let px = x * w;
        let py = (1. - y - 0.84 * hh) * h;
        out += &format!(
            "{sx:.4} 0 0 {size:.4} {px:.4} {py:.4} Tm <{}> Tj\n",
            hex(&word.value)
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
