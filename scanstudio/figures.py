"""Imágenes (fotografías, grabados, ilustraciones) dentro de las páginas de un libro o una revista.

Detección: PP-DocLayoutV3 de PaddleOCR (análisis de maquetación, Apache-2.0) con RapidLayout sobre ONNX Runtime;
también reconoce el pie de cada imagen («Fig. 3. …»), que se lee con Tesseract y sirve de descripción.
Para extraerlas con calidad se vuelve a escanear SÓLO la zona de la cama donde están (page_box_to_bed)."""
from __future__ import annotations

import os
import sys
import threading

import cv2
import numpy as np

MODEL = "pp_doc_layoutv3.onnx"
IMAGE_KINDS = {"image": "imagen", "chart": "gráfico", "seal": "sello", "header_image": "imagen",
               "footer_image": "imagen"}
MIN_SCORE = 0.5
MIN_AREA = 0.01  # fracción de la página (descarta viñetas y adornos pequeños)
_ENGINE = None
_LOCK = threading.Lock()


def _model_path():
    if getattr(sys, "frozen", False):
        base = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
        return os.path.join(base, "rapid_layout", "models", MODEL)
    import importlib.util
    spec = importlib.util.find_spec("rapid_layout")
    if spec is None or not spec.origin:
        return ""
    return os.path.join(os.path.dirname(spec.origin), "models", MODEL)


def available():
    if os.environ.get("SCANSTUDIO_NO_LAYOUT"):
        return False
    p = _model_path()
    return bool(p) and os.path.isfile(p)


def _engine():
    global _ENGINE
    if _ENGINE is None:
        import logging
        from rapid_layout import ModelType, RapidLayout
        logging.getLogger("RapidLayout").setLevel(logging.ERROR)
        _ENGINE = RapidLayout(model_type=ModelType.PP_DOC_LAYOUTV3, model_dir_or_path=_model_path(),
                              conf_thresh=0.35)
    return _ENGINE


def _bgr8(img):
    from .imgio import to_uint8
    a = to_uint8(img)
    if a.ndim == 2:
        a = cv2.cvtColor(a, cv2.COLOR_GRAY2BGR)
    elif a.shape[2] == 4:
        a = np.ascontiguousarray(a[..., :3])
    return np.ascontiguousarray(a)


def detect(page, side=1600):
    """Imágenes de una página: [{"box": (x0, y0, x1, y1) normalizado, "score", "kind", "caption_box"}] en orden
    de lectura (de arriba abajo). [] si no hay modelo o no hay imágenes."""
    if not available():
        return []
    from .imgio import downscale
    small, _ = downscale(_bgr8(page), side)
    h, w = small.shape[:2]
    with _LOCK:
        r = _engine()(small)
    boxes = [] if r is None or r.boxes is None else list(zip(r.boxes, r.class_names, r.scores))
    figs, caps = [], []
    for b, c, s in boxes:
        x0, y0, x1, y1 = (float(b[0]) / w, float(b[1]) / h, float(b[2]) / w, float(b[3]) / h)
        if c == "figure_title":
            caps.append((x0, y0, x1, y1))
        elif c in IMAGE_KINDS and s >= MIN_SCORE and (x1 - x0) * (y1 - y0) >= MIN_AREA:
            figs.append({"box": (max(0.0, x0), max(0.0, y0), min(1.0, x1), min(1.0, y1)), "score": float(s),
                         "kind": IMAGE_KINDS[c]})
    # sin duplicados (dos cajas casi iguales)
    out = []
    for f in sorted(figs, key=lambda f: -f["score"]):
        if all(_iou(f["box"], g["box"]) < 0.6 for g in out):
            out.append(f)
    out.sort(key=lambda f: (round(f["box"][1], 2), f["box"][0]))
    # pie de cada imagen: el más cercano debajo (o encima) y que se solape en horizontal
    for f in out:
        x0, y0, x1, y1 = f["box"]
        best, dist = None, 0.12
        for c in caps:
            ov = min(x1, c[2]) - max(x0, c[0])
            if ov <= 0:
                continue
            d = c[1] - y1 if c[1] >= y1 - 0.01 else y0 - c[3]
            if 0 <= d < dist:
                best, dist = c, d
        f["caption_box"] = best
    return out


def _iou(a, b):
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / u if u > 0 else 0.0


def caption_text(page, box, lang="spa"):
    """Texto del pie de una imagen (Tesseract)."""
    if not box:
        return ""
    import subprocess
    import tempfile
    from .export import find_tesseract, tesseract_langs
    exe = find_tesseract()
    if not exe:
        return ""
    img = _bgr8(page)
    h, w = img.shape[:2]
    x0, y0, x1, y1 = box
    pad = 0.006
    crop = img[max(0, int((y0 - pad) * h)):min(h, int((y1 + pad) * h)),
               max(0, int((x0 - pad) * w)):min(w, int((x1 + pad) * w))]
    if crop.size == 0:
        return ""
    g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    if g.shape[0] < 60:  # renglón pequeño: se agranda (Tesseract lee mejor ~30 px de alto)
        g = cv2.resize(g, None, fx=60 / g.shape[0], fy=60 / g.shape[0], interpolation=cv2.INTER_CUBIC)
    langs = tesseract_langs(exe)
    lg = "+".join(x for x in ("spa", "eng") if x in langs) or "eng"
    fd, p = tempfile.mkstemp(suffix=".png", prefix="pie_")
    os.close(fd)
    try:
        cv2.imwrite(p, g)
        r = subprocess.run([exe, p, "stdout", "--psm", "6", "-l", lg], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=30,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return " ".join((r.stdout or "").split())
    except Exception:  # noqa: BLE001
        return ""
    finally:
        try:
            os.remove(p)
        except OSError:
            pass


# ------------------------------------------------------------ de la página a la cama del escáner
def _unrotate(u, v, rot):
    """Punto normalizado de la página GIRADA (rot horario) → punto en el recorte sin girar."""
    rot = int(rot) % 360
    if rot == 90:
        return v, 1.0 - u
    if rot == 180:
        return 1.0 - u, 1.0 - v
    if rot == 270:
        return 1.0 - v, u
    return u, v


def page_point_to_src(origin, u, v):
    """Punto normalizado de la página (tal como se ve) → punto normalizado del escaneo original."""
    a, b = _unrotate(u, v, origin.get("rot", 0))
    q = np.asarray(origin.get("quad") or [[0, 0], [1, 0], [1, 1], [0, 1]], np.float64)
    top = q[0] + a * (q[1] - q[0])
    bot = q[3] + a * (q[2] - q[3])
    p = top + b * (bot - top)
    return float(p[0]), float(p[1])


def page_box_to_bed(origin, box, margin_mm=3.0, bed_mm=None):
    """Caja normalizada de la página → rectángulo (x, y, w, h) en mm de la cama donde está la imagen.
    None si no se sabe de qué zona de la cama salió la página."""
    area = origin.get("area_mm")
    if not area:
        return None
    ax, ay, aw, ah = area
    x0, y0, x1, y1 = box
    pts = [page_point_to_src(origin, u, v) for u, v in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
    xs = [ax + p[0] * aw for p in pts]
    ys = [ay + p[1] * ah for p in pts]
    X0, Y0 = min(xs) - margin_mm, min(ys) - margin_mm
    X1, Y1 = max(xs) + margin_mm, max(ys) + margin_mm
    if bed_mm:
        X0, Y0 = max(0.0, X0), max(0.0, Y0)
        X1, Y1 = min(float(bed_mm[0]), X1), min(float(bed_mm[1]), Y1)
    return (X0, Y0, X1 - X0, Y1 - Y0)


def union_rect(rects):
    x0 = min(r[0] for r in rects)
    y0 = min(r[1] for r in rects)
    x1 = max(r[0] + r[2] for r in rects)
    y1 = max(r[1] + r[3] for r in rects)
    return (x0, y0, x1 - x0, y1 - y0)


def crop_from_scan(scan, scan_area, rect, dpi):
    """Recorta de un escaneo (que cubre scan_area mm a dpi) el rectángulo rect (mm)."""
    sx, sy = scan_area[0], scan_area[1]
    k = dpi / 25.4
    h, w = scan.shape[:2]
    x0 = int(max(0, round((rect[0] - sx) * k)))
    y0 = int(max(0, round((rect[1] - sy) * k)))
    x1 = int(min(w, round((rect[0] + rect[2] - sx) * k)))
    y1 = int(min(h, round((rect[1] + rect[3] - sy) * k)))
    return np.ascontiguousarray(scan[y0:y1, x0:x1])


def tighten(crop, margin_px):
    """Ajusta el recorte (que lleva margin_px de margen por lado) al borde exacto de la imagen: en cada lado, la
    primera fila/columna que ya no es papel. Si no se distingue del papel (foto muy clara), se quita el margen."""
    from .imgio import to_uint8
    a = to_uint8(crop)
    g = a if a.ndim == 2 else cv2.cvtColor(np.ascontiguousarray(a[..., :3]), cv2.COLOR_BGR2GRAY)
    h, w = g.shape
    m = int(margin_px)
    if m < 2 or h <= 4 * m or w <= 4 * m:
        return crop
    border = np.concatenate([g[:max(1, m // 3)].ravel(), g[-max(1, m // 3):].ravel(),
                             g[:, :max(1, m // 3)].ravel(), g[:, -max(1, m // 3):].ravel()])
    paper = float(np.median(border))
    diff = np.abs(cv2.GaussianBlur(g, (0, 0), 1.5).astype(np.int16) - paper) > 22
    ys, xs = slice(m * 2, h - m * 2), slice(m * 2, w - m * 2)  # (lo de en medio: sin el pie ni el texto vecino)

    def edge(profile, start, step, limit):
        i = start
        for _ in range(limit):
            if profile[i] > 0.6:
                return i
            i += step
        return None
    rows = diff[:, xs].mean(axis=1)
    cols = diff[ys, :].mean(axis=0)
    lim = 2 * m
    top = edge(rows, 0, 1, lim)
    bot = edge(rows, h - 1, -1, lim)
    left = edge(cols, 0, 1, lim)
    right = edge(cols, w - 1, -1, lim)
    top = m if top is None else top
    left = m if left is None else left
    bot = h - m if bot is None else bot + 1
    right = w - m if right is None else right + 1
    return np.ascontiguousarray(crop[top:bot, left:right])


def extract_job(backend, items, dpi, color, progress=None):
    """Un solo escaneo de la zona que abarca todas las imágenes pedidas y un recorte por imagen.
    items: [{"rect": (x, y, w, h) mm, "rot": giro de la página, "skew": inclinación, ...}].
    Devuelve [(imagen, item)]."""
    from .processing import rotate90, rotate_any
    from .scanner import ScanRequest
    from .proc import CANCEL
    CANCEL.clear()
    area = union_rect([it["rect"] for it in items])
    if progress:
        progress(f"Escaneando sólo la zona de {len(items)} imagen{'es' if len(items) != 1 else ''} "
                 f"({area[2]:.0f} × {area[3]:.0f} mm) a {dpi} ppp…")
    scan = backend.acquire(ScanRequest(dpi=dpi, color=color, depth=8, area_mm=area), progress)
    out = []
    for k, it in enumerate(items, 1):
        if progress:
            progress(f"Recortando la imagen {k} de {len(items)}…")
        c = crop_from_scan(scan, area, it["rect"], dpi)
        if c.size == 0:
            continue
        if it.get("rot"):
            c = rotate90(c, it["rot"])
        if abs(it.get("skew") or 0.0) >= 0.2:
            fill = 255
            c = rotate_any(c, it["skew"], fill=(fill, fill, fill) if c.ndim == 3 else fill)
        out.append((tighten(c, it.get("margin_mm", 3.0) * dpi / 25.4), it))
    return out
