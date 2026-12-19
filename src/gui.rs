use anyhow::{Context as _, Result, ensure};
use eframe::egui::{self as e, *};
use image::{DynamicImage, GenericImageView};
use rfd::FileDialog;
use scanstudio::scan::Area;
use scanstudio::{
    files::{self, Library},
    platform,
    process::{self, Adjust},
    scan::*,
};
use std::{
    fs::File,
    path::{Path, PathBuf},
    thread::{self, JoinHandle},
};

pub fn run() -> Result<()> {
    let root = PathBuf::from(std::env::var_os("LOCALAPPDATA").context("Falta LOCALAPPDATA")?)
        .join("ScanStudio-Rust");
    std::fs::create_dir_all(&root)?;
    let lock = File::options()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(root.join("session.lock"))?;
    lock.try_lock()
        .context("Cierre la otra instancia de ScanStudio")?;
    let library = Library::load(&root)
        .context("No se pudo recuperar library.json. Se conservaron los originales.")?;
    let viewport = ViewportBuilder::default()
        .with_inner_size([1220., 810.])
        .with_min_inner_size([980., 640.])
        .with_icon(eframe::icon_data::from_png_bytes(include_bytes!(
            "../assets/scanstudio.png"
        ))?);
    eframe::run_native(
        "ScanStudio  ·  V39 II",
        eframe::NativeOptions {
            viewport,
            ..Default::default()
        },
        Box::new(move |cc| {
            let mut style = (*cc.egui_ctx.style()).clone();
            style.spacing.item_spacing = vec2(8., 9.);
            style.spacing.button_padding = vec2(10., 6.);
            style.spacing.slider_width = 110.;
            cc.egui_ctx.set_style(style);
            let mut app = App {
                root,
                lib: library,
                index: 0,
                job: None,
                progress: None,
                texture: None,
                live: None,
                base: None,
                show_live: true,
                dim: (0, 0),
                crop: [0; 4],
                spine: 50,
                horizontal: false,
                reread_pdf: false,
                recursive: false,
                inbox: None,
                tab: 0,
                quality: 93,
                sim: false,
                search: String::new(),
                lang: 0,
                engine: 0,
                vertical: false,
                overlap: 0,
                align: false,
                zoom: 1.,
                format: 0,
                status: "Listo".into(),
                error: false,
            };
            app.task("Abriendo biblioteca", |_, _, _| Ok(()));
            Ok(Box::new(app))
        }),
    )
    .map_err(|err| anyhow::anyhow!("{err}"))
}
struct Report {
    lib: Library,
    index: usize,
    preview: Option<(image::RgbaImage, (u32, u32))>,
    status: Result<()>,
}
struct App {
    root: PathBuf,
    lib: Library,
    index: usize,
    job: Option<JoinHandle<Report>>,
    progress: Option<std::sync::Arc<scanstudio::large::Progress>>,
    texture: Option<TextureHandle>,
    base: Option<DynamicImage>,
    live: Option<(Adjust, Option<process::Bounds>, TextureHandle)>,
    show_live: bool,
    dim: (u32, u32),
    crop: [u32; 4],
    spine: u32,
    horizontal: bool,
    reread_pdf: bool,
    recursive: bool,
    inbox: Option<scanstudio::inbox::Inbox>,
    tab: usize,
    quality: u8,
    sim: bool,
    search: String,
    lang: usize,
    engine: usize,
    vertical: bool,
    overlap: u32,
    align: bool,
    zoom: f32,
    format: usize,
    status: String,
    error: bool,
}
const FORMATS: [&str; 5] = ["png", "jpg", "tiff", "webp", "txt"];
const LANGS: [(&str, &str); 6] = [
    ("Español", "es"),
    ("Inglés", "en"),
    ("Francés", "fr"),
    ("Alemán", "de"),
    ("Portugués", "pt"),
    ("Italiano", "it"),
];
fn button(ui: &mut Ui, text: &str) -> bool {
    ui.add_sized(
        [ui.available_width(), 36.],
        Button::new(RichText::new(text).color(Color32::WHITE).strong())
            .fill(Color32::from_rgb(0, 108, 116)),
    )
    .clicked()
}
fn select<T: PartialEq + Copy>(
    ui: &mut Ui,
    id: &str,
    val: &mut T,
    choices: impl IntoIterator<Item = (T, String)>,
) {
    let choices: Vec<_> = choices.into_iter().collect();
    let current = choices
        .iter()
        .find(|(v, _)| v == val)
        .map(|(_, s)| s.as_str())
        .unwrap_or("Elegir");
    ComboBox::from_id_salt(id)
        .width(ui.available_width())
        .selected_text(current)
        .show_ui(ui, |ui| {
            for (v, name) in choices {
                ui.selectable_value(val, v, name);
            }
        });
}
fn confirm(title: &str) -> bool {
    rfd::MessageDialog::new()
        .set_title("ScanStudio")
        .set_description(title)
        .set_buttons(rfd::MessageButtons::YesNo)
        .show()
        == rfd::MessageDialogResult::Yes
}
impl App {
    fn reader(&self) -> scanstudio::ocr::Engine {
        use scanstudio::ocr::Engine;
        match self.engine {
            1 => Engine::Enhanced,
            2 => Engine::Windows(LANGS[self.lang].1),
            3 => Engine::Combined(LANGS[self.lang].1),
            _ => Engine::Latin,
        }
    }
    fn task(
        &mut self,
        status: &str,
        f: impl FnOnce(&mut Library, &Path, &mut usize) -> Result<()> + Send + 'static,
    ) {
        if self.job.is_some() {
            return;
        }
        self.status = status.into();
        self.error = false;
        let (mut lib, root, mut index) = (self.lib.clone(), self.root.clone(), self.index);
        self.job = Some(thread::spawn(move || {
            let mut result = f(&mut lib, &root, &mut index);
            if let Err(e) = lib.save(&root) {
                result = Err(e.context("No se pudo guardar la biblioteca"))
            }
            index = index.min(lib.pages.len().saturating_sub(1));
            let preview = if let Some(p) = lib.pages.get(index) {
                match p.read(&root) {
                    Ok(im) => {
                        let thumb = im.thumbnail(1700, 1700).into_rgba8();
                        Some((thumb, im.dimensions()))
                    }
                    Err(e) => {
                        if result.is_ok() {
                            result = Err(e);
                        }
                        None
                    }
                }
            } else {
                None
            };
            Report {
                lib,
                index,
                preview,
                status: result,
            }
        }));
    }
    fn poll(&mut self, ctx: &e::Context) {
        if self.job.as_ref().is_some_and(|j| j.is_finished()) {
            let result = match self.job.take().unwrap().join() {
                Ok(r) => {
                    self.lib = r.lib;
                    self.index = r.index;
                    self.base = None;
                    self.live = None;
                    self.texture = r.preview.map(|(thumb, dim)| {
                        let img = ColorImage::from_rgba_unmultiplied(
                            [thumb.width() as usize, thumb.height() as usize],
                            &thumb,
                        );
                        self.base = Some(DynamicImage::ImageRgba8(thumb).thumbnail(720, 720));
                        self.dim = dim;
                        self.crop = [0, 0, dim.0, dim.1];
                        ctx.load_texture("page", img, TextureOptions::LINEAR)
                    });
                    r.status
                }
                Err(_) => Err(anyhow::anyhow!("Error interno en el proceso")),
            };
            self.progress = None;
            self.error = result.is_err();
            self.status = match result {
                Ok(()) => "Listo".into(),
                Err(err) => format!("{err:#}"),
            };
        }
        if self.job.is_some() {
            ctx.request_repaint_after(std::time::Duration::from_millis(80));
        }
    }
    fn import(&mut self, paths: Vec<PathBuf>) {
        let recursive = self.recursive;
        self.task("Importando archivos", move |lib, root, i| {
            let start = lib.pages.len();
            let dpi = lib.request.dpi;
            for path in paths {
                if path.file_name().is_some_and(|p| p == "serie.json") {
                    scanstudio::archive::import(lib, root, &path)?;
                    continue;
                }
                let files = if path.is_dir() {
                    files::folder(&path, recursive, root)?
                } else {
                    vec![path]
                };
                for path in files {
                    let name = path
                        .file_stem()
                        .unwrap_or_default()
                        .to_string_lossy()
                        .into_owned();
                    if matches!(files::ext(&path).as_str(), "png" | "tif" | "tiff")
                        && let Ok((w, h)) = image::image_dimensions(&path)
                        && u64::from(w) * u64::from(h) > MAX_PIXELS
                    {
                        let preview = scanstudio::strips::preview(&path)?;
                        lib.add(root, &preview, format!("Vista · {name}"), dpi)?;
                        lib.pages.last_mut().unwrap().original = Some(path);
                        lib.save(root)?;
                        continue;
                    }
                    let add =
                        |im: DynamicImage, n: u32| lib.add(root, &im, format!("{name} · {n}"), dpi);
                    match files::ext(&path).as_str() {
                        "pdf" => {
                            let _apt = platform::Apartment::new()?;
                            platform::import_pdf(&path, dpi, add)?;
                        }
                        "tiff" | "tif" => files::import_tiff(&path, add)?,
                        "gif" => files::import_gif(&path, add)?,
                        _ => lib.add(
                            root,
                            &files::read(&path).with_context(|| path.display().to_string())?,
                            name,
                            dpi,
                        )?,
                    }
                }
            }
            *i = start;
            Ok(())
        })
    }
    fn open(&mut self) {
        if let Some(paths) = FileDialog::new()
            .add_filter(
                "Documentos e imágenes",
                &[
                    "pdf", "tif", "tiff", "png", "jpg", "jpeg", "bmp", "gif", "webp",
                ],
            )
            .pick_files()
        {
            self.import(paths)
        }
    }
    fn folder(&mut self) {
        if let Some(dir) = FileDialog::new().pick_folder() {
            self.import(vec![dir])
        }
    }
    fn scan_large(&mut self, grid: scanstudio::large::Grid) {
        let Some(mut path) = FileDialog::new()
            .add_filter("PNG o TIFF", &["png", "tif", "tiff"])
            .set_file_name("ScanStudio-grande.png")
            .save_file()
        else {
            return;
        };
        if !matches!(files::ext(&path).as_str(), "png" | "tiff" | "tif") {
            path.set_extension("png");
        }
        if path.exists() || path.starts_with(&self.root) {
            self.error = true;
            self.status = "Elija un archivo nuevo fuera de la biblioteca".into();
            return;
        }
        let mut suffix = path.as_os_str().to_owned();
        suffix.push(".scanstudio");
        if Path::new(&suffix).exists()
            && !confirm(
                "¿Continuar con las zonas ya guardadas? El original debe estar en la misma posición.",
            )
        {
            return;
        }
        if !grid.job.sim
            && !confirm(&format!(
                "Se realizarán hasta {} pasadas. Se guardará el cristal o la selección sin separar fotos ni páginas. No mueva el original. ¿Continuar?",
                grid.cols * grid.rows * if grid.job.fast { 2 } else { 1 }
            ))
        {
            return;
        }
        let progress = std::sync::Arc::new(scanstudio::large::Progress::default());
        self.progress = Some(progress.clone());
        self.task("Guardando por zonas", move |lib, root, i| {
            grid.capture(&path, &progress)?;
            let preview = scanstudio::strips::preview(&path)?;
            *i = lib.pages.len();
            lib.add(
                root,
                &preview,
                format!("Vista · {}", path.file_name().unwrap().to_string_lossy()),
                grid.job.request.dpi,
            )?;
            lib.pages[*i].original = Some(path);
            Ok(())
        })
    }
    fn scan(&mut self) {
        let request = scanstudio::capture::Job::new(&self.lib, self.sim);
        if request.estimate().is_err()
            && let Ok(grid) = scanstudio::large::Grid::new(request)
        {
            self.scan_large(grid);
            return;
        }
        let sim = self.sim;
        self.task(
            if sim {
                "Simulando captura"
            } else {
                "Escaneando con Epson"
            },
            move |lib, root, i| {
                let r = lib.request;
                let job=scanstudio::capture::Job::new(lib,sim);
                let (im,partial)=job.run()?;
                *i = lib.pages.len();
                if partial{
                    lib.add(root,&im,format!("INCOMPLETO · {} filas",im.height()),r.dpi)?;
                    if job.fast {
                        anyhow::bail!("Color rápido interrumpido. Se conservó el detalle disponible en gris. Repita la toma para obtener el color.");
                    }
                    lib.pages[*i].pending=Some(job);
                    anyhow::bail!("La transferencia se interrumpió. Se conservaron las filas completas. Revise el escáner antes de volver a capturar.");
                }
                let name = if sim { "Simulación" } else { "Escaneo" };
                let mut add = |img: &DynamicImage| {
                    lib.add(
                        root,
                        img,
                        format!("{name} {:04}", lib.pages.len() + 1),
                        r.dpi,
                    )
                };
                if matches!(r.area, Area::Libro | Area::Varias | Area::Auto) {
                    for part in process::split(&im, r.area)? {
                        add(&part)?;
                    }
                } else {
                    add(&im)?;
                }
                Ok(())
            },
        )
    }
    fn edit(&mut self, f: impl FnOnce(DynamicImage) -> Result<DynamicImage> + Send + 'static) {
        self.task("Procesando página", move |lib, root, i| {
            let p = &mut lib.pages[*i];
            let out = f(p.read(root)?)?;
            p.edit(root, &out)
        })
    }
    fn split(&mut self, area: Area, manual: Option<(bool, u32)>) {
        self.task("Separando páginas", move |lib, root, i| {
            let p = lib.pages[*i].clone();
            let im = p.read(root)?;
            let parts = if let Some((horizontal, percent)) = manual {
                scanstudio::book::split(&im, horizontal, percent)?
            } else {
                process::split(&im, area)?
            };
            ensure!(
                parts.len() > 1 || area == Area::Auto,
                "No se detectaron dos originales"
            );
            *i = lib.pages.len();
            for (n, part) in parts.into_iter().enumerate() {
                lib.add(root, &part, format!("{} · {}", p.title, n + 1), p.dpi)?;
            }
            Ok(())
        })
    }
    fn output(&mut self, pdf: bool, all: bool) {
        let quality = self.quality;
        let format = FORMATS[self.format];
        if all
            && self.lib.pages.iter().any(|p| p.original.is_some())
            && !confirm(
                "Este lote contiene vistas reducidas. Para guardar los originales completos use Editar. ¿Exportar el lote con las vistas reducidas?",
            )
        {
            return;
        }
        if !pdf && all {
            if let Some(dir) = FileDialog::new().pick_folder() {
                self.task("Convirtiendo lote", move |lib, root, _| {
                    files::batch(root, &lib.pages, &dir, format, quality)
                });
            }
            return;
        }
        let suffix = if pdf { "pdf" } else { format };
        if let Some(mut path) = FileDialog::new()
            .add_filter(suffix, &[suffix])
            .set_file_name(format!("ScanStudio.{suffix}"))
            .save_file()
        {
            if files::ext(&path) != suffix {
                path.set_extension(suffix);
            }
            let replace = path.exists();
            if replace && !confirm("¿Sustituir el archivo de destino?") {
                return;
            }
            if path.starts_with(&self.root) {
                self.status = "Elija una carpeta fuera de la biblioteca interna".into();
                self.error = true;
                return;
            }
            let reader = self.reread_pdf.then(|| self.reader());
            self.task("Exportando", move |lib, root, i| {
                let p = &lib.pages[*i];
                if pdf {
                    let pages = if all {
                        &lib.pages[..]
                    } else {
                        std::slice::from_ref(p)
                    };
                    files::pdf_with_ocr(root, pages, &path, quality, replace, reader)
                } else {
                    files::export(&path, &p.read(root)?, p, quality, replace)
                }
            })
        }
    }
    fn capture_panel(&mut self, ui: &mut Ui) {
        ui.heading("Captura");
        ui.label("Epson Perfection V39 II");
        let mut driver = if self.lib.direct {
            2
        } else if self.lib.twain {
            1
        } else {
            0
        };
        select(
            ui,
            "driver",
            &mut driver,
            [
                (0, "Windows WIA".into()),
                (1, "TWAIN x64".into()),
                (2, "Epson directo 6.7.92".into()),
            ],
        );
        self.lib.direct = driver == 2;
        self.lib.twain = driver == 1;
        if self
            .lib
            .pages
            .get(self.index)
            .is_some_and(|p| p.pending.is_some())
            && button(ui, "Continuar toma incompleta")
            && confirm("¿Sigue el original en la misma posición?")
        {
            self.task("Continuando escaneo", |lib, root, i| {
                let p = &mut lib.pages[*i];
                let job = p.pending.context("Sin toma pendiente")?;
                let (im, partial) = job.resume(p.read(root)?)?;
                p.edit(root, &im)?;
                p.title = format!(
                    "{} · {} filas",
                    if partial {
                        "INCOMPLETO"
                    } else {
                        "Escaneo recuperado"
                    },
                    im.height()
                );
                if partial {
                    p.pending = Some(job);
                }
                Ok(())
            });
        }
        ComboBox::from_id_salt("profile")
            .width(ui.available_width())
            .selected_text("Cargar perfil…")
            .show_ui(ui, |ui| {
                for (n, (title, dpi, mode, area)) in PROFILES.into_iter().enumerate() {
                    if ui.selectable_label(false, title).clicked() {
                        self.lib.request = Request {
                            dpi,
                            mode,
                            area,
                            ..self.lib.request
                        };
                        self.lib.adjustment = Adjust::preset(n);
                        self.lib.deep = matches!(n, 5 | 6 | 9);
                        if self.lib.deep {
                            self.lib.twain = true;
                            self.lib.direct = false;
                            self.lib.fast = false;
                        }
                        self.show_live = true;
                    }
                }
            });
        ui.small("Los ajustes del perfil se aplican en Editar.");
        let r = &mut self.lib.request;
        select(
            ui,
            "dpi",
            &mut r.dpi,
            RESOLUTIONS.map(|d| (d, format!("{d} ppp"))),
        );
        select(
            ui,
            "mode",
            &mut r.mode,
            [
                (Mode::Color, "Color".into()),
                (Mode::Gris, "Grises".into()),
                (Mode::Binario, "Blanco y negro".into()),
            ],
        );
        select(
            ui,
            "area",
            &mut r.area,
            [
                (Area::Cama, "Cristal completo"),
                (Area::Carta, "Carta"),
                (Area::A4, "A4"),
                (Area::A5, "A5"),
                (Area::Foto, "Foto 10 × 15 cm"),
                (Area::Auto, "Recorte automático"),
                (Area::Libro, "Libro abierto"),
                (Area::Varias, "Varias fotos"),
                (Area::Seleccion, "Selección manual"),
            ]
            .map(|(a, s)| (a, s.to_string())),
        );
        if r.area == Area::Seleccion {
            for (label, v) in ["X", "Y", "Ancho", "Alto"].into_iter().zip(&mut r.rect) {
                ui.horizontal(|ui| {
                    ui.label(label);
                    ui.add(DragValue::new(v).speed(0.1).range(0.0..=297.).suffix(" mm"));
                });
            }
        }
        if r.mode == Mode::Color && r.dpi >= 600 {
            ui.checkbox(&mut self.lib.fast, "Color rápido · dos pasadas");
        }
        if self.lib.twain
            && r.mode != Mode::Binario
            && !(self.lib.fast && r.mode == Mode::Color && r.dpi >= 600)
        {
            ui.checkbox(&mut self.lib.deep, "16 bits por canal (RGB de 48 bits)");
        }
        ui.checkbox(&mut self.sim, "Usar simulador");
        let job = scanstudio::capture::Job::new(&self.lib, self.sim);
        let estimate = job.estimate();
        if let Ok((bytes, t)) = &estimate {
            ui.small(format!(
                "≈ {:.1} MB sin comprimir · {:.0} s",
                *bytes as f64 / 1e6,
                t
            ));
            if button(
                ui,
                if self.sim {
                    "Simular captura"
                } else {
                    "Escanear"
                },
            ) {
                self.scan()
            }
        }
        match scanstudio::large::Grid::new(job) {
            Ok(grid) => {
                if estimate.is_err() || grid.cols * grid.rows > 1 {
                    let bytes =
                        grid.width as f64 * grid.height as f64 * if job.deep { 6. } else { 3. };
                    ui.small(format!(
                        "{} × {} px · {} zonas. Reserve {:.1} GB. Salida directa sin separación.",
                        grid.width,
                        grid.height,
                        grid.cols * grid.rows,
                        bytes * 2.2 / 1e9
                    ));
                    if button(ui, "Guardar o continuar por zonas…") {
                        self.scan_large(grid);
                    }
                }
            }
            Err(e) => {
                ui.colored_label(ui.visuals().error_fg_color, e.to_string());
            }
        }
        ui.separator();
        ui.label("Serie para nuevas páginas");
        ui.add(
            TextEdit::singleline(&mut self.lib.active_series).hint_text("Nombre de libro o serie"),
        );
        ui.label("Importar");
        ui.small("La resolución seleccionada se usa para importar y renderizar PDF.");
        if button(ui, "Abrir archivos…") {
            self.open()
        }
        if ui.button("Importar serie de ScanStudio 1.x…").clicked() {
            let mut dialog = FileDialog::new().add_filter("serie.json", &["json"]);
            if let Some(base) = std::env::var_os("LOCALAPPDATA") {
                let dir = PathBuf::from(base)
                    .join("ScanStudio")
                    .join("serie_en_curso");
                if dir.is_dir() {
                    dialog = dialog.set_directory(dir);
                }
            }
            if let Some(file) = dialog.pick_file() {
                if file.file_name().is_some_and(|p| p == "serie.json") {
                    self.import(vec![file]);
                } else {
                    self.error = true;
                    self.status = "Elija el archivo serie.json de ScanStudio".into();
                }
            }
        }
        ui.checkbox(&mut self.recursive, "Incluir subcarpetas");
        if button(ui, "Importar carpeta…") {
            self.folder()
        }
        ui.separator();
        ui.label("Carpeta de entrada");
        if let Some(inbox) = &self.inbox {
            ui.label(inbox.path.display().to_string());
            if ui.button("Dejar de vigilar").clicked() {
                self.inbox = None;
            }
        } else {
            ui.small("Importa los archivos nuevos o modificados durante esta sesión. No incluye subcarpetas.");
            if button(ui, "Vigilar carpeta…")
                && let Some(dir) = FileDialog::new().pick_folder()
            {
                match scanstudio::inbox::Inbox::start(dir, &self.root) {
                    Ok(w) => {
                        self.inbox = Some(w);
                        self.status = "Vigilando la carpeta de entrada".into();
                        self.error = false;
                        ui.ctx().request_repaint();
                    }
                    Err(e) => {
                        self.error = true;
                        self.status = e.to_string();
                    }
                }
            }
        }
    }
    fn adjustments(&mut self, ui: &mut Ui) {
        ui.heading("Ajustes");
        ui.checkbox(&mut self.show_live, "Vista previa de ajustes");
        let a = &mut self.lib.adjustment;
        ui.add(Slider::new(&mut a.brightness, -100..=100).text("Brillo"));
        ui.add(Slider::new(&mut a.contrast, -90.0..=100.).text("Contraste"));
        ui.add(Slider::new(&mut a.gamma, 0.1..=3.).text("Gamma"));
        ui.add(Slider::new(&mut a.saturation, 0.0..=2.).text("Saturación"));
        ui.add(Slider::new(&mut a.angle, -15.0..=15.).text("Ángulo"));
        ui.add(Slider::new(&mut a.threshold, 0..=255).text("Umbral B/N"));
        ui.checkbox(&mut a.adaptive, "B/N adaptativo");
        ui.checkbox(&mut a.dust, "Reducir polvo");
        ui.checkbox(&mut a.mono, "Escala de grises");
        ui.checkbox(&mut a.levels, "Niveles automáticos");
        ui.checkbox(&mut a.balance, "Balance por canal");
        ui.checkbox(&mut a.sharp, "Enfocar");
        ui.checkbox(&mut a.noise, "Reducir ruido");
        ui.checkbox(&mut a.descreen, "Destramar");
        ui.checkbox(&mut a.clean, "Blanquear fondo");
        ui.checkbox(&mut a.gutter, "Aclarar lomo");
        ui.checkbox(&mut a.deskew, "Enderezar texto");
        ui.checkbox(&mut a.dewarp, "Corregir renglones curvos");
        let (adj, reference) = (*a, self.lib.reference);
        if ui.button("Restablecer ajustes").clicked() {
            *a = Adjust::default();
        }
        if reference.is_some() {
            if ui.button("Quitar referencia").clicked() {
                self.lib.reference = None;
            }
        } else if ui.button("Fijar referencia de color").clicked() {
            self.task("Calculando referencia", |lib, root, i| {
                lib.reference = Some(process::levels(&lib.pages[*i].read(root)?, true));
                lib.adjustment.balance = true;
                Ok(())
            })
        }
        if let Some(original) = self.lib.pages[self.index].original.clone() {
            ui.separator();
            ui.small("Los cambios en la vista no modifican el original. Use los ajustes actuales sobre el original para guardar a tamaño completo.");
            ui.small("Escriba la extensión .png, .tiff o .pdf para elegir el formato. El PDF grande usa JPEG sin OCR.");
            if button(ui, "Procesar original completo…")
                && let Some(mut path) = FileDialog::new().set_file_name("Completa.png").save_file()
            {
                if path.extension().is_none() {
                    path.set_extension("png");
                }
                let dpi = self.lib.pages[self.index].dpi;
                self.task("Procesando por franjas", move |_, root, _| {
                    ensure!(!path.starts_with(root), "Elija otra carpeta de destino");
                    scanstudio::strips::render(&original, &path, dpi, adj, reference)
                });
            }
        }
        if button(ui, "Aplicar a la página") && adj != Adjust::default() {
            self.show_live = false;
            self.edit(move |im| Ok(process::apply(im, adj, reference)))
        }
        if ui.button("Aplicar al lote").clicked()
            && adj != Adjust::default()
            && confirm(
                "¿Aplicar estos ajustes a todas las páginas? Se borrará el texto OCR de las páginas editadas.",
            )
        {
            self.show_live = false;
            self.task("Ajustando lote", move |lib, root, _| {
                for p in &mut lib.pages {
                    let im = process::apply(p.read(root)?, adj, reference);
                    p.edit(root, &im)?;
                }
                Ok(())
            })
        }
    }
    fn geometry(&mut self, ui: &mut Ui) {
        ui.heading("Encuadre");
        ui.horizontal(|ui| {
            if ui.button("Girar 90°").clicked() {
                self.edit(|im| Ok(im.rotate90()))
            }
            if ui.button("Girar 270°").clicked() {
                self.edit(|im| Ok(im.rotate270()))
            }
        });
        if button(ui, "Orientar por texto") {
            self.task("Comparando cuatro orientaciones", |lib, root, i| {
                let p = &mut lib.pages[*i];
                let im = p.read(root)?;
                let rotated = match scanstudio::vision::orientation(&im)? {
                    90 => im.rotate90(),
                    180 => im.rotate180(),
                    270 => im.rotate270(),
                    _ => return Ok(()),
                };
                p.edit(root, &rotated)
            });
        }
        ui.label("Recorte en píxeles");
        ui.small("Arrastre sobre la imagen para marcar el recorte.");
        for (label, v) in ["X", "Y", "Ancho", "Alto"].into_iter().zip(&mut self.crop) {
            ui.horizontal(|ui| {
                ui.label(label);
                ui.add(DragValue::new(v));
            });
        }
        if button(ui, "Recortar") {
            let rect = self.crop;
            self.edit(move |im| process::crop(&im, rect));
        }
        ui.separator();
        ui.label("Crear páginas nuevas");
        for (area, label) in [
            (Area::Auto, "Recorte automático"),
            (Area::Libro, "Separar libro"),
            (Area::Varias, "Separar fotos"),
        ] {
            if ui.button(label).clicked() {
                self.split(area, None)
            }
        }
        ui.separator();
        ui.collapsing("Separar libro manualmente", |ui| {
            ui.checkbox(&mut self.horizontal, "Lomo horizontal");
            ui.add(
                Slider::new(&mut self.spine, 1..=99)
                    .suffix(" %")
                    .text("Posición"),
            );
            if button(ui, "Separar en dos páginas") {
                self.split(Area::Libro, Some((self.horizontal, self.spine)))
            }
        });
        ui.separator();
        ui.label("Foto grande por partes");
        ui.small("Ordene las tomas de izquierda a derecha o de arriba abajo. Use 0 para detectar el solapamiento.");
        ui.checkbox(&mut self.vertical, "Unión vertical");
        ui.checkbox(&mut self.align, "Corregir giro y exposición");
        if !self.align {
            ui.add(Slider::new(&mut self.overlap, 0..=80).suffix(" %"));
        } else {
            ui.small("Deje 30 % de solapamiento. Use la misma resolución y giros pequeños.");
        }
        if button(ui, "Unir con la siguiente") {
            let (v, o) = (self.vertical, self.overlap);
            let align = self.align;
            self.task("Uniendo tomas", move |lib, root, i| {
                let a = &lib.pages[*i];
                let b = lib.pages.get(*i + 1).context("Falta la siguiente toma")?;
                ensure!(a.dpi == b.dpi, "Las resoluciones deben coincidir");
                let im = if align {
                    scanstudio::mosaic::join(&a.read(root)?, &b.read(root)?, v)?
                } else {
                    process::join(&a.read(root)?, &b.read(root)?, v, o)?
                };
                let dpi = a.dpi;
                *i = lib.pages.len();
                lib.add(root, &im, "Panorámica".into(), dpi)
            })
        }
    }
    fn people(&mut self, ui: &mut Ui) {
        ui.heading("Personas");
        ui.small("El análisis es local. Las ubicaciones y los vectores faciales se guardan en la biblioteca. Verifique las sugerencias antes de aceptarlas.");
        for (label, all) in [("Analizar esta página", false), ("Analizar lote", true)] {
            if button(ui, label) {
                self.task("Buscando rostros", move |lib, root, i| {
                    for (n, p) in lib.pages.iter_mut().enumerate() {
                        if (all || n == *i) && p.faces.is_empty() {
                            p.faces = scanstudio::vision::faces(&p.read(root)?)?;
                        }
                    }
                    Ok(())
                })
            }
        }
        let i = self.index;
        for j in 0..self.lib.pages[i].faces.len() {
            let selected = &self.lib.pages[i].faces[j];
            let mut matches: Vec<_> = self
                .lib
                .pages
                .iter()
                .enumerate()
                .filter(|(n, _)| *n != i)
                .flat_map(|(n, p)| {
                    p.faces
                        .iter()
                        .map(move |f| (n, selected.similarity(f), f.name.clone()))
                })
                .filter(|m| m.1 >= 0.45)
                .collect();
            matches.sort_by(|a, b| b.1.total_cmp(&a.1));
            ui.separator();
            ui.label(format!("Rostro {}", j + 1));
            let name = &mut self.lib.pages[i].faces[j].name;
            ui.add(TextEdit::singleline(name).hint_text("Nombre local"));
            if name.is_empty()
                && let Some((_, _, suggestion)) = matches.iter().find(|m| !m.2.is_empty())
                && ui.button(format!("¿Es {suggestion}?")).clicked()
            {
                *name = suggestion.clone();
            }
            if !matches.is_empty() {
                ui.small("Posibles coincidencias");
            }
            ui.horizontal_wrapped(|ui| {
                for (n, _, _) in matches.iter().take(10) {
                    if ui.link(format!("Pág. {}", n + 1)).clicked() {
                        self.index = *n;
                        self.task("Abriendo página", |_, _, _| Ok(()));
                    }
                }
            });
        }
        if !self.lib.pages[i].faces.is_empty() && ui.button("Copiar nombres a metadatos").clicked()
        {
            let p = &mut self.lib.pages[i];
            let mut names = p
                .field("people")
                .split([',', ';'])
                .map(|s| s.trim().to_string())
                .filter(|s| !s.is_empty())
                .collect::<Vec<_>>();
            for f in &p.faces {
                let name = f.name.trim().to_string();
                if !name.is_empty() && !names.contains(&name) {
                    names.push(name);
                }
            }
            p.meta.insert("people".into(), names.join(", "));
        }
        if ui.button("Borrar análisis del lote").clicked()
            && confirm(
                "¿Eliminar vectores y nombres locales? Los datos ya copiados a metadatos se conservan.",
            )
        {
            self.task("Borrando análisis", |lib, _, _| {
                for p in &mut lib.pages {
                    p.faces.clear();
                }
                Ok(())
            })
        }
    }
    fn output_panel(&mut self, ui: &mut Ui) {
        ui.heading("Datos de archivo");
        let p = &mut self.lib.pages[self.index];
        ui.label("Título");
        ui.text_edit_singleline(&mut p.title);
        ui.collapsing("Serie, personas y otros datos", |ui| {
            for (key, label) in scanstudio::archive::FIELDS {
                ui.label(label);
                ui.text_edit_singleline(p.meta.entry(key.into()).or_default());
            }
        });
        ui.label("Notas");
        ui.add(TextEdit::multiline(&mut p.notes).desired_rows(2));
        ui.add(DragValue::new(&mut p.dpi).range(1..=9600).suffix(" ppp"));
        ui.separator();
        ui.label("Reconocimiento de texto");
        select(
            ui,
            "engine",
            &mut self.engine,
            [
                (0, "PaddleOCR latino · Rust".into()),
                (1, "Texto desvaído · dos lecturas".into()),
                (2, "Windows".into()),
                (3, "PaddleOCR + Windows".into()),
            ],
        );
        if self.engine >= 2 {
            ui.small("Idioma del paquete OCR de Windows");
            select(
                ui,
                "lang",
                &mut self.lang,
                LANGS.iter().enumerate().map(|(n, l)| (n, l.0.to_string())),
            );
        } else {
            ui.small("Reconocimiento local multilingüe con alfabeto latino.");
        }
        ui.horizontal(|ui| {
            for (all, label) in [(false, "Leer página"), (true, "Leer lote")] {
                if ui.button(label).clicked() {
                    let reader = self.reader();
                    self.task("Reconociendo texto", move |lib, root, i| {
                        for (n, p) in lib.pages.iter_mut().enumerate() {
                            if all || n == *i {
                                let (words, names) = reader
                                    .read(&p.read(root)?)
                                    .with_context(|| format!("Página {}", n + 1))?;
                                if words.is_empty() {
                                    if all {
                                        continue;
                                    }
                                    anyhow::bail!(
                                        "No se detectó texto. Se conservó la lectura anterior."
                                    );
                                }
                                p.text = scanstudio::ocr::text(&words);
                                p.words = words;
                                p.engines = names;
                            }
                        }
                        Ok(())
                    })
                }
            }
        });
        let page = &mut self.lib.pages[self.index];
        if !page.engines.is_empty() {
            ui.small(format!("Lecturas: {}", page.engines));
        }
        if ui
            .add(
                TextEdit::multiline(&mut page.text)
                    .desired_rows(4)
                    .hint_text("Texto OCR editable"),
            )
            .changed()
        {
            page.words.clear();
            page.engines.clear();
        }
        ui.separator();
        ui.heading("Exportar");
        if self.lib.pages[self.index].original.is_some() {
            ui.label(
                "Aquí se exporta la vista reducida. En Editar puede procesar el archivo completo.",
            );
        }
        ui.small("Compresión G4 automática para TIFF y PDF en blanco y negro puro.");
        select(
            ui,
            "format",
            &mut self.format,
            FORMATS
                .iter()
                .enumerate()
                .map(|(i, s)| (i, s.to_uppercase())),
        );
        ui.add(Slider::new(&mut self.quality, 35..=100).text("JPEG / PDF"));
        if button(ui, "Guardar página…") {
            self.output(false, false)
        }
        if button(ui, "Convertir lote…") {
            self.output(false, true)
        }
        ui.checkbox(&mut self.reread_pdf, "Generar texto al crear el PDF");
        if self.reread_pdf {
            ui.small("Usa el motor seleccionado. El PDF recibe una lectura nueva. Las correcciones manuales quedan en la biblioteca.");
        }
        if button(ui, "PDF de la página…") {
            self.output(true, false)
        }
        let series = self.lib.pages[self.index].field("series").to_owned();
        if !series.is_empty()
            && ui
                .button("PDF de esta serie…")
                .on_hover_text(&series)
                .clicked()
        {
            let quality = self.quality;
            if let Some(mut path) = FileDialog::new()
                .add_filter("PDF", &["pdf"])
                .set_file_name("Serie.pdf")
                .save_file()
            {
                path.set_extension("pdf");
                let replace = path.exists();
                if replace && !confirm("¿Sustituir el PDF de destino?") {
                    return;
                }
                let reader = self.reread_pdf.then(|| self.reader());
                self.task("Exportando serie", move |lib, root, _| {
                    ensure!(!path.starts_with(root), "Elija otra carpeta de destino");
                    let pages: Vec<_> = lib
                        .pages
                        .iter()
                        .filter(|p| p.field("series") == series)
                        .cloned()
                        .collect();
                    files::pdf_with_ocr(root, &pages, &path, quality, replace, reader)
                });
            }
        }
        if button(ui, "PDF de todo el lote…") {
            self.output(true, true)
        }
    }
    fn list(&mut self, ui: &mut Ui) {
        let n = self.lib.pages.len();
        ui.heading(format!("Lote  ·  {n}"));
        ui.add(TextEdit::singleline(&mut self.search).hint_text("Buscar en datos y OCR"));
        if n == 0 {
            ui.label("Sin páginas");
            return;
        }
        ui.horizontal(|ui| {
            let i = self.index;
            if ui.add_enabled(i > 0, Button::new("Subir")).clicked() {
                self.lib.pages.swap(i, i - 1);
                self.index -= 1;
            }
            if ui.add_enabled(i + 1 < n, Button::new("Bajar")).clicked() {
                self.lib.pages.swap(i, i + 1);
                self.index += 1;
            }
            if ui.button("Quitar").clicked()
                && confirm("¿Quitar la página del lote? Su copia local se conserva.")
            {
                self.task("Actualizando lote", |lib, _, i| {
                    lib.pages.remove(*i);
                    Ok(())
                });
            }
        });
        let query = self.search.trim().to_lowercase();
        ScrollArea::vertical().show(ui, |ui| {
            for i in 0..n {
                let p = &self.lib.pages[i];
                if !query.is_empty()
                    && !p.description().to_lowercase().contains(&query)
                    && !p.text.to_lowercase().contains(&query)
                    && !p
                        .faces
                        .iter()
                        .any(|f| f.name.to_lowercase().contains(&query))
                {
                    continue;
                }
                if ui
                    .selectable_label(self.index == i, format!("{:02}   {}", i + 1, p.title))
                    .clicked()
                {
                    self.index = i;
                    self.task("Abriendo página", |_, _, _| Ok(()));
                }
            }
        });
    }
}
impl eframe::App for App {
    fn update(&mut self, ctx: &e::Context, _: &mut eframe::Frame) {
        self.poll(ctx);
        if let Some(inbox) = &self.inbox {
            ctx.request_repaint_after(std::time::Duration::from_secs(1));
            if self.job.is_none()
                && !ctx.input(|i| i.viewport().close_requested() || !i.raw.dropped_files.is_empty())
            {
                match inbox.next_file() {
                    Ok(Some(file)) => self.import(vec![file]),
                    Ok(None) => {}
                    Err(e) => {
                        self.inbox = None;
                        self.error = true;
                        self.status = format!("Carpeta de entrada · {e}");
                    }
                }
            }
        }
        let busy = self.job.is_some();
        let has = !self.lib.pages.is_empty();
        if !has {
            self.tab = 0;
        }
        if ctx.input(|i| i.viewport().close_requested()) {
            if busy {
                ctx.send_viewport_cmd(ViewportCommand::CancelClose);
            } else if let Err(e) = self.lib.save(&self.root) {
                self.error = true;
                self.status = e.to_string();
                ctx.send_viewport_cmd(ViewportCommand::CancelClose);
            }
        }
        if !busy {
            let dropped = ctx.input(|i| {
                i.raw
                    .dropped_files
                    .iter()
                    .filter_map(|f| f.path.clone())
                    .collect::<Vec<_>>()
            });
            if !dropped.is_empty() {
                self.import(dropped);
            }
        }
        ctx.set_visuals(if self.lib.dark {
            Visuals::dark()
        } else {
            Visuals::light()
        });
        TopBottomPanel::top("top").show(ctx, |ui| {
            ui.add_space(6.);
            ui.horizontal(|ui| {
                if busy {
                    ui.disable();
                }
                ui.heading("ScanStudio");
                ui.menu_button("V39 II · Rust", |ui| {
                    ui.strong(concat!("ScanStudio ", env!("CARGO_PKG_VERSION")));
                    ui.label("OCR y búsqueda de rostros con RTen");
                    ui.hyperlink_to(
                        "Código fuente y guía",
                        concat!(
                            "https://github.com/Mito0504/scanstudio-v39/tree/v",
                            env!("CARGO_PKG_VERSION")
                        ),
                    );
                    ui.collapsing("Licencias", |ui| {
                        ScrollArea::vertical().max_height(320.).show(ui, |ui| {
                            ui.set_max_width(400.);
                            for (name, body) in [
                                ("ScanStudio", include_str!("../LICENSE")),
                                (
                                    "YuNet",
                                    include_str!("../assets/ai/face_detection_yunet.license"),
                                ),
                                (
                                    "SFace",
                                    include_str!("../assets/ai/face_recognition_sface.license"),
                                ),
                                ("PaddleOCR", include_str!("../assets/ai/PaddleOCR.license")),
                                ("sRGB", include_str!("../assets/sRGB-license.txt")),
                            ] {
                                ui.strong(name);
                                ui.label(body);
                            }
                        });
                    });
                });
                ui.separator();
                for (n, label) in ["Capturar", "Editar", "Encuadre", "OCR y salida", "Personas"]
                    .into_iter()
                    .enumerate()
                {
                    ui.add_enabled_ui(has || n == 0, |ui| {
                        ui.selectable_value(&mut self.tab, n, label);
                    });
                }
                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                    ui.checkbox(&mut self.lib.dark, "Oscuro");
                    if ui
                        .add_enabled(
                            has && self.lib.pages[self.index].versions.len() > 1,
                            Button::new("Deshacer edición"),
                        )
                        .clicked()
                    {
                        self.task("Deshaciendo", |lib, _, i| {
                            lib.pages[*i].undo();
                            Ok(())
                        });
                    }
                });
            });
            ui.add_space(6.);
        });
        TopBottomPanel::bottom("status").show(ctx, |ui| {
            ui.horizontal_wrapped(|ui| {
                if busy {
                    ui.spinner();
                    if let Some(p) = &self.progress {
                        use std::sync::atomic::Ordering::Relaxed;
                        let n = p.count.load(Relaxed);
                        let total = p.total.load(Relaxed);
                        ui.label(format!("{n}/{total} zonas"));
                        if n < total && ui.button("Pausar tras esta zona").clicked() {
                            p.pause.store(true, Relaxed);
                        }
                    }
                }
                if self.error {
                    ui.colored_label(ui.visuals().error_fg_color, &self.status);
                } else {
                    ui.label(&self.status);
                }
                if has {
                    ui.separator();
                    ui.label(format!(
                        "{} × {} px   /   {} ppp",
                        self.dim.0, self.dim.1, self.lib.pages[self.index].dpi
                    ));
                }
            });
        });
        SidePanel::left("pages")
            .default_width(214.)
            .width_range(205.0..=320.)
            .show(ctx, |ui| {
                if busy {
                    ui.disable();
                }
                ui.add_space(10.);
                self.list(ui)
            });
        SidePanel::right("tools").exact_width(276.).show(ctx, |ui| {
            if busy {
                ui.disable();
            }
            ui.add_space(10.);
            ScrollArea::vertical()
                .id_salt(self.tab)
                .show(ui, |ui| match self.tab {
                    0 => self.capture_panel(ui),
                    1 => self.adjustments(ui),
                    2 => self.geometry(ui),
                    3 => self.output_panel(ui),
                    _ => self.people(ui),
                });
        });
        CentralPanel::default().show(ctx, |ui| {
            if busy {
                ui.disable();
            }
            let adj = self.lib.adjustment;
            let reference = self.lib.reference;
            let preview = self.tab == 1 && self.show_live && adj != Adjust::default();
            if preview
                && let Some(base) = &self.base
                && self
                    .live
                    .as_ref()
                    .is_none_or(|(a, r, _)| *a != adj || *r != reference)
            {
                let thumb = process::apply(base.clone(), adj, reference).into_rgb8();
                let pixels =
                    ColorImage::from_rgb([thumb.width() as usize, thumb.height() as usize], &thumb);
                self.live = Some((
                    adj,
                    reference,
                    ctx.load_texture("preview", pixels, TextureOptions::LINEAR),
                ));
            }
            let view = if preview {
                self.live.as_ref().map(|(_, _, tex)| tex)
            } else {
                self.texture.as_ref()
            };
            if let Some(tex) = view {
                ui.horizontal(|ui| {
                    ui.label(if preview {
                        "Ajustes sin aplicar"
                    } else {
                        "Vista"
                    });
                    ui.add(Slider::new(&mut self.zoom, 0.25..=4.0).suffix("×"));
                    if ui.button("Ajustar").clicked() {
                        self.zoom = 1.;
                    }
                });
                let avail = ui.available_size();
                let size = tex.size_vec2();
                let size = size * (avail.x / size.x).min(avail.y / size.y) * self.zoom;
                ScrollArea::both().show(ui, |ui| {
                    ui.add_space(((avail.y - size.y) * 0.5).max(0.));
                    ui.horizontal(|ui| {
                        ui.add_space(((avail.x - size.x) * 0.5).max(0.));
                        let response =
                            ui.add(e::Image::new((tex.id(), size)).sense(if self.tab == 2 {
                                Sense::drag()
                            } else {
                                Sense::hover()
                            }));
                        let rect = response.rect;
                        if self.tab == 4 {
                            for (i, f) in self.lib.pages[self.index].faces.iter().enumerate() {
                                let [x, y, w, h] = f.rect;
                                let face = Rect::from_min_size(
                                    rect.min + vec2(x * size.x, y * size.y),
                                    vec2(w * size.x, h * size.y),
                                );
                                ui.painter().rect_stroke(
                                    face,
                                    3.,
                                    Stroke::new(2., Color32::LIGHT_GREEN),
                                    StrokeKind::Inside,
                                );
                                ui.painter().text(
                                    face.min,
                                    Align2::LEFT_TOP,
                                    format!("{} {}", i + 1, f.name),
                                    FontId::proportional(17.),
                                    Color32::LIGHT_GREEN,
                                );
                            }
                        }
                        if self.tab == 2 {
                            let sx = size.x / self.dim.0 as f32;
                            let sy = size.y / self.dim.1 as f32;
                            if response.dragged()
                                && let Some((start, end)) = ui.input(|i| {
                                    i.pointer.press_origin().zip(i.pointer.interact_pos())
                                })
                            {
                                let selection = Rect::from_two_pos(start, end).intersect(rect);
                                if selection.is_positive() {
                                    let min = selection.min - rect.min;
                                    let max = selection.max - rect.min;
                                    let x = (min.x / sx) as u32;
                                    let y = (min.y / sy) as u32;
                                    self.crop = [
                                        x,
                                        y,
                                        ((max.x / sx).ceil() as u32)
                                            .min(self.dim.0)
                                            .saturating_sub(x),
                                        ((max.y / sy).ceil() as u32)
                                            .min(self.dim.1)
                                            .saturating_sub(y),
                                    ];
                                }
                            }
                            let [x, y, w, h] = self.crop;
                            ui.painter().rect_stroke(
                                Rect::from_min_size(
                                    rect.min + vec2(x as f32 * sx, y as f32 * sy),
                                    vec2(w as f32 * sx, h as f32 * sy),
                                ),
                                0.,
                                Stroke::new(2., Color32::LIGHT_BLUE),
                                StrokeKind::Inside,
                            );
                        }
                    });
                });
            } else if !busy {
                ui.vertical_centered(|ui| {
                    ui.add_space(ui.available_height() * 0.23);
                    ui.heading(RichText::new("Digitaliza tu archivo").size(26.).strong());
                    ui.label("Conecta tu Epson o arrastra archivos aquí.");
                    ui.add_space(15.);
                    for (label, area) in [
                        ("Escanear documento", Area::Cama),
                        ("Escanear libro", Area::Libro),
                        ("Separar varias fotos", Area::Varias),
                    ] {
                        if ui.add_sized([235., 38.], Button::new(label)).clicked() {
                            self.lib.request.area = area;
                            self.scan();
                        }
                    }
                    if ui
                        .add_sized([235., 38.], Button::new("Editar o convertir archivos"))
                        .clicked()
                    {
                        self.open();
                    }
                    if ui.link("Probar sin escáner").clicked() {
                        self.sim = true;
                        self.lib.request = Request {
                            area: Area::Varias,
                            dpi: 150,
                            ..Default::default()
                        };
                        self.scan();
                    }
                });
            }
        });
        if self.job.is_some() {
            ctx.request_repaint_after(std::time::Duration::from_millis(80));
        }
    }
}
