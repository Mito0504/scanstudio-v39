#![cfg_attr(windows, windows_subsystem = "windows")]
#[cfg(windows)]
use anyhow::Context;
#[cfg(windows)]
mod gui;
use anyhow::{Result, ensure};
use scanstudio::{files, process, scan};

fn self_test(dir: &std::path::Path) -> Result<()> {
    std::fs::create_dir(dir)?;
    let req = scan::Request {
        dpi: 75,
        ..Default::default()
    };
    let parts = process::split(&req.simulate()?, scan::Area::Varias)?;
    ensure!(parts.len() == 2, "Separación incorrecta");
    let mut library = files::Library::default();
    for (i, part) in parts.iter().enumerate() {
        library.add(dir, part, format!("Foto {}", i + 1), 75)?;
    }
    let lib = files::Library::load(dir)?;
    files::batch(dir, &lib.pages, dir, "jpg", 92)?;
    files::batch(dir, &lib.pages, dir, "tiff", 92)?;
    files::pdf(dir, &lib.pages, &dir.join("prueba.pdf"), 92, false)?;
    let pdf = lopdf::Document::load(dir.join("prueba.pdf"))?;
    ensure!(pdf.get_pages().len() == 2, "PDF incorrecto");
    // Verificar con un patrón de un bit no alineado a bytes y una capa de texto.
    let bw = image::DynamicImage::ImageLuma8(image::GrayImage::from_fn(601, 300, |x, y| {
        image::Luma([if (x / 50 + y / 50) % 2 == 0 { 0 } else { 255 }])
    }));
    let mut page = files::Page {
        title: "Álbum de prueba".into(),
        dpi: 150,
        ..Default::default()
    };
    page.edit(dir, &bw)?;
    page.words = scanstudio::ocr::parse_tsv(
        "level\tpage_num\t...\n5\t1\t1\t1\t1\t1\t10\t20\t100\t25\t95\tÁlbum",
        601,
        300,
    )?;
    page.text = scanstudio::ocr::text(&page.words);
    files::export(&dir.join("bn.tiff"), &bw, &page, 95, false)?;
    ensure!(
        files::read(&dir.join("bn.tiff"))?.to_luma8() == bw.to_luma8(),
        "TIFF G4 distinto al original"
    );
    files::pdf(dir, &[page], &dir.join("bn.pdf"), 95, false)?;
    let doc = lopdf::Document::load(dir.join("bn.pdf"))?;
    ensure!(
        doc.extract_text(&[1])?.contains("Álbum"),
        "Texto PDF incorrecto"
    );
    let sample = image::load_from_memory(include_bytes!("../tests/fixtures/lectura.png"))?;
    let mut fixture = files::Page {
        title: "Lectura".into(),
        dpi: 300,
        ..Default::default()
    };
    fixture.edit(dir, &sample)?;
    fixture.text = "Corrección manual".into();
    let path = dir.join("ocr.pdf");
    files::pdf_with_ocr(
        dir,
        std::slice::from_ref(&fixture),
        &path,
        94,
        false,
        Some(scanstudio::ocr::Engine::Latin),
    )?;
    let text = lopdf::Document::load(path)?.extract_text(&[1])?;
    let compact: String = text.split_whitespace().collect();
    ensure!(
        compact.contains("ArchivodeMéxico2026") && compact.contains("Páginanúmerotres"),
        "No se conservó el texto reconocido · {text}"
    );
    ensure!(
        fixture.text == "Corrección manual",
        "La exportación modificó la biblioteca"
    );
    std::fs::write(
        dir.join("OK.txt"),
        "ScanStudio 2 · 2 fotos, JPEG, TIFF, PDF, G4 y OCR local con tildes",
    )?;
    Ok(())
}
fn run() -> Result<()> {
    let mut args = std::env::args_os().skip(1);
    let cmd = args.next();
    if cmd.as_deref() == Some(std::ffi::OsStr::new("--ocr-pdf")) {
        let path = std::path::PathBuf::from(
            args.next()
                .ok_or_else(|| anyhow::anyhow!("Indique el PDF nuevo"))?,
        );
        ensure!(
            files::ext(&path) == "pdf" && !path.try_exists()?,
            "Indique un PDF nuevo"
        );
        let dir = tempfile::tempdir()?;
        let mut pages = files::Library::default();
        for input in args {
            let src = std::path::Path::new(&input);
            pages.add(
                dir.path(),
                &files::read(src)?,
                src.file_stem()
                    .unwrap_or_default()
                    .to_string_lossy()
                    .into_owned(),
                300,
            )?;
        }
        return files::pdf_with_ocr(
            dir.path(),
            &pages.pages,
            &path,
            94,
            false,
            Some(scanstudio::ocr::Engine::Latin),
        );
    }
    if cmd.as_deref() == Some(std::ffi::OsStr::new("--large-edit")) {
        let input = args
            .next()
            .ok_or_else(|| anyhow::anyhow!("Falta el original"))?;
        let output = args
            .next()
            .ok_or_else(|| anyhow::anyhow!("Falta el destino PNG, TIFF o PDF"))?;
        let dpi = args
            .next()
            .ok_or_else(|| anyhow::anyhow!("Falta la resolución"))?
            .to_string_lossy()
            .parse::<u32>()?;
        ensure!((1..=9600).contains(&dpi), "Resolución no válida");
        let settings = args
            .next()
            .map(|s| serde_json::from_str(&s.to_string_lossy()))
            .transpose()?
            .unwrap_or_default();
        return scanstudio::strips::render(
            std::path::Path::new(&input),
            std::path::Path::new(&output),
            dpi,
            settings,
            None,
        );
    }
    if cmd.as_deref() == Some(std::ffi::OsStr::new("--large-test")) {
        let mut job = scanstudio::capture::Job::new(&Default::default(), true);
        job.request = scan::Request {
            dpi: 2400,
            area: scan::Area::Seleccion,
            rect: [0., 0., 150., 125.],
            ..Default::default()
        };
        let grid = scanstudio::large::Grid::new(job)?;
        let dest = args
            .next()
            .ok_or_else(|| anyhow::anyhow!("Indique un PNG o TIFF nuevo"))?;
        return grid.capture(std::path::Path::new(&dest), &Default::default());
    }
    #[cfg(windows)]
    if cmd.as_deref() == Some(std::ffi::OsStr::new("--epson")) {
        return scanstudio::epson::worker(
            &args.next().context("Falta solicitud")?.to_string_lossy(),
        );
    }
    if matches!(
        cmd.as_deref().and_then(|v| v.to_str()),
        Some("--paddle" | "--faces")
    ) {
        let input = args
            .next()
            .ok_or_else(|| anyhow::anyhow!("Indique una imagen"))?;
        let path = args
            .next()
            .ok_or_else(|| anyhow::anyhow!("Indique la ruta de salida"))?;
        let im = files::read(std::path::Path::new(&input))?;
        let text = if cmd.as_deref() == Some(std::ffi::OsStr::new("--paddle")) {
            scanstudio::ocr::text(&scanstudio::vision::paddle(&im)?)
        } else {
            let faces = scanstudio::vision::faces(&im)?;
            serde_json::to_string(&faces.iter().map(|face| face.rect).collect::<Vec<_>>())?
        };
        return files::atomic(std::path::Path::new(&path), false, |out| {
            use std::io::Write;
            out.write_all(text.as_bytes())?;
            Ok(())
        });
    }
    #[cfg(windows)]
    if cmd.as_deref() == Some(std::ffi::OsStr::new("--twain")) {
        return scanstudio::twain::worker(
            &args.next().context("Falta solicitud")?.to_string_lossy(),
        );
    }
    if cmd.as_deref() == Some(std::ffi::OsStr::new("--self-test")) {
        return self_test(&std::path::PathBuf::from(
            args.next()
                .ok_or_else(|| anyhow::anyhow!("Indique una carpeta nueva"))?,
        ));
    }
    #[cfg(windows)]
    return gui::run();
    #[cfg(not(windows))]
    anyhow::bail!("La interfaz requiere Windows. Use --self-test CARPETA_NUEVA.")
}
fn main() {
    if let Err(e) = run() {
        eprintln!("{e:#}");
        #[cfg(windows)]
        if std::env::args_os().len() == 1 {
            rfd::MessageDialog::new()
                .set_title("ScanStudio")
                .set_description(format!("{e:#}"))
                .set_level(rfd::MessageLevel::Error)
                .show();
        }
        std::process::exit(1)
    }
}
