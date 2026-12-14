"""Proceso auxiliar «Epson directo»: escanea el V39 II con la biblioteca de Epson (es2command.dll, protocolo
ESC/I) sin pasar por TWAIN.

Ventaja: el controlador TWAIN no acepta más de ~31 200 px de ancho (6,5" a 4800 ppp) y obliga a escanear la
cama en 2 franjas. Ese tope lo impone la biblioteca con el valor que declara el firmware; el escáner sí escanea
el ancho completo (40 800 px a 4800 ppp, comprobado). Aquí se eleva ese tope SÓLO en la memoria de este
proceso (no se modifica ningún archivo ni el controlador) y se escanea la cama entera en UNA pasada.

    python -m scanstudio.epson_worker caps
    python -m scanstudio.epson_worker scan --dpi 4800 --color color --area x,y,w,h(mm) --out salida.npy
Escribe líneas JSON en stdout, con los mismos eventos que twain_worker («begin», «rows», «partial», «done»…).
"""
from __future__ import annotations

import argparse
import ctypes as ct
import json
import os
import struct
import sys
import threading
import time

CORE = r"C:\Program Files\EPSON\Epson Scan 2\Core"
DLL = os.path.join(CORE, "es2command.dll")
STI_CLASS = r"SYSTEM\CurrentControlSet\Control\Class\{6BDD1FC6-810F-11D0-BEC7-08002BE2092F}"
MODEL = "Perfection V39II"
FIRMWARE_MAX_W = 31200        # ancho máximo (px) que declara el firmware del V39 II
FULL_MAX_W = 40800            # 8,5" a 4800 ppp: lo que el escáner realmente escanea
ESC_I = 0                     # ESCreateScanner: kESCommandTypeESCI (el V39 II usa ESC/I clásico)
RGB24, MONO8 = 0x0708, 0x0808

# vtable de CESScannerThread en Windows (es2command 6.7.92, obtenida de la propia DLL)
V_SETDELEGATE, V_SETCONN, V_DESTROY, V_OPEN, V_CLOSE, V_ISOPEN, V_SCAN, V_CANCEL = 0, 1, 2, 3, 4, 5, 8, 10
V_GETALLKEYS, V_GETVALUE, V_SETJSON, V_GETAVAIL = 28, 30, 32, 35
# IESScannedImage / IESBuffer
I_SETDELEGATE, I_SETSTORAGE, I_WIDTH, I_HEIGHT, I_BYTESPERROW = 3, 26, 29, 30, 34
B_LENGTH, B_PTR = 3, 5
STORAGE_NONE = 1
ERRORS = {1: "parámetro no válido", 104: "área demasiado grande", 200: "error enviando datos al escáner",
          201: "error recibiendo datos del escáner", 202: "respuesta no válida del escáner",
          203: "no se pudo abrir el escáner", 301: "el escáner está ocupado (¿otro programa lo usa?)",
          302: "error fatal del escáner", 303: "tapa abierta", 304: "lámpara/sensor con error"}


# sin datos del escáner: a 4800 ppp la primera línea llega en < 1 min y luego una cada ~30 ms
STALL_FIRST_S = float(os.environ.get("SCANSTUDIO_STALL_FIRST_S", 180))
STALL_S = float(os.environ.get("SCANSTUDIO_STALL_S", 120))
STALL_MSG = "el escáner dejó de responder (sin datos durante {s} s)"


def emit(**kw):
    line = (json.dumps(kw, ensure_ascii=False) + "\n").encode("utf-8")  # siempre UTF-8
    if sys.stdout is not None and hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write(line)
        sys.stdout.buffer.flush()
    else:
        os.write(1, line)


def available() -> bool:
    return os.name == "nt" and os.path.exists(DLL)


def find_device():
    """(InternalName, nombre) del V39 II: el InternalName es el DeviceID de WIA («{6BDD…}\\0008»)."""
    try:
        import pythoncom
        import win32com.client
        pythoncom.CoInitialize()
        for info in win32com.client.Dispatch("WIA.DeviceManager").DeviceInfos:
            name = str(info.Properties("Name").Value)
            if MODEL.replace(" ", "").lower() in name.replace(" ", "").lower():
                return str(info.DeviceID), name
    except Exception:  # noqa: BLE001
        pass
    return _find_device_registry()


def _find_device_registry():
    import winreg
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, STI_CLASS) as cls:
        i = 0
        while True:
            try:
                sub = winreg.EnumKey(cls, i)
            except OSError:
                break
            i += 1
            try:
                with winreg.OpenKey(cls, sub) as k:
                    name = ""
                    for v in ("FriendlyName", "DriverDesc"):
                        try:
                            name = winreg.QueryValueEx(k, v)[0]
                            break
                        except OSError:
                            pass
                    if MODEL.replace(" ", "").lower() in name.replace(" ", "").lower():
                        return "{6BDD1FC6-810F-11D0-BEC7-08002BE2092F}\\" + sub, name
            except OSError:
                pass
    raise RuntimeError("no se encontró el Epson Perfection V39 II en el registro de Windows (¿driver instalado?)")


# ------------------------------------------------------------------ envoltorio mínimo de es2command
_DTOR = ct.CFUNCTYPE(ct.c_void_p, ct.c_void_p, ct.c_uint)
_SETS = ct.CFUNCTYPE(ct.c_bool, ct.c_void_p, ct.c_wchar_p)
_GETS = ct.CFUNCTYPE(ct.c_void_p, ct.c_void_p)
SLOT = ct.CFUNCTYPE(ct.c_void_p, ct.c_void_p, ct.c_void_p, ct.c_void_p, ct.c_void_p)


def vcall(obj, i, res, argtypes, *args):
    vt = ct.cast(obj, ct.POINTER(ct.POINTER(ct.c_void_p))).contents
    return ct.CFUNCTYPE(res, ct.c_void_p, *argtypes)(vt[i])(obj, *args)


class _ResultString:
    """Implementación de IESResultString (la biblioteca devuelve los textos JSON a través de él)."""

    def __init__(self):
        self.value = ""
        self._buf = ct.create_unicode_buffer(1)
        self._f = [_DTOR(lambda t, f: None), _SETS(self._set), _GETS(self._get)]
        self._vt = (ct.c_void_p * 3)(*[ct.cast(f, ct.c_void_p) for f in self._f])
        self._obj = (ct.c_void_p * 2)(ct.addressof(self._vt), 0)

    def _set(self, this, s):
        self.value = s or ""
        return True

    def _get(self, this):
        self._buf = ct.create_unicode_buffer(self.value)
        return ct.addressof(self._buf)

    @property
    def ptr(self):
        return ct.addressof(self._obj)


class ES2:
    def __init__(self):
        os.add_dll_directory(CORE)
        self.dll = ct.CDLL(DLL)
        self.p = ct.c_void_p()
        e = self.dll.ESCreateScanner(ESC_I, ct.byref(self.p))
        if e or not self.p.value:
            raise RuntimeError(f"ESCreateScanner falló ({e})")
        self.opened = False

    def call(self, i, res, argtypes, *args):
        return vcall(self.p.value, i, res, argtypes, *args)

    def open(self):
        sti, name = find_device()
        conn = {"ConnectionSetting": [{"ConnectType": {"int": 0}, "InternalName": {"string": sti},
                                       "DeviceName": {"string": name}}]}
        e = self.call(V_SETCONN, ct.c_int, [ct.c_wchar_p], json.dumps(conn))
        if e:
            raise RuntimeError(f"conexión rechazada ({ERRORS.get(e, e)})")
        e = self.call(V_OPEN, ct.c_int, [])
        if e:
            raise RuntimeError(f"no se pudo abrir el escáner: {ERRORS.get(e, e)}")
        self.opened = True

    def get(self, key):
        r = _ResultString()
        e = self.call(V_GETVALUE, ct.c_int, [ct.c_wchar_p, ct.c_void_p], key, r.ptr)
        if e or not r.value.strip():
            return None
        return next(iter(json.loads(r.value)[key].values()))

    def set(self, key, typ, value):
        return self.call(V_SETJSON, ct.c_int, [ct.c_wchar_p], json.dumps({key: {typ: value}}))

    def close(self):
        try:
            if self.opened:
                self.call(V_CLOSE, ct.c_int, [])
        finally:
            self.call(V_DESTROY, None, [])


# ------------------------------------------------------------------ tope de ancho (sólo en memoria)
class _MBI(ct.Structure):
    _fields_ = [("BaseAddress", ct.c_void_p), ("AllocationBase", ct.c_void_p), ("AllocationProtect", ct.c_ulong),
                ("PartitionId", ct.c_ushort), ("RegionSize", ct.c_size_t), ("State", ct.c_ulong),
                ("Protect", ct.c_ulong), ("Type", ct.c_ulong)]


def _safe_read(addr, n):
    """Lee memoria de ESTE proceso sin riesgo: si otra hebra la libera a la vez, devuelve lo que pudo leer
    (ct.string_at provocaba una violación de acceso que cerraba el proceso)."""
    k = ct.windll.kernel32
    k.ReadProcessMemory.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_void_p, ct.c_size_t,
                                    ct.POINTER(ct.c_size_t)]
    buf = ct.create_string_buffer(n)
    got = ct.c_size_t(0)
    if not k.ReadProcessMemory(ct.c_void_p(-1), ct.c_void_p(addr), buf, n, ct.byref(got)) and not got.value:
        return b""
    return buf.raw[:got.value]


def _safe_write_u32(addr, value):
    k = ct.windll.kernel32
    k.WriteProcessMemory.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_void_p, ct.c_size_t,
                                     ct.POINTER(ct.c_size_t)]
    v = ct.c_uint32(value)
    done = ct.c_size_t(0)
    return bool(k.WriteProcessMemory(ct.c_void_p(-1), ct.c_void_p(addr), ct.byref(v), 4, ct.byref(done)))


def _readable(addr, n):
    m = _MBI()
    if not ct.windll.kernel32.VirtualQuery(ct.c_void_p(addr), ct.byref(m), ct.sizeof(m)):
        return False
    return (m.State == 0x1000 and m.Protect in (0x02, 0x04, 0x20, 0x40)
            and addr + n <= (m.BaseAddress or 0) + m.RegionSize)


def _find_u32(root, target, depth=3, span=0x3000, seen=None):
    """Direcciones de un uint32 == target en los objetos alcanzables desde root (lectura protegida)."""
    seen = set() if seen is None else seen
    if root in seen or not _readable(root, 16):
        return set()
    seen.add(root)
    n = span
    while n > 16 and not _readable(root, n):
        n //= 2
    mem = _safe_read(root, n)
    n = len(mem)
    if n < 16:
        return set()
    hits = {root + o for o in range(0, n - 4, 4) if struct.unpack_from("<I", mem, o)[0] == target}
    if depth:
        for o in range(0, n - 8, 8):
            p = struct.unpack_from("<Q", mem, o)[0]
            if 0x10000 < p < 0x7FFFFFFFFFFF and p % 8 == 0:
                hits |= _find_u32(p, target, depth - 1, span, seen)
    return hits


# ST_ESCI_EXTENDED_IDENTITY (respuesta «FS I» del firmware, empaquetada): MaxWidthPixels en +16 y el nombre del
# producto (16 caracteres ASCII) en +46. El nombre junto al ancho declarado identifica la estructura sin dudas.
_EXTID_MAXW, _EXTID_NAME = 16, 46
_PRODUCT = b"Perfection V39II"


def _private_rw_regions():
    m = _MBI()
    addr = 0x10000
    q = ct.windll.kernel32.VirtualQuery
    while addr < 0x7FFFFFFF0000 and q(ct.c_void_p(addr), ct.byref(m), ct.sizeof(m)):
        base, size = (m.BaseAddress or 0), m.RegionSize
        if m.State == 0x1000 and m.Protect == 0x04 and m.Type == 0x20000 and size <= (512 << 20):
            yield base, size  # comprometida, lectura/escritura, privada (montículo)
        addr = base + size


def raise_width_limit(es: ES2) -> int:
    """Sube MaxWidthPixels (firmware: 31 200) al ancho real de la cama, sólo en la memoria de este proceso.
    Devuelve el ancho máximo resultante (si no reconoce la estructura no toca nada)."""
    patched = 0
    for base, size in _private_rw_regions():
        mem = _safe_read(base, size)
        i = mem.find(_PRODUCT)
        while i != -1:
            s = i - _EXTID_NAME
            if s >= 0 and s + _EXTID_MAXW + 4 <= len(mem) and \
                    struct.unpack_from("<I", mem, s + _EXTID_MAXW)[0] == FIRMWARE_MAX_W:
                patched += _safe_write_u32(base + s + _EXTID_MAXW, FULL_MAX_W)
            i = mem.find(_PRODUCT, i + 1)
    if not patched:  # método anterior: búsqueda desde el objeto del escáner
        hits = _find_u32(es.p.value, FIRMWARE_MAX_W)
        if len(hits) == 1:
            patched = int(_safe_write_u32(hits.pop(), FULL_MAX_W))
    return FULL_MAX_W if patched else FIRMWARE_MAX_W


def open_ready():
    es = ES2()
    try:
        es.open()
        return es, raise_width_limit(es)
    except Exception:
        es.close()
        raise


# ------------------------------------------------------------------ comandos
def cmd_caps(_a):
    es, max_w = open_ready()
    try:
        size = es.get("maxScanSize") or {"x": 8.5, "y": 11.7}
        emit(event="caps", source="Epson directo (ESC/I)", optical_dpi=int(es.get("opticalResolution") or 4800),
             max_w_px=max_w, bed_in=[float(size["x"]), float(size["y"])], depth16=False)
    finally:
        es.close()


class _Sink:
    """Recibe los bloques de datos y los escribe en el .npy (BGR o gris) a medida que llegan."""

    def __init__(self, path, color):
        self.path, self.color = path, color
        self.mm = None
        self.carry = bytearray()
        self.rows = 0
        self.last_pct = -1

    origin = None  # (x, y) en píxeles del área real en la cama (para reanudar exactamente en la línea siguiente)

    def begin(self, w, h, bpr):
        import numpy as np
        self.np = np
        self.w, self.h, self.bpr = w, h, bpr
        self.ch = 3 if self.color else 1
        self.mm = np.lib.format.open_memmap(self.path, mode="w+", dtype=np.uint8, shape=(h, w, self.ch))
        extra = {"x0_px": self.origin[0], "y0_px": self.origin[1]} if self.origin else {}
        emit(event="begin", raw=self.path, w=w, h=h, ch=self.ch, dtype="uint8", **extra)

    def data(self, ptr, n):
        if self.mm is None or not n:
            return
        self.carry += ct.string_at(ptr, n)
        k = min(len(self.carry) // self.bpr, self.h - self.rows)
        if k <= 0:
            return
        np = self.np
        raw = np.frombuffer(bytes(self.carry[:k * self.bpr]), np.uint8).reshape(k, self.bpr)
        del self.carry[:k * self.bpr]
        strip = raw[:, :self.w * self.ch].reshape(k, self.w, self.ch)
        self.mm[self.rows:self.rows + k] = strip[:, :, ::-1] if self.ch == 3 else strip  # RGB -> BGR
        self.rows += k
        pct = int(100 * self.rows / self.h)
        if pct != self.last_pct:
            self.last_pct = pct
            self.mm.flush()
            emit(event="rows", rows=self.rows, pct=pct, msg=f"Escaneando… {pct} %")

    def close(self):
        if self.mm is not None:
            self.mm.flush()
            self.mm = None


def cmd_scan(a):
    t0 = time.perf_counter()
    color = a.color == "color"
    if os.path.exists(a.out):
        os.remove(a.out)
    emit(event="progress", msg="Abriendo el escáner (Epson directo)…")
    es, max_w = open_ready()
    sink = _Sink(a.out, color)
    st = {"err": None, "warm": False}

    def img_begin(this, img, _a, _b):
        sink.begin(vcall(img, I_WIDTH, ct.c_int, []), vcall(img, I_HEIGHT, ct.c_int, []),
                   vcall(img, I_BYTESPERROW, ct.c_int, []))
        return 0

    def img_abort(this, img, _a, _b):
        st["err"] = st["err"] or "la imagen se interrumpió"
        return 0

    def img_data(this, img, buf, _b):
        try:
            sink.data(vcall(buf, B_PTR, ct.c_void_p, []), vcall(buf, B_LENGTH, ct.c_uint32, []))
        except Exception as e:  # noqa: BLE001  (no dejar escapar excepciones a la DLL)
            st["err"] = f"error guardando datos: {e}"
        return 0

    img_fn = [SLOT(img_begin), SLOT(lambda *x: 0), SLOT(img_abort), SLOT(img_data)]
    img_vt = (ct.c_void_p * 4)(*[ct.cast(f, ct.c_void_p) for f in img_fn])
    img_dg = (ct.c_void_p * 2)(ct.addressof(img_vt), 0)

    def scanner_slot(i):
        def f(this, scanner, b, _c):
            if i == 2 and b:  # ScannerWillScanToScannedImage: datos directos, sin archivo temporal de Epson
                vcall(b, I_SETSTORAGE, None, [ct.c_int], STORAGE_NONE)
                vcall(b, I_SETDELEGATE, ct.c_int, [ct.c_void_p], ct.addressof(img_dg))
            elif i in (6, 7, 8) and b:  # completado con error / interrumpido / error de comunicación
                st["err"] = st["err"] or ERRORS.get(int(b), f"error {int(b)}")
            elif i == 9:
                emit(event="progress", msg="Calentando la lámpara…")
            elif i == 10:
                emit(event="progress", msg=f"Escaneando a {a.dpi} ppp…")
            return 0
        return f

    sc_fn = [SLOT(scanner_slot(i)) for i in range(30)]
    sc_vt = (ct.c_void_p * 30)(*[ct.cast(f, ct.c_void_p) for f in sc_fn])
    sc_dg = (ct.c_void_p * 2)(ct.addressof(sc_vt), 0)
    try:
        from .epson_color import COLOR_MATRIX, GAMMA_MODE_18, LINEAR_TABLE
        bed = es.get("maxScanSize") or {"x": 8.5, "y": 11.7}
        bw, bh = float(bed["x"]), float(bed["y"])
        x, y, w, h = (float(v) / 25.4 for v in a.area.split(",")) if a.area else (0.0, 0.0, bw, bh)
        x, y = min(max(0.0, x), bw - 0.05), min(max(0.0, y), bh - 0.05)
        # dentro de la cama (216 mm de la interfaz = 8,5"), con 1 píxel de margen: al pasar a píxeles el redondeo
        # podía salirse 1 línea del final de la cama y el escáner rechazaba el área («parámetro no válido»)
        px = 1.0 / max(1, a.dpi)
        w, h = min(w, bw - x - px), min(h, bh - y - px)
        settings = [("functionalUnitType", "int", 1), ("colorFormat", "int", RGB24 if color else MONO8),
                    ("xResolution", "int", a.dpi), ("yResolution", "int", a.dpi),
                    ("gammaMode", "int", GAMMA_MODE_18), ("scanningMode", "int", 0),
                    ("gammaTableRed", "array", LINEAR_TABLE), ("gammaTableGreen", "array", LINEAR_TABLE),
                    ("gammaTableBlue", "array", LINEAR_TABLE), ("gammaTableMono", "array", LINEAR_TABLE),
                    ("colorMatrix", "array_f", COLOR_MATRIX),
                    ("scanArea", "rect_f", {"x": x, "y": y, "w": w, "h": h})]
        # (digitalICE —eliminación de polvo por infrarrojo— figura en la biblioteca de Epson, pero el V39 II no
        #  tiene lámpara infrarroja: con digitalICE=1/2 el escáner rechaza el escaneo. Probado el 2026-12-04.)
        for key, typ, val in settings:
            e = es.set(key, typ, val)
            if e and key in ("colorFormat", "xResolution", "yResolution", "scanArea"):
                raise RuntimeError(f"el escáner no acepta {key}={val if key != 'scanArea' else 'área'} "
                                   f"({ERRORS.get(e, e)})")
        px = es.get("scanSizeInPixel") or {}
        rect = es.get("scanAreaInPixel") or {}
        if "y" in rect:
            sink.origin = (int(rect.get("x", 0)), int(rect["y"]))
        if int(px.get("x", 0)) > max_w:
            raise RuntimeError(f"área demasiado ancha para una pasada ({px.get('x')} px > {max_w})")
        es.call(V_SETDELEGATE, None, [ct.c_void_p], ct.addressof(sc_dg))
        emit(event="progress", msg=f"Escaneando a {a.dpi} ppp (una pasada, {px.get('x')} × {px.get('y')} px)…")
        stop_file = a.out + ".cancel"
        done = threading.Event()

        def watch_cancel():  # la app pide cancelar creando <salida>.cancel: se avisa al escáner (no se mata)
            # además vigila que lleguen datos: si el escáner se queda colgado, la biblioteca de Epson esperaba
            # hasta 26 min antes de fallar (parecía que la app se había congelado)
            t_last, rows_last = time.monotonic(), 0
            while not done.wait(0.3):
                if os.path.exists(stop_file):
                    st["cancel"] = True
                    emit(event="progress", msg="Cancelando: el escáner termina la línea y vuelve al inicio…")
                    es.call(V_CANCEL, ct.c_int, [])
                    return
                now = time.monotonic()
                if sink.rows != rows_last:
                    t_last, rows_last = now, sink.rows
                    continue
                # antes de la 1.ª línea el carro recorre el margen superior del área (a la velocidad de escaneo)
                limit = STALL_FIRST_S + y * min(a.dpi, 4800) * 0.03 if rows_last == 0 else STALL_S
                if now - t_last > limit:
                    st["stalled"] = int(limit)
                    emit(event="progress", msg="El escáner no responde; deteniendo…")
                    threading.Thread(target=lambda: es.call(V_CANCEL, ct.c_int, []), daemon=True).start()
                    if done.wait(60):  # la cancelación ordenada funcionó
                        return
                    # la biblioteca sigue bloqueada esperando al USB: se termina este proceso auxiliar
                    try:
                        sink.mm.flush()
                    except Exception:  # noqa: BLE001
                        pass
                    if sink.rows:
                        emit(event="partial", raw=a.out)
                    emit(event="error", msg=STALL_MSG.format(s=int(limit)))
                    os._exit(1)
        threading.Thread(target=watch_cancel, daemon=True).start()
        e = es.call(V_SCAN, ct.c_int, [])
        done.set()
        if st.get("cancel"):
            st["err"] = "cancelado por el usuario"
        elif st.get("stalled"):
            st["err"] = STALL_MSG.format(s=st["stalled"])
        elif e and not st["err"]:
            st["err"] = ERRORS.get(e, f"error {e}")
    finally:
        sink.close()
        es.close()
        try:
            os.remove(a.out + ".cancel")
        except OSError:
            pass
    if st["err"] or sink.rows == 0:
        if sink.rows:
            emit(event="partial", raw=a.out)
        raise RuntimeError(f"el escaneo falló: {st['err'] or 'no llegaron datos'}")
    emit(event="done", raw=a.out, rows=sink.rows, seconds=round(time.perf_counter() - t0, 2),
         warning="" if sink.rows == sink.h else f"llegaron {sink.rows} de {sink.h} líneas")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=["caps", "scan"])
    p.add_argument("--dpi", type=int, default=300)
    p.add_argument("--color", default="color")
    p.add_argument("--area", default="")
    p.add_argument("--out", default="")
    p.add_argument("--source", default="")   # compatibilidad con los argumentos de twain_worker
    p.add_argument("--depth", type=int, default=8)
    a = p.parse_args()
    try:
        {"caps": cmd_caps, "scan": cmd_scan}[a.cmd](a)
    except Exception as e:  # noqa: BLE001
        emit(event="error", msg=str(e) or e.__class__.__name__)
        sys.exit(1)


if __name__ == "__main__":
    main()
