//! Acceso nativo a Windows. Ejecutar en un hilo MTA dedicado.
use crate::scan::*;
use anyhow::{Context, Result, ensure};
use image::DynamicImage;
use windows::{
    Devices::{Enumeration::DeviceInformation, Scanners::*},
    Foundation::Rect,
    Storage::StorageFolder,
    Win32::System::WinRT::*,
    core::HSTRING,
};

pub struct Apartment(std::marker::PhantomData<*mut ()>);
impl Apartment {
    pub fn new() -> Result<Self> {
        // Cada inicialización satisfactoria se equilibra en Drop en el mismo hilo.
        unsafe { RoInitialize(RO_INIT_MULTITHREADED)? };
        Ok(Self(std::marker::PhantomData))
    }
}
impl Drop for Apartment {
    fn drop(&mut self) {
        unsafe { RoUninitialize() }
    }
}

pub fn capture(r: Request) -> Result<DynamicImage> {
    r.size()?;
    let list =
        DeviceInformation::FindAllAsyncAqsFilter(&ImageScanner::GetDeviceSelector()?)?.get()?;
    let mut found = None;
    for i in 0..list.Size()? {
        let info = list.GetAt(i)?;
        if info
            .Name()?
            .to_string()
            .to_uppercase()
            .replace(' ', "")
            .contains("V39")
        {
            found = Some(info);
            break;
        }
    }
    let dev =
        found.context("No se encontró el Epson V39. Revise el cable y el controlador WIA.")?;
    let scanner = ImageScanner::FromIdAsync(&dev.Id()?)?.get()?;
    let cfg = scanner.FlatbedConfiguration()?;
    for fmt in [
        ImageScannerFormat::Png,
        ImageScannerFormat::Tiff,
        ImageScannerFormat::DeviceIndependentBitmap,
    ] {
        if cfg.IsFormatSupported(fmt)? {
            cfg.SetFormat(fmt)?;
            break;
        }
    }
    let mode = if r.mode == Mode::Color {
        ImageScannerColorMode::Color
    } else {
        ImageScannerColorMode::Grayscale
    };
    if cfg.IsColorModeSupported(mode)? {
        cfg.SetColorMode(mode)?;
    }
    let dpi = r.dpi as f32;
    cfg.SetDesiredResolution(ImageScannerResolution {
        DpiX: dpi,
        DpiY: dpi,
    })?;
    let actual = cfg.ActualResolution()?;
    ensure!(
        actual.DpiX == dpi && actual.DpiY == dpi,
        "El controlador ofrece {} × {} ppp. Elija una resolución compatible.",
        actual.DpiX,
        actual.DpiY
    );
    let [x, y, w, h] = r.region()?;
    let max = cfg.MaxScanArea()?;
    let min = cfg.MinScanArea()?;
    let width = w.max(min.Width).max(25.4).min(max.Width);
    let height = h.max(min.Height).max(25.4).min(max.Height);
    let left = x.min(max.Width - width);
    let top = y.min(max.Height - height);
    check(pixels(width, r.dpi), pixels(height, r.dpi))?;
    cfg.SetSelectedScanRegion(Rect {
        X: left,
        Y: top,
        Width: width,
        Height: height,
    })?;
    let dir = tempfile::tempdir()?;
    let folder =
        StorageFolder::GetFolderFromPathAsync(&HSTRING::from(dir.path().as_os_str()))?.get()?;
    let files = scanner
        .ScanFilesToFolderAsync(ImageScannerScanSource::Flatbed, &folder)?
        .get()?
        .ScannedFiles()?;
    let path = files.GetAt(0)?.Path()?.to_os_string();
    let img = image::open(&path)
        .with_context(|| format!("Captura sin decodificar en {}", dir.path().display()));
    let img = match img {
        Ok(img) => img,
        Err(e) => {
            let _ = dir.keep();
            return Err(e);
        }
    };
    let ox = pixels(x - left, r.dpi);
    let oy = pixels(y - top, r.dpi);
    let (tw, th) = r.size()?;
    if !(img.width() + 10 >= tw + ox
        && img.height() + 10 >= th + oy
        && img.width() > ox
        && img.height() > oy)
    {
        let _ = dir.keep();
        anyhow::bail!(
            "Captura incompleta conservada en {}",
            std::path::Path::new(&path).display()
        );
    }
    let img = img.crop_imm(ox, oy, tw.min(img.width() - ox), th.min(img.height() - oy));
    Ok(match r.mode {
        Mode::Color => img,
        Mode::Gris => img.grayscale(),
        Mode::Binario => {
            let mut g = img.into_luma8();
            for v in g.as_mut() {
                *v = if *v < 150 { 0 } else { 255 }
            }
            g.into()
        }
    })
}
use windows::{
    Data::Pdf::{PdfDocument, PdfPageRenderOptions},
    Globalization::Language,
    Graphics::Imaging::{BitmapPixelFormat, SoftwareBitmap},
    Media::Ocr::OcrEngine,
    Storage::{
        StorageFile,
        Streams::{DataReader, DataWriter, InMemoryRandomAccessStream},
    },
};

pub fn import_pdf(
    path: &std::path::Path,
    dpi: u32,
    mut add: impl FnMut(DynamicImage, u32) -> Result<()>,
) -> Result<()> {
    let file = StorageFile::GetFileFromPathAsync(&HSTRING::from(path.as_os_str()))?.get()?;
    let doc = PdfDocument::LoadFromFileAsync(&file)?.get()?;
    for n in 0..doc.PageCount()? {
        let page = doc.GetPage(n)?;
        let size = page.Size()?;
        let w = (size.Width * dpi as f32 / 96.).round() as u32;
        let h = (size.Height * dpi as f32 / 96.).round() as u32;
        check(w, h)?;
        let opts = PdfPageRenderOptions::new()?;
        opts.SetDestinationWidth(w)?;
        opts.SetDestinationHeight(h)?;
        let stream = InMemoryRandomAccessStream::new()?;
        page.RenderWithOptionsToStreamAsync(&stream, &opts)?.get()?;
        let count = u32::try_from(stream.Size()?)?;
        let reader = DataReader::CreateDataReader(&stream.GetInputStreamAt(0)?)?;
        ensure!(
            reader.LoadAsync(count)?.get()? == count,
            "Página incompleta"
        );
        let mut bytes = vec![0; count as usize];
        reader.ReadBytes(&mut bytes)?;
        page.Close()?;
        add(image::load_from_memory(&bytes)?, n + 1)?;
    }
    Ok(())
}

use crate::ocr::Word;
pub fn ocr(im: &DynamicImage, lang: &str) -> Result<Vec<Word>> {
    let language = Language::CreateLanguage(&HSTRING::from(lang))?;
    ensure!(
        OcrEngine::IsLanguageSupported(&language)?,
        "Instale el idioma OCR {lang} en Windows."
    );
    let engine = OcrEngine::TryCreateFromLanguage(&language)?;
    let max = OcrEngine::MaxImageDimension()?;
    let g = if im.width().max(im.height()) > max {
        im.thumbnail(max, max).into_luma8()
    } else {
        im.to_luma8()
    };
    let writer = DataWriter::new()?;
    writer.WriteBytes(&g)?;
    let bitmap = SoftwareBitmap::CreateCopyFromBuffer(
        &writer.DetachBuffer()?,
        BitmapPixelFormat::Gray8,
        g.width() as i32,
        g.height() as i32,
    )?;
    let lines = engine.RecognizeAsync(&bitmap)?.get()?.Lines()?;
    let mut result = vec![];
    let (w, h) = (g.width() as f32, g.height() as f32);
    for i in 0..lines.Size()? {
        let words = lines.GetAt(i)?.Words()?;
        for j in 0..words.Size()? {
            let word = words.GetAt(j)?;
            let r = word.BoundingRect()?;
            result.push(Word {
                value: word.Text()?.to_string(),
                rect: [r.X / w, r.Y / h, r.Width / w, r.Height / h],
                line: i,
                confidence: 75.,
            });
        }
    }
    Ok(result)
}

pub fn tesseract(im: &DynamicImage, lang: &str, dpi: u32) -> Result<Vec<Word>> {
    use std::{os::windows::process::CommandExt, process::Command};
    let dir = tempfile::tempdir()?;
    let path = dir.path().join("ocr.png");
    im.save(&path)?;
    let exe = std::path::Path::new(r"C:\Program Files\Tesseract-OCR\tesseract.exe");
    let out = Command::new(if exe.is_file() {
        exe
    } else {
        std::path::Path::new("tesseract.exe")
    })
    .creation_flags(0x08000000)
    .arg(&path)
    .args(["stdout", "--dpi", &dpi.to_string(), "-l", lang, "tsv"])
    .output()
    .context("Instale Tesseract OCR y el idioma seleccionado.")?;
    ensure!(
        out.status.success(),
        "Tesseract: {}",
        String::from_utf8_lossy(&out.stderr)
    );
    crate::ocr::parse_tsv(&String::from_utf8(out.stdout)?, im.width(), im.height())
}

pub fn recognize(
    im: &DynamicImage,
    engine: usize,
    windows: &str,
    language: &str,
    dpi: u32,
) -> Result<(Vec<Word>, String)> {
    let mut results = vec![];
    let mut names = vec![];
    let mut errors = vec![];
    let mut collect = |name: String, reading: Result<Vec<Word>>| match reading {
        Ok(words) if !words.is_empty() => {
            names.push(name);
            results.push(words);
        }
        Ok(_) => errors.push(format!("{name} sin texto")),
        Err(err) => errors.push(format!("{name}: {err}")),
    };
    if engine == 1 || engine == 3 {
        collect(
            format!("Tesseract {language}"),
            tesseract(im, language, dpi),
        );
    }
    if engine == 2 || engine == 3 {
        let code = if language == "eng" {
            "eng".to_string()
        } else {
            format!("{language}+eng")
        };
        if engine == 2 || language != "eng" {
            collect(format!("Tesseract {code}"), tesseract(im, &code, dpi));
        }
    }
    if engine == 0 || engine == 3 {
        if windows.is_empty() {
            ensure!(engine != 0, "Use Tesseract para español antiguo");
        } else {
            collect(
                "Windows".into(),
                Apartment::new().and_then(|_apt| ocr(im, windows)),
            );
        }
    }
    if engine == 3 || engine == 4 {
        collect("PaddleOCR v5".into(), crate::vision::paddle(im));
    }
    ensure!(!results.is_empty(), "{}", errors.join(" · "));
    Ok((crate::ocr::combine(results)?, names.join(" + ")))
}

pub fn searchable_pdf(
    root: &std::path::Path,
    pages: &[crate::files::Page],
    dest: &std::path::Path,
    quality: u8,
    replace: bool,
    language: &str,
) -> Result<()> {
    use std::{os::windows::process::CommandExt, process::Command};
    let temp = tempfile::tempdir()?;
    let input = temp.path().join("original.pdf");
    let output = temp.path().join("ocr.pdf");
    let mut images = pages.to_vec();
    for page in &mut images {
        page.text.clear();
        page.words.clear();
    }
    crate::files::pdf(root, &images, &input, quality, false)?;
    let result = Command::new("ocrmypdf.exe")
        .creation_flags(0x08000000)
        .args(["-l", language, "--output-type", "pdf", "--optimize", "0"])
        .arg(input)
        .arg(&output)
        .output()
        .context("Instale OCRmyPDF y agregue ocrmypdf.exe a PATH.")?;
    ensure!(
        result.status.success(),
        "OCRmyPDF: {}",
        String::from_utf8_lossy(&result.stderr)
            .chars()
            .rev()
            .take(600)
            .collect::<String>()
            .chars()
            .rev()
            .collect::<String>()
    );
    let doc = lopdf::Document::load(&output)?;
    ensure!(
        doc.get_pages().len() == pages.len(),
        "OCRmyPDF devolvió un número de páginas distinto"
    );
    drop(doc);
    crate::files::atomic(dest, replace, |f| {
        std::io::copy(&mut std::fs::File::open(output)?, f)?;
        Ok(())
    })
}
