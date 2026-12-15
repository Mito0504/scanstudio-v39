"""Serie sin terminar guardada en disco (libro o documento escaneado página a página): sobrevive a cerrar la app,
a un corte o a «Pausar», y se borra sólo al pulsar «Terminar» (con el PDF ya guardado) o al descartarla.
Cada página se guarda sin pérdida (PNG, también 16 bits) y serie.json recuerda orden, ajustes y datos."""
from __future__ import annotations

import datetime as _dt
import json
import os
import shutil
import uuid

import cv2
import numpy as np

MANIFEST = "serie.json"


def folder():
    d = os.environ.get("SCANSTUDIO_SERIES_DIR") or os.path.join(
        os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "ScanStudio", "serie_en_curso")
    os.makedirs(d, exist_ok=True)
    return d


def new_id():
    return uuid.uuid4().hex[:12]


def _img_path(pid):
    return os.path.join(folder(), pid + ".png")


def save_image(pid, img, progress=None):
    """Guarda la imagen de una página (sin pérdida). Se escribe aparte y se renombra: nunca queda a medias."""
    p = _img_path(pid)
    tmp = p + ".tmp.png"
    a = img
    if a.ndim == 3 and a.shape[2] == 4:
        a = a[..., :3]
    if not cv2.imwrite(tmp, np.ascontiguousarray(a), [cv2.IMWRITE_PNG_COMPRESSION, 1]):
        raise OSError(f"No se pudo guardar la página de la serie en {p}")
    os.replace(tmp, p)
    return p


def save_images(items, progress=None):
    """items: [(id, imagen)]. Para ejecutar en segundo plano."""
    for k, (pid, img) in enumerate(items):
        if progress:
            progress(f"Guardando la serie ({k + 1}/{len(items)})…", k / max(1, len(items)))
        save_image(pid, img)
    return len(items)


def _jsonable(v):
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items() if not isinstance(x, np.ndarray)}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating,)):
        return float(v)
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    return None


def write_manifest(kind, pages, started=None, info=None):
    """pages: [{"id", "name", "dpi", "color", "adj", "meta", "saved_path"}] en el orden de la serie.
    info: datos del libro (título, autor, editorial, fecha)."""
    d = folder()
    data = {"kind": kind, "started": started or _dt.datetime.now().isoformat(timespec="seconds"),
            "updated": _dt.datetime.now().isoformat(timespec="seconds"), "pages": _jsonable(pages)}
    if info:
        data["info"] = _jsonable(info)
    tmp = os.path.join(d, MANIFEST + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, os.path.join(d, MANIFEST))
    # imágenes que ya no son de la serie (páginas eliminadas)
    keep = {p["id"] for p in pages}
    for n in os.listdir(d):
        if n.endswith(".png") and not n.endswith(".tmp.png") and n[:-4] not in keep:
            try:
                os.remove(os.path.join(d, n))
            except OSError:
                pass
    return data


def load():
    """La serie pendiente: dict(kind, started, updated, pages=[…, "file"]) sólo con las páginas cuya imagen
    existe; None si no hay ninguna."""
    p = os.path.join(folder(), MANIFEST)
    try:
        with open(p, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    pages = []
    for e in data.get("pages") or []:
        f = _img_path(str(e.get("id", "")))
        if os.path.isfile(f):
            pages.append(dict(e, file=f))
    if not pages:
        return None
    data["pages"] = pages
    return data


def read_image(entry):
    return cv2.imread(entry["file"], cv2.IMREAD_UNCHANGED)


def clear():
    """Borra la serie pendiente (al terminarla o descartarla)."""
    d = folder()
    shutil.rmtree(d, ignore_errors=True)
