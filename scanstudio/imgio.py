"""Utilidades de E/S y conversión de imágenes (compatibles con rutas Unicode en Windows)."""
from __future__ import annotations

import os

import cv2
import numpy as np


HUGE_FILE = 700 * 1024 * 1024  # TIFF mayores se abren en disco (np.memmap), no en RAM


def imread(path: str) -> np.ndarray:
    if path.lower().endswith((".tif", ".tiff")) and os.path.getsize(path) > HUGE_FILE:
        return _imread_huge_tiff(path)
    data = np.fromfile(path, dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_UNCHANGED)
    if img is None:
        raise IOError(f"No se pudo leer la imagen: {path}")
    if img.ndim == 3 and img.shape[2] == 4:
        img = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
    return img


def _imread_huge_tiff(path: str) -> np.ndarray:
    """Abre un TIFF enorme (p. ej. cama completa a 4800 ppp de VueScan, 7–14 GB) decodificándolo a un archivo
    en disco (np.memmap) y pasando RGB→BGR por bloques: nunca se carga entero en memoria."""
    import tempfile

    import tifffile
    d = os.path.join(tempfile.gettempdir(), "scanstudio_scans")
    os.makedirs(d, exist_ok=True)
    fd, out = tempfile.mkstemp(suffix=".npy", prefix="import_", dir=d)
    os.close(fd)
    os.remove(out)
    with tifffile.TiffFile(path) as tf:
        page = tf.pages[0]
        shape, dtype = page.shape, page.dtype
        mm = np.lib.format.open_memmap(out, mode="w+", dtype=dtype, shape=shape)
        page.asarray(out=mm)  # decodifica directamente al archivo
    if mm.ndim == 3 and mm.shape[2] >= 3:
        if mm.shape[2] == 4:  # RGBA: se descarta el alfa con una vista (sin copiar)
            mm = mm[..., :3]
        for y in range(0, mm.shape[0], 1024):  # RGB -> BGR por bloques de filas
            mm[y:y + 1024] = mm[y:y + 1024, :, ::-1].copy()
    mm.flush()
    return mm


def imwrite(path: str, img: np.ndarray, params=()) -> None:
    ext = os.path.splitext(path)[1] or ".png"
    ok, buf = cv2.imencode(ext, img, list(params))
    if not ok:
        raise IOError(f"No se pudo codificar la imagen: {path}")
    buf.tofile(path)


def max_value(img: np.ndarray) -> int:
    return 65535 if img.dtype == np.uint16 else 255


def to_float(img: np.ndarray) -> np.ndarray:
    return img.astype(np.float32) * (1.0 / max_value(img))


def from_float(f: np.ndarray, dtype) -> np.ndarray:
    m = 65535 if dtype == np.uint16 else 255
    return np.clip(f * m + 0.5, 0, m).astype(dtype)


def to_uint8(img: np.ndarray) -> np.ndarray:
    if img.dtype == np.uint8:
        return img
    if img.dtype == np.uint16:
        return (img >> 8).astype(np.uint8)
    return np.clip(img * 255.0 + 0.5, 0, 255).astype(np.uint8)


def to_gray(img: np.ndarray) -> np.ndarray:
    if img.ndim == 2:
        return img
    if img.shape[2] == 1:
        return img[..., 0]
    return cv2.cvtColor(img, cv2.COLOR_BGRA2GRAY if img.shape[2] == 4 else cv2.COLOR_BGR2GRAY)


def to_bgr(img: np.ndarray) -> np.ndarray:
    if img.ndim == 3:
        return img
    return cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)


def downscale(img: np.ndarray, max_side: int):
    """Devuelve (imagen_reducida, escala) con escala <= 1."""
    h, w = img.shape[:2]
    s = min(1.0, max_side / float(max(h, w)))
    if s >= 1.0:
        return img, 1.0
    step = int(1.0 / s) // 2
    if step >= 2 and img.nbytes > 300 * 1024 * 1024:
        # imagen enorme (posiblemente en disco): primero un submuestreo por saltos (sólo lee lo necesario)
        img = np.ascontiguousarray(img[::step, ::step])
    small = cv2.resize(img, (max(1, int(round(w * s))), max(1, int(round(h * s)))),
                       interpolation=cv2.INTER_AREA)
    return small, s


def is_binary(img: np.ndarray) -> bool:
    if img.ndim != 2 or img.dtype != np.uint8:
        return False
    sample = img[:: max(1, img.shape[0] // 64), :: max(1, img.shape[1] // 64)]
    return bool(np.all((sample == 0) | (sample == 255)))
