//! TWAIN 2.x x64. Sólo el proceso auxiliar carga la DSM del sistema.
//! ABI de twain.h (TWAIN Working Group), alineación de dos bytes en Windows.
use crate::{
    scan::{Mode, Request},
    transfer::{Plan, Rows, recover},
};
use anyhow::{Context, Result, bail, ensure};
use std::{
    ffi::c_void,
    io::{Read, Seek},
    process::Command,
    ptr::null_mut,
    time::{Duration, Instant},
};
use windows_sys::Win32::{
    Foundation::{GlobalFree, HWND},
    System::{LibraryLoader::*, Memory::*},
    UI::WindowsAndMessaging::*,
};

pub fn capture(req: Request, deep: bool, direct: bool) -> Result<(image::DynamicImage, bool)> {
    let plan = Plan::new(req, deep)?;
    let mut raw = tempfile::tempfile()?;
    let mut log = tempfile::tempfile()?;
    let mut process = Command::new(std::env::current_exe()?)
        .arg(if direct { "--epson" } else { "--twain" })
        .arg(serde_json::to_string(&(req, deep))?)
        .stdout(raw.try_clone()?)
        .stderr(log.try_clone()?)
        .spawn()?;
    let (mut last, mut since) = (0, Instant::now());
    let success = loop {
        if let Some(exit) = process.try_wait()? {
            break exit.success();
        }
        let size = raw.metadata()?.len();
        if size != last {
            last = size;
            since = Instant::now();
        }
        if since.elapsed()
            > Duration::from_secs(
                180 + if last == 0 {
                    (plan.area[1] * plan.dpi as f32 * 0.03 / 25.4) as u64
                } else {
                    0
                },
            )
        {
            process.kill()?;
            process.wait()?;
            break false;
        }
        std::thread::sleep(Duration::from_millis(100));
    };
    raw.rewind()?;
    log.rewind()?;
    let mut message = String::new();
    let _ = log.take(4096).read_to_string(&mut message);
    let (im, partial) = recover(raw, plan, req.mode == Mode::Binario).with_context(|| {
        if message.trim().is_empty() {
            "El controlador se interrumpió o dejó de responder".to_owned()
        } else {
            message
        }
    })?;
    Ok((im, partial || !success))
}

#[repr(C, packed(2))]
#[derive(Default)]
struct Identity {
    id: u32,
    version: [u16; 4],
    info: [u8; 32],
    info_end: u16,
    major: u16,
    minor: u16,
    groups: u32,
    manufacturer: [u8; 32],
    m_end: u16,
    family: [u8; 32],
    f_end: u16,
    name: [u8; 32],
    n_end: u16,
}
#[repr(C, packed(2))]
struct Capability {
    code: u16,
    kind: u16,
    handle: *mut c_void,
}
#[repr(C, packed(2))]
struct Ui {
    show: u16,
    modal: u16,
    parent: HWND,
}
#[repr(C, packed(2))]
struct Event {
    event: *mut MSG,
    message: u16,
}
#[repr(C, packed(2))]
#[derive(Default)]
struct Info {
    xres: u32,
    yres: u32,
    w: i32,
    h: i32,
    samples: i16,
    bits: [i16; 8],
    total: i16,
    planar: u16,
    kind: i16,
    compression: u16,
}
#[repr(C, packed(2))]
struct Block {
    compression: u16,
    stride: u32,
    cols: u32,
    rows: u32,
    x: u32,
    y: u32,
    written: u32,
    flags: u32,
    length: u32,
    ptr: *mut u8,
}
const _: () = {
    assert!(size_of::<Identity>() == 156);
    assert!(size_of::<Info>() == 42);
    assert!(size_of::<Block>() == 42);
};
type Entry =
    unsafe extern "system" fn(*mut Identity, *mut Identity, u32, u16, u16, *mut c_void) -> u16;

struct Source {
    entry: Entry,
    app: Identity,
    source: Identity,
    parent: HWND,
    state: u8,
}
impl Source {
    // Cada llamada pasa la estructura que corresponde al DAT. El controlador
    // sólo puede usar esos punteros durante la llamada síncrona.
    fn call<T>(&mut self, dat: u16, msg: u16, data: &mut T) -> u16 {
        let dest = if matches!(dat, 3 | 4) {
            null_mut()
        } else {
            &mut self.source
        };
        let group = if dat >= 0x100 { 2 } else { 1 };
        unsafe {
            (self.entry)(
                &mut self.app,
                dest,
                group,
                dat,
                msg,
                std::ptr::from_mut(data).cast(),
            )
        }
    }
    fn require<T>(&mut self, dat: u16, msg: u16, data: &mut T) -> Result<()> {
        let rc = self.call(dat, msg, data);
        ensure!(
            rc == 0,
            "TWAIN rechazó DAT {dat:#x}, MSG {msg:#x} (código {rc})"
        );
        Ok(())
    }
    fn set(&mut self, code: u16, ty: u16, value: u32) -> Result<()> {
        // TW_ONEVALUE: tipo (2 bytes) y valor (4 bytes).
        unsafe {
            let mem = GlobalAlloc(GMEM_MOVEABLE, 6);
            ensure!(!mem.is_null(), "Sin memoria para TWAIN");
            let ptr = GlobalLock(mem).cast::<u8>();
            if ptr.is_null() {
                GlobalFree(mem);
                bail!("No se pudo bloquear el contenedor TWAIN")
            }
            ptr.cast::<u16>().write_unaligned(ty);
            ptr.add(2).cast::<u32>().write_unaligned(value);
            GlobalUnlock(mem);
            let rc = self.call(
                1,
                6,
                &mut Capability {
                    code,
                    kind: 5,
                    handle: mem,
                },
            );
            GlobalFree(mem);
            ensure!(
                matches!(rc, 0 | 2),
                "TWAIN no admite la opción {code:#x} con valor {value}"
            );
        }
        Ok(())
    }
    fn enable(&mut self, plan: Plan) -> Result<()> {
        let mut parent = self.parent;
        self.require(4, 0x301, &mut parent)?;
        self.state = 3;
        let mut dev = Identity::default();
        let mut msg = 4;
        loop {
            ensure!(
                self.call(3, msg, &mut dev) == 0,
                "No se encontró el Epson V39 en TWAIN de 64 bits."
            );
            let name = String::from_utf8_lossy(&dev.name).to_uppercase();
            if name.contains("V39") && !name.contains("VUESCAN") {
                break;
            }
            msg = 5;
        }
        self.require(3, 0x401, &mut dev)?;
        self.source = dev;
        self.state = 4;
        self.set(0x102, 4, 0)?;
        self.set(0x101, 4, if plan.channels == 3 { 2 } else { 1 })?;
        if plan.bits == 16 {
            self.set(0x112b, 4, plan.channels * 16)
                .context("No se aceptaron 16 bits por canal")?;
        }
        for (cap, ty) in [
            (0x1150, 6),
            (0x1156, 4),
            (0x112d, 6),
            (0x1151, 6),
            (0x1152, 6),
            (0x1159, 6),
            (0x1122, 4),
            (0x100b, 6),
        ] {
            let _ = self.set(cap, ty, 0);
        }
        self.set(0x1118, 7, plan.dpi)?;
        self.set(0x1119, 7, plan.dpi)?;
        self.set(0x103, 4, 2)?;
        let [x, y, w, h] = plan.area;
        let fix = |mm: f32| ((mm / 25.4 * 65536.).round() as u32).rotate_left(16);
        self.require(
            0x102,
            6,
            &mut [fix(x), fix(y), fix(x + w), fix(y + h), 1, 1, 1],
        )?;
        let mut ui = Ui {
            show: 0,
            modal: 0,
            parent: self.parent,
        };
        self.require(9, 0x502, &mut ui)?;
        self.state = 5;
        loop {
            let mut msg = MSG::default();
            // La ventana se creó en este mismo hilo del proceso de captura.
            ensure!(
                unsafe { GetMessageW(&mut msg, null_mut(), 0, 0) } > 0,
                "Se cerró TWAIN"
            );
            let mut event = Event {
                event: &mut msg,
                message: 0,
            };
            let rc = self.call(2, 0x601, &mut event);
            match event.message {
                0x101 => {
                    self.state = 6;
                    return Ok(());
                }
                0x102 | 0x103 => bail!("Captura cancelada"),
                _ => (),
            }
            if rc != 4 {
                unsafe {
                    TranslateMessage(&msg);
                    DispatchMessageW(&msg);
                }
            }
        }
    }
    fn receive(&mut self, plan: Plan) -> Result<()> {
        let mut info = Info::default();
        self.require(0x101, 1, &mut info)?;
        ensure!(
            info.xres == plan.dpi && info.yres == plan.dpi,
            "El controlador cambió la resolución"
        );
        ensure!(
            info.planar == 0
                && info.compression == 0
                && info.samples as u32 == plan.channels
                && info.total as u32 == plan.channels * plan.bits
                && info.bits[..plan.channels as usize]
                    .iter()
                    .all(|&n| n as u32 == plan.bits)
                && info.kind == if plan.channels == 3 { 2 } else { 1 },
            "Formato TWAIN distinto al solicitado. Verifique la profundidad."
        );
        let (w, h) = (u32::try_from(info.w)?, u32::try_from(info.h)?);
        let mut sink = Rows::new(
            std::io::BufWriter::new(std::io::stdout().lock()),
            plan,
            w,
            h,
        )?;
        let mut setup = [0u32; 3];
        self.require(6, 1, &mut setup)?;
        let [min, max, pref] = setup;
        let mut len = pref.max(min).max(1 << 20);
        if max != 0 {
            len = len.min(max);
        }
        ensure!(
            len >= min && len <= 128 << 20,
            "Tamaño de bloque TWAIN inválido"
        );
        let mut buf = vec![0u8; len as usize];
        loop {
            let mut block = Block {
                compression: 0,
                stride: 0,
                cols: 0,
                rows: 0,
                x: 0,
                y: 0,
                written: 0,
                flags: 9,
                length: len,
                ptr: buf.as_mut_ptr(),
            };
            let rc = self.call(0x103, 1, &mut block);
            ensure!(
                matches!(rc, 0 | 6),
                "Transferencia TWAIN interrumpida ({rc})"
            );
            self.state = 7;
            if block.rows != 0 {
                ensure!(
                    block.compression == 0
                        && block.cols == w
                        && block.x == 0
                        && block.written <= len,
                    "Bloque TWAIN incompatible"
                );
                sink.push(
                    block.y,
                    block.rows,
                    block.stride,
                    &buf[..block.written as usize],
                )?;
            } else {
                ensure!(rc == 6, "TWAIN no entregó filas");
            }
            if rc == 6 {
                ensure!(sink.done(), "Imagen incompleta");
                return Ok(());
            }
        }
    }
}
impl Drop for Source {
    fn drop(&mut self) {
        let mut pending = [0u16; 3];
        if self.state == 7 && self.call(5, 0x701, &mut pending) == 0 && pending[0] == 0 {
            self.state = 5
        }
        if self.state >= 6 {
            self.call(5, 7, &mut pending);
        }
        if self.state >= 5 {
            self.call(
                9,
                0x501,
                &mut Ui {
                    show: 0,
                    modal: 0,
                    parent: self.parent,
                },
            );
        }
        if self.state >= 4 {
            let mut dev = std::mem::take(&mut self.source);
            self.call(3, 0x402, &mut dev);
        }
        if self.state >= 3 {
            let mut parent = self.parent;
            self.call(4, 0x302, &mut parent);
        }
        unsafe {
            DestroyWindow(self.parent);
        }
    }
}
pub fn worker(json: &str) -> Result<()> {
    let (req, deep) = serde_json::from_str(json)?;
    let plan = Plan::new(req, deep)?;
    // La biblioteca del sistema se descarga al terminar este proceso dedicado.
    let (entry, parent) = unsafe {
        let module = LoadLibraryExW(
            windows_sys::w!("TWAINDSM.dll"),
            null_mut(),
            LOAD_LIBRARY_SEARCH_SYSTEM32,
        );
        ensure!(
            !module.is_null(),
            "Instale TWAIN DSM x64 y el controlador de Epson Scan 2."
        );
        let symbol = GetProcAddress(module, c"DSM_Entry".as_ptr().cast())
            .context("DSM_Entry no disponible")?;
        let parent = CreateWindowExW(
            0,
            windows_sys::w!("STATIC"),
            windows_sys::w!("ScanStudio TWAIN"),
            0,
            0,
            0,
            1,
            1,
            null_mut(),
            null_mut(),
            null_mut(),
            null_mut(),
        );
        ensure!(!parent.is_null(), "No se pudo crear la ventana TWAIN");
        (
            std::mem::transmute::<unsafe extern "system" fn() -> isize, Entry>(symbol),
            parent,
        )
    };
    let mut app = Identity {
        version: [2, 0, 13, 1],
        major: 2,
        minor: 4,
        groups: 0x20000003,
        ..Default::default()
    };
    app.name[..10].copy_from_slice(b"ScanStudio");
    app.manufacturer[..10].copy_from_slice(b"ScanStudio");
    app.family[..3].copy_from_slice(b"V39");
    let mut src = Source {
        entry,
        parent,
        app,
        source: Identity::default(),
        state: 2,
    };
    src.enable(plan)?;
    src.receive(plan)
}
