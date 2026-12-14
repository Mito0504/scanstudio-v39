"""Caducidad de los archivos temporales: se borran al cumplir 24 h de ORDENADOR ENCENDIDO.

El reloj es QueryUnbiasedInterruptTime de Windows: avanza sólo con el equipo encendido (no cuenta suspensión ni
hibernación). Un registro (temporales.json) acumula, para cada temporal, las horas de encendido que lleva.
Se actualiza al abrir ScanStudio, cada 10 min mientras está abierto y al cerrarlo; dentro de un mismo arranque
de Windows también cuenta el tiempo encendido con ScanStudio cerrado. Lo que quede entre la última
actualización y un apagado no se puede medir: ese rato no se cuenta (el temporal dura un poco más, nunca menos).
Un temporal en uso (abierto por la app) no se borra: se reintenta en la siguiente actualización."""
from __future__ import annotations

import ctypes
import datetime as _dt
import glob
import json
import os
import shutil
import tempfile
import threading

TTL_HOURS = 24.0
_LOCK = threading.Lock()


def _app_dir():
    d = os.environ.get("SCANSTUDIO_TEMPLEDGER_DIR") or os.path.join(
        os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "ScanStudio")
    os.makedirs(d, exist_ok=True)
    return d


def ledger_path():
    return os.path.join(_app_dir(), "temporales.json")


def powered_on_seconds():
    """Segundos de encendido desde el arranque de Windows (sin suspensión/hibernación)."""
    try:
        v = ctypes.c_ulonglong(0)
        if ctypes.windll.kernel32.QueryUnbiasedInterruptTime(ctypes.byref(v)):
            return v.value / 1e7
    except Exception:  # noqa: BLE001
        pass
    import time
    return time.monotonic()


def boot_id():
    """Identifica el arranque actual de Windows (hora de arranque, al minuto)."""
    try:
        ms = ctypes.windll.kernel32.GetTickCount64
        ms.restype = ctypes.c_ulonglong
        boot = _dt.datetime.now() - _dt.timedelta(milliseconds=ms())
        return boot.strftime("%Y-%m-%d %H:%M")
    except Exception:  # noqa: BLE001
        return "?"


def managed_items():
    """Temporales de ScanStudio: archivos y carpetas (una carpeta caduca entera)."""
    tmp = tempfile.gettempdir()
    items = []
    scan_dir = os.path.join(tmp, "scanstudio_scans")
    if os.path.isdir(scan_dir):
        items += [os.path.join(scan_dir, n) for n in os.listdir(scan_dir)]
    items += glob.glob(os.path.join(tmp, "scanstudio_ocr_*"))
    items += glob.glob(os.path.join(tmp, "osd_*.png")) + glob.glob(os.path.join(tmp, "ori_*.png"))
    kept = set()  # escaneos por partes guardados con «Continuar más tarde»: no caducan hasta terminarlos
    try:
        from .gui.stitch_wizard import SESSION_FILE, tiles_root
        root = tiles_root()
        for n in os.listdir(root):
            p = os.path.join(root, n)
            if os.path.exists(os.path.join(p, SESSION_FILE)):
                kept.add(os.path.normcase(p))
            else:
                items.append(p)
    except Exception:  # noqa: BLE001
        pass
    res = os.environ.get("SCANSTUDIO_RESUME_DIR") or os.path.join(
        os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "ScanStudio", "reanudar")
    if os.path.isdir(res) and os.listdir(res) and not _resume_kept(res, kept):
        items.append(res + os.sep)  # escaneo pendiente de reanudar: caduca como un todo (se vacía la carpeta)
    return sorted(set(items))


def _resume_kept(res, kept):
    """¿El escaneo pendiente de reanudar es la toma a medias de un escaneo por partes guardado?"""
    try:
        with open(os.path.join(res, "estado.json"), encoding="utf-8") as fh:
            meta = json.load(fh).get("meta") or {}
        return meta.get("mode") == "stitch" and os.path.normcase(meta.get("session") or "") in kept
    except (OSError, ValueError, AttributeError):
        return False


def _remove(p):
    try:
        if p.endswith(os.sep):  # vaciar (no borrar) la carpeta
            for n in os.listdir(p):
                q = os.path.join(p, n)
                if os.path.isdir(q):
                    shutil.rmtree(q)
                else:
                    os.remove(q)
        elif os.path.isdir(p):
            shutil.rmtree(p)
        else:
            os.remove(p)
        return True
    except OSError:
        return False


def tick(ttl_hours=TTL_HOURS):
    """Suma el tiempo encendido transcurrido a cada temporal y borra los caducados. Devuelve los borrados."""
    with _LOCK:
        try:
            with open(ledger_path(), encoding="utf-8") as fh:
                led = json.load(fh)
        except (OSError, ValueError):
            led = {}
        now, bid = powered_on_seconds(), boot_id()
        same_boot = led.get("boot") == bid and now >= float(led.get("last", 0))
        delta = now - float(led.get("last", 0)) if same_boot else now  # arranque nuevo: lo encendido desde él
        delta = max(0.0, delta)
        ages = led.get("files", {})
        purged = _purge_marked(led)  # de archivos ya guardados: no esperan a la caducidad
        current = managed_items()
        new_ages = {p: float(ages.get(p, 0.0)) + (delta if p in ages else 0.0) for p in current}
        removed = []
        for p, age in list(new_ages.items()):
            if age >= ttl_hours * 3600 and _remove(p):
                removed.append(p)
                del new_ages[p]
        led = {"boot": bid, "last": now, "files": new_ages, "borrar": led.get("borrar", []),
               "nota": "Horas de ordenador encendido de cada temporal de ScanStudio; se borran a las "
                       f"{ttl_hours:g} h. «borrar»: de archivos ya guardados, se borran en cuanto se pueda."}
        tmp = ledger_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(led, fh, ensure_ascii=False, indent=0)
        os.replace(tmp, ledger_path())
    if removed or purged:
        try:
            from .proc import log
            if removed:
                log(f"Temporales caducados ({ttl_hours:g} h encendido) borrados: " + " | ".join(removed))
            if purged:
                log("Temporales de archivos ya guardados borrados: " + " | ".join(purged))
        except Exception:  # noqa: BLE001
            pass
    return removed + purged


# ------------------------------------------------------------ borrado al guardar definitivamente
def _roots():
    out = [os.path.join(tempfile.gettempdir(), "scanstudio_scans")]
    try:
        from .gui.stitch_wizard import tiles_root
        out.append(tiles_root())
    except Exception:  # noqa: BLE001
        pass
    return [os.path.normcase(os.path.abspath(r)) for r in out]


def is_managed(path):
    """¿Es un temporal de ScanStudio (escaneo en disco o carpeta de tomas por partes)? Nunca otra cosa."""
    if not path:
        return False
    p = os.path.normcase(os.path.abspath(path))
    return any(p.startswith(r + os.sep) for r in _roots())


def array_files(*arrays):
    """Archivos temporales que respaldan estos arrays (np.memmap de escaneos grandes)."""
    import numpy as np
    out = set()
    for a in arrays:
        seen = 0
        while a is not None and seen < 8:  # vistas: se sube por .base hasta el memmap
            fn = getattr(a, "filename", None) if isinstance(a, np.memmap) else None
            if fn and is_managed(fn):
                out.add(os.path.abspath(fn))
                break
            a, seen = getattr(a, "base", None), seen + 1
    return out


def delete_now(paths):
    """Intenta borrar ya; devuelve los que siguen en uso (o no se pudieron borrar)."""
    left = []
    for p in paths:
        if not is_managed(p) or not os.path.exists(p):
            continue
        try:
            if os.path.isdir(p):
                shutil.rmtree(p)
            else:
                os.remove(p)
        except OSError:
            left.append(p)
    return left


def mark_for_deletion(paths):
    """Temporales de archivos ya guardados que aún estaban en uso: se borran en cuanto se pueda (al revisar la
    caducidad, al abrir ScanStudio), sin esperar las 24 h."""
    paths = [p for p in paths if is_managed(p)]
    if not paths:
        return
    with _LOCK:
        try:
            with open(ledger_path(), encoding="utf-8") as fh:
                led = json.load(fh)
        except (OSError, ValueError):
            led = {}
        led["borrar"] = sorted(set(led.get("borrar", [])) | set(paths))
        tmp = ledger_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(led, fh, ensure_ascii=False, indent=0)
        os.replace(tmp, ledger_path())


def _purge_marked(led):
    pend = led.get("borrar", [])
    if not pend:
        return []
    left = delete_now(pend)
    done = [p for p in pend if p not in left]
    led["borrar"] = left
    return done


def age_hours(path):
    try:
        with open(ledger_path(), encoding="utf-8") as fh:
            return float(json.load(fh).get("files", {}).get(path, 0.0)) / 3600
    except (OSError, ValueError):
        return 0.0
