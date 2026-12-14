"""Proceso auxiliar TWAIN (Epson Scan 2): escanea sin mostrar la interfaz de Epson y guarda un TIFF.

Se ejecuta en un proceso aparte para que un bloqueo del controlador no congele la aplicación:
    python -m scanstudio.twain_worker scan --source "EPSON Perfection V39II" --dpi 4400 --color color
           --depth 8 --area x,y,w,h(mm) --out salida.tif
    python -m scanstudio.twain_worker caps --source "..."
    python -m scanstudio.twain_worker list
Escribe en stdout líneas JSON: {"event": "...", ...}
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time


def emit(**kw):
    # siempre UTF-8 (la app lo lee así); sys.stdout usaría la página de códigos de la consola (á -> �)
    line = (json.dumps(kw, ensure_ascii=False) + "\n").encode("utf-8")
    if sys.stdout is not None and hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write(line)
        sys.stdout.buffer.flush()
    else:  # .exe sin consola: escribir directo a la tubería heredada
        os.write(1, line)


def _hidden_window():
    import win32con
    import win32gui
    wc = win32gui.WNDCLASS()
    wc.lpszClassName = "ScanStudioTwainHost"
    wc.lpfnWndProc = {}
    wc.hInstance = win32gui.GetModuleHandle(None)
    try:
        win32gui.RegisterClass(wc)
    except win32gui.error:
        pass
    return win32gui.CreateWindow(wc.lpszClassName, "ScanStudio TWAIN", win32con.WS_OVERLAPPED,
                                 0, 0, 1, 1, 0, 0, wc.hInstance, None)


def _cur(src, cap):
    v = src.get_capability_current(cap)
    if isinstance(v, tuple) and len(v) == 2:
        v = v[1]
    return v


def _manager():
    import twain
    return twain.SourceManager(_hidden_window())


def _pick(sm, name):
    srcs = sm.source_list
    if name in srcs:
        return name
    for s in srcs:
        if "V39" in s.upper() and "VUESCAN" not in s.upper():
            return s
    raise RuntimeError("No se encontró la fuente TWAIN de Epson Scan 2 para el V39 II.")


# ----- transferencia por memoria (estructuras del estándar TWAIN 2.x, empaquetado de 2 bytes) -----
import ctypes as ct  # noqa: E402


class TW_SETUPMEMXFER(ct.Structure):
    _pack_ = 2
    _fields_ = [("MinBufSize", ct.c_uint32), ("MaxBufSize", ct.c_uint32), ("Preferred", ct.c_uint32)]


class TW_MEMORY(ct.Structure):
    _pack_ = 2
    _fields_ = [("Flags", ct.c_uint32), ("Length", ct.c_uint32), ("TheMem", ct.c_void_p)]


class TW_IMAGEMEMXFER(ct.Structure):
    _pack_ = 2
    _fields_ = [("Compression", ct.c_uint16), ("BytesPerRow", ct.c_uint32), ("Columns", ct.c_uint32),
                ("Rows", ct.c_uint32), ("XOffset", ct.c_uint32), ("YOffset", ct.c_uint32),
                ("BytesWritten", ct.c_uint32), ("Memory", TW_MEMORY)]


def _memory_transfer(src, C, raw_path):
    """Recibe la imagen en franjas y la escribe EN DISCO a medida que llega (np.memmap, BGR o gris).

    Eventos: «begin» (tamaño y archivo) y «rows» cada 1 % para que la interfaz muestre el escaneo en vivo.
    Si la transferencia falla, lo recibido ya está en el archivo (se puede recuperar).
    Devuelve (forma, filas_recibidas)."""
    import numpy as np
    info = src.image_info
    width, height = int(info["ImageWidth"]), int(info["ImageLength"])
    bpp = int(info["BitsPerPixel"])
    ch = 3 if bpp >= 24 else 1
    bps = bpp // ch  # bits por muestra: 8 o 16
    dt = np.uint16 if bps == 16 else np.uint8
    setup = TW_SETUPMEMXFER()
    src._call(C.DG_CONTROL, C.DAT_SETUPMEMXFER, C.MSG_GET, ct.byref(setup), (C.TWRC_SUCCESS,))
    size = max(int(setup.Preferred or 0), int(setup.MinBufSize or 0), 1 << 20)
    if setup.MaxBufSize and setup.MaxBufSize != 0xFFFFFFFF:
        size = min(size, int(setup.MaxBufSize))
    buf = ct.create_string_buffer(size)
    if height <= 0:
        raise RuntimeError("el controlador no informó el alto de la imagen")
    shape = (height, width, ch)
    mm = np.lib.format.open_memmap(raw_path, mode="w+", dtype=dt, shape=shape)  # .npy: lleva su cabecera
    emit(event="begin", raw=raw_path, w=width, h=height, ch=ch, dtype=np.dtype(dt).name)
    received = 0
    last_pct = -1
    try:
        while True:
            mx = TW_IMAGEMEMXFER()
            mx.Compression = 0xFFFF
            mx.BytesPerRow = mx.Columns = mx.Rows = mx.XOffset = mx.YOffset = mx.BytesWritten = 0xFFFFFFFF
            mx.Memory.Flags = C.TWMF_APPOWNS | C.TWMF_POINTER
            mx.Memory.Length = size
            mx.Memory.TheMem = ct.cast(buf, ct.c_void_p)
            rv = src._call(C.DG_IMAGE, C.DAT_IMAGEMEMXFER, C.MSG_GET, ct.byref(mx),
                           (C.TWRC_SUCCESS, C.TWRC_XFERDONE, C.TWRC_CANCEL))
            if rv == C.TWRC_CANCEL:
                raise RuntimeError("transferencia cancelada por el controlador")
            rows, bpr, cols = int(mx.Rows), int(mx.BytesPerRow), int(mx.Columns)
            if rows and bpr:
                raw = np.frombuffer(buf.raw[:rows * bpr], np.uint8).reshape(rows, bpr)[:, :cols * ch * (bps // 8)]
                strip = np.ascontiguousarray(raw).view(dt).reshape(rows, cols, ch)  # 16 bits: little-endian
                y = int(mx.YOffset)
                y1, c1 = min(height, y + rows), min(width, cols)
                if y < height:
                    mm[y:y1, :c1] = strip[:y1 - y, :c1, ::-1] if ch == 3 else strip[:y1 - y, :c1]  # RGB -> BGR
                received = max(received, y1)
                pct = int(100 * received / height)
                if pct != last_pct:
                    last_pct = pct
                    mm.flush()
                    emit(event="rows", rows=received, pct=pct, msg=f"Escaneando… {pct} %")
            if rv == C.TWRC_XFERDONE:
                break
    finally:
        mm.flush()
        del mm
    return shape, received


def cmd_list(_a):
    sm = _manager()
    emit(event="sources", sources=[s for s in sm.source_list])
    sm.close()


def cmd_caps(a):
    from twain import constants as C
    sm = _manager()
    src = sm.open_source(_pick(sm, a.source))
    res = src.get_capability(C.ICAP_XRESOLUTION)
    if isinstance(res, tuple):
        res = res[1]
    optical = None
    try:
        optical = float(_cur(src, C.ICAP_XNATIVERESOLUTION))
    except Exception:  # noqa: BLE001
        pass
    depth16 = False
    try:
        src.set_capability(C.ICAP_PIXELTYPE, C.TWTY_UINT16, C.TWPT_RGB)
        src.set_capability(C.ICAP_BITDEPTH, C.TWTY_UINT16, 48)
        depth16 = int(_cur(src, C.ICAP_BITDEPTH)) == 48
    except Exception:  # noqa: BLE001
        depth16 = False
    emit(event="caps", source=src.name, min_dpi=int(res["MinValue"]), max_dpi=int(res["MaxValue"]),
         optical_dpi=int(optical or 4800), depth16=depth16,
         bed_in=[float(_cur(src, C.ICAP_PHYSICALWIDTH)),
                 float(_cur(src, C.ICAP_PHYSICALHEIGHT))])
    src.close()
    sm.close()


def cmd_scan(a):
    from twain import constants as C
    t0 = time.perf_counter()
    sm = _manager()
    src = sm.open_source(_pick(sm, a.source))
    emit(event="progress", msg="Escáner listo (TWAIN). Configurando…")
    src.set_capability(C.ICAP_UNITS, C.TWTY_UINT16, C.TWUN_INCHES)
    ptype = {"color": C.TWPT_RGB, "gray": C.TWPT_GRAY, "bw": C.TWPT_GRAY}[a.color]
    src.set_capability(C.ICAP_PIXELTYPE, C.TWTY_UINT16, ptype)
    warn = []
    if a.depth == 16:
        try:
            src.set_capability(C.ICAP_BITDEPTH, C.TWTY_UINT16, 48 if a.color == "color" else 16)
        except Exception:  # noqa: BLE001
            warn.append("El controlador no aceptó 16 bits por canal; se usaron 8.")
    # El controlador Epson trae activados recorte/tamaño/enderezado automáticos: ignoran el área pedida y
    # escanean el documento entero que detectan (a 4800 ppp eso son varios GB y la transferencia falla).
    for cap, typ, val in ((C.ICAP_AUTOMATICBORDERDETECTION, C.TWTY_BOOL, False),
                          (C.ICAP_AUTOSIZE, C.TWTY_UINT16, 0),
                          (C.ICAP_UNDEFINEDIMAGESIZE, C.TWTY_BOOL, False),
                          (C.ICAP_AUTOMATICDESKEW, C.TWTY_BOOL, False),
                          (C.ICAP_AUTOMATICROTATE, C.TWTY_BOOL, False),
                          (C.ICAP_AUTOMATICCOLORENABLED, C.TWTY_BOOL, False),
                          (C.ICAP_SUPPORTEDSIZES, C.TWTY_UINT16, 0)):  # TWSS_NONE: sin tamaño predefinido
        try:
            src.set_capability(cap, typ, val)
        except Exception:  # noqa: BLE001
            pass
    src.set_capability(C.ICAP_XRESOLUTION, C.TWTY_FIX32, float(a.dpi))
    src.set_capability(C.ICAP_YRESOLUTION, C.TWTY_FIX32, float(a.dpi))
    layout = None
    if a.area:
        x, y, w, h = (float(v) / 25.4 for v in a.area.split(","))
        layout = (x, y, x + w, y + h)
        src.set_image_layout(layout)
        expected = (w * a.dpi) * (h * a.dpi)
    else:
        bw = float(_cur(src, C.ICAP_PHYSICALWIDTH))
        bh = float(_cur(src, C.ICAP_PHYSICALHEIGHT))
        expected = (bw * a.dpi) * (bh * a.dpi)
    for cap, typ, val in ((C.CAP_INDICATORS, C.TWTY_BOOL, False),):
        try:
            src.set_capability(cap, typ, val)
        except Exception:  # noqa: BLE001
            pass
    raw_path = a.out  # archivo .npy que se rellena mientras se escanea
    if os.path.exists(raw_path):
        os.remove(raw_path)

    import twain
    from twain import exceptions as X
    state = {"n": 0, "error": None, "rows": 0}

    def cb():
        # Una sola imagen por escaneo. Cualquier fallo cancela todo: nunca se reintenta en bucle
        # (repetir la transferencia deja al V39 II en error E425).
        state["n"] += 1
        if state["n"] > 1:
            raise X.CancelAll
        emit(event="progress", msg=f"Recibiendo imagen a {a.dpi} ppp…")
        try:
            info = src.image_info
            got = float(info["ImageWidth"]) * float(info["ImageLength"])
            if got > expected * 1.15 + 1e5:
                raise RuntimeError(f"el controlador ignoró el área pedida ({info['ImageWidth']}×{info['ImageLength']} "
                                   "px); se canceló para no transferir una imagen gigante")
            shape, rows = _memory_transfer(src, C, raw_path)
            state["rows"] = rows
        except Exception as e:  # noqa: BLE001
            import traceback
            state["error"] = f"la transferencia falló ({e.__class__.__name__}: {e})"
            if os.path.exists(raw_path):
                emit(event="partial", raw=raw_path)  # lo recibido sigue en el archivo
            emit(event="debug", trace=traceback.format_exc()[-1500:])
            try:
                src._end_xfer()
            except Exception:  # noqa: BLE001
                pass
            raise X.CancelAll from None
        more = src._end_xfer()
        if more:
            raise X.CancelAll
        return 0

    # Transferencia por memoria (franjas): la nativa (un único DIB) falla con imágenes de 4800 ppp.
    src.set_capability(C.ICAP_XFERMECH, C.TWTY_UINT16, C.TWSX_MEMORY)
    if layout:
        src.set_image_layout(layout)  # se vuelve a fijar: algunos ajustes previos lo restablecen
    emit(event="progress", msg=f"Escaneando a {a.dpi} ppp…")
    src._acquire(cb, show_ui=False, modal=False)
    src.close()
    sm.close()
    if state["error"] or not os.path.exists(raw_path):
        raise RuntimeError("El controlador TWAIN no entregó la imagen: " + (state["error"] or "sin datos"))
    emit(event="done", raw=raw_path, rows=state["rows"], seconds=round(time.perf_counter() - t0, 2),
         warning=" ".join(warn))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=["list", "caps", "scan"])
    p.add_argument("--source", default="EPSON Perfection V39II")
    p.add_argument("--dpi", type=int, default=300)
    p.add_argument("--color", default="color")
    p.add_argument("--depth", type=int, default=8)
    p.add_argument("--area", default="")
    p.add_argument("--out", default="")
    a = p.parse_args()
    try:
        {"list": cmd_list, "caps": cmd_caps, "scan": cmd_scan}[a.cmd](a)
    except Exception as e:  # noqa: BLE001
        emit(event="error", msg=str(e) or e.__class__.__name__)
        sys.exit(1)


if __name__ == "__main__":
    main()
