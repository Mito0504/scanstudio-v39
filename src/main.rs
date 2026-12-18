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
    std::fs::write(
        dir.join("OK.txt"),
        "ScanStudio 2 · 2 fotos, JPEG, TIFF y PDF",
    )?;
    Ok(())
}
fn run() -> Result<()> {
    let mut args = std::env::args_os().skip(1);
    let cmd = args.next();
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
