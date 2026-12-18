//! Interfaz ESC/I de Epson Scan 2 (ABI x64 6.7.92, como en epson_worker.py).
//! Sólo se carga en el proceso de captura. No se altera el controlador.
use crate::transfer::{Plan, Rows};
use anyhow::{Context, Result, bail, ensure};
use serde_json::json;
use std::{
    ffi::c_void,
    io::{BufWriter, Stdout},
    ptr::null_mut,
    sync::Mutex,
};
use windows_sys::Win32::{
    Storage::FileSystem::*,
    System::{LibraryLoader::*, Registry::*},
};

type Ptr = *mut c_void;
fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain([0]).collect()
}
fn string(raw: &[u16]) -> String {
    String::from_utf16_lossy(raw.split(|&v| v == 0).next().unwrap_or_default())
}
fn device() -> Result<(String, String)> {
    const CLASS: &str = "{6BDD1FC6-810F-11D0-BEC7-08002BE2092F}";
    let path = wide(&format!(r"SYSTEM\CurrentControlSet\Control\Class\{CLASS}"));
    let mut key = null_mut();
    // Los nombres y los datos del registro son cadenas UTF-16 terminadas en cero.
    unsafe {
        ensure!(
            RegOpenKeyExW(HKEY_LOCAL_MACHINE, path.as_ptr(), 0, KEY_READ, &mut key) == 0,
            "No se encontró la clase de dispositivos de imagen"
        );
        let mut sub = [0u16; 256];
        for i in 0..1024 {
            if RegEnumKeyW(key, i, sub.as_mut_ptr(), 256) != 0 {
                break;
            }
            let suffix = string(&sub);
            if suffix.len() != 4 || !suffix.chars().all(|c| c.is_ascii_digit()) {
                continue;
            }
            for prop in ["FriendlyName", "DriverDesc"] {
                let mut buf = [0u16; 512];
                let mut len = 1024;
                if RegGetValueW(
                    key,
                    sub.as_ptr(),
                    wide(prop).as_ptr(),
                    RRF_RT_REG_SZ,
                    null_mut(),
                    buf.as_mut_ptr().cast(),
                    &mut len,
                ) == 0
                {
                    let name = string(&buf);
                    if name
                        .to_uppercase()
                        .replace(' ', "")
                        .contains("PERFECTIONV39II")
                    {
                        RegCloseKey(key);
                        return Ok((format!(r"{CLASS}\{suffix}"), name));
                    }
                }
            }
        }
        RegCloseKey(key);
    }
    bail!("No se encontró Perfection V39 II. Compruebe la instalación de Epson Scan 2.")
}
fn load() -> Result<Ptr> {
    let path = wide(r"C:\Program Files\EPSON\Epson Scan 2\Core\es2command.dll");
    // Verificar la versión antes de utilizar las posiciones de la tabla virtual.
    unsafe {
        let n = GetFileVersionInfoSizeW(path.as_ptr(), null_mut());
        ensure!(
            (1..=8_388_608).contains(&n),
            "Instale Epson Scan 2 x64 en su carpeta predeterminada o seleccione TWAIN."
        );
        let mut buf = vec![0u32; n.div_ceil(4) as usize];
        let mut info = null_mut();
        let mut len = 0;
        ensure!(
            GetFileVersionInfoW(path.as_ptr(), 0, n, buf.as_mut_ptr().cast()) != 0
                && VerQueryValueW(
                    buf.as_ptr().cast(),
                    wide("\\").as_ptr(),
                    &mut info,
                    &mut len
                ) != 0
                && len as usize >= size_of::<VS_FIXEDFILEINFO>()
                && !info.is_null(),
            "Versión de Epson desconocida"
        );
        let v = info.cast::<VS_FIXEDFILEINFO>().read_unaligned();
        ensure!(
            v.dwFileVersionMS == (6 << 16 | 7) && v.dwFileVersionLS >> 16 == 92,
            "Epson directo requiere es2command 6.7.92. Use TWAIN para otras versiones."
        );
        let dll = LoadLibraryExW(
            path.as_ptr(),
            null_mut(),
            LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_SYSTEM32,
        );
        ensure!(!dll.is_null(), "No se pudo cargar Epson Scan 2");
        let f = GetProcAddress(dll, c"ESCreateScanner".as_ptr().cast())
            .context("Falta ESCreateScanner")?;
        let create = std::mem::transmute::<
            unsafe extern "system" fn() -> isize,
            unsafe extern "system" fn(i32, *mut Ptr) -> i32,
        >(f);
        let mut scanner = null_mut();
        ensure!(
            create(0, &mut scanner) == 0 && !scanner.is_null(),
            "Error al iniciar ESC/I"
        );
        Ok(scanner)
    }
}
// Los objetos pertenecen a es2command. Cada sitio de llamada declara la
// firma del método concreto antes de invocarlo.
macro_rules! method {
    ($obj:expr,$index:expr,$ty:ty) => {{
        let table = *($obj as *const *const Ptr);
        std::mem::transmute::<Ptr, $ty>(*table.add($index))
    }};
}
type Slot = unsafe extern "system" fn(Ptr, Ptr, Ptr, Ptr) -> usize;
type Query = unsafe extern "system" fn(Ptr) -> i32;
type SendJson = unsafe extern "system" fn(Ptr, *const u16) -> i32;
struct Scanner {
    ptr: Ptr,
    opened: bool,
}
impl Drop for Scanner {
    fn drop(&mut self) {
        unsafe {
            if self.opened {
                method!(self.ptr, 4, Query)(self.ptr);
            }
            method!(self.ptr, 2, unsafe extern "system" fn(Ptr))(self.ptr);
        }
    }
}
struct Sink {
    plan: Plan,
    rows: Option<Rows<BufWriter<Stdout>>>,
    carry: Vec<u8>,
    stride: usize,
    y: u32,
    error: Option<String>,
}
static SINK: Mutex<Option<Sink>> = Mutex::new(None);
fn callback(f: impl FnOnce(&mut Sink) -> Result<()>) -> usize {
    let _ = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        if let Ok(mut guard) = SINK.lock()
            && let Some(sink) = guard.as_mut()
            && sink.error.is_none()
            && let Err(e) = f(sink)
        {
            sink.error = Some(e.to_string());
        }
    }));
    0
}
unsafe extern "system" fn noop(_: Ptr, _: Ptr, _: Ptr, _: Ptr) -> usize {
    0
}
unsafe extern "system" fn begin(_: Ptr, img: Ptr, _: Ptr, _: Ptr) -> usize {
    callback(|s| {
        ensure!(
            !img.is_null() && s.rows.is_none(),
            "Inicio de imagen no válido"
        );
        let (w, h, stride) = unsafe {
            (
                method!(img, 29, Query)(img),
                method!(img, 30, Query)(img),
                method!(img, 34, Query)(img),
            )
        };
        ensure!(
            (1..=1048576).contains(&stride)
                && w > 0
                && h > 0
                && i64::from(stride) >= i64::from(w) * i64::from(s.plan.channels),
            "Dimensiones ESC/I inválidas"
        );
        s.stride = stride as usize;
        s.rows = Some(Rows::new(
            BufWriter::new(std::io::stdout()),
            s.plan,
            w as u32,
            h as u32,
        )?);
        Ok(())
    })
}
unsafe extern "system" fn data(_: Ptr, _: Ptr, buf: Ptr, _: Ptr) -> usize {
    callback(|s| {
        ensure!(!buf.is_null() && s.stride > 0, "Faltan datos ESC/I");
        // El bloque es prestado sólo durante esta llamada al delegado.
        unsafe {
            let len = method!(buf, 3, unsafe extern "system" fn(Ptr) -> u32)(buf) as usize;
            if len == 0 {
                return Ok(());
            }
            let ptr = method!(buf, 5, unsafe extern "system" fn(Ptr) -> *const u8)(buf);
            ensure!(!ptr.is_null() && len <= 128 << 20, "Bloque ESC/I inválido");
            s.carry
                .extend_from_slice(std::slice::from_raw_parts(ptr, len));
        }
        let n = s.carry.len() / s.stride;
        if n > 0 {
            s.rows.as_mut().context("Sin cabecera")?.push(
                s.y,
                n as u32,
                s.stride as u32,
                &s.carry,
            )?;
            s.y += n as u32;
            s.carry.drain(..n * s.stride);
        }
        Ok(())
    })
}
unsafe extern "system" fn aborted(_: Ptr, _: Ptr, _: Ptr, _: Ptr) -> usize {
    callback(|_| bail!("El equipo interrumpió la imagen"))
}
unsafe extern "system" fn failed(_: Ptr, _: Ptr, code: Ptr, _: Ptr) -> usize {
    if code.is_null() {
        0
    } else {
        callback(|_| bail!("Error de comunicación Epson {}", code as usize))
    }
}
unsafe extern "system" fn attach(this: Ptr, _: Ptr, img: Ptr, _: Ptr) -> usize {
    if !img.is_null() && !this.is_null() {
        unsafe {
            let delegate = *this.cast::<Ptr>().add(1);
            method!(img, 26, unsafe extern "system" fn(Ptr, i32))(img, 1);
            method!(img, 3, unsafe extern "system" fn(Ptr, Ptr) -> i32)(img, delegate);
        }
    }
    0
}
pub fn worker(request: &str) -> Result<()> {
    let (req, deep): (crate::scan::Request, bool) = serde_json::from_str(request)?;
    ensure!(!deep, "Use TWAIN para 16 bits");
    let plan = Plan::new(req, false)?;
    let (id, name) = device()?;
    let image_table: [Slot; 4] = [begin, noop, aborted, data];
    let mut image_delegate = [image_table.as_ptr() as Ptr, null_mut()];
    let mut table = [noop as Slot; 30];
    table[2] = attach;
    table[6..=8].fill(failed);
    let mut delegate = [table.as_ptr() as Ptr, image_delegate.as_mut_ptr().cast()];
    let ptr = load()?;
    let mut scanner = Scanner { ptr, opened: false };
    let conn = json!({"ConnectionSetting":[{"ConnectType":{"int":0},"InternalName":{"string":id},"DeviceName":{"string":name}}]});
    unsafe {
        ensure!(
            method!(ptr, 1, SendJson)(ptr, wide(&conn.to_string()).as_ptr()) == 0,
            "Conexión Epson rechazada"
        );
        let code = method!(ptr, 3, Query)(ptr);
        ensure!(code == 0, "Epson no disponible ({code})");
    }
    scanner.opened = true;
    let [x, y, w, h] = plan.area.map(|v| v as f64 / 25.4);
    let px = 1. / plan.dpi as f64;
    let area = json!({"x":x,"y":y,"w":w.min(8.5-x-px),"h":h.min(11.7-y-px)});
    let table: Vec<i32> = (0..256).collect();
    let settings = [
        ("functionalUnitType", "int", json!(1)),
        (
            "colorFormat",
            "int",
            json!(if plan.channels == 3 { 0x0708 } else { 0x0808 }),
        ),
        ("xResolution", "int", json!(plan.dpi)),
        ("yResolution", "int", json!(plan.dpi)),
        ("gammaMode", "int", json!(4)),
        ("scanningMode", "int", json!(0)),
        ("gammaTableRed", "array", json!(table)),
        ("gammaTableGreen", "array", json!(table)),
        ("gammaTableBlue", "array", json!(table)),
        ("gammaTableMono", "array", json!(table)),
        (
            "colorMatrix",
            "array_f",
            json!([
                1.0899, 0.0242, -0.1141, 0.0337, 1.1088, -0.1425, 0.0213, -0.2518, 1.2305
            ]),
        ),
        ("scanArea", "rect_f", area),
    ];
    for (key, kind, value) in settings {
        let packet = wide(&json!({(key):{(kind):value}}).to_string());
        let code = unsafe { method!(ptr, 32, SendJson)(ptr, packet.as_ptr()) };
        if matches!(
            key,
            "xResolution" | "yResolution" | "colorFormat" | "scanArea"
        ) {
            ensure!(code == 0, "Epson rechazó {key} ({code})");
        }
    }
    *SINK.lock().unwrap() = Some(Sink {
        plan,
        rows: None,
        carry: vec![],
        stride: 0,
        y: 0,
        error: None,
    });
    // El delegado y ambas tablas se mantienen vivos hasta cerrar y destruir el escáner.
    let status = unsafe {
        method!(ptr, 0, unsafe extern "system" fn(Ptr, Ptr))(ptr, delegate.as_mut_ptr().cast());
        method!(ptr, 8, Query)(ptr)
    };
    drop(scanner);
    let sink = SINK
        .lock()
        .map_err(|_| anyhow::anyhow!("Error de recepción"))?
        .take()
        .context("No hay imagen")?;
    if let Some(error) = sink.error {
        bail!("{error}")
    }
    ensure!(
        status == 0 && sink.rows.is_some_and(|r| r.done()),
        "Escaneo incompleto ({status})"
    );
    Ok(())
}
