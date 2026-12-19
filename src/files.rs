use crate::process::{Adjust, Bounds};
use crate::scan::{Request, check};
use anyhow::{Context, Result, ensure};
use image::{
    DynamicImage as Img, GenericImageView, ImageDecoder, ImageReader,
    codecs::jpeg::{JpegEncoder, PixelDensity},
};
use serde::{Deserialize, Serialize};
use std::{
    fs::{self, File},
    io::{BufWriter, Write},
    path::{Path, PathBuf},
};
use tempfile::NamedTempFile;

#[derive(Clone, Serialize, Deserialize, Default, Debug)]
pub struct Page {
    pub title: String,
    #[serde(default)]
    pub meta: crate::archive::Metadata,
    #[serde(default)]
    pub legacy: Option<String>,
    pub notes: String,
    pub dpi: u32,
    pub text: String,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub words: Vec<crate::ocr::Word>,
    #[serde(default)]
    pub engines: String,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub faces: Vec<crate::vision::Face>,
    pub versions: Vec<String>,
    #[serde(default)]
    pub pending: Option<crate::capture::Job>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub original: Option<PathBuf>,
}
#[derive(Clone, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct Library {
    pub pages: Vec<Page>,
    pub active_series: String,
    pub request: Request,
    pub adjustment: Adjust,
    pub reference: Option<Bounds>,
    pub dark: bool,
    pub twain: bool,
    pub direct: bool,
    pub fast: bool,
    pub deep: bool,
}
pub fn atomic(
    path: &Path,
    replace: bool,
    write: impl FnOnce(&mut File) -> Result<()>,
) -> Result<()> {
    let mut tmp = NamedTempFile::new_in(path.parent().context("Destino inválido")?)?;
    write(tmp.as_file_mut())?;
    tmp.as_file().sync_all()?;
    if replace {
        tmp.persist(path)?;
    } else {
        tmp.persist_noclobber(path).with_context(|| {
            format!(
                "No se pudo crear {}. Compruebe si ya existe.",
                path.display()
            )
        })?;
    }
    Ok(())
}

impl Library {
    pub fn load(root: &Path) -> Result<Self> {
        fs::create_dir_all(root)?;
        let path = root.join("library.json");
        if !path.try_exists()? {
            return Ok(Self::default());
        }
        let lib: Self = serde_json::from_reader(File::open(path)?)?;
        for page in &lib.pages {
            ensure!(
                !page.versions.is_empty() && page.dpi > 0,
                "Registro incompleto"
            );
            for name in &page.versions {
                ensure!(
                    Path::new(name).file_name() == Some(name.as_ref()) && name.ends_with(".png"),
                    "Ruta de página inválida"
                );
            }
        }
        Ok(lib)
    }
    pub fn save(&self, root: &Path) -> Result<()> {
        atomic(&root.join("library.json"), true, |file| {
            serde_json::to_writer_pretty(file, self)?;
            Ok(())
        })
    }
    pub fn add(&mut self, root: &Path, im: &Img, title: String, dpi: u32) -> Result<()> {
        let mut page = Page {
            title,
            dpi,
            ..Default::default()
        };
        if !self.active_series.trim().is_empty() {
            page.meta
                .insert("series".into(), self.active_series.trim().to_owned());
        }
        page.edit(root, im)?;
        self.pages.push(page);
        self.save(root)
    }
}
impl Page {
    pub fn path(&self, root: &Path) -> PathBuf {
        root.join(self.versions.last().expect("página validada"))
    }
    pub fn edit(&mut self, root: &Path, im: &Img) -> Result<()> {
        check(im.width(), im.height())?;
        let mut f = tempfile::Builder::new()
            .prefix("scan-")
            .suffix(".png")
            .tempfile_in(root)?;
        write_png(f.as_file_mut(), im, self)?;
        f.as_file().sync_all()?;
        let (_, path) = f.keep()?;
        self.versions
            .push(path.file_name().unwrap().to_string_lossy().into_owned());
        self.text.clear();
        self.words.clear();
        self.engines.clear();
        self.faces.clear();
        self.pending = None;
        Ok(())
    }
    pub fn read(&self, root: &Path) -> Result<Img> {
        read(&self.path(root))
    }
    pub fn undo(&mut self) {
        if self.versions.len() > 1 {
            self.versions.pop();
            self.text.clear();
            self.words.clear();
            self.engines.clear();
            self.faces.clear();
            self.pending = None;
        }
    }
    pub fn description(&self) -> String {
        let mut s = format!("{}\n{}", self.title, self.notes);
        for (key, label) in crate::archive::FIELDS {
            if !self.field(key).is_empty() {
                s += &format!("\n{label}: {}", self.field(key));
            }
        }
        s
    }
}
pub fn read(path: &Path) -> Result<Img> {
    let mut decoder = ImageReader::open(path)?
        .with_guessed_format()?
        .into_decoder()?;
    let (w, h) = decoder.dimensions();
    check(w, h)?;
    let orientation = decoder.orientation()?;
    let mut im = Img::from_decoder(decoder)?;
    im.apply_orientation(orientation);
    Ok(im)
}
pub fn ext(p: &Path) -> String {
    p.extension()
        .unwrap_or_default()
        .to_string_lossy()
        .to_lowercase()
}
pub fn import_gif(path: &Path, mut add: impl FnMut(Img, u32) -> Result<()>) -> Result<()> {
    use image::AnimationDecoder;
    let decoder = image::codecs::gif::GifDecoder::new(std::io::BufReader::new(File::open(path)?))?;
    let (w, h) = decoder.dimensions();
    check(w, h)?;
    let mut n = 0;
    for frame in decoder.into_frames() {
        n += 1;
        add(Img::ImageRgba8(frame?.into_buffer()), n)?;
    }
    ensure!(n > 0, "El GIF no contiene imágenes");
    Ok(())
}
pub fn folder(path: &Path, recursive: bool, library: &Path) -> Result<Vec<PathBuf>> {
    let mut paths = Vec::new();
    let library = fs::canonicalize(library)?;
    let mut pending = vec![path.to_path_buf()];
    let mut seen = std::collections::HashSet::new();
    while let Some(dir) = pending.pop() {
        let real = fs::canonicalize(&dir)?;
        if real.starts_with(&library) || !seen.insert(real) {
            continue;
        }
        for entry in fs::read_dir(dir)? {
            let entry = entry?;
            let kind = entry.file_type()?;
            let child = entry.path();
            if kind.is_dir()
                && recursive
                && !entry.file_name().eq_ignore_ascii_case("Originales")
                && ext(&child) != "scanstudio"
            {
                pending.push(child);
            } else if kind.is_file()
                && matches!(
                    ext(&child).as_str(),
                    "jpg" | "jpeg" | "bmp" | "gif" | "png" | "tif" | "tiff" | "webp" | "pdf"
                )
            {
                paths.push(child);
            }
        }
    }
    paths.sort();
    ensure!(!paths.is_empty(), "No hay archivos compatibles");
    Ok(paths)
}
fn deep(im: &Img) -> bool {
    im.color().bits_per_pixel() > im.color().channel_count() as u16 * 8
}
pub const SRGB: &[u8] = include_bytes!("../assets/sRGB.icc");
pub fn png_rgb<W: Write>(out: W, w: u32, h: u32) -> Result<png::Encoder<'static, W>> {
    let mut info = png::Info::with_size(w, h);
    info.color_type = png::ColorType::Rgb;
    info.icc_profile = Some(std::borrow::Cow::Borrowed(SRGB));
    Ok(png::Encoder::with_info(out, info)?)
}
fn write_png(file: &mut File, im: &Img, p: &Page) -> Result<()> {
    let mut buf = BufWriter::new(file);
    let mut enc = png_rgb(&mut buf, im.width(), im.height())?;
    let ppm = (p.dpi as f32 / 0.0254).round() as u32;
    enc.set_pixel_dims(Some(png::PixelDimensions {
        xppu: ppm,
        yppu: ppm,
        unit: png::Unit::Meter,
    }));
    enc.add_itxt_chunk("XML:com.adobe.xmp".into(), p.xmp())?;
    enc.add_itxt_chunk("Title".into(), p.title.clone())?;
    enc.add_itxt_chunk("Description".into(), p.notes.clone())?;
    let alpha = im.color().has_alpha();
    enc.set_color(if alpha {
        png::ColorType::Rgba
    } else {
        png::ColorType::Rgb
    });
    enc.set_depth(if deep(im) {
        png::BitDepth::Sixteen
    } else {
        png::BitDepth::Eight
    });
    enc.set_compression(png::Compression::Fast);
    let mut writer = enc.write_header()?;
    if deep(im) {
        let raw = if alpha {
            im.to_rgba16().into_raw()
        } else {
            im.to_rgb16().into_raw()
        };
        let mut stream = writer.stream_writer()?;
        for chunk in raw.chunks(32768) {
            let bytes: Vec<u8> = chunk.iter().flat_map(|x| x.to_be_bytes()).collect();
            stream.write_all(&bytes)?;
        }
        stream.finish()?;
    } else if alpha {
        writer.write_image_data(&im.to_rgba8())?
    } else if let Some(rgb) = im.as_rgb8() {
        writer.write_image_data(rgb)?
    } else {
        writer.write_image_data(&im.to_rgb8())?
    }
    writer.finish()?;
    buf.flush()?;
    Ok(())
}
fn jpeg(out: impl Write, im: &Img, dpi: u32, quality: u8) -> Result<()> {
    let mut enc = JpegEncoder::new_with_quality(out, quality);
    use image::ImageEncoder;
    enc.set_icc_profile(SRGB.to_vec())?;
    enc.set_pixel_density(PixelDensity::dpi(dpi.min(65535) as u16));
    enc.encode_image(&im.to_rgb8())?;
    Ok(())
}
pub fn export(path: &Path, im: &Img, p: &Page, quality: u8, replace: bool) -> Result<()> {
    use tiff::{
        encoder::{Compression, Rational, TiffEncoder, colortype},
        tags::{ResolutionUnit, Tag},
    };
    atomic(path, replace, |file| {
        match ext(path).as_str() {
            "png" => write_png(file, im, p)?,
            "jpg" | "jpeg" => {
                let mut data = Vec::new();
                jpeg(&mut data, im, p.dpi, quality)?;
                let desc = p.description();
                ensure!(desc.len() <= 65533, "Descripción demasiado larga");
                let xmp = format!("http://ns.adobe.com/xap/1.0/\0{}", p.xmp());
                ensure!(xmp.len() <= 65533, "Datos XMP demasiado largos");
                // Mantener JFIF como primer segmento para los lectores de resolución.
                let start = if data.starts_with(&[255, 216, 255, 224]) {
                    4 + u16::from_be_bytes([data[4], data[5]]) as usize
                } else {
                    2
                };
                file.write_all(&data[..start])?;
                file.write_all(&[255, 225])?;
                file.write_all(&((xmp.len() + 2) as u16).to_be_bytes())?;
                file.write_all(xmp.as_bytes())?;
                file.write_all(&[255, 254])?;
                file.write_all(&((desc.len() + 2) as u16).to_be_bytes())?;
                file.write_all(desc.as_bytes())?;
                file.write_all(&data[start..])?;
            }
            "tiff" | "tif" => {
                let desc = p
                    .description()
                    .chars()
                    .map(|c| {
                        if c.is_ascii() && c != '\0' {
                            c.to_string()
                        } else {
                            c.escape_unicode().to_string()
                        }
                    })
                    .collect::<String>();
                if let Some(data) = crate::bilevel::encode(im) {
                    return crate::bilevel::tiff(
                        file,
                        &data,
                        im.width(),
                        im.height(),
                        p.dpi,
                        &desc,
                        &p.xmp(),
                    );
                }
                let mut tiff = TiffEncoder::new(file)?.with_compression(Compression::Lzw);
                let (w, h) = im.dimensions();
                macro_rules! write_tiff {
                    ($kind:ty,$data:expr) => {{
                        let mut page = tiff.new_image::<$kind>(w, h)?;
                        page.resolution(ResolutionUnit::Inch, Rational { n: p.dpi, d: 1 });
                        page.encoder()
                            .write_tag(Tag::ImageDescription, desc.as_str())?;
                        page.encoder()
                            .write_tag(Tag::Unknown(700), p.xmp().as_bytes())?;
                        page.encoder().write_tag(Tag::Unknown(34675), SRGB)?;
                        page.write_data(&$data)?;
                    }};
                }
                match (deep(im), im.color().has_alpha()) {
                    (true, true) => write_tiff!(colortype::RGBA16, im.to_rgba16()),
                    (true, false) => write_tiff!(colortype::RGB16, im.to_rgb16()),
                    (false, true) => write_tiff!(colortype::RGBA8, im.to_rgba8()),
                    _ => write_tiff!(colortype::RGB8, im.to_rgb8()),
                }
            }
            "webp" => {
                use image::ImageEncoder;
                ensure!(
                    im.width() <= 16383 && im.height() <= 16383,
                    "WebP admite hasta 16 383 píxeles por lado"
                );
                let mut encoder = image::codecs::webp::WebPEncoder::new_lossless(file);
                encoder.set_icc_profile(SRGB.to_vec())?;
                encoder.write_image(
                    &im.to_rgba8(),
                    im.width(),
                    im.height(),
                    image::ExtendedColorType::Rgba8,
                )?;
            }
            "txt" => file.write_all(p.text.as_bytes())?,
            _ => anyhow::bail!("Use PNG, TIFF, JPG, WebP o TXT"),
        }
        Ok(())
    })
}

pub fn pdf(root: &Path, pages: &[Page], path: &Path, quality: u8, replace: bool) -> Result<()> {
    pdf_with_ocr(root, pages, path, quality, replace, None)
}
pub fn pdf_with_ocr(
    root: &Path,
    pages: &[Page],
    path: &Path,
    quality: u8,
    replace: bool,
    reader: Option<crate::ocr::Engine>,
) -> Result<()> {
    use lopdf::{Document, Object, Stream, dictionary};
    ensure!(!pages.is_empty(), "El lote está vacío");
    let mut doc = Document::with_version("1.5");
    let parent = doc.new_object_id();
    let mut kids = Vec::<Object>::new();
    let profile = doc.add_object(Stream::new(
        dictionary! {"N"=>3,"Alternate"=>"DeviceRGB"},
        SRGB.to_vec(),
    ));
    let font=doc.add_object(dictionary!{"Type"=>"Font","Subtype"=>"Type1","BaseFont"=>"Helvetica","Encoding"=>"WinAnsiEncoding"});
    for (index, p) in pages.iter().enumerate() {
        let im = p.read(root)?;
        let fresh;
        let (words, text) = if let Some(engine) = reader {
            fresh = engine
                .read(&im)
                .with_context(|| format!("OCR en página {}", index + 1))?
                .0;
            (fresh.as_slice(), "")
        } else {
            (p.words.as_slice(), p.text.as_str())
        };
        let mut attrs = dictionary! {"Type"=>"XObject","Subtype"=>"Image","Width"=>im.width(),"Height"=>im.height()};
        let data = if let Some(data) = crate::bilevel::encode(&im) {
            attrs.set("ColorSpace", "DeviceGray");
            attrs.set("BitsPerComponent", 1);
            attrs.set("Filter", "CCITTFaxDecode");
            attrs.set(
                "DecodeParms",
                dictionary! {"K"=>-1,"Columns"=>im.width(),"Rows"=>im.height(),"BlackIs1"=>false},
            );
            data
        } else {
            attrs.set(
                "ColorSpace",
                vec![Object::Name(b"ICCBased".to_vec()), profile.into()],
            );
            attrs.set("BitsPerComponent", 8);
            attrs.set("Filter", "DCTDecode");
            let mut data = Vec::new();
            jpeg(&mut data, &im, p.dpi, quality)?;
            data
        };
        let image = doc.add_object(Stream::new(attrs, data));
        let scale = 72. / p.dpi as f32;
        let (w, h) = (scale * im.width() as f32, scale * im.height() as f32);
        let mut content = format!("q {w:.4} 0 0 {h:.4} 0 0 cm /Im Do Q\n");
        if !words.is_empty() && (reader.is_some() || text == crate::ocr::text(words)) {
            content += &crate::ocr::layer(words, w, h);
        } else if !text.is_empty() {
            let step = h / (text.lines().count() + 1) as f32;
            content += &format!("BT /F {:.3} Tf 3 Tr 0 {h:.3} Td\n", step.min(10.));
            for line in text.lines() {
                let hex = crate::ocr::hex(line);
                content += &format!("0 -{step:.4} Td <{hex}> Tj\n");
            }
            content += "ET\n";
        }
        let stream = doc.add_object(Stream::new(dictionary! {}, content.into_bytes()));
        let id=doc.add_object(dictionary!{"Type"=>"Page","Parent"=>parent,"MediaBox"=>vec![0.into(),0.into(),w.into(),h.into()],"Resources"=>dictionary!{"XObject"=>dictionary!{"Im"=>image},"Font"=>dictionary!{"F"=>font}},"Contents"=>stream});
        kids.push(id.into());
    }
    doc.objects.insert(
        parent,
        dictionary! {"Type"=>"Pages","Count"=>kids.len()as i64,"Kids"=>kids}.into(),
    );
    let meta = doc.add_object(Stream::new(
        dictionary! {"Type"=>"Metadata","Subtype"=>"XML"},
        pages[0].xmp().into_bytes(),
    ));
    let catalog = doc.add_object(dictionary! {"Type"=>"Catalog","Pages"=>parent,"Metadata"=>meta});
    doc.trailer.set("Root", catalog);
    let info=doc.add_object(dictionary!{"Title"=>lopdf::text_string(&pages[0].title),"Subject"=>lopdf::text_string(&pages[0].notes),"Author"=>lopdf::text_string(pages[0].field("creator")),"Keywords"=>lopdf::text_string(pages[0].field("keywords"))});
    doc.trailer.set("Info", info);
    atomic(path, replace, |out| {
        doc.save_to(out)?;
        Ok(())
    })
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn roundtrip() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let root = dir.path();
        let mut lib = Library::default();
        let mut im = Img::new_rgb16(40, 60);
        im.as_mut_rgb16().unwrap()[(5, 7)] = image::Rgb([1555, 34567, 65534]);
        lib.add(root, &im, "Prueba áé".into(), 600)?;
        let mut lib = Library::load(root)?;
        let p = &mut lib.pages[0];
        assert_eq!(p.read(root)?, im);
        for ext in ["png", "jpg", "tiff"] {
            let path = root.join(format!("prueba.{ext}"));
            export(&path, &im, p, 95, false)?;
            assert!(export(&path, &im, p, 95, false).is_err());
            let loaded = read(&path)?;
            if ext != "jpg" {
                assert_eq!(loaded, im)
            } else {
                assert_eq!(loaded.dimensions(), (40, 60));
            }
        }
        p.text = "hola".into();
        p.edit(root, &im.rotate90())?;
        assert_eq!(p.text, "");
        p.undo();
        assert_eq!(p.read(root)?, im);
        Ok(())
    }
    #[test]
    fn atomic_failure() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let path = dir.path().join("a.png");
        fs::write(&path, "original")?;
        assert!(
            atomic(&path, true, |f| {
                f.write_all(b"partial")?;
                anyhow::bail!("interrupción")
            })
            .is_err()
        );
        assert_eq!(fs::read_to_string(path)?, "original");
        Ok(())
    }
    #[test]
    fn document() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let root = dir.path();
        let mut lib = Library::default();
        for n in 1..=2 {
            lib.add(root, &Img::new_rgb8(300, 600), n.to_string(), 300)?;
        }
        lib.pages[0].text = "Álbum\nniñez".into();
        let path = root.join("libro.pdf");
        pdf(root, &lib.pages, &path, 90, false)?;
        let doc = lopdf::Document::load(path)?;
        assert_eq!(doc.get_pages().len(), 2);
        assert!(doc.extract_text(&[1])?.contains("niñez"));
        Ok(())
    }
}

pub fn import_tiff(path: &Path, mut add: impl FnMut(Img, u32) -> Result<()>) -> Result<()> {
    use tiff::{
        ColorType as C,
        decoder::{Decoder, DecodingResult as D},
    };
    let mut reader = Decoder::new(std::io::BufReader::new(File::open(path)?))?;
    if !reader.more_images() {
        return add(read(path)?, 1);
    }
    let mut n = 0;
    loop {
        let (w, h) = reader.dimensions()?;
        check(w, h)?;
        macro_rules! img {
            ($variant:ident,$buf:expr) => {
                Img::$variant(
                    image::ImageBuffer::from_raw(w, h, $buf).context("Datos TIFF incompletos")?,
                )
            };
        }
        let data = match (reader.colortype()?, reader.read_image()?) {
            (C::RGB(8), D::U8(v)) => img!(ImageRgb8, v),
            (C::RGBA(8), D::U8(v)) => img!(ImageRgba8, v),
            (C::Gray(8), D::U8(v)) => img!(ImageLuma8, v),
            (C::RGB(16), D::U16(v)) => img!(ImageRgb16, v),
            (C::RGBA(16), D::U16(v)) => img!(ImageRgba16, v),
            (C::Gray(16), D::U16(v)) => img!(ImageLuma16, v),
            _ => anyhow::bail!("TIFF multipágina: se requieren 8 o 16 bits por canal"),
        };
        n += 1;
        add(data, n)?;
        if !reader.more_images() {
            break;
        }
        reader.next_image()?;
    }
    Ok(())
}

pub fn batch(root: &Path, pages: &[Page], dir: &Path, format: &str, quality: u8) -> Result<()> {
    ensure!(
        matches!(format, "jpg" | "tiff" | "png" | "webp" | "txt"),
        "Formato no compatible"
    );
    let paths: Vec<_> = (1..=pages.len())
        .map(|i| dir.join(format!("ScanStudio-{i:04}.{format}")))
        .collect();
    for path in &paths {
        ensure!(
            !path.try_exists()?,
            "Ya existe {}. Seleccione otra carpeta.",
            path.display()
        );
    }
    for (p, path) in pages.iter().zip(paths) {
        export(&path, &p.read(root)?, p, quality, false)?;
    }
    Ok(())
}
#[test]
fn multiple_tiff() -> Result<()> {
    let dir = tempfile::tempdir()?;
    let file = dir.path().join("pages.tif");
    let mut enc = tiff::encoder::TiffEncoder::new(File::create(&file)?)?;
    for n in [10, 20] {
        enc.write_image::<tiff::encoder::colortype::Gray8>(2, 2, &[n; 4])?;
    }
    drop(enc);
    let mut values = Vec::new();
    import_tiff(&file, |im, _| {
        values.push(im.to_luma8()[(0, 0)][0]);
        Ok(())
    })?;
    assert_eq!(values, [10, 20]);
    Ok(())
}

#[test]
fn folder_gif_webp() -> Result<()> {
    let dir = tempfile::tempdir()?;
    let root = dir.path();
    for d in ["library", "Originales", "sub", "job.png.scanstudio"] {
        fs::create_dir(root.join(d))?;
        fs::write(root.join(d).join("skip.png"), [])?;
    }
    let src = root.join("test.gif");
    let mut gif = image::codecs::gif::GifEncoder::new(File::create(&src)?);
    for v in [0, 255] {
        gif.encode_frame(image::Frame::new(image::RgbaImage::from_pixel(
            5,
            4,
            image::Rgba([v, 0, 0, 255]),
        )))?;
    }
    drop(gif);
    assert_eq!(folder(root, false, &root.join("library"))?.len(), 1);
    assert_eq!(folder(root, true, &root.join("library"))?.len(), 2);
    let mut count = 0;
    import_gif(&src, |im, n| {
        count += 1;
        let path = root.join(format!("page-{n}.webp"));
        export(&path, &im, &Page::default(), 95, false)?;
        assert_eq!(read(&path)?.to_rgba8(), im.to_rgba8());
        Ok(())
    })?;
    assert_eq!(count, 2);
    Ok(())
}
