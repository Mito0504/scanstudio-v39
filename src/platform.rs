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
            dir.keep();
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
        dir.keep();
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
