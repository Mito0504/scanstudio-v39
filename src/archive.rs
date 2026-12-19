//! Datos de archivo e importación no destructiva de series de ScanStudio 1.x.
use crate::files::{self, Library, Page};
use anyhow::{Context, Result, ensure};
use serde::Deserialize;
use std::{
    collections::{BTreeMap, HashSet},
    fs::File,
    path::Path,
};

pub type Metadata = BTreeMap<String, String>;
pub const FIELDS: [(&str, &str); 9] = [
    ("series", "Serie o libro"),
    ("date", "Fecha"),
    ("place", "Lugar"),
    ("people", "Personas"),
    ("source", "Álbum o procedencia"),
    ("creator", "Autor"),
    ("publisher", "Editorial"),
    ("rights", "Derechos"),
    ("keywords", "Palabras clave"),
];

fn xml(value: &str) -> String {
    value
        .chars()
        .filter(|&c| c >= ' ' || matches!(c, '\t' | '\n' | '\r'))
        .collect::<String>()
        .replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
}
fn list(value: &str) -> String {
    value
        .split([',', ';'])
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(|s| format!("<rdf:li>{}</rdf:li>", xml(s)))
        .collect()
}
impl Page {
    pub fn field(&self, name: &str) -> &str {
        self.meta.get(name).map_or("", |v| v.trim())
    }
    pub fn xmp(&self) -> String {
        let mut packet = String::from(
            r#"<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:iptc="http://iptc.org/std/Iptc4xmpExt/2008-02-29/" xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/" xmlns:scan="https://scanstudio.local/ns/1.0/">"#,
        );
        for (tag, value) in [
            ("title", self.title.as_str()),
            ("description", &self.notes),
            ("rights", self.field("rights")),
        ] {
            if !value.is_empty() {
                packet += &format!(
                    r#"<dc:{tag}><rdf:Alt><rdf:li xml:lang="x-default">{}</rdf:li></rdf:Alt></dc:{tag}>"#,
                    xml(value)
                );
            }
        }
        for (tag, name) in [
            ("dc:source", "source"),
            ("photoshop:City", "place"),
            ("scan:Serie", "series"),
            ("scan:FechaTexto", "date"),
        ] {
            if !self.field(name).is_empty() {
                packet += &format!("<{tag}>{}</{tag}>", xml(self.field(name)));
            }
        }
        for (tag, ty, name) in [
            ("dc:creator", "Seq", "creator"),
            ("dc:publisher", "Bag", "publisher"),
            ("dc:subject", "Bag", "keywords"),
            ("iptc:PersonInImage", "Bag", "people"),
        ] {
            let value = list(self.field(name));
            if !value.is_empty() {
                packet += &format!("<{tag}><rdf:{ty}>{value}</rdf:{ty}></{tag}>");
            }
        }
        packet += "</rdf:Description></rdf:RDF></x:xmpmeta>";
        packet
    }
}

#[derive(Deserialize)]
struct Series {
    #[serde(default)]
    started: String,
    #[serde(default)]
    info: serde_json::Value,
    pages: Vec<Entry>,
}
#[derive(Deserialize)]
struct Entry {
    id: String,
    name: String,
    dpi: u32,
    #[serde(default)]
    meta: serde_json::Value,
}
pub fn import(lib: &mut Library, root: &Path, manifest: &Path) -> Result<usize> {
    let dir = manifest.parent().context("Falta la carpeta de la serie")?;
    let series: Series = serde_json::from_reader(File::open(manifest)?)?;
    let fallback = format!("Serie {}", series.started);
    let name = series.info["title"]
        .as_str()
        .filter(|s| !s.trim().is_empty())
        .unwrap_or(&fallback);
    let mut known: HashSet<_> = lib.pages.iter().filter_map(|p| p.legacy.clone()).collect();
    let mut pages = vec![];
    for entry in series.pages {
        ensure!(
            !entry.id.is_empty()
                && entry
                    .id
                    .chars()
                    .all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-')
                && (1..=9600).contains(&entry.dpi),
            "Página inválida en serie.json"
        );
        if !known.insert(entry.id.clone()) {
            continue;
        }
        let file = dir.join(format!("{}.png", entry.id));
        ensure!(
            file.is_file() && !file.is_symlink(),
            "Falta la página {}",
            file.display()
        );
        let mut page = Page {
            title: entry.meta["title"]
                .as_str()
                .unwrap_or(&entry.name)
                .to_owned(),
            dpi: entry.dpi,
            notes: entry.meta["description"].as_str().unwrap_or("").to_owned(),
            legacy: Some(entry.id),
            ..Default::default()
        };
        page.meta.insert("series".into(), name.to_owned());
        for (key, _) in FIELDS {
            let fallback = if key == "creator" { "author" } else { key };
            if let Some(v) = entry.meta[key]
                .as_str()
                .or_else(|| series.info[fallback].as_str())
            {
                page.meta.insert(key.into(), v.to_owned());
            }
        }
        pages.push((page, file));
    }
    ensure!(
        !pages.is_empty(),
        "La serie está vacía o sus páginas ya están en el lote."
    );
    let mut staged = Vec::<Page>::new();
    let count = pages.len();
    let result = (|| -> Result<()> {
        for (mut page, file) in pages {
            page.edit(
                root,
                &files::read(&file).with_context(|| file.display().to_string())?,
            )?;
            staged.push(page);
        }
        Ok(())
    })();
    if let Err(err) = result {
        for p in staged {
            let _ = std::fs::remove_file(p.path(root));
        }
        return Err(err);
    }
    lib.pages.extend(staged);
    lib.save(root)?;
    Ok(count)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn old_series() -> Result<()> {
        let old = tempfile::tempdir()?;
        let root = tempfile::tempdir()?;
        let manifest = old.path().join("serie.json");
        let data = r#"{"info":{"title":"Historia & arte","author":"Ángel"},"pages":[{"id":"z","name":"Tapa","dpi":600,"meta":{"people":"Ana;César"}},{"id":"a","name":"Página 1","dpi":300}]}"#;
        std::fs::write(&manifest, data)?;
        let mut lib = Library::default();
        image::DynamicImage::new_rgb16(5, 6).save(old.path().join("z.png"))?;
        assert!(import(&mut lib, root.path(), &manifest).is_err());
        assert!(lib.pages.is_empty());
        image::DynamicImage::new_rgb8(10, 9).save(old.path().join("a.png"))?;
        assert_eq!(import(&mut lib, root.path(), &manifest)?, 2);
        let mut lib = Library::load(root.path())?;
        let p = &lib.pages[0];
        assert_eq!(p.title, "Tapa");
        assert_eq!(p.field("creator"), "Ángel");
        assert_eq!(p.dpi, 600);
        assert!(p.xmp().contains("Historia &amp; arte"));
        assert!(p.xmp().contains("<rdf:li>César</rdf:li>"));
        assert!(p.read(root.path())?.as_rgb16().is_some());
        assert!(import(&mut lib, root.path(), &manifest).is_err());
        assert_eq!(lib.pages.len(), 2);
        assert_eq!(std::fs::read_to_string(manifest)?, data);
        Ok(())
    }
}
