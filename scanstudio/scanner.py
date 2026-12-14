"""Backends de escáner: WIA 2.0 (Epson Perfection V39 II) y un simulador para pruebas sin hardware."""
from __future__ import annotations

import os
import tempfile
import time
from dataclasses import dataclass
from typing import Callable, Optional

import cv2
import numpy as np

from . import v39
from .imgio import imread

ProgressCb = Optional[Callable[[str], None]]


@dataclass
class ScanRequest:
    dpi: int = 300
    color: str = "color"           # color | gray | bw  (bw se escanea en gris y se binariza después)
    depth: int = 8                 # 8 | 16
    area_mm: Optional[tuple] = None  # (x, y, w, h) en mm desde la esquina de origen; None = cama completa
    preview: bool = False


class ScannerError(Exception):
    pass


class ScanCancelled(ScannerError):
    """El usuario canceló (nunca provoca reintentos ni cambios de modo)."""


class DirectUnavailable(ScannerError):
    """El modo «Epson directo» falló antes de recibir datos: se reintenta con TWAIN."""


HUNG_MSG = ("El escáner dejó de responder (no envió datos).\n\n"
            "Apáguelo con su botón (o desconecte el cable USB unos 10 segundos), vuelva a encenderlo y repita el "
            "escaneo. Lo ya escaneado se conserva (en «Por partes», las tomas anteriores siguen en la lista).")


class ScannerBackend:
    name = "?"
    is_simulator = False
    bed_mm = (v39.BED_W_MM, v39.BED_H_MM)

    def scan(self, req: ScanRequest, progress: ProgressCb = None) -> np.ndarray:
        raise NotImplementedError

    def acquire(self, req: ScanRequest, progress: ProgressCb = None) -> np.ndarray:
        """Escaneo con los modos compuestos. «color_fast» = gris a la resolución pedida (detalle, ~3× más
        rápido en el sensor CIS) + color a ¼ de resolución (crominancia), fundidos en YCrCb."""
        if req.color != "color_fast":
            return self.scan(req, progress)
        from .processing import fuse_luma_chroma
        chroma_dpi = int(max(150, min(1200, req.dpi // 4)))

        def sub(n, label):
            return (lambda m: progress(f"Pasada {n}/2 ({label}): {m}")) if progress else None
        g = self.scan(ScanRequest(dpi=req.dpi, color="gray", depth=8, area_mm=req.area_mm),
                      sub(1, f"detalle, gris {req.dpi} ppp"))
        warn = getattr(self, "last_warning", "")
        c = self.scan(ScanRequest(dpi=chroma_dpi, color="color", depth=8, area_mm=req.area_mm),
                      sub(2, f"color {chroma_dpi} ppp"))
        if progress:
            progress("Fusionando detalle y color…")
        out = fuse_luma_chroma(g, c)
        self.last_warning = warn
        if getattr(self, "resume_state", None) is not None:
            self.resume_state = None  # dos pasadas fundidas: no se reanuda una sola de ellas
        return out

    def info(self) -> str:
        return self.name


# ---------------------------------------------------------------- WIA ---------
WIA_FMT_BMP = "{B96B3CAB-0728-11D3-9D7B-0000F81EF32E}"
WIA_FMT_PNG = "{B96B3CAF-0728-11D3-9D7B-0000F81EF32E}"
WIA_FMT_TIFF = "{B96B3CB1-0728-11D3-9D7B-0000F81EF32E}"

P_DEV_BED_W = 3074          # milésimas de pulgada
P_DEV_BED_H = 3075
P_DEPTH = 4104
P_DATATYPE = 4103
P_INTENT = 6146
P_XRES = 6147
P_YRES = 6148
P_XPOS = 6149
P_YPOS = 6150
P_XEXT = 6151
P_YEXT = 6152
P_BRIGHT = 6154
P_CONTRAST = 6155

WIA_ERRORS = {
    0x80210001: "Error general del escáner.",
    0x80210002: "Atasco de papel.",
    0x80210003: "No hay documento en el alimentador.",
    0x80210005: "El escáner está apagado o desconectado. Revise el cable USB.",
    0x80210006: "El escáner está ocupado por otro programa (VueScan, Epson Scan 2, Epson Event Manager…). "
                "Ciérrelo o desconecte y conecte el cable USB.",
    0x80210007: "El escáner se está calentando; intente de nuevo en unos segundos.",
    0x8021000A: "El dispositivo está bloqueado.",
    0x8021000C: "Error de comunicación USB con el escáner.",
    0x80210015: "No se encontró el escáner.",
    0x80210016: "El escáner se desconectó durante la operación.",
    0x80210064: "La tapa del escáner está abierta.",
}


def _hresult(e) -> int:
    code = None
    try:
        if e.excepinfo and e.excepinfo[5]:
            code = e.excepinfo[5]
    except Exception:
        pass
    if code is None:
        code = getattr(e, "hresult", 0)
    return int(code) & 0xFFFFFFFF


def _wia_message(e) -> str:
    code = _hresult(e)
    if code in WIA_ERRORS:
        return WIA_ERRORS[code]
    try:
        desc = e.excepinfo[2]
    except Exception:
        desc = None
    return f"Error WIA 0x{code:08X}: {desc or e}"


def _find_prop(props, pid):
    for p in props:
        if p.PropertyID == pid:
            return p
    return None


def _get(props, pid, default=None):
    p = _find_prop(props, pid)
    if p is None:
        return default
    try:
        return p.Value
    except Exception:
        return default


def _valid_values(p):
    """Devuelve ('range', min, max, step) | ('list', [valores]) | None."""
    try:
        st = p.SubType
        if st == 1:
            return ("range", p.SubTypeMin, p.SubTypeMax, p.SubTypeStep)
        if st in (2, 3):
            vals = p.SubTypeValues
            return ("list", [vals.Item(i) for i in range(1, vals.Count + 1)])
    except Exception:
        pass
    return None


def _set(props, pid, value, nearest=True) -> bool:
    p = _find_prop(props, pid)
    if p is None:
        return False
    if nearest and isinstance(value, (int, float)):
        vv = _valid_values(p)
        if vv and vv[0] == "range":
            _, lo, hi, step = vv
            value = int(min(max(value, lo), hi))
            if step and step > 1:
                value = lo + int(round((value - lo) / step)) * step
        elif vv and vv[0] == "list" and vv[1]:
            value = min(vv[1], key=lambda x: abs(x - value))
    try:
        p.Value = value
        return True
    except Exception:
        return False


class WiaScanner(ScannerBackend):
    def __init__(self, device_id: str, name: str):
        self.device_id = device_id
        self.name = name
        self.last_warning = ""

    @staticmethod
    def list_devices():
        try:
            import win32com.client
            dm = win32com.client.Dispatch("WIA.DeviceManager")
        except Exception as e:  # noqa: BLE001
            from .proc import log
            log(f"WIA no disponible: {e!r}")
            return []
        out = []
        for i in range(1, dm.DeviceInfos.Count + 1):
            di = dm.DeviceInfos.Item(i)
            # 1 = escáner; 65535 = «desconocido»: así lo informa Windows mientras el controlador Epson aún está
            # ocupado o iniciándose (p. ej. justo después de que otro programa lo suelte). 2/3 = cámara/vídeo.
            if di.Type not in (1, 65535):
                continue
            name = _get(di.Properties, 7, None) or "Escáner WIA"  # 7 = Name
            for p in di.Properties:
                if p.Name == "Name":
                    name = p.Value
            out.append((di.DeviceID, name))
        return out

    def _connect(self):
        import win32com.client
        dm = win32com.client.Dispatch("WIA.DeviceManager")
        for i in range(1, dm.DeviceInfos.Count + 1):
            di = dm.DeviceInfos.Item(i)
            if di.DeviceID == self.device_id:
                return di.Connect()
        raise ScannerError("El escáner ya no está disponible. ¿Está conectado y encendido?")

    caps = None  # {"max_dpi": int, "min_dpi": int, "depth16": bool}

    def _com(self, fn, *args):
        """Ejecuta fn en un apartamento COM propio y libera los objetos WIA antes de cerrarlo."""
        import gc
        import pythoncom
        pythoncom.CoInitialize()
        try:
            return fn(*args)
        finally:
            gc.collect()
            pythoncom.CoUninitialize()

    def capabilities(self, progress: ProgressCb = None) -> dict:
        return self._com(self._caps_impl)

    def _caps_impl(self):
        import pywintypes
        try:
            dev = self._connect()
        except pywintypes.com_error as e:
            raise ScannerError(_wia_message(e)) from None
        props = dev.Items.Item(1).Properties
        caps = {"max_dpi": 1200, "min_dpi": 50, "depth16": False}
        vv = _valid_values(_find_prop(props, P_XRES))
        if vv and vv[0] == "range":
            caps["min_dpi"], caps["max_dpi"] = int(vv[1]), int(vv[2])
        elif vv and vv[0] == "list":
            caps["min_dpi"], caps["max_dpi"] = int(min(vv[1])), int(max(vv[1]))
        dv = _valid_values(_find_prop(props, P_DEPTH))
        caps["depth16"] = bool(dv and dv[0] == "list" and (48 in dv[1] or 16 in dv[1]))
        self.caps = caps
        return caps

    def scan(self, req: ScanRequest, progress: ProgressCb = None) -> np.ndarray:
        return self._com(self._scan_impl, req, progress)

    def _scan_impl(self, req: ScanRequest, progress: ProgressCb = None) -> np.ndarray:
        import pywintypes
        tmp = None
        try:
            if progress:
                progress("Conectando con el escáner…")
            try:
                dev = self._connect()
            except pywintypes.com_error as e:
                raise ScannerError(_wia_message(e)) from None
            bw_in = (_get(dev.Properties, P_DEV_BED_W) or v39.BED_W_MM / 25.4 * 1000) / 1000.0
            bh_in = (_get(dev.Properties, P_DEV_BED_H) or v39.BED_H_MM / 25.4 * 1000) / 1000.0
            self.bed_mm = (bw_in * 25.4, bh_in * 25.4)
            item = dev.Items.Item(1)
            props = item.Properties
            dpi = int(req.dpi)
            # El "intent" restablece otras propiedades: se fija primero.
            _set(props, P_INTENT, 1 if req.color == "color" else 2, nearest=False)
            _set(props, P_DATATYPE, 3 if req.color == "color" else 2, nearest=False)
            _set(props, P_XRES, dpi)
            _set(props, P_YRES, dpi)
            real_dpi = int(_get(props, P_XRES, dpi))
            self.last_warning = ""
            if real_dpi != dpi:
                self.last_warning = f"El controlador ajustó la resolución a {real_dpi} ppp."
            want_bits = (48 if req.color == "color" else 16) if req.depth == 16 else (24 if req.color == "color" else 8)
            if not _set(props, P_DEPTH, want_bits, nearest=False) and req.depth == 16:
                self.last_warning += " El controlador WIA no permite 16 bits; se usaron 8 bits."
                _set(props, P_DEPTH, 24 if req.color == "color" else 8, nearest=False)
            _set(props, P_BRIGHT, 0)
            _set(props, P_CONTRAST, 0)

            max_w = int(round(bw_in * real_dpi))
            max_h = int(round(bh_in * real_dpi))
            if req.area_mm:
                x, y, w, h = req.area_mm
                px = max(0, v39.mm_to_px(x, real_dpi))
                py = max(0, v39.mm_to_px(y, real_dpi))
                pw = max(16, v39.mm_to_px(w, real_dpi))
                ph = max(16, v39.mm_to_px(h, real_dpi))
            else:
                px, py, pw, ph = 0, 0, max_w, max_h
            pw = min(pw, max_w - px)
            ph = min(ph, max_h - py)
            # Orden seguro: extensión pequeña -> posición -> extensión final.
            _set(props, P_XEXT, 16)
            _set(props, P_YEXT, 16)
            _set(props, P_XPOS, px)
            _set(props, P_YPOS, py)
            _set(props, P_XEXT, pw)
            _set(props, P_YEXT, ph)

            if progress:
                progress(f"Escaneando a {real_dpi} ppp ({pw}×{ph} px)…")
            img_file = None
            last_err = None
            for fmt in (WIA_FMT_PNG, WIA_FMT_TIFF, WIA_FMT_BMP):
                try:
                    img_file = item.Transfer(fmt)
                    break
                except pywintypes.com_error as e:
                    last_err = e
                    code = _hresult(e)
                    if code in WIA_ERRORS:  # error real del dispositivo, no de formato
                        raise ScannerError(_wia_message(e)) from None
            if img_file is None:
                raise ScannerError(_wia_message(last_err))
            ext = {WIA_FMT_PNG: ".png", WIA_FMT_TIFF: ".tif", WIA_FMT_BMP: ".bmp"}.get(
                str(img_file.FormatID).upper(), ".img")
            fd, tmp = tempfile.mkstemp(suffix=ext, prefix="scanstudio_")
            os.close(fd)
            os.remove(tmp)  # SaveFile falla si el archivo existe
            img_file.SaveFile(tmp)
            img = imread(tmp)
            if req.color != "color" and img.ndim == 3:
                img = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            if req.color == "color" and img.ndim == 2:
                img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
            return img
        except ScannerError:
            raise
        except Exception as e:  # noqa: BLE001
            try:
                import pywintypes as _p
                if isinstance(e, _p.com_error):
                    raise ScannerError(_wia_message(e)) from None
            except ImportError:
                pass
            raise ScannerError(str(e)) from None
        finally:
            if tmp and os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass


# ---------------------------------------------------------------- TWAIN -------
def _twain_call(args, progress=None, timeout=3600, on_event=None, worker="twain"):
    """Ejecuta el proceso auxiliar (twain_worker o epson_worker) y devuelve el último evento JSON."""
    import json
    import sys
    module = "scanstudio.epson_worker" if worker == "epson" else "scanstudio.twain_worker"
    label = "Epson directo" if worker == "epson" else "El controlador TWAIN"
    if getattr(sys, "frozen", False):  # aplicación empaquetada (.exe): se relanza a sí misma
        cmd = [sys.executable, "--epson-worker" if worker == "epson" else "--twain-worker"] + args
        root = os.path.dirname(sys.executable)
    else:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        exe = sys.executable
        if exe.lower().endswith("pythonw.exe") and os.path.exists(exe[:-5] + ".exe"):
            exe = exe[:-5] + ".exe"
        cmd = [exe, "-m", module] + args
    from .proc import Cancelled, TimedOut, run_lines
    state = {"last": None}

    def on_line(line):
        line = line.strip()
        if not line.startswith("{"):
            return  # avisos del controlador por stderr: se descartan (quedan en el registro final)
        try:
            ev = json.loads(line)
        except ValueError:
            return
        if ev.get("event") not in ("rows", "begin", "partial", "debug"):
            state["last"] = ev
        if on_event:
            on_event(ev)
        if ev.get("event") in ("progress", "rows") and progress:
            progress(ev.get("msg", ""))

    soft = None
    if worker == "epson" and "--out" in args:  # cancelación ordenada: el proceso avisa al escáner y termina
        stop_file = args[args.index("--out") + 1] + ".cancel"

        def soft():
            open(stop_file, "w").close()
    try:
        _, tail = run_lines(cmd, on_line, timeout=timeout, cwd=root, soft_cancel=soft)
    except TimedOut:
        raise ScannerError(f"{label} no respondió en {timeout // 60} min y se canceló el escaneo. "
                           "Apague y encienda el escáner (desconecte el USB) antes de reintentar.") from None
    except Cancelled:
        raise ScanCancelled("Escaneo cancelado.") from None
    last = state["last"]
    if last is None or last.get("event") not in ("done", "caps", "sources", "error"):
        from .proc import log
        log(f"{label}: el proceso terminó sin resultado. Últimas líneas:\n" + "\n".join(tail)[-1500:])
        if last is None or last.get("event") != "error":
            raise ScannerError(f"{label} se cerró inesperadamente sin entregar la imagen. "
                               + "\n".join(t for t in tail if not t.startswith("{"))[-300:])
    if last.get("event") == "error":
        msg = last.get("msg", "")
        if "busy" in msg.lower() or "ocupad" in msg.lower():
            msg = WIA_ERRORS[0x80210006]
        raise ScannerError(("Epson directo: " if worker == "epson" else "TWAIN: ") + msg)
    return last


TWAIN_MIN_SIDE_MM = 25.6  # el controlador Epson ignora áreas con un lado < 1" y escanea la cama entera
TWAIN_MAX_SIDE_PX = 30000  # y también las de más de ~32 767 px de ANCHO (≈173 mm a 4800 ppp)
TWAIN_MAX_HEIGHT_PX = 60000  # el alto admite mucho más (34 016 px y 52 913 px comprobados)
TILE_OVERLAP_MM = 2.0
# Modo «Epson directo» (es2command, ESC/I): ancho completo en una pasada. Resoluciones comprobadas en el V39 II.
DIRECT_DPIS = (300, 600, 1200, 2400, 4800)
DIRECT_MAX_W_PX = 40800


def epson_direct_available() -> bool:
    if os.environ.get("SCANSTUDIO_NO_DIRECT"):
        return False
    try:
        from . import epson_worker
        return epson_worker.available()
    except Exception:  # noqa: BLE001
        return False


def twain_tiles(w_mm, h_mm, dpi, max_w_px=TWAIN_MAX_SIDE_PX):
    """Bloques (columnas, filas) en que hay que dividir un área (por el ancho máximo de una pasada)."""
    max_w = max_w_px / dpi * 25.4 + 0.5  # tolerancia: la cama mide 215,9 mm (el resto lo recorta el escáner)
    max_h = TWAIN_MAX_HEIGHT_PX / dpi * 25.4
    ov = TILE_OVERLAP_MM
    nx = 1 if w_mm <= max_w else int(np.ceil((w_mm - ov) / (max_w - ov)))
    ny = 1 if h_mm <= max_h else int(np.ceil((h_mm - ov) / (max_h - ov)))
    return nx, ny


def max_single_pass_dpi(w_mm, h_mm, choices, max_w_px=TWAIN_MAX_SIDE_PX):
    """Mayor resolución de la lista que cabe en un solo bloque."""
    ok = [d for d in choices if w_mm / 25.4 * d <= max_w_px and h_mm / 25.4 * d <= TWAIN_MAX_HEIGHT_PX]
    return max(ok) if ok else None


def _twain_min_area(area_mm, bed_mm, dpi):
    """Amplía el área a ≥ 1" por lado (dentro de la cama) y devuelve (área_ampliada, recorte_en_px | None)."""
    x, y, w, h = area_mm
    bw, bh = bed_mm
    nw, nh = max(w, TWAIN_MIN_SIDE_MM), max(h, TWAIN_MIN_SIDE_MM)
    if (nw, nh) == (w, h):
        return area_mm, None
    nx = min(max(0.0, x), max(0.0, bw - nw))
    ny = min(max(0.0, y), max(0.0, bh - nh))
    crop = (v39.mm_to_px(x - nx, dpi), v39.mm_to_px(y - ny, dpi), v39.mm_to_px(w, dpi), v39.mm_to_px(h, dpi))
    return (nx, ny, nw, nh), crop


def _refine_offset(canvas, img, px, py, ov_px):
    """Corrige el desplazamiento (pocos píxeles) entre bloques usando la franja solapada."""
    try:
        from .imgio import to_gray, to_uint8
        if px > 0:   # bloque a la derecha: comparar franja vertical
            a = canvas[py:py + img.shape[0], px:px + ov_px]
            b = img[:a.shape[0], :ov_px]
        else:        # bloque debajo: franja horizontal
            a = canvas[py:py + ov_px, px:px + img.shape[1]]
            b = img[:ov_px, :a.shape[1]]
        if a.size == 0 or a.shape != b.shape or to_gray(to_uint8(a)).std() < 3:
            return 0, 0
        fa = to_gray(to_uint8(a)).astype(np.float32)
        fb = to_gray(to_uint8(b)).astype(np.float32)
        (dx, dy), resp = cv2.phaseCorrelate(fb, fa)
        if resp < 0.1 or abs(dx) > ov_px / 3 or abs(dy) > ov_px / 3:
            return 0, 0
        return int(round(dx)), int(round(dy))
    except Exception:  # noqa: BLE001
        return 0, 0


def twain_available() -> bool:
    try:
        import importlib.util
        return bool(importlib.util.find_spec("twain")) and os.path.exists(r"C:\Windows\System32\twaindsm.dll")
    except Exception:
        return False


class TwainScanner(ScannerBackend):
    """Epson Scan 2 vía TWAIN sin interfaz: hasta 4800 ppp ópticos (9600 interpolados)."""

    def __init__(self, source="EPSON Perfection V39II"):
        self.source = source
        self.name = f"{source} — alta resolución (TWAIN)"
        self.last_warning = ""
        self.caps = None
        self.direct = None          # modo «Epson directo»: None = sin comprobar, True/False
        self.direct_max_w = DIRECT_MAX_W_PX
        import threading
        # Nunca dos procesos con el escáner a la vez (comprobación de capacidades y escaneo): el controlador
        # de Epson falla con errores engañosos («área demasiado grande», «transferencia cancelada»).
        self._lock = threading.RLock()
        try:
            self._load_resume()  # escaneo pendiente de una sesión anterior
        except Exception:  # noqa: BLE001
            self.resume_state = None

    def _hold(self, progress=None):
        if not self._lock.acquire(blocking=False):
            if progress:
                progress("Esperando a que termine la comprobación del escáner…")
            self._lock.acquire()

    def capabilities(self, progress: ProgressCb = None) -> dict:
        self._hold(progress)
        try:
            from .proc import CANCEL
            CANCEL.clear()  # una cancelación anterior no debe abortar la comprobación del escáner
            return self._capabilities(progress)
        finally:
            self._lock.release()

    def _capabilities(self, progress: ProgressCb = None) -> dict:
        # 1) modo directo primero (rápido): si funciona, escanear no depende de TWAIN
        self._probe_direct(progress)
        if self.direct:
            self.bed_mm = (215.9, 297.18)
            self.caps = {"max_dpi": 9600, "min_dpi": 50, "depth16": False, "optical_dpi": v39.OPTICAL_DPI,
                         "direct": True}
            return self.caps  # (TWAIN sólo se usará como respaldo; no hace falta esperarlo al abrir la app)
        # 2) sin modo directo: TWAIN
        ev = _twain_call(["caps", "--source", self.source], progress, timeout=120)
        bw, bh = ev.get("bed_in", [v39.BED_W_MM / 25.4, v39.BED_H_MM / 25.4])
        self.bed_mm = (bw * 25.4, bh * 25.4)
        # Por encima de la resolución óptica (4800 ppp) el controlador interpola; la interfaz lo indica.
        optical = min(int(ev.get("optical_dpi") or v39.OPTICAL_DPI), v39.OPTICAL_DPI)
        self.caps = {"max_dpi": int(ev["max_dpi"]), "min_dpi": int(ev["min_dpi"]),
                     "depth16": bool(ev.get("depth16")), "optical_dpi": optical, "direct": False}
        return self.caps

    def _probe_direct(self, progress=None):
        """Comprueba el modo «Epson directo» (abre el escáner con es2command y lee su ancho máximo)."""
        if not epson_direct_available():
            self.direct = False
            return
        try:
            ev = _twain_call(["caps"], progress, timeout=90, worker="epson")
            self.direct_max_w = int(ev.get("max_w_px") or TWAIN_MAX_SIDE_PX)
            self.direct = True
            self.name = f"{self.source} — alta resolución (Epson directo)"
        except ScannerError as e:
            from .proc import log
            log(f"Modo Epson directo no disponible: {e}")
            self.direct = False

    MAX_SIDE_PX = TWAIN_MAX_SIDE_PX
    live = None  # escaneo en curso: {"raw", "rows", "h", "w", "ch", "dtype", "label"} (la interfaz lo muestra)

    def uses_direct(self, req: ScanRequest) -> bool:
        """Con el modo directo disponible se usa SIEMPRE (sin límite de área). El controlador de Epson no
        entrega 16 bits por ningún medio, así que no se pierde nada; el resto de resoluciones se reescalan."""
        return bool(self.direct)

    def native_dpi(self, req: ScanRequest) -> int:
        """Resolución a la que escanea el hardware: la nativa igual o superior (máx. 4800 ópticos)."""
        d = min(int(req.dpi), v39.OPTICAL_DPI)
        if self.uses_direct(req):
            return min(x for x in DIRECT_DPIS if x >= d) if d <= DIRECT_DPIS[-1] else DIRECT_DPIS[-1]
        return d

    def max_width_px(self, req: ScanRequest) -> int:
        return self.direct_max_w if self.uses_direct(req) else TWAIN_MAX_SIDE_PX

    def tiles(self, w_mm, h_mm, req: ScanRequest):
        return twain_tiles(w_mm, h_mm, self.native_dpi(req), self.max_width_px(req))

    def scan(self, req: ScanRequest, progress: ProgressCb = None) -> np.ndarray:
        self._hold(progress)
        try:
            return self._scan(req, progress)
        finally:
            self._lock.release()

    def _scan(self, req: ScanRequest, progress: ProgressCb = None) -> np.ndarray:
        from .proc import log
        if self.direct is None:  # aún sin comprobar: se comprueba ahora (no se cae a TWAIN por prisa)
            self._probe_direct(progress)
        if req.area_mm is not None:
            req.area_mm = tuple(float(v) for v in req.area_mm)  # (los recuadros llegan como float32 de NumPy)
        area = req.area_mm or (0.0, 0.0, float(self.bed_mm[0]), float(self.bed_mm[1]))
        if not req.preview and self.resume_state is not None:
            self._clear_resume()  # un escaneo nuevo sustituye al pendiente de reanudar
        self._partial_info = None
        self._partial_file = None
        img, native, note = self._scan_retry(req, area, progress)
        info = self._partial_info
        if info and not req.preview and self.tiles(area[2], area[3], req) == (1, 1):
            # se detuvo a mitad: se guarda EN DISCO lo necesario para reanudar donde quedó (sobrevive a cerrar
            # la app o a un fallo)
            self.resume_state = {"req": req, "area": tuple(area), "native": native, "img": img,
                                 "rows": info["rows"], "total": info["h"], "origin": info.get("origin"),
                                 "file": self._partial_file}
            try:
                self._persist_resume()
                self.last_warning += " Puede reanudarlo donde quedó (botón «Reanudar escaneo interrumpido»)."
            except Exception as e:  # noqa: BLE001
                log(f"No se pudo guardar el estado para reanudar: {e!r}")
                self.last_warning += " Puede reanudarlo mientras no cierre la app (botón «Reanudar»)."
        return self._finish(img, req, native, note, progress)

    # ------------------------------------------------ estado de «reanudar» en disco
    @staticmethod
    def _resume_dir():
        d = os.environ.get("SCANSTUDIO_RESUME_DIR") or os.path.join(
            os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "ScanStudio", "reanudar")
        os.makedirs(d, exist_ok=True)
        return d

    def _persist_resume(self):
        """Guarda la parte escaneada (.npy) y los datos para continuar (estado.json)."""
        import json
        st = self.resume_state
        d = self._resume_dir()
        path = st.get("file")
        if not path or not os.path.exists(path):  # (p. ej. tras volver a detenerse) copiar a un archivo propio
            fd, path = tempfile.mkstemp(suffix=".npy", prefix="parcial_", dir=d)
            os.close(fd)
            img = st["img"]
            mm = np.lib.format.open_memmap(path, mode="w+", dtype=img.dtype, shape=img.shape)
            for i in range(0, img.shape[0], 1024):
                mm[i:i + 1024] = img[i:i + 1024]
            mm.flush()
            del mm
            st["file"] = path
            st["img"] = _squeeze(np.load(path, mmap_mode="r"))
        req = st["req"]
        data = {"req": {"dpi": req.dpi, "color": req.color, "depth": req.depth,
                        "area_mm": list(req.area_mm) if req.area_mm else None},
                "area": list(st["area"]), "native": st["native"], "rows": st["rows"], "total": st["total"],
                "origin": list(st["origin"]) if st.get("origin") else None, "file": path,
                "meta": st.get("meta"), "source": self.source, "time": time.strftime("%Y-%m-%d %H:%M:%S")}
        # valores de NumPy (float32 de los recuadros, int64…) -> tipos de Python; se serializa ANTES de abrir
        # el archivo para no dejar nunca un estado a medias
        text = json.dumps(data, ensure_ascii=False, default=_jsonable)
        tmp = os.path.join(d, "estado.json.tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, os.path.join(d, "estado.json"))

    def _load_resume(self):
        """Recupera un escaneo pendiente de una sesión anterior (y limpia restos que ya no sirven)."""
        import json
        d = self._resume_dir()
        state_file = os.path.join(d, "estado.json")
        keep = None
        try:
            with open(state_file, encoding="utf-8") as fh:
                data = json.load(fh)
            if os.path.exists(data["file"]):
                r = data["req"]
                arr = _squeeze(np.load(data["file"], mmap_mode="r"))
                rows = min(int(data["rows"]), arr.shape[0])
                self.resume_state = {
                    "req": ScanRequest(dpi=int(r["dpi"]), color=r["color"], depth=int(r["depth"]),
                                       area_mm=tuple(r["area_mm"]) if r.get("area_mm") else None),
                    "area": tuple(data["area"]), "native": int(data["native"]), "img": arr[:rows], "rows": rows,
                    "total": int(data["total"]), "origin": tuple(data["origin"]) if data.get("origin") else None,
                    "file": data["file"], "meta": data.get("meta")}
                keep = os.path.normcase(data["file"])
        except (OSError, ValueError, KeyError, TypeError):
            pass
        for n in os.listdir(d):  # restos de escaneos ya reanudados o descartados
            p = os.path.join(d, n)
            if n.endswith(".npy") and os.path.normcase(p) != keep:
                _remove(p)

    def _clear_resume(self):
        st, self.resume_state = self.resume_state, None
        d = self._resume_dir()
        _remove(os.path.join(d, "estado.json"))
        if st and st.get("file"):
            st["img"] = None
            _remove(st["file"])  # si la página aún lo usa (memoria mapeada) se borra al abrir la app

    def set_resume_meta(self, meta: dict):
        """Datos de la interfaz para continuar (modo de recorte, ajustes); se guardan con el escaneo."""
        if self.resume_state is not None:
            self.resume_state["meta"] = meta
            try:
                self._persist_resume()
            except Exception:  # noqa: BLE001
                pass

    def resume_meta(self):
        return (self.resume_state or {}).get("meta")

    def _scan_retry(self, req, area, progress, allow_twain=True):
        """Escaneo a la resolución nativa con reintentos si el modo directo falla ANTES de recibir datos.
        Devuelve (imagen, ppp_nativos_usados, nota). allow_twain=False: nunca se cambia a TWAIN (al reanudar,
        TWAIN no puede continuar en la línea exacta)."""
        from .proc import log
        for attempt in range(3):
            try:
                return self._scan_native(req, area, progress), self.native_dpi(req), ""
            except DirectUnavailable as e:  # p. ej. el escáner aún no estaba libre al abrirlo
                log(f"Epson directo, intento {attempt + 1}/3 falló antes de recibir datos: {e}")
                if "dejó de responder" in str(e):  # colgado: reintentar (o TWAIN) sólo alarga la espera
                    raise ScannerError(HUNG_MSG) from None
                if attempt == 2 and not allow_twain:
                    raise ScannerError(f"No se pudo continuar el escaneo ({e}). Sigue pendiente: compruebe el "
                                       "escáner y pulse «Reanudar» de nuevo.") from None
                if attempt < 2:
                    if progress:
                        progress("El escáner aún no estaba listo; reintentando…")
                    time.sleep(3 + 3 * attempt)
                    continue
                # último recurso: TWAIN sólo para ESTE escaneo (el modo directo sigue activo después)
                if progress:
                    progress("El modo directo no respondió; se usa TWAIN para este escaneo…")
                self.direct = False
                try:
                    native = self.native_dpi(req)
                    img = self._scan_native(req, area, progress)
                finally:
                    self.direct = True
                return img, native, f"El modo Epson directo no respondió ({e}); este escaneo se hizo por TWAIN."

    def _finish(self, img, req, native, note, progress):
        if native != int(req.dpi):
            if progress:
                progress(f"Reescalando de {native} a {req.dpi} ppp…")
            img = resample_scan(img, int(req.dpi) / native)
            if int(req.dpi) > v39.OPTICAL_DPI:
                note += (" " if note else "") + f"Escaneado a {native} ppp ópticos e interpolado a {req.dpi} ppp."
        if note:
            self.last_warning = (self.last_warning + " " if self.last_warning else "") + note
        return img

    resume_state = None
    _partial_info = None
    _partial_file = None
    _last_origin = None

    def can_resume(self) -> bool:
        return self.resume_state is not None

    def resume_info(self) -> str:
        st = self.resume_state
        if not st:
            return ""
        x, y, w, h = st["area"]
        done = st["rows"] / st["native"] * 25.4
        return (f"{st['req'].dpi} ppp, área {w:.0f} × {h:.0f} mm: escaneado {done:.0f} de {h:.0f} mm "
                f"({100 * st['rows'] / max(1, st['total']):.0f} %).")

    def resume(self, progress: ProgressCb = None) -> np.ndarray:
        """Escanea SÓLO lo que faltaba, empezando exactamente en la línea siguiente a la última recibida (no se
        vuelve a escanear nada) y lo une a lo ya escaneado usando la posición real en píxeles que informa el
        escáner para cada pasada. No mueva el original entre la interrupción y la reanudación."""
        st = self.resume_state
        if not st:
            raise ScannerError("No hay ningún escaneo pendiente de reanudar.")
        self._hold(progress)
        try:
            req, native = st["req"], st["native"]
            x, y, w, h = st["area"]
            rows = st["rows"]
            # inicio = línea siguiente a la última recibida (+0,1 px para que el redondeo nunca la repita)
            y2 = y + (rows + 0.1) / native * 25.4
            rem = (x, y2, w, y + h - y2)
            if progress:
                progress(f"Reanudando en la línea {rows} ({rows / native * 25.4:.1f} mm; faltan "
                         f"{rem[3]:.0f} mm, no se repite nada)…")
            from .proc import log
            log(f"Reanudar: {self.resume_info()} -> zona restante {tuple(round(v, 3) for v in rem)} mm")
            self._partial_info = None
            self._last_origin = None
            nreq = ScanRequest(dpi=req.dpi, color=req.color, depth=req.depth, area_mm=rem)
            part2, native2, _ = self._scan_retry(nreq, rem, progress, allow_twain=False)
            origin2 = self._last_origin
            if native2 != native:  # (respaldo TWAIN a otra resolución) igualar a la primera parte
                part2 = resample_scan(part2, native / native2)
                origin2 = None
            info2 = self._partial_info
            warn2 = self.last_warning if info2 else ""
            o1 = st.get("origin")
            if o1 and origin2 and o1[1] is not None and origin2[1] is not None:
                r0 = int(origin2[1]) - int(o1[1])  # filas exactas según el propio escáner
                xoff = int(origin2[0] or 0) - int(o1[0] or 0)
            else:
                r0, xoff = rows, 0
            if progress:
                progress("Uniendo con lo escaneado antes…")
            full, _ = join_resumed(st["img"], part2, r0, dx=xoff)
            note = (f"Reanudado en la línea {rows} sin repetir nada"
                    + (f" (la continuación empezó {r0 - rows:+d} px respecto al corte)." if r0 != rows else "."))
            if info2:  # se volvió a detener: se puede reanudar otra vez
                old = st.get("file")
                st.update(img=full, rows=int(full.shape[0]), file=None)
                try:
                    self._persist_resume()
                    if old:
                        _remove(old)
                except Exception as e:  # noqa: BLE001
                    log(f"No se pudo guardar el estado para reanudar: {e!r}")
                self.last_warning = f"{warn2} Puede volver a reanudarlo."
            else:
                self._clear_resume()
                self.last_warning = ""
            return self._finish(full, req, native, note, progress)
        finally:
            self._lock.release()

    def _scan_native(self, req, area, progress):
        from .proc import log
        native = self.native_dpi(req)
        nreq = ScanRequest(dpi=native, color=req.color, depth=8 if self.uses_direct(req) else req.depth,
                           area_mm=req.area_mm, preview=req.preview)
        log(f"Escaneo: pedido {req.dpi} ppp → hardware {native} ppp, {req.color} {nreq.depth} bits, área "
            f"{tuple(round(v, 1) for v in area)} mm, modo {'Epson directo' if self.uses_direct(req) else 'TWAIN'}, "
            f"bloques {self.tiles(area[2], area[3], req)}")
        return self._scan_area(nreq, area, progress)

    def _scan_area(self, req, area, progress):
        nx, ny = self.tiles(area[2], area[3], req)
        if nx * ny == 1:
            return self._scan_one(req, progress)
        return self._scan_tiled(req, area, nx, ny, progress)

    def _scan_tiled(self, req, area, nx, ny, progress):
        """Área más ancha que el máximo del controlador: franjas verticales con 2 mm de solape, unidas con
        alineación subpíxel. Si una franja falla se conserva lo que ya se había escaneado."""
        x, y, w, h = area
        ov = TILE_OVERLAP_MM
        tw_mm, th_mm = (w + (nx - 1) * ov) / nx, (h + (ny - 1) * ov) / ny
        W, H = v39.mm_to_px(w, req.dpi), v39.mm_to_px(h, req.dpi)
        canvas = None
        warn = []
        for j in range(ny):
            for i in range(nx):
                k = j * nx + i + 1
                tx, ty = x + i * (tw_mm - ov), y + j * (th_mm - ov)
                sub = ScanRequest(dpi=req.dpi, color=req.color, depth=req.depth, area_mm=(tx, ty, tw_mm, th_mm))
                label = f"Franja {k}/{nx * ny}"
                try:
                    img = self._scan_one(sub, (lambda m, lb=label: progress(f"{lb}: {m}")) if progress else None,
                                         label=label)
                except ScannerError as e:
                    if canvas is None or isinstance(e, ScanCancelled):
                        raise
                    warn.append(f"{label} falló ({e}); se conserva lo escaneado hasta entonces.")
                    self.last_warning = " ".join(warn)
                    return canvas
                if self.last_warning:
                    warn.append(f"{label}: {self.last_warning}")
                if canvas is None:
                    canvas = _big_array((H, W) + img.shape[2:], img.dtype)
                    canvas[...] = 255 if img.dtype == np.uint8 else 65535
                px, py = v39.mm_to_px(tx - x, req.dpi), v39.mm_to_px(ty - y, req.dpi)
                dx, dy = _refine_offset(canvas, img, px, py, v39.mm_to_px(ov, req.dpi)) if k > 1 else (0, 0)
                px, py = max(0, px + dx), max(0, py + dy)
                hh, ww = min(img.shape[0], H - py), min(img.shape[1], W - px)
                canvas[py:py + hh, px:px + ww] = img[:hh, :ww]
                del img
        self.last_warning = " ".join(warn)
        return canvas

    def _scan_one(self, req: ScanRequest, progress: ProgressCb = None, label: str = "") -> np.ndarray:
        out = _scan_file(".npy")
        direct = self.uses_direct(req)
        worker = "epson" if direct else "twain"
        args = ["scan", "--source", self.source, "--dpi", str(int(req.dpi)), "--color", req.color,
                "--depth", str(req.depth), "--out", out]
        crop = None
        if req.area_mm:
            # el área mínima de 1" es una limitación del controlador TWAIN; el modo directo no la tiene
            area, crop = (req.area_mm, None) if direct else _twain_min_area(req.area_mm, self.bed_mm, req.dpi)
            args += ["--area", ",".join(f"{v:.3f}" for v in area)]
        if progress:
            progress("Abriendo el escáner (Epson directo)…" if direct else "Iniciando Epson Scan 2 (TWAIN)…")
        h_mm = req.area_mm[3] if req.area_mm else self.bed_mm[1]
        lines = h_mm / 25.4 * min(req.dpi, v39.OPTICAL_DPI)
        live = {"raw": None, "rows": 0, "label": label or ("Una pasada · Epson directo" if direct else "")}
        self.live = live

        def on_event(ev):
            kind = ev.get("event")
            if kind == "begin":
                live.update(raw=ev["raw"], h=ev["h"], w=ev["w"], ch=ev["ch"], dtype=ev["dtype"])
                self._last_origin = (ev.get("x0_px"), ev.get("y0_px"))  # posición real en la cama (px)
            elif kind == "rows":
                live["rows"] = ev.get("rows", 0)
                live["pct"] = ev.get("pct", 0)
        try:
            ev = _twain_call(args, progress, timeout=int(120 + lines * 0.06), on_event=on_event, worker=worker)
            self.last_warning = ev.get("warning", "")
            img = _load_scan(out, live.get("rows") or None)
        except ScannerError as e:
            img = None
            rows = int(live.get("rows") or 0)
            if direct and os.path.exists(out) and rows >= max(16, 0.01 * live.get("h", 0)):
                # se conserva el archivo (no se carga ni se borra): es la base para reanudar, también tras
                # cerrar la app
                try:
                    fd, keep = tempfile.mkstemp(suffix=".npy", prefix="parcial_", dir=self._resume_dir())
                    os.close(fd)
                    os.replace(out, keep)
                    img = _squeeze(np.load(keep, mmap_mode="r"))[:rows]
                    self._partial_file = keep
                except Exception:  # noqa: BLE001
                    img = None
            if img is None:
                img = _recover_partial(out, live)
            if img is None:
                _remove(out)
                if direct and not live.get("raw") and not isinstance(e, ScanCancelled):
                    raise DirectUnavailable(str(e)) from None
                raise
            pct = 100 * img.shape[0] / max(1, live.get("h", img.shape[0]))
            self.last_warning = (f"Escaneo INCOMPLETO: se recuperó el {pct:.0f} % ({img.shape[0]} líneas). "
                                 f"Causa: {e}")
            self._partial_info = {"rows": int(img.shape[0]), "h": int(live.get("h") or img.shape[0]),
                                  "origin": self._last_origin}
        finally:
            self.live = None
        if crop:
            x0, y0, w, h = crop
            img = img[y0:y0 + h, x0:x0 + w]
        if req.color != "color" and img.ndim == 3:
            img = cv2.cvtColor(np.ascontiguousarray(img), cv2.COLOR_BGR2GRAY)
        if req.color == "color" and img.ndim == 2:
            img = cv2.cvtColor(np.ascontiguousarray(img), cv2.COLOR_GRAY2BGR)
        if req.depth == 16 and img.dtype == np.uint8 and not self.last_warning:
            self.last_warning = "El controlador entregó 8 bits por canal."
        return img


# ---------------------------------------------------------------- imágenes en disco
SCAN_DIR = os.path.join(tempfile.gettempdir(), "scanstudio_scans")
RAM_LIMIT = 600 * 1024 * 1024  # por encima, la imagen se queda en disco (np.memmap) en vez de en RAM


def _scan_file(ext):
    os.makedirs(SCAN_DIR, exist_ok=True)
    fd, p = tempfile.mkstemp(suffix=ext, prefix="scan_", dir=SCAN_DIR)
    os.close(fd)
    os.remove(p)
    return p


def _remove(p):
    try:
        os.remove(p)
    except OSError:
        pass


def _big_array(shape, dtype):
    """Array en RAM si es razonable; si no, respaldado por un archivo en disco."""
    n = int(np.prod(shape)) * np.dtype(dtype).itemsize
    if n <= RAM_LIMIT:
        return np.empty(shape, dtype)
    return np.lib.format.open_memmap(_scan_file(".npy"), mode="w+", dtype=dtype, shape=shape)


def _jsonable(o):
    """Convierte valores de NumPy para JSON (float32/int64/arrays)."""
    if isinstance(o, np.generic):
        return o.item()
    if isinstance(o, np.ndarray):
        return o.tolist()
    raise TypeError(f"no serializable: {type(o).__name__}")


def resample_scan(img, s):
    """Reescala por bloques de filas (vale para imágenes de decenas de GB en disco). s > 1 interpola."""
    h, w = img.shape[:2]
    H, W = max(1, int(round(h * s))), max(1, int(round(w * s)))
    ch = img.shape[2] if img.ndim == 3 else 1
    out = _big_array((H, W) + img.shape[2:], img.dtype)
    interp = cv2.INTER_CUBIC if s > 1 else cv2.INTER_AREA
    step = max(32, int((64 << 20) // max(1, W * ch * img.dtype.itemsize)))  # ~64 MB de salida por bloque
    from fractions import Fraction
    q = Fraction(s).limit_denominator(64).denominator  # bloques alineados: s0·s entero -> sin costuras
    pad = 4 * q
    for o0 in range(0, H, step):
        o1 = min(H, o0 + step)
        s0 = max(0, (int(o0 / s) - pad) // q * q)
        s1 = int(np.ceil(o1 / s)) + pad
        s1 = s0 + -(-(s1 - s0) // q) * q
        off = int(round(s0 * s))
        ch_h = max(1, int(round((s1 - s0) * s)))
        chunk = np.ascontiguousarray(img[s0:min(s1, h)])
        if s1 > h:  # último bloque: completar repitiendo el borde (igual que el reescalado de una vez)
            chunk = cv2.copyMakeBorder(chunk, 0, s1 - h, 0, 0, cv2.BORDER_REPLICATE)
        r = cv2.resize(chunk, (W, ch_h), interpolation=interp)
        if r.ndim < out.ndim:
            r = r[..., None]
        a, b = o0 - off, min(o1 - off, r.shape[0])
        out[o0:o0 + (b - a)] = r[a:b]
        if o0 + (b - a) < o1:  # redondeo en el borde inferior: repetir la última fila
            out[o0 + (b - a):o1] = r[b - 1:b]
    return out


def _resume_offset(a, b, max_shift):
    """Desplazamiento (dx, dy) de la franja b respecto a la a (misma zona escaneada dos veces)."""
    from .imgio import to_gray, to_uint8
    h, w = a.shape[:2]
    win = min(w, 4096)
    best, best_std = 0, -1.0
    for c0 in range(0, max(1, w - win + 1), max(1, win // 2)):  # ventana con más textura
        sd = float(to_gray(to_uint8(np.asarray(a[:, c0:c0 + win:4]))).std())
        if sd > best_std:
            best, best_std = c0, sd
    if best_std < 2.0:
        return 0, 0  # zona lisa (papel en blanco): no hay referencia; se usa la posición nominal
    fa = to_gray(to_uint8(np.ascontiguousarray(a[:, best:best + win]))).astype(np.float32)
    fb = to_gray(to_uint8(np.ascontiguousarray(b[:, best:best + win]))).astype(np.float32)
    hann = cv2.createHanningWindow((fa.shape[1], fa.shape[0]), cv2.CV_32F)
    (dx, dy), resp = cv2.phaseCorrelate(fa, fb, hann)
    if resp < 0.05 or abs(dx) > max_shift or abs(dy) > max_shift:
        return 0, 0
    return int(round(dx)), int(round(dy))


def join_resumed(part1, part2, r0, dx=0):
    """Une la continuación (part2, cuya fila 0 es la fila r0 de part1 y su columna 0 la columna dx) a lo ya
    escaneado. Sin solape (r0 == filas de part1) se coloca tal cual; si hay franja común se alinea con
    precisión subpíxel y se funde. Devuelve (imagen, (dx, dy_corrección))."""
    rows1, W = part1.shape[:2]
    h2 = part2.shape[0]
    ov = rows1 - r0
    dy = 0
    if ov >= 16 and h2 >= ov:
        sx, sy = _resume_offset(part1[r0:rows1], part2[:ov], max(4, ov // 3))
        # part2 está desplazada (sx, sy) respecto a part1: su fila 0 equivale a la fila r0 - sy de part1
        dx, dy = dx - sx, -sy
    start = max(0, r0 + dy)
    H = start + h2
    out = _big_array((H, W) + part1.shape[2:], part1.dtype)
    keep = min(start, rows1)
    out[:keep] = part1[:keep]
    if start > rows1:  # hueco (no debería pasar): repetir la última fila recibida
        out[rows1:start] = part1[rows1 - 1:rows1]

    def shifted(rows):  # filas de part2 desplazadas dx columnas (bordes repetidos)
        blk = np.array(part2[rows][:, :W])
        if blk.shape[1] < W:  # (no debería pasar: misma área y resolución) completar con el borde
            blk = np.concatenate([blk] + [blk[:, -1:]] * (W - blk.shape[1]), axis=1)
        if dx:
            blk = np.roll(blk, dx, axis=1)
            if dx > 0:
                blk[:, :dx] = blk[:, dx:dx + 1]
            else:
                blk[:, dx:] = blk[:, dx - 1:dx]
        return blk
    m = min(rows1 - start, h2)  # franja común: fundido lineal (sin escalón visible)
    if m > 0:
        t = np.linspace(0.0, 1.0, m, dtype=np.float32).reshape((m, 1) + (1,) * (part1.ndim - 2))
        a = np.asarray(part1[start:start + m]).astype(np.float32)
        b = shifted(slice(0, m)).astype(np.float32)
        out[start:start + m] = np.clip(a * (1 - t) + b * t + 0.5, 0, np.iinfo(part1.dtype).max).astype(part1.dtype)
    step = 2048
    for k in range(max(0, m), h2, step):
        out[start + k:start + min(h2, k + step)] = shifted(slice(k, min(h2, k + step)))
    return out, (dx, dy)


def _squeeze(a):
    return a[..., 0] if a.ndim == 3 and a.shape[2] == 1 else a


def _load_scan(path, rows=None):
    arr = np.load(path, mmap_mode="r")
    if rows:
        arr = arr[:rows]
    arr = _squeeze(arr)
    if arr.nbytes <= RAM_LIMIT:
        out = np.array(arr)
        del arr
        _remove(path)
        return out
    return arr  # imagen enorme: se queda en disco (sólo lectura); se borra al cerrar la app


def _recover_partial(path, live):
    """Lo ya recibido de un escaneo que falló (si es al menos un 1 %)."""
    rows = int(live.get("rows") or 0)
    if not os.path.exists(path) or rows < max(16, 0.01 * live.get("h", 0)):
        return None
    try:
        return _load_scan(path, rows)
    except Exception:  # noqa: BLE001
        return None


def live_preview(backend, max_side=1400):
    """Vista reducida del escaneo en curso (para mostrarlo mientras avanza) o None."""
    live = getattr(backend, "live", None)
    if not live or not live.get("raw") or not live.get("rows"):
        return None
    try:
        arr = np.load(live["raw"], mmap_mode="r")
    except Exception:  # noqa: BLE001
        return None
    h, w = arr.shape[:2]
    step = max(1, int(np.ceil(max(h, w) / max_side)))
    rows = int(live["rows"])
    view = np.array(arr[:rows:step, ::step])
    del arr
    view = _squeeze(view)
    full = np.full((int(np.ceil(h / step)), view.shape[1]) + view.shape[2:], 235, view.dtype)  # parte pendiente
    full[:view.shape[0]] = view
    return full, live.get("pct", int(100 * rows / max(1, h))), live.get("label", "")


def cleanup_scans(max_age_h=24, all_files=False):
    import time as _t
    if not os.path.isdir(SCAN_DIR):
        return
    for n in os.listdir(SCAN_DIR):
        p = os.path.join(SCAN_DIR, n)
        try:
            if all_files or _t.time() - os.path.getmtime(p) > max_age_h * 3600:
                os.remove(p)
        except OSError:
            pass


# ---------------------------------------------------------------- Simulador ---
SIM_MASTER_DPI = 200
SIM_MAX_DPI = 300
SIM_PHOTO_IN = (14.0, 10.0)   # fotografía grande virtual (más grande que la cama)


def _make_virtual_photo(seed=7) -> np.ndarray:
    rng = np.random.default_rng(seed)
    w = int(SIM_PHOTO_IN[0] * SIM_MASTER_DPI)
    h = int(SIM_PHOTO_IN[1] * SIM_MASTER_DPI)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    img = np.zeros((h, w, 3), np.float32)
    img[..., 0] = 120 + 90 * (yy / h)
    img[..., 1] = 140 + 60 * np.sin(xx / w * 3.1)
    img[..., 2] = 170 - 80 * (yy / h) + 30 * np.cos(xx / w * 5)
    img = img.astype(np.uint8)
    for _ in range(260):
        c = tuple(int(v) for v in rng.integers(0, 255, 3))
        x, y = int(rng.integers(0, w)), int(rng.integers(0, h))
        kind = rng.integers(0, 3)
        if kind == 0:
            cv2.ellipse(img, (x, y), (int(rng.integers(8, 120)), int(rng.integers(8, 90))),
                        float(rng.integers(0, 180)), 0, 360, c, -1, cv2.LINE_AA)
        elif kind == 1:
            cv2.rectangle(img, (x, y), (x + int(rng.integers(10, 160)), y + int(rng.integers(10, 120))), c, -1)
        else:
            cv2.line(img, (x, y), (x + int(rng.integers(-300, 300)), y + int(rng.integers(-300, 300))),
                     c, int(rng.integers(1, 6)), cv2.LINE_AA)
    for i in range(40):
        cv2.putText(img, f"ScanStudio {i:02d}", (int(rng.integers(0, w - 300)), int(rng.integers(40, h))),
                    cv2.FONT_HERSHEY_SIMPLEX, float(rng.uniform(0.8, 2.2)),
                    tuple(int(v) for v in rng.integers(0, 120, 3)), 2, cv2.LINE_AA)
    img = cv2.GaussianBlur(img, (0, 0), 0.8)
    grain = rng.normal(0, 4, img.shape).astype(np.float32)
    return np.clip(img.astype(np.float32) + grain, 0, 255).astype(np.uint8)


def _make_small_photos_scene(dpi: int, bed_mm) -> np.ndarray:
    """Cama con dos fotos pequeñas giradas (para probar 'varias fotos')."""
    photo = SimulatedScanner.virtual_photo()
    bw, bh = v39.mm_to_px(bed_mm[0], dpi), v39.mm_to_px(bed_mm[1], dpi)
    bed = np.full((bh, bw, 3), 244, np.uint8)
    specs = [((0, 0, 900, 600), (30, 25), 3.0), ((1200, 700, 1700, 1300), (40, 140), -4.0)]
    for (x0, y0, x1, y1), (ox_mm, oy_mm), ang in specs:
        crop = photo[y0:y1, x0:x1]
        s = dpi / SIM_MASTER_DPI
        crop = cv2.resize(crop, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
        crop = cv2.copyMakeBorder(crop, 6, 6, 6, 6, cv2.BORDER_CONSTANT, value=(250, 250, 250))
        h, w = crop.shape[:2]
        M = cv2.getRotationMatrix2D((w / 2, h / 2), ang, 1.0)
        M[0, 2] += v39.mm_to_px(ox_mm, dpi)
        M[1, 2] += v39.mm_to_px(oy_mm, dpi)
        mask = cv2.warpAffine(np.full((h, w), 255, np.uint8), M, (bw, bh))
        warped = cv2.warpAffine(crop, M, (bw, bh))
        bed[mask > 128] = warped[mask > 128]
    return bed


class SimulatedScanner(ScannerBackend):
    name = "Simulador (sin hardware)"
    is_simulator = True
    _photo = None

    def __init__(self):
        self.tile_hint = None   # (filas, columnas, índice)
        self.last_warning = ""
        self._rng = np.random.default_rng(1)

    @classmethod
    def virtual_photo(cls):
        if cls._photo is None:
            cls._photo = _make_virtual_photo()
        return cls._photo

    def capabilities(self, progress: ProgressCb = None) -> dict:
        return {"max_dpi": SIM_MAX_DPI, "min_dpi": 50, "depth16": True}

    def set_tile_hint(self, rows, cols, index):
        self.tile_hint = (rows, cols, index) if rows and cols else None

    def tile_origin_in(self, rows, cols, index):
        """Punto de la foto virtual (pulgadas) que queda en la esquina de origen de la cama."""
        pw, ph = SIM_PHOTO_IN
        tw, th = min(pw, 8.1), min(ph, 11.2)
        r, c = divmod(index, cols)
        ox = 0 if cols == 1 else (pw - tw) * c / (cols - 1)
        oy = 0 if rows == 1 else (ph - th) * r / (rows - 1)
        return ox, oy

    def scan(self, req: ScanRequest, progress: ProgressCb = None) -> np.ndarray:
        dpi = min(req.dpi, SIM_MAX_DPI)
        self.last_warning = "" if dpi == req.dpi else f"El simulador limita la resolución a {SIM_MAX_DPI} ppp."
        if progress:
            progress(f"Simulando escaneo a {dpi} ppp…")
        time.sleep(0.4)
        bw, bh = v39.mm_to_px(self.bed_mm[0], dpi), v39.mm_to_px(self.bed_mm[1], dpi)
        if self.tile_hint and not req.preview:
            rows, cols, idx = self.tile_hint
            ox, oy = self.tile_origin_in(rows, cols, idx)
            photo = self.virtual_photo()
            s = dpi / SIM_MASTER_DPI
            ang = float(self._rng.uniform(-1.5, 1.5))
            jx, jy = self._rng.uniform(-0.08, 0.08, 2)
            a = np.deg2rad(ang)
            R = np.array([[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]]) * s
            src0 = np.array([ox * SIM_MASTER_DPI, oy * SIM_MASTER_DPI])
            dst0 = np.array([(0.12 + jx) * dpi, (0.12 + jy) * dpi])
            t = dst0 - R @ src0
            M = np.hstack([R, t[:, None]]).astype(np.float32)
            bed = cv2.warpAffine(photo, M, (bw, bh), flags=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC,
                                 borderMode=cv2.BORDER_CONSTANT, borderValue=(244, 244, 244))
        else:
            bed = _make_small_photos_scene(dpi, self.bed_mm)
        noise = self._rng.normal(0, 1.5, bed.shape).astype(np.float32)
        bed = np.clip(bed.astype(np.float32) + noise, 0, 255).astype(np.uint8)
        if req.area_mm:
            x, y, w, h = req.area_mm
            x0, y0 = max(0, v39.mm_to_px(x, dpi)), max(0, v39.mm_to_px(y, dpi))
            bed = bed[y0:y0 + max(8, v39.mm_to_px(h, dpi)), x0:x0 + max(8, v39.mm_to_px(w, dpi))]
        if req.color != "color":
            bed = cv2.cvtColor(bed, cv2.COLOR_BGR2GRAY)
        if req.depth == 16:
            bed = bed.astype(np.uint16) * 257
        return np.ascontiguousarray(bed)


def discover() -> list:
    if os.environ.get("SCANSTUDIO_SIMULATOR_ONLY"):
        return [SimulatedScanner()]
    wia = [WiaScanner(i, n) for i, n in WiaScanner.list_devices()]
    backends = []
    # El V39 II primero: TWAIN (alta resolución) y luego WIA (rápido, hasta 1200 ppp)
    if any("V39" in b.name.upper() for b in wia) and twain_available():
        backends.append(TwainScanner(next(b.name for b in wia if "V39" in b.name.upper())))
    wia.sort(key=lambda b: 0 if "V39" in b.name.upper() else 1)
    for b in wia:
        b.name = f"{b.name} — rápido (WIA, hasta 1200 ppp)" if "V39" in b.name.upper() else b.name
    backends += wia
    backends.append(SimulatedScanner())
    return backends
