"""Importar escaneos ya hechos en cualquier formato (imágenes, TIFF/GIF de varias páginas y PDF).

Cada archivo se expande en «unidades» (archivo, nº de página): un PDF de 30 páginas son 30 unidades. Las unidades
se leen de una en una (memoria acotada) y se pueden volver a leer después para editar el recorte."""
from __future__ import annotations

import os
import re

import cv2
import numpy as np

from . import imgio

PDF_EXTS = (".pdf",)
IMAGE_EXTS = (".tif", ".tiff", ".png", ".jpg", ".jpeg", ".jpe", ".jfif", ".bmp", ".dib", ".webp", ".jp2", ".j2k", ".jxl",
              ".jpx", ".gif", ".psd", ".tga", ".pcx", ".ppm", ".pgm", ".pbm", ".pnm", ".pfm", ".ico", ".sr",
              ".ras", ".exr", ".hdr", ".heic", ".heif", ".avif", ".dcx", ".im", ".sgi", ".xbm")
IMPORT_EXTS = IMAGE_EXTS + PDF_EXTS
PDF_DEFAULT_DPI = 300
PDF_MAX_DPI = 1200
BATCH_LIMIT = 100  # páginas por lote; el resto queda en cola
OUTPUT_DIRS = {"TIFF", "PNG", "JPG", "WEBP", "JP2", "JXL", "PDF"}  # carpetas por tipo del proceso en bloque


def is_supported(path: str) -> bool:
    return path.lower().endswith(IMPORT_EXTS)


def _natural_key(s):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def expand_paths(paths, skip_dirs=("Originales",)):
    """Archivos compatibles de una lista de archivos y carpetas (carpetas: con subcarpetas, en orden natural)."""
    out, seen = [], set()
    for p in paths:
        if os.path.isdir(p):
            for root, dirs, files in os.walk(p):
                skip = set(skip_dirs)
                if "Originales" in dirs:  # carpeta ya procesada en bloque: no reimportar sus resultados
                    skip |= {d for d in dirs if d.upper() in OUTPUT_DIRS}
                # carpetas de resultados marcadas por ScanStudio (aunque aún no exista «Originales»)
                skip |= {d for d in dirs if os.path.exists(os.path.join(root, d, ".scanstudio_salida"))}
                dirs[:] = sorted((d for d in dirs if d not in skip), key=_natural_key)
                for n in sorted(files, key=_natural_key):
                    f = os.path.join(root, n)
                    if is_supported(f) and f not in seen:
                        seen.add(f)
                        out.append(f)
        elif os.path.isfile(p) and is_supported(p) and p not in seen:
            seen.add(p)
            out.append(p)
    return out


def page_count(path: str) -> int:
    low = path.lower()
    try:
        if low.endswith(PDF_EXTS):
            import pypdfium2 as pdfium
            doc = pdfium.PdfDocument(path)
            try:
                return len(doc)
            finally:
                doc.close()
        if low.endswith((".tif", ".tiff")):
            import tifffile
            with tifffile.TiffFile(path) as tf:
                return max(1, len(tf.pages))
        if low.endswith((".gif", ".dcx", ".webp")):
            from PIL import Image
            with Image.open(path) as im:
                return max(1, int(getattr(im, "n_frames", 1)))
    except Exception:  # noqa: BLE001  (se intentará leer igualmente como una sola página)
        pass
    return 1


def units_for(paths):
    """[(archivo, página, total de páginas)] de todos los archivos/carpetas."""
    out = []
    for f in expand_paths(paths):
        n = page_count(f)
        out += [(f, k, n) for k in range(n)]
    return out


def unit_label(path, index, total):
    name = os.path.basename(path)
    return f"{name} · pág. {index + 1}" if total > 1 else name


# ------------------------------------------------------------------ lectura
def read_page(path: str, index: int = 0):
    """(imagen BGR/gris uint8 o uint16, ppp) de la página `index` del archivo."""
    low = path.lower()
    if low.endswith(PDF_EXTS):
        return _read_pdf(path, index)
    if low.endswith((".tif", ".tiff")):
        return _read_tiff(path, index)
    if low.endswith(".jxl"):
        try:
            from imagecodecs._jpegxl import jpegxl_decode
        except ImportError:
            from imagecodecs import jpegxl_decode
        with open(path, "rb") as fh:
            return _to_bgr(jpegxl_decode(fh.read())), _dpi(path)
    if index == 0:
        try:
            img = imgio.imread(path)
            return img, _dpi(path)
        except Exception:  # noqa: BLE001  (formato que OpenCV no decodifica: se prueba con Pillow)
            pass
    return _read_pil(path, index)


def _dpi(path, default=300):
    try:
        from .gui.stitch_wizard import _read_dpi
        return _read_dpi(path) or default
    except Exception:  # noqa: BLE001
        return default


def _to_bgr(a):
    a = np.asarray(a)
    if a.dtype == np.bool_:
        a = a.astype(np.uint8) * 255
    if a.dtype not in (np.uint8, np.uint16):
        a = a.astype(np.float32)
        hi = float(a.max()) or 1.0
        a = np.clip(a / (hi if hi > 1.0 else 1.0) * 255.0, 0, 255).astype(np.uint8)
    if a.ndim == 3:
        if a.shape[2] == 1:
            return np.ascontiguousarray(a[..., 0])
        if a.shape[2] == 2:  # gris + alfa
            return np.ascontiguousarray(a[..., 0])
        if a.shape[2] >= 4:
            a = a[..., :3]
        return np.ascontiguousarray(a[..., ::-1])  # RGB -> BGR
    return np.ascontiguousarray(a)


def _read_tiff(path, index):
    if index == 0 and os.path.getsize(path) > imgio.HUGE_FILE:
        return imgio.imread(path), _dpi(path)
    try:
        import tifffile
        with tifffile.TiffFile(path) as tf:
            page = tf.pages[index]
            a = page.asarray()
            photometric = int(getattr(page, "photometric", 2) or 2)
        if a.ndim == 3 and a.shape[0] in (3, 4) and a.shape[-1] not in (3, 4):  # planar
            a = np.moveaxis(a, 0, -1)
        if photometric == 0 and a.ndim == 2:  # MINISWHITE (faxes, B/N): blanco = 0
            a = (a.max() - a) if a.dtype != np.bool_ else ~a
        if photometric == 5:  # CMYK
            from PIL import Image
            img = Image.fromarray(a.astype(np.uint8), "CMYK").convert("RGB")
            a = np.asarray(img)
        return _to_bgr(a), _dpi(path)
    except Exception:  # noqa: BLE001
        return _read_pil(path, index)


def _read_pil(path, index):
    from PIL import Image, ImageOps
    Image.MAX_IMAGE_PIXELS = None
    if path.lower().endswith((".heic", ".heif", ".avif")):
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
        except Exception:  # noqa: BLE001
            pass
    with Image.open(path) as im:
        if index:
            im.seek(index)
        dpi = im.info.get("dpi", (0, 0))[0] or 0
        if index == 0:
            im = ImageOps.exif_transpose(im)  # fotos de móvil: respetar la orientación EXIF
        if im.mode in ("I;16", "I;16B", "I;16L", "I"):
            a = np.asarray(im)
            a = a.astype(np.uint16) if a.dtype != np.uint16 else a
            return a, int(round(dpi)) or 300
        if im.mode == "CMYK" or im.mode == "YCbCr" or im.mode == "LAB" or im.mode == "HSV":
            im = im.convert("RGB")
        elif im.mode in ("P", "PA", "RGBA", "LA", "1", "F"):
            im = im.convert("RGB" if im.mode in ("P", "PA", "RGBA") else "L")
        return _to_bgr(np.asarray(im)), int(round(dpi)) or 300


def _pdf_native_dpi(page):
    """Resolución del escaneo incrustado (si la página es una imagen); si no, la predeterminada."""
    try:
        import pypdfium2.raw as pdfium_c
        w_pt, h_pt = page.get_size()
        best = 0
        for obj in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE], max_depth=2):
            pw, ph = obj.get_px_size()
            l, b, r, t = obj.get_bounds() if hasattr(obj, "get_bounds") else obj.get_pos()
            ow_in, oh_in = (r - l) / 72.0, (t - b) / 72.0
            if ow_in <= 0 or oh_in <= 0:
                continue
            full_w = ow_in >= 0.9 * w_pt / 72.0 or oh_in >= 0.9 * h_pt / 72.0  # franjas de un escaneo enorme
            if not full_w and ow_in * oh_in < 0.25 * (w_pt / 72.0) * (h_pt / 72.0):  # logotipos, sellos: no
                continue
            best = max(best, pw / ow_in, ph / oh_in)
        if best:
            # resolución nativa del escaneo (redondeada): ni se agranda ni se pierde detalle
            return int(min(PDF_MAX_DPI, max(72, round(best / 25.0) * 25)))
    except Exception:  # noqa: BLE001
        pass
    return PDF_DEFAULT_DPI


def _read_pdf(path, index):
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(path)
    try:
        page = doc[index]
        try:
            dpi = _pdf_native_dpi(page)
            bmp = page.render(scale=dpi / 72.0, may_draw_forms=True)
            a = bmp.to_numpy()
            w_pt, h_pt = page.get_size()
            ew, eh = int(round(w_pt * dpi / 72.0)), int(round(h_pt * dpi / 72.0))
            if 0 < a.shape[0] - eh <= 1 or 0 < a.shape[1] - ew <= 1:  # pdfium redondea hacia arriba (+1 px)
                a = a[:min(eh, a.shape[0]) if a.shape[0] - eh <= 1 else a.shape[0],
                      :min(ew, a.shape[1]) if a.shape[1] - ew <= 1 else a.shape[1]]
            mode = bmp.mode
        finally:
            page.close()
    finally:
        doc.close()
    if mode in ("BGRA", "BGRX", "BGR"):
        a = a[..., :3].copy()
    elif mode in ("RGBA", "RGBX", "RGB"):
        a = np.ascontiguousarray(a[..., :3][..., ::-1])
    elif a.ndim == 3 and a.shape[2] == 1:
        a = a[..., 0].copy()
    if a.ndim == 3 and np.array_equal(a[..., 0], a[..., 1]) and np.array_equal(a[..., 1], a[..., 2]):
        a = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY)  # páginas en gris: 1 canal
    return a, dpi
