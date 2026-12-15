"""Procesamiento de imagen para documentos y fotografías (8 y 16 bits por canal)."""
from __future__ import annotations

import cv2
import numpy as np

from .imgio import downscale, from_float, to_float, to_gray, to_uint8


# ------------------------------------------------------------ utilidades -------
def _sample(f: np.ndarray, n=400_000):
    flat = f.reshape(-1, f.shape[2]) if f.ndim == 3 else f.reshape(-1, 1)
    step = max(1, flat.shape[0] // n)
    return flat[::step]


def _luma(f):
    return f if f.ndim == 2 else cv2.cvtColor(f, cv2.COLOR_BGR2GRAY)


# ------------------------------------------------------------ tonalidad --------
# Cada corrección automática devuelve (imagen, parámetros). Si recibe `params`, NO analiza
# la imagen y aplica exactamente esos valores: así el «bloqueo de color» reproduce la misma
# corrección en todos los escaneos.
def auto_levels(f, clip=0.4, params=None):
    """Estira el histograma de luminancia (conserva el color)."""
    if params is None:
        s = _sample(_luma(f)[..., None] if f.ndim == 3 else f)
        lo, hi = np.percentile(s, [clip, 100 - clip])
        params = (float(lo), float(hi))
    lo, hi = params
    if hi - lo < 1e-3:
        return f, params
    return np.clip((f - lo) / (hi - lo), 0, 1), params


def restore_color(f, clip=0.6, params=None):
    """Restauración de color desvanecido: estiramiento por canal + equilibrio gris."""
    if f.ndim == 2:
        if params is not None and "levels" not in params:
            params = None
        out, p = auto_levels(f, clip, None if params is None else params["levels"])
        return out, {"levels": p}
    if params is not None and len(params.get("chan", [])) != 3:
        params = None
    if params is None:
        s = _sample(f)
        chan = [tuple(float(v) for v in np.percentile(s[:, c], [clip, 100 - clip])) for c in range(3)]
    else:
        chan = params["chan"]
    out = np.empty_like(f)
    for c in range(3):
        lo, hi = chan[c]
        out[..., c] = (f[..., c] - lo) / max(hi - lo, 1e-3)
    out = np.clip(out, 0, 1)
    out, wb = white_balance(out, strength=0.6, params=None if params is None else params.get("wb"))
    return out, {"chan": chan, "wb": wb}


def white_balance(f, strength=1.0, params=None):
    """Mundo gris robusto con límite de ganancia."""
    if f.ndim == 2:
        return f, params
    if params is not None and len(params) != 3:
        params = None
    if params is None:
        s = _sample(f)
        lum = s.mean(axis=1)
        keep = (lum > 0.08) & (lum < 0.95)
        if keep.sum() < 100:
            return f, [1.0, 1.0, 1.0]
        means = s[keep].mean(axis=0)
        gray = means.mean()
        gains = np.clip(gray / np.maximum(means, 1e-4), 0.7, 1.4)
        params = [float(g) for g in 1 + (gains - 1) * strength]
    return np.clip(f * np.array(params, np.float32).reshape(1, 1, 3), 0, 1), params


def tone(f, brightness=0, contrast=0, gamma=100):
    if brightness:
        f = f + brightness / 200.0
    if contrast:
        k = 1 + contrast / 100.0 if contrast < 0 else 1 + contrast / 50.0
        f = (f - 0.5) * k + 0.5
    f = np.clip(f, 0, 1)
    if gamma and gamma != 100:
        f = np.power(f, 100.0 / gamma)
    return f


def saturation(f, amount):
    if f.ndim == 2 or not amount:
        return f
    lum = _luma(f)[..., None]
    return np.clip(lum + (f - lum) * (1 + amount / 100.0), 0, 1)


# ------------------------------------------------------------ limpieza ---------
def remove_dust(img, level, dpi):
    """Sustituye motas pequeñas y aisladas por la mediana local. Trabaja en el tipo nativo."""
    if not level:
        return img
    thr = {1: 0.16, 2: 0.11, 3: 0.075}[int(level)]
    max_area_mm2 = {1: 0.25, 2: 0.6, 3: 1.2}[int(level)]
    work, s = (img, 1.0) if dpi <= 600 else downscale(img, int(max(img.shape[:2]) * 600 / dpi))
    g = to_float(to_gray(work))
    med = to_float(to_gray(cv2.medianBlur(work, 5)))
    diff = np.abs(g - med)
    mask = (diff > thr).astype(np.uint8)
    n, lab, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    eff_dpi = dpi * s
    max_area = max(2, max_area_mm2 * (eff_dpi / 25.4) ** 2)
    keep = np.zeros(n, np.uint8)
    keep[1:] = (stats[1:, cv2.CC_STAT_AREA] <= max_area).astype(np.uint8)
    mask = keep[lab] * 255
    mask = cv2.dilate(mask, np.ones((3, 3), np.uint8))
    if s < 1:
        mask = cv2.resize(mask, (img.shape[1], img.shape[0]), interpolation=cv2.INTER_NEAREST)
    if not mask.any():
        return img
    k = 5 if dpi <= 600 else 7 if img.dtype == np.uint8 else 5
    if img.dtype == np.uint16 and k > 5:
        k = 5
    med_full = cv2.medianBlur(img, k)
    # dos pasadas para motas grandes en alta resolución
    if dpi > 600:
        med_full = cv2.medianBlur(med_full, 5)
    out = img.copy()
    m = mask > 0
    out[m] = med_full[m]
    return out


def denoise(f, strength, dpi):
    """Bilateral (preserva bordes). En imágenes grandes sólo filtra la luminancia y suaviza el color,
    que es lo que percibe el ojo y es ~3× más rápido."""
    if not strength:
        return f
    sc = 0.015 + 0.0012 * strength
    if f.ndim == 3 and f.shape[0] * f.shape[1] > 25e6:
        ycc = cv2.cvtColor(f, cv2.COLOR_BGR2YCrCb)
        ycc[..., 0] = cv2.bilateralFilter(np.ascontiguousarray(ycc[..., 0]), 5, sc, 7.5)
        sig = 0.8 + strength / 60.0
        ycc[..., 1] = cv2.GaussianBlur(ycc[..., 1], (0, 0), sig)
        ycc[..., 2] = cv2.GaussianBlur(ycc[..., 2], (0, 0), sig)
        return np.clip(cv2.cvtColor(ycc, cv2.COLOR_YCrCb2BGR), 0, 1)
    return cv2.bilateralFilter(f, 5, sc, 7.5)


def descreen(f, dpi):
    """Elimina la trama de impresión (moiré) sin emborronar texto ni bordes: se suaviza la trama y se
    recupera el original donde hay bordes reales (detectados sobre la imagen ya suavizada)."""
    sigma = max(0.6, dpi / 330.0)
    blur = cv2.GaussianBlur(f, (0, 0), sigma)
    lum = _luma(blur)
    gx = cv2.Sobel(lum, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(lum, cv2.CV_32F, 0, 1, ksize=3)
    mag = cv2.GaussianBlur(np.sqrt(gx * gx + gy * gy), (0, 0), sigma)
    ref = float(np.percentile(mag[::4, ::4], 99)) + 1e-4
    a = np.clip((mag / ref - 0.35) / 0.4, 0, 1) * 0.7  # 0 = trama (suavizar), 0.7 = borde (conservar)
    if f.ndim == 3:
        a = a[..., None]
    return blur * (1 - a) + cv2.GaussianBlur(f, (0, 0), sigma * 0.35) * a


def sharpen(f, amount, dpi):
    if not amount:
        return f
    sigma = max(0.7, dpi / 400.0)
    blur = cv2.GaussianBlur(f, (0, 0), sigma)
    return np.clip(f + (f - blur) * (amount / 100.0), 0, 1)


def document_clean(f):
    """Normaliza el fondo (papel blanco uniforme) dividiendo por el fondo estimado."""
    small, s = downscale(f, 900)
    k = max(15, int(max(small.shape[:2]) / 25) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    bg = cv2.morphologyEx(small, cv2.MORPH_CLOSE, kernel)
    bg = cv2.GaussianBlur(bg, (0, 0), k / 3)
    bg = cv2.resize(bg, (f.shape[1], f.shape[0]), interpolation=cv2.INTER_LINEAR)
    out = f / np.maximum(bg, 0.05)
    out = np.clip(out, 0, 1)
    # blanquear fondo y profundizar tinta
    out = np.clip((out - 0.08) / 0.84, 0, 1)
    out = np.power(out, 1.25)
    return out


def to_bw(img8_gray, dpi, offset=0):
    block = max(15, int(dpi / 8) | 1)
    return cv2.adaptiveThreshold(img8_gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                 cv2.THRESH_BINARY, block, 12 + offset / 5.0)


# ------------------------------------------------------------ geometría --------
def deskew_angle(img) -> float:
    """Ángulo (grados) del texto por perfil de proyección. Positivo = girar antihorario."""
    small, _ = downscale(img, 1000)  # reducir primero: con imágenes enormes no se copia la imagen completa
    small = to_uint8(to_gray(small))
    _, bw = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    if bw.mean() < 1:
        return 0.0
    h, w = bw.shape
    c = (w / 2, h / 2)

    def score(a):
        M = cv2.getRotationMatrix2D(c, a, 1.0)
        r = cv2.warpAffine(bw, M, (w, h), flags=cv2.INTER_NEAREST)
        p = r.sum(axis=1, dtype=np.float64)
        return np.var(p)

    best = max(np.arange(-6, 6.01, 0.5), key=score)
    best = max(np.arange(best - 0.5, best + 0.51, 0.1), key=score)
    return float(best) if abs(best) > 0.05 else 0.0


def rotate_any(img, angle, fill=None):
    if abs(angle) < 1e-3:
        return img
    h, w = img.shape[:2]
    M = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    if img.nbytes >= SAFE_CV_BYTES:  # > ~2 GB: por bloques (warpAffine de OpenCV se desborda)
        px = img.dtype.itemsize * (img.shape[2] if img.ndim == 3 else 1)
        return _warp_tiled(img, np.vstack([M, [0, 0, 1]]), w, h, px)
    if fill is None or not (img.ndim == 2 or img.shape[2] == 3):
        if fill is None:
            return cv2.warpAffine(img, M, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
        return cv2.warpAffine(img, M, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT,
                              borderValue=fill)  # con transparencia: las esquinas quedan transparentes
    return _rotate_page_fill(img, M)


def _rotate_page_fill(img, M):
    """Giro fino de una página SIN esquinas blancas: lo que queda descubierto se rellena con el propio borde de la
    página reflejado (mismo color, textura y manchas que el margen vecino). El reflejo se toma unos píxeles hacia
    dentro, para no copiar en la esquina la línea oscura del filo del papel, y la unión se funde suavemente."""
    h, w = img.shape[:2]
    main = cv2.warpAffine(img, M, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT_101)
    valid = cv2.warpAffine(np.full((h, w), 255, np.uint8), M, (w, h), flags=cv2.INTER_LINEAR,
                           borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    if valid.min() == 255:
        return main
    k = int(max(2, round(0.004 * min(h, w))))  # filo del papel que no se copia
    if h > 4 * k and w > 4 * k:
        sub = np.ascontiguousarray(img[k:h - k, k:w - k])
        T = np.array([[1, 0, k], [0, 1, k], [0, 0, 1]], np.float64)
        M2 = (np.vstack([M, [0, 0, 1]]) @ T)[:2]
        fill = cv2.warpAffine(sub, M2, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT_101)
    else:
        fill = main
    # peso de la imagen real: 1 dentro, 0 en lo descubierto, con una transición de unos píxeles
    r = max(1, k // 2)
    a = cv2.erode(valid, np.ones((2 * r + 1, 2 * r + 1), np.uint8))
    a = cv2.GaussianBlur(a, (0, 0), r).astype(np.float32) / 255.0
    if img.ndim == 3:
        a = a[..., None]
    out = main.astype(np.float32) * a + fill.astype(np.float32) * (1.0 - a)
    top = 65535 if img.dtype == np.uint16 else 255
    return np.clip(np.rint(out), 0, top).astype(img.dtype)


def rotate90(img, deg):
    deg = int(deg) % 360
    if deg and img.nbytes >= SAFE_CV_BYTES:  # cv2.rotate corrompe imágenes de más de ~2 GB
        return rotate90_big(img, deg)
    if deg == 90:
        return cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
    if deg == 180:
        return cv2.rotate(img, cv2.ROTATE_180)
    if deg == 270:
        return cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return img


def _order_corners(pts):
    pts = np.asarray(pts, np.float32)
    s = pts.sum(axis=1)
    d = np.diff(pts, axis=1).ravel()
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)], pts[np.argmax(s)], pts[np.argmax(d)]], np.float32)


def _estimate_bed_color(small_bgr):
    """Color (Lab) de la tapa del escáner visible alrededor de los originales, o None si no se ve."""
    h, w = small_bgr.shape[:2]
    lab = cv2.cvtColor(cv2.GaussianBlur(small_bgr, (5, 5), 0), cv2.COLOR_BGR2LAB).astype(np.float32)
    b = max(3, int(0.015 * max(h, w)))
    border = np.concatenate([lab[:b].reshape(-1, 3), lab[-b:].reshape(-1, 3),
                             lab[:, :b].reshape(-1, 3), lab[:, -b:].reshape(-1, 3)])
    chroma = np.hypot(border[:, 1] - 128, border[:, 2] - 128)
    # 1) tapa blanca: píxeles muy claros y neutros en el borde
    bright = border[(border[:, 0] > 200) & (chroma < 9)]
    if len(bright) > 0.06 * len(border):
        cand = np.median(bright, axis=0)
        if (np.linalg.norm(border - cand, axis=1) < 9).mean() > 0.06:
            return cand
    # 2) fondo de otro color (tapa retirada, cartulina): mayoría uniforme del borde
    med = np.median(border, axis=0)
    if (np.linalg.norm(border - med, axis=1) < 8).mean() > 0.55:
        return med
    return None


def _split_on_gaps(lab, box, depth=0):
    """Separa originales que quedaron juntos en una zona: busca columnas/filas casi enteras de «tapa» (claras y
    neutras, aunque con la sombra que hay entre dos fotos) en el interior de la zona. Devuelve cajas."""
    x, y, bw, bh = box
    if depth > 4 or min(bw, bh) < 40:
        return [box]
    sub = lab[y:y + bh, x:x + bw]
    gapish = (np.hypot(sub[..., 1] - 128, sub[..., 2] - 128) < 8) & (sub[..., 0] > 185)
    for axis in (0, 1):  # 0: hueco vertical (columnas), 1: hueco horizontal (filas)
        frac = gapish.mean(axis=0 if axis == 0 else 1)
        n = len(frac)
        lo, hi = int(0.08 * n), int(0.92 * n)
        idx = np.nonzero(frac[lo:hi] > 0.8)[0] + lo
        if len(idx) < 2:
            continue
        runs = np.split(idx, np.nonzero(np.diff(idx) > 1)[0] + 1)
        run = max(runs, key=len)
        a, b = int(run[0]), int(run[-1]) + 1
        if axis == 0:
            parts = [(x, y, a, bh), (x + b, y, bw - b, bh)]
        else:
            parts = [(x, y, bw, a), (x, y + b, bw, bh - b)]
        out = []
        for p_ in parts:
            out += _split_on_gaps(lab, p_, depth + 1)
        return out
    return [box]


def _rect_in_box(lab, box, min_area):
    """minAreaRect del original dentro de una caja (lo que no es tapa clara y neutra), o None."""
    x, y, bw, bh = box
    sub = lab[y:y + bh, x:x + bw]
    gapish = (np.hypot(sub[..., 1] - 128, sub[..., 2] - 128) < 8) & (sub[..., 0] > 185)
    m = (~gapish).astype(np.uint8) * 255
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    fill = np.zeros_like(m)
    cv2.drawContours(fill, cnts, -1, 255, -1)
    fill = cv2.morphologyEx(fill, cv2.MORPH_OPEN, np.ones((9, 9), np.uint8))
    cnts, _ = cv2.findContours(fill, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not cnts:
        return None
    c = max(cnts, key=cv2.contourArea)
    if cv2.contourArea(c) < min_area:
        return None
    (cx, cy), size, ang = cv2.minAreaRect(c)
    return (cx + x, cy + y), size, ang


def _refine_region(small, lab, box, min_area):
    """Dentro de una zona detectada demasiado grande: fondo = color de su propio contorno (tapa con sombra, de
    otro tono…); el original es lo distinto a ese fondo que NO toca el contorno. Devuelve un minAreaRect o None."""
    x, y, bw, bh = box
    sub = lab[y:y + bh, x:x + bw]
    if min(bw, bh) < 40:
        return None
    r = max(3, int(0.02 * max(bw, bh)))
    yy, xx = np.mgrid[0:bh, 0:bw].astype(np.float32)
    ring_mask = np.zeros((bh, bw), bool)
    ring_mask[:r] = ring_mask[-r:] = True
    ring_mask[:, :r] = ring_mask[:, -r:] = True
    ring = sub[ring_mask]
    # la sombra de la tapa es un degradado: brillo de fondo = plano ajustado al contorno (robusto: 2 pasadas)
    A = np.stack([np.ones(ring.shape[0], np.float32), xx[ring_mask] / bw, yy[ring_mask] / bh], 1)
    keep = np.ones(len(ring), bool)
    for _ in range(2):
        coef, *_ = np.linalg.lstsq(A[keep], ring[keep, 0], rcond=None)
        res = np.abs(A @ coef - ring[:, 0])
        keep = res < max(4.0, 2.5 * np.median(res))
    L_bg = coef[0] + coef[1] * xx / bw + coef[2] * yy / bh
    ab_bg = np.median(ring[keep, 1:], axis=0)
    d = np.sqrt((sub[..., 0] - L_bg) ** 2 + ((sub[..., 1:] - ab_bg) ** 2).sum(-1) * 2.0)
    spread = np.median(d[ring_mask][keep])
    thr = float(np.clip(3.0 * spread + 6, 8, 20))
    near = (d < thr).astype(np.uint8)
    n, labels = cv2.connectedComponents(near, connectivity=4)
    edge_labels = np.unique(np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]]))
    edge_labels = edge_labels[edge_labels > 0]
    fg = (~np.isin(labels, edge_labels)).astype(np.uint8) * 255
    # bordes nítidos del original ayudan a cerrar su contorno
    edges = cv2.Canny(cv2.cvtColor(small[y:y + bh, x:x + bw], cv2.COLOR_BGR2GRAY), 40, 110)
    fg = cv2.bitwise_or(fg, edges)
    fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    cnts, _ = cv2.findContours(fg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    fill = np.zeros_like(fg)
    cv2.drawContours(fill, cnts, -1, 255, -1)
    fill = cv2.morphologyEx(fill, cv2.MORPH_OPEN, np.ones((7, 7), np.uint8))
    cnts, _ = cv2.findContours(fill, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    rects = []
    for c in sorted(cnts, key=cv2.contourArea, reverse=True):
        area = cv2.contourArea(c)
        rect = cv2.minAreaRect(c)
        rect_area = max(1.0, rect[1][0] * rect[1][1])
        # claramente menor que la zona y con forma de rectángulo (fotos, tarjetas, páginas)
        if area < min_area or area > 0.85 * bw * bh or area / rect_area < 0.8:
            continue
        (cx, cy), size, ang = rect
        rects.append(((cx + x, cy + y), size, ang))
    return rects or None  # varias fotos dentro de la zona: todas


def find_photos(img, min_area_frac=0.015, max_items=12):
    """Detecta fotografías sobre la cama. Devuelve lista de polígonos (4×2) en coordenadas normalizadas."""
    small, s = downscale(img, 1000)
    small = to_uint8(small)
    if small.ndim == 2:
        small = cv2.cvtColor(small, cv2.COLOR_GRAY2BGR)
    if small.shape[2] == 4:
        small = np.ascontiguousarray(small[..., :3])
    h, w = small.shape[:2]
    bg = _estimate_bed_color(small)
    if bg is None:
        return []
    lab = cv2.cvtColor(cv2.GaussianBlur(small, (5, 5), 0), cv2.COLOR_BGR2LAB).astype(np.float32)
    dist = np.linalg.norm(lab - bg, axis=2)
    chroma = np.hypot(lab[..., 1] - 128, lab[..., 2] - 128)
    bg_chroma = float(np.hypot(bg[1] - 128, bg[2] - 128))
    if bg_chroma < 9 and bg[0] > 190:
        # tapa blanca: admite sombras suaves pero no el papel amarillento (más saturado)
        near = (dist < 9) | ((chroma < max(6.5, bg_chroma + 4)) & (lab[..., 0] > bg[0] - 18))
    else:
        near = dist < 10
    near = near.astype(np.uint8)
    # fondo = zonas del color de la tapa conectadas al borde de la cama
    n, labels = cv2.connectedComponents(near, connectivity=4)
    border_labels = np.unique(np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]]))
    border_labels = border_labels[border_labels > 0]
    bgmask = np.isin(labels, border_labels).astype(np.uint8)
    fg = (1 - bgmask) * 255
    # bordes: delimitan fotos claras sobre la tapa blanca, pero no se usan dentro del fondo amplio
    edges = cv2.Canny(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), 40, 110)
    core = cv2.erode(bgmask, np.ones((5, 5), np.uint8))
    edges[core > 0] = 0
    fg = cv2.bitwise_or(fg.astype(np.uint8), edges)
    fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    cnts, _ = cv2.findContours(fg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    fg = np.zeros_like(fg)
    cv2.drawContours(fg, cnts, -1, 255, -1)  # rellenar huecos claros dentro de cada original
    fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, np.ones((7, 7), np.uint8))
    # descartar el margen exterior (borde de la cama del CIS)
    fg[:2, :] = 0
    fg[-2:, :] = 0
    fg[:, :2] = 0
    fg[:, -2:] = 0
    cnts, _ = cv2.findContours(fg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    out = []
    for c in sorted(cnts, key=cv2.contourArea, reverse=True)[:max_items]:
        if cv2.contourArea(c) < min_area_frac * w * h:
            continue
        rect = cv2.minAreaRect(c)
        (rw, rh) = rect[1]
        if min(rw, rh) < 0.04 * max(w, h):
            continue
        # zona sospechosa (muy grande o pegada a 2+ bordes de la cama): suele ser tapa con sombra o de otro tono
        # que se confundió con el original; se busca el original DENTRO con el fondo local de esa zona
        x, y, bw_, bh_ = cv2.boundingRect(c)
        touches = (x <= 4) + (y <= 4) + (x + bw_ >= w - 4) + (y + bh_ >= h - 4)
        found = [rect]
        boxes = _split_on_gaps(lab, (x, y, bw_, bh_))
        if len(boxes) > 1:  # varios originales juntos separados por un hueco de tapa
            rects = [r_ for r_ in (_rect_in_box(lab, b_, min_area_frac * w * h) for b_ in boxes) if r_]
            if len(rects) > 1:
                found = rects
                boxes = None
        if boxes is not None and (touches >= 2 or cv2.contourArea(c) > 0.45 * w * h):
            inner = _refine_region(small, lab, (x, y, bw_, bh_), min_area_frac * w * h)
            if inner:
                found = inner
        for rect in found:
            pts = _order_corners(cv2.boxPoints(rect))
            pts[:, 0] /= w
            pts[:, 1] /= h
            out.append(pts)
    out.sort(key=lambda p: (round(p[:, 1].min() * 8), p[:, 0].min()))
    return out


def quad_outside(img_shape, quad_norm):
    """Cuánto (px) se sale el recuadro de la imagen y la tolerancia por debajo de la cual se considera dentro."""
    h, w = img_shape[:2]
    q = np.asarray(quad_norm, np.float64) * (w, h)
    over = max(-q[:, 0].min(), -q[:, 1].min(), q[:, 0].max() - (w - 1), q[:, 1].max() - (h - 1), 0.0)
    return over, max(2.0, 0.006 * max(w, h))


def extract_quad(img, quad_norm, inset_px=None, tile_rows=None):
    """Recorta y endereza un cuadrilátero (normalizado) de la imagen completa.
    Si el recuadro se sale de la imagen (más allá de un pequeño margen de redondeo), lo que queda fuera del
    escaneo se devuelve TRANSPARENTE: resultado BGRA. Sólo entonces; si no, BGR/gris normal."""
    h, w = img.shape[:2]
    over, tol = quad_outside(img.shape, quad_norm)
    q = np.asarray(quad_norm, np.float32) * np.array([w, h], np.float32)
    transparent = over > tol
    if not transparent and over > 0:  # se sale sólo por redondeo: se ajusta al borde (sin transparencia)
        q[:, 0] = np.clip(q[:, 0], 0, w - 1)
        q[:, 1] = np.clip(q[:, 1], 0, h - 1)
    if transparent:
        inset_px = 0 if inset_px is None else inset_px
    tl, tr, br, bl = q
    ow = int(round(max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl))))
    oh = int(round(max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr))))
    if inset_px is None:
        inset_px = max(1, int(0.004 * max(ow, oh)))
    dst = np.array([[-inset_px, -inset_px], [ow - 1 + inset_px, -inset_px],
                    [ow - 1 + inset_px, oh - 1 + inset_px], [-inset_px, oh - 1 + inset_px]], np.float32)
    M = cv2.getPerspectiveTransform(q, dst)
    if transparent and img.ndim == 2:
        img = cv2.cvtColor(np.ascontiguousarray(img), cv2.COLOR_GRAY2BGR)
    if transparent and img.ndim == 3 and img.shape[2] == 4:
        img = np.ascontiguousarray(img[..., :3])  # (el alfa anterior se pierde: se recalcula para este recorte)
    px_bytes = img.dtype.itemsize * (img.shape[2] if img.ndim == 3 else 1)
    out_bytes = ow * oh * (px_bytes + (img.dtype.itemsize if transparent else 0))
    if tile_rows is None and out_bytes < SAFE_CV_BYTES and img.nbytes < SAFE_CV_BYTES:
        if not transparent:
            return cv2.warpPerspective(img, M, (ow, oh), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
        white = (65535 if img.dtype == np.uint16 else 255,) * 3
        rgb = cv2.warpPerspective(img, M, (ow, oh), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT,
                                  borderValue=white)
        a = cv2.warpPerspective(np.full((h, w), 255, np.uint8), M, (ow, oh), flags=cv2.INTER_LINEAR,
                                borderMode=cv2.BORDER_CONSTANT, borderValue=0)
        return _with_alpha(rgb, a)
    return _warp_tiled(img, M, ow, oh, px_bytes, tile_rows, transparent)


def _with_alpha(bgr, a8):
    a = a8.astype(bgr.dtype) * 257 if bgr.dtype == np.uint16 else a8
    return np.dstack([bgr, a])


def has_alpha(img):
    return img is not None and img.ndim == 3 and img.shape[2] == 4


# OpenCV usa enteros de 32 bits en varias operaciones: con imágenes de más de ~2 GB (p. ej. un recorte de dos fotos
# a 4800 ppp) warpPerspective escribe las filas desplazadas a partir de ese punto (franjas moradas). Por encima de
# este tamaño se trabaja por bloques.
SAFE_CV_BYTES = 1_500_000_000


def _warp_tiled(img, M, ow, oh, px_bytes, tile_rows=None, transparent=False):
    """warpPerspective por bloques de filas de salida: cada bloque lee sólo la zona del original que necesita.
    transparent=True: lo que cae fuera de la imagen queda transparente (salida BGRA)."""
    from .scanner import _big_array
    h, w = img.shape[:2]
    ch = img.shape[2] if img.ndim == 3 else 1
    out = _big_array((oh, ow, ch + 1) if transparent else (oh, ow) + img.shape[2:], img.dtype)
    white = (65535 if img.dtype == np.uint16 else 255,) * max(3, ch)
    Minv = np.linalg.inv(M)
    rows = tile_rows or max(32, int(256_000_000 // max(1, ow * px_bytes)))
    pad = 6  # vecinos que necesita la interpolación cúbica
    for y0 in range(0, oh, rows):
        y1 = min(oh, y0 + rows)
        c = np.array([[0, y0, 1], [ow, y0, 1], [0, y1, 1], [ow, y1, 1]], np.float64) @ Minv.T
        c = c[:, :2] / c[:, 2:3]
        sx0 = int(np.clip(np.floor(c[:, 0].min()) - pad, 0, w - 1))
        sx1 = int(np.clip(np.ceil(c[:, 0].max()) + pad, sx0 + 1, w))
        sy0 = int(np.clip(np.floor(c[:, 1].min()) - pad, 0, h - 1))
        sy1 = int(np.clip(np.ceil(c[:, 1].max()) + pad, sy0 + 1, h))
        sub = np.ascontiguousarray(img[sy0:sy1, sx0:sx1])
        # coordenadas del bloque: salida desplazada -y0; entrada desplazada (+sx0, +sy0)
        Mb = np.array([[1, 0, 0], [0, 1, -y0], [0, 0, 1]], np.float64) @ M @ \
            np.array([[1, 0, sx0], [0, 1, sy0], [0, 0, 1]], np.float64)
        if not transparent:
            out[y0:y1] = cv2.warpPerspective(sub, Mb, (ow, y1 - y0), flags=cv2.INTER_CUBIC,
                                             borderMode=cv2.BORDER_REPLICATE)
            continue
        # fuera de la imagen: blanco transparente. Los bordes del bloque que NO son borde de la imagen se
        # extienden repitiendo (son interiores) y el alfa los marca como opacos.
        rgb = cv2.warpPerspective(sub, Mb, (ow, y1 - y0), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
        # máscara: borde de 0 SÓLO en los lados que son borde real de la imagen; los bordes interiores del bloque
        # se repiten (siguen opacos)
        pl, pt, pr, pb = int(sx0 == 0), int(sy0 == 0), int(sx1 == w), int(sy1 == h)
        m = np.pad(np.full((sy1 - sy0, sx1 - sx0), 255, np.uint8), ((pt, pb), (pl, pr)), constant_values=0)
        Mm = Mb @ np.array([[1, 0, -pl], [0, 1, -pt], [0, 0, 1]], np.float64)
        a = cv2.warpPerspective(m, Mm, (ow, y1 - y0), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        if rgb.ndim == 2:
            rgb = cv2.cvtColor(rgb, cv2.COLOR_GRAY2BGR)
        rgb[a == 0] = white[:rgb.shape[2]]
        out[y0:y1] = _with_alpha(rgb, a)
    return out


# ------------------------------------------------------------ orientación -------
def detect_orientation(img, min_conf=3.0):
    """Giro (0/90/180/270, en sentido horario) que deja el texto derecho, según el detector de orientación
    de Tesseract (OSD). Devuelve (grados, confianza); (0, 0) si no hay texto suficiente o falta Tesseract."""
    import os
    import re
    import subprocess
    import tempfile
    from .export import find_tesseract
    exe = find_tesseract()
    if not exe:
        return 0, 0.0
    small, _ = downscale(img, 1800)
    small = to_uint8(to_gray(small))
    fd, p = tempfile.mkstemp(suffix=".png", prefix="osd_")
    os.close(fd)
    try:
        cv2.imwrite(p, small)
        r = subprocess.run([exe, p, "stdout", "--psm", "0"], capture_output=True, text=True, timeout=30,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        rot = re.search(r"Rotate:\s*(\d+)", r.stdout or "")
        conf = re.search(r"Orientation confidence:\s*([\d.]+)", r.stdout or "")
        if not rot or not conf:
            return 0, 0.0
        deg, c = int(rot.group(1)) % 360, float(conf.group(1))
        return (deg, c) if c >= min_conf else (0, c)  # c se devuelve siempre: indica si hay texto
    except Exception:  # noqa: BLE001
        return 0, 0.0
    finally:
        try:
            os.remove(p)
        except OSError:
            pass


_ROT_CODES = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
_FACE_NET = None
YUNET = "face_detection_yunet_2023mar.onnx"  # detector de caras oficial de OpenCV (opencv_zoo, licencia MIT)


def _face_detector():
    global _FACE_NET
    if _FACE_NET is None:
        import os
        import sys
        here = os.path.dirname(os.path.abspath(__file__))
        for d in (os.path.join(here, "models"), os.path.join(getattr(sys, "_MEIPASS", ""), "scanstudio", "models")):
            p = os.path.join(d, YUNET)
            if os.path.isfile(p) and hasattr(cv2, "FaceDetectorYN"):
                try:
                    _FACE_NET = cv2.FaceDetectorYN.create(p, "", (320, 320), 0.7, 0.3, 50)
                except cv2.error:
                    _FACE_NET = False
                break
        else:
            _FACE_NET = False
    return _FACE_NET or None


def _faces_score(bgr):
    """Confianza de la mejor cara encontrada. El detector también «ve» caras al revés, pero con bastante menos
    confianza (p. ej. 0,72 frente a 0,93 derecha): la orientación con la cara más segura es la correcta."""
    net = _face_detector()
    if net is None:
        return 0.0
    h, w = bgr.shape[:2]
    net.setInputSize((w, h))
    _, faces = net.detect(np.ascontiguousarray(bgr))
    if faces is None or not len(faces):
        return 0.0
    side = float(max(h, w))
    big = [f for f in faces if max(f[2], f[3]) >= 0.02 * side]  # ignorar «caras» diminutas (texturas)
    return float(max((f[14] for f in big), default=0.0))


def _text_score(gray, exe, lang):
    """Palabras reconocidas con confianza ≥ 60 (ponderadas por longitud) en una orientación. Sólo cuentan las
    palabras horizontales: Tesseract también lee renglones verticales (en la vista girada al revés)."""
    import os
    import subprocess
    import tempfile
    fd, p = tempfile.mkstemp(suffix=".png", prefix="ori_")
    os.close(fd)
    try:
        cv2.imwrite(p, gray)
        r = subprocess.run([exe, p, "stdout", "--psm", "3", "-l", lang, "--dpi", "150", "tsv"], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=60,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        s = 0.0
        for line in (r.stdout or "").splitlines()[1:]:
            c = line.split("\t")
            if len(c) >= 12 and c[11].strip():
                word = c[11].strip()
                if float(c[10]) >= 60 and sum(ch.isalpha() for ch in word) >= 3 and int(c[8]) >= int(c[9]):
                    s += float(c[10]) * len(word)
        return s
    except Exception:  # noqa: BLE001
        return 0.0
    finally:
        try:
            os.remove(p)
        except OSError:
            pass


def rotate90_big(img, deg):
    """Giro de 90/180/270° (horario) de una imagen enorme, por bloques de filas (memoria acotada)."""
    deg %= 360
    if not deg:
        return img
    from .scanner import _big_array
    h, w = img.shape[:2]
    shape = (h, w) if deg == 180 else (w, h)
    out = _big_array(shape + img.shape[2:], img.dtype)
    step = 1024
    for i0 in range(0, h, step):
        i1 = min(h, i0 + step)
        blk = np.ascontiguousarray(img[i0:i1])
        if deg == 90:      # horario: la fila i pasa a la columna h-1-i
            out[:, h - i1:h - i0] = np.rot90(blk, -1)
        elif deg == 270:   # antihorario: la fila i pasa a la columna i
            out[:, i0:i1] = np.rot90(blk, 1)
        else:
            out[h - i1:h - i0] = blk[::-1, ::-1]
    return out


def orient_any(img, hint=0, info=None):
    """Orientación automática también para imágenes enormes (se analiza una copia reducida)."""
    if img.shape[0] * img.shape[1] <= HUGE_PIXELS:
        return None
    step = int(np.ceil(max(img.shape[:2]) / 2400))
    deg, why = auto_orientation(np.ascontiguousarray(img[::step, ::step]))
    if not why and hint:
        deg, why = int(hint) % 360, "como en la vista previa"
    if info is not None:
        info["rot"] = int(deg)
        info["why"] = why
    return (rotate90_big(img, deg), f"girada {deg}° ({why})") if deg else (img, "")


def auto_orientation(img, dpi=None):
    """Giro horario (0/90/180/270) que deja el original DERECHO a la vista. Combina: caras (fotos de personas),
    detector de orientación de Tesseract y, si duda, lectura del texto en las 4 orientaciones.
    Devuelve (grados, motivo); (0, "") si no hay pistas suficientes."""
    gray = to_uint8(to_gray(img))
    # caras: en la cama completa y en cada foto detectada (la cara es mayor respecto a la imagen)
    base, _ = downscale(to_uint8(img), 1400)
    if base.ndim == 3 and base.shape[2] == 4:
        base = base[..., :3]
    base = np.ascontiguousarray(base if base.ndim == 3 else cv2.cvtColor(base, cv2.COLOR_GRAY2BGR))
    try:
        quads = find_photos(base)[:4]
    except Exception:  # noqa: BLE001
        quads = []
    # varias escalas: una cara al revés baja mucho de confianza al reducir; la derecha se mantiene
    face = {k: 0.0 for k in (0, 90, 180, 270)}
    scales = (700, 1000, 1400)
    for side in scales:
        small, _ = downscale(base, side)
        views = [np.ascontiguousarray(small)]
        for q in quads:
            c = extract_quad(small, q)
            if min(c.shape[:2]) >= 60:
                views.append(np.ascontiguousarray(c))
        for k in face:
            face[k] += max(_faces_score(v if k == 0 else cv2.rotate(v, _ROT_CODES[k])) for v in views) / len(scales)
    best = max(face, key=face.get)
    others = max(v for k, v in face.items() if k != best)
    if face[best] >= 0.8 and face[best] >= others + 0.08:  # cara derecha clara y bastante más segura
        return best, "cara"
    # texto: detector OSD de Tesseract
    deg, conf = detect_orientation(img)
    if deg or conf >= 3.0:
        return deg, "texto"
    from .export import find_tesseract, tesseract_langs
    exe = find_tesseract()
    if not exe:
        return 0, ""
    langs = tesseract_langs(exe)
    lang = "+".join(l for l in ("spa", "eng") if l in langs) or "eng"
    # a ~150 ppp (si se conoce la resolución) y como mucho 2400 px
    scale = min(1.0, 150.0 / dpi) if dpi else 1.0
    t = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else gray
    t, _ = downscale(t, 2400)
    t = np.ascontiguousarray(t)
    views = [t]
    if img.ndim == 3 and img.shape[2] >= 3:
        # papel de color (p. ej. una tapa roja): en gris el texto negro pierde contraste; en el canal más claro
        # de cada punto el papel queda casi blanco y la tinta sigue oscura
        v = to_uint8(np.ascontiguousarray(img[..., :3].max(axis=2)))
        v = cv2.resize(v, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else v
        views.append(np.ascontiguousarray(downscale(v, 2400)[0]))
    total = {k: 0.0 for k in (0, 90, 180, 270)}
    for t in views:  # las lecturas de las dos vistas se suman
        for k in total:
            total[k] += _text_score(t if k == 0 else cv2.rotate(t, _ROT_CODES[k]), exe, lang)
        best = max(total, key=total.get)
        others = max(v for k, v in total.items() if k != best)
        if total[best] >= 1500 and total[best] >= 2.0 * others:
            return best, "texto"
        if total[best] >= 600 and others <= 0.15 * total[best]:  # poco texto (p. ej. una tapa), pero sólo derecho
            return best, "texto"
    return 0, ""


def book_rotation(pages, spine_axis, hint=0):
    """Giro horario común a las dos páginas de un libro abierto para verlo DERECHO.
    spine_axis: "h" si en el escaneo el lomo es horizontal (páginas una encima de otra) → sólo 90° o 270°;
    "v" si el lomo es vertical (páginas lado a lado) → sólo 0° o 180°. Las pistas (texto, caras) de AMBAS
    páginas deciden entre los dos giros posibles. Devuelve (grados, motivo); motivo "" si no hubo pistas."""
    cands = (90, 270) if spine_axis == "h" else (0, 180)
    views = []
    for im in pages:
        small, _ = downscale(to_uint8(im), 1800)
        if small.ndim == 3 and small.shape[2] == 4:
            small = small[..., :3]
        views.append(np.ascontiguousarray(small))
    # 1) detector de orientación de Tesseract en cada página (votos ponderados por su confianza)
    votes = {c: 0.0 for c in cands}
    for v in views:
        deg, conf = detect_orientation(v)
        if conf >= 3.0 and deg in votes:
            votes[deg] += conf
    a, b = cands
    if max(votes.values()) > 0 and max(votes.values()) >= 1.5 * min(votes.values()):
        return (a if votes[a] >= votes[b] else b), "texto"
    # 2) caras (fotografías en la página)
    face = {c: 0.0 for c in cands}
    for v in views:
        bgr = v if v.ndim == 3 else cv2.cvtColor(v, cv2.COLOR_GRAY2BGR)
        bgr, _ = downscale(bgr, 1000)
        for c in cands:
            face[c] = max(face[c], _faces_score(np.ascontiguousarray(bgr if c == 0 else cv2.rotate(bgr, _ROT_CODES[c]))))
    if max(face.values()) >= 0.8 and abs(face[a] - face[b]) >= 0.08:
        return (a if face[a] > face[b] else b), "cara"
    # 3) lectura del texto en los dos giros posibles
    from .export import find_tesseract, tesseract_langs
    exe = find_tesseract()
    if exe:
        langs = tesseract_langs(exe)
        lang = "+".join(l for l in ("spa", "eng") if l in langs) or "eng"
        txt = {c: 0.0 for c in cands}
        for v in views:
            g = to_gray(v)
            g, _ = downscale(g, 1600)
            for c in cands:
                txt[c] += _text_score(np.ascontiguousarray(g if c == 0 else cv2.rotate(g, _ROT_CODES[c])), exe, lang)
        if max(txt.values()) >= 600 and max(txt.values()) >= 1.6 * min(txt.values()):
            return (a if txt[a] > txt[b] else b), "texto"
    # sin pistas: como la vista previa si encaja; si no, el giro habitual de un libro puesto de lado en la cama
    if int(hint) % 360 in cands:
        return int(hint) % 360, "vista previa"
    return cands[0], ""


def book_page_order(spine_axis, rot):
    """Orden de lectura de las dos mitades (0 = arriba/izquierda en el escaneo) tras girar el libro `rot`° en
    sentido horario: primero la página que queda a la IZQUIERDA. Devuelve [índice primero, índice segundo]."""
    d0 = (0.0, -1.0) if spine_axis == "h" else (-1.0, 0.0)  # centro de la mitad 0 respecto al lomo
    x, y = d0
    for _ in range((int(rot) % 360) // 90):
        x, y = -y, x  # giro horario de 90° (eje y hacia abajo)
    return [0, 1] if x < 0 else [1, 0]


def straighten_and_orient(img, deskew="auto", orient=True, hint=0, info=None):
    """Recorte «inteligente»: gira 90/180/270° si el texto lo indica y endereza la inclinación fina.
    deskew="auto": sólo si se detectó texto (en fotos sin texto el enderezado por renglones no es fiable).
    Devuelve (imagen, descripción de lo aplicado)."""
    notes = []
    deg, why = auto_orientation(img) if orient else (0, "")
    if orient and not why and hint:  # la imagen sola no da pistas (p. ej. sólo media cara): como la vista previa
        deg, why = int(hint) % 360, "vista previa"
    has_text = why == "texto"
    if deskew == "auto" and not has_text:
        has_text = detect_orientation(img)[1] >= 3.0
    if orient and deg:
        img = rotate90(img, deg)
        notes.append(f"girada {deg}°" + (" (como en la vista previa)" if why == "vista previa" else ""))
    if info is not None:
        info["rot"] = int(deg) if orient else 0
        info["why"] = why if orient else ""
    if (deskew is True or (deskew == "auto" and has_text)) and img.nbytes < SAFE_CV_BYTES:
        ang = deskew_angle(img)
        if abs(ang) >= 0.2:
            fill = 255 if img.dtype == np.uint8 else 65535
            img = rotate_any(img, ang, fill=(fill, fill, fill) if img.ndim == 3 else fill)
            notes.append(f"enderezada {ang:+.1f}°")
            if info is not None:
                info["skew"] = float(ang)
    return img, ", ".join(notes)


def recrop(src, quad, rot=0, skew=0.0):
    """Vuelve a recortar una página desde su escaneo original (edición manual del recorte después)."""
    full = np.allclose(np.asarray(quad, np.float64), [[0, 0], [1, 0], [1, 1], [0, 1]], atol=1e-6)
    img = src if full else extract_quad(src, quad, inset_px=0)  # recuadro completo: sin remuestrear
    if rot:
        img = rotate90(img, rot)
    if skew and abs(skew) >= 0.05:
        fill = 255 if img.dtype == np.uint8 else 65535
        ch = img.shape[2] if img.ndim == 3 else 1
        img = rotate_any(img, skew, fill=(fill,) * 3 + ((0,) if ch == 4 else ()) if ch >= 3 else fill)
    return img


# ------------------------------------------------------------ color rápido -----
def _fuse_tiled(g8, c8):
    """fuse_luma_chroma para imágenes enormes: alineación y curva de tono sobre copias reducidas, y el color
    se amplía y funde por bloques de filas (memoria acotada, sin operaciones de OpenCV de más de ~2 GB)."""
    from .scanner import _big_array
    H, W = g8.shape[:2]
    ch, cw = c8.shape[:2]
    step = int(np.ceil(max(H, W) / 1500))
    a8 = np.ascontiguousarray(g8[::step, ::step])
    sz = (a8.shape[1], a8.shape[0])
    c_small = cv2.resize(c8, sz, interpolation=cv2.INTER_AREA)
    Ls = cv2.cvtColor(c_small, cv2.COLOR_BGR2YCrCb)[..., 0]
    win = cv2.createHanningWindow(sz, cv2.CV_32F)
    (dx, dy), _ = cv2.phaseCorrelate(Ls.astype(np.float32), a8.astype(np.float32), win)
    if abs(dx) > 0.02 * sz[0] or abs(dy) > 0.02 * sz[1]:
        dx = dy = 0.0
    Ls = cv2.warpAffine(Ls, np.float32([[1, 0, dx], [0, 1, dy]]), sz, borderMode=cv2.BORDER_REPLICATE)
    dx, dy = dx * W / sz[0], dy * H / sz[1]
    gs = a8.ravel().astype(np.int32)
    cnt = np.bincount(gs, minlength=256).astype(np.float64)
    tot = np.bincount(gs, weights=Ls.ravel().astype(np.float64), minlength=256)
    lvl = np.arange(256)
    have = cnt > 3
    if have.sum() >= 8:
        lut = np.interp(lvl, lvl[have], tot[have] / cnt[have])
        lut = np.convolve(np.pad(lut, 4, mode="edge"), np.ones(9) / 9, mode="valid")
        lut = np.maximum.accumulate(lut)
    else:
        lut = lvl.astype(np.float64)
    lut8 = np.clip(lut + 0.5, 0, 255).astype(np.uint8)
    out = _big_array((H, W, 3), np.uint8)
    rx, ry = cw / W, ch / H
    rows = max(64, int(200_000_000 // (W * 3)))
    for y0 in range(0, H, rows):
        y1 = min(H, y0 + rows)
        # píxel (x, y) del bloque <- color original en ((x+.5-dx)·rx-.5, (y+y0+.5-dy)·ry-.5)  (= resize + traslación)
        M = np.float64([[rx, 0, (0.5 - dx) * rx - 0.5], [0, ry, (y0 + 0.5 - dy) * ry - 0.5]])
        up = cv2.warpAffine(c8, M, (W, y1 - y0), flags=cv2.INTER_CUBIC | cv2.WARP_INVERSE_MAP,
                            borderMode=cv2.BORDER_REPLICATE)
        ycc = cv2.cvtColor(up, cv2.COLOR_BGR2YCrCb)
        ycc[..., 0] = lut8[np.asarray(g8[y0:y1])]
        out[y0:y1] = cv2.cvtColor(ycc, cv2.COLOR_YCrCb2BGR)
    return out


def fuse_luma_chroma(gray_hr: np.ndarray, color_lr: np.ndarray) -> np.ndarray:
    """Color de alta resolución a partir de dos pasadas: gris en alta resolución (detalle)
    + color en baja resolución (crominancia). Devuelve BGR uint8 del tamaño de `gray_hr`."""
    g8 = to_uint8(gray_hr)
    c8 = to_uint8(color_lr)
    if c8.ndim == 2:
        c8 = cv2.cvtColor(c8, cv2.COLOR_GRAY2BGR)
    H, W = g8.shape[:2]
    if H * W * 3 >= SAFE_CV_BYTES:  # resultado de varios GB: por bloques (OpenCV falla pasados ~2 GB)
        return _fuse_tiled(g8, np.ascontiguousarray(c8))
    up = cv2.resize(c8, (W, H), interpolation=cv2.INTER_CUBIC)
    lab = cv2.cvtColor(up, cv2.COLOR_BGR2YCrCb)  # Y (luma) se corresponde directamente con el gris
    L_low = lab[..., 0].astype(np.float32)
    # 1) alineación subpíxel (traslación) entre las dos pasadas: correlación de fase en el centro
    s = min(1.0, 1500.0 / max(H, W))
    a = cv2.resize(g8, None, fx=s, fy=s, interpolation=cv2.INTER_AREA).astype(np.float32)
    b = cv2.resize(L_low.astype(np.uint8), (a.shape[1], a.shape[0]), interpolation=cv2.INTER_AREA).astype(np.float32)
    win = cv2.createHanningWindow((a.shape[1], a.shape[0]), cv2.CV_32F)
    (dx, dy), _ = cv2.phaseCorrelate(b, a, win)
    dx, dy = dx / s, dy / s
    if abs(dx) > 0.02 * W or abs(dy) > 0.02 * H:  # desplazamiento absurdo: no confiar
        dx = dy = 0.0
    M = np.float32([[1, 0, dx], [0, 1, dy]])
    lab = cv2.warpAffine(lab, M, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    L_low = lab[..., 0].astype(np.float32)
    # 2) igualar el tono del gris (otra iluminación del CIS) con la luma del color: curva aprendida
    #    (gris medio por nivel → luma media), monótona y suavizada.
    sz = (int(round(W * s)), int(round(H * s)))
    gs = cv2.resize(g8, sz, interpolation=cv2.INTER_AREA).ravel().astype(np.int32)
    ls = cv2.resize(L_low, sz, interpolation=cv2.INTER_AREA).ravel()
    cnt = np.bincount(gs, minlength=256).astype(np.float64)
    tot = np.bincount(gs, weights=ls, minlength=256)
    lvl = np.arange(256)
    have = cnt > 3
    if have.sum() >= 8:
        lut = np.interp(lvl, lvl[have], tot[have] / cnt[have])
        lut = np.convolve(np.pad(lut, 4, mode="edge"), np.ones(9) / 9, mode="valid")
        lut = np.maximum.accumulate(lut)
    else:
        lut = lvl.astype(np.float64)
    L_hr = np.clip(lut[g8] + 0.5, 0, 255).astype(np.uint8)
    lab[..., 0] = L_hr
    return cv2.cvtColor(lab, cv2.COLOR_YCrCb2BGR)


# ------------------------------------------------------------ canalización -----
def process(img: np.ndarray, adj: dict, color: str = "color", dpi: int = 300, geometric: bool = True,
            color_ref: dict | None = None, ref_out: dict | None = None) -> np.ndarray:
    """Aplica los ajustes. Devuelve el mismo tipo de dato (uint8/uint16), o uint8 binario en modo B/N.

    color_ref: parámetros de color fijados (bloqueo de color). Si se indica, las correcciones
               automáticas no se recalculan y todas las imágenes reciben la misma corrección.
    ref_out:   diccionario que recibe los parámetros calculados (para fijar una referencia).
    """
    if img is None:
        return img
    if has_alpha(img):  # recorte con zona transparente: se procesa el color y el alfa acompaña la geometría
        a = img[..., 3]
        out = process(np.ascontiguousarray(img[..., :3]), adj, color, dpi, geometric=False, color_ref=color_ref,
                      ref_out=ref_out)
        if out.ndim == 2:
            out = cv2.cvtColor(out, cv2.COLOR_GRAY2BGR)
        if out.dtype != a.dtype:
            a = (a >> 8).astype(np.uint8) if out.dtype == np.uint8 else a.astype(np.uint16) * 257
        merged = np.dstack([out, a])
        if geometric:
            full = 65535 if merged.dtype == np.uint16 else 255
            if adj.get("deskew"):
                ang = deskew_angle(merged[..., :3])
                if ang:
                    merged = rotate_any(merged, ang, fill=(full, full, full, 0))
            if adj.get("angle"):  # enderezado manual (positivo = horario)
                merged = rotate_any(merged, -float(adj["angle"]), fill=(full, full, full, 0))
            if adj.get("rotate"):
                merged = rotate90(merged, adj["rotate"])
        return merged
    dtype = img.dtype
    work = img
    if color in ("gray", "bw") and work.ndim == 3:
        work = cv2.cvtColor(work, cv2.COLOR_BGR2GRAY)
    if adj.get("dust"):
        work = remove_dust(work, adj["dust"], dpi)
    if adj.get("scratches"):
        from .restore import remove_scratches
        work = remove_scratches(work, adj["scratches"], dpi)
    tonal = any(adj.get(k) for k in ("descreen", "denoise", "restore_color", "auto_levels", "white_balance",
                                         "saturation", "doc_clean", "sharpen", "gutter", "brightness", "contrast"))
    tonal = tonal or adj.get("gamma", 100) != 100
    if not tonal:
        # sin ajustes de tono: nada de float32 (a 4800 ppp ahorra varios GB de memoria)
        return _geometry_and_mode(work, adj, color, dpi, geometric)
    f = to_float(work)
    if adj.get("gutter"):
        from .restore import flatten_illumination
        f = flatten_illumination(f)
    if adj.get("descreen"):
        f = descreen(f, dpi)
    if adj.get("denoise"):
        f = denoise(f, adj["denoise"], dpi)
    ref = color_ref or {}
    learned = {}
    if adj.get("restore_color"):
        f, learned["restore"] = restore_color(f, params=ref.get("restore"))
    elif adj.get("auto_levels"):
        f, learned["levels"] = auto_levels(f, params=ref.get("levels"))
    if adj.get("white_balance"):
        f, learned["wb"] = white_balance(f, params=ref.get("wb"))
    if color_ref is not None:
        # Corrección activada después de fijar la referencia: se incorpora a la referencia compartida
        # para que todas las imágenes siguientes usen exactamente el mismo valor.
        for k, v in learned.items():
            color_ref.setdefault(k, v)
    if ref_out is not None:
        ref_out.update(learned)
    f = tone(f, adj.get("brightness", 0), adj.get("contrast", 0), adj.get("gamma", 100))
    f = saturation(f, adj.get("saturation", 0))
    if adj.get("doc_clean"):
        f = document_clean(f)
    if adj.get("sharpen"):
        f = sharpen(f, adj["sharpen"], dpi)
    out = from_float(f, dtype)
    del f
    return _geometry_and_mode(out, adj, color, dpi, geometric)


HUGE_PIXELS = 400_000_000  # p. ej. una página completa a 4800 ppp (2 200 Mpx): se procesa por franjas


def process_any(img, adj, color="color", dpi=300, color_ref=None, notes=None):
    """Como process(), pero las imágenes enormes se procesan por franjas de filas leídas del disco (memoria
    acotada). Los parámetros automáticos de color se calculan UNA vez sobre una copia reducida y se aplican
    iguales a todas las franjas (mismo mecanismo que el bloqueo de color): no hay saltos de tono."""
    if img is None or img.shape[0] * img.shape[1] <= HUGE_PIXELS:
        return process(img, adj, color, dpi, color_ref=color_ref)
    from .scanner import _big_array
    h, w = img.shape[:2]
    step = int(np.ceil(max(h, w) / 4000))
    small = np.ascontiguousarray(img[::step, ::step])
    learned = {}
    ref = dict(color_ref) if color_ref else None
    process(small, adj, color, max(50, dpi // step), geometric=False, color_ref=ref, ref_out=learned)
    params = dict(color_ref or {})
    params.update({k: v for k, v in learned.items() if k not in params})
    if notes is not None and any(adj.get(k) for k in ("deskew", "dewarp")):
        notes.append("Imagen muy grande: se omitió el enderezado fino/aplanado (el giro de 90/180/270° sí se aplica).")
    pad, rows = 64, 2048
    out = None
    for s0 in range(0, h, rows):
        s1 = min(h, s0 + rows)
        a0, a1 = max(0, s0 - pad), min(h, s1 + pad)  # margen: filtros de vecindad sin costuras
        r = process(np.ascontiguousarray(img[a0:a1]), adj, color, dpi, geometric=False, color_ref=dict(params))
        if out is None:
            out = _big_array((h, w) + r.shape[2:], r.dtype)
        out[s0:s1] = r[s0 - a0:s0 - a0 + (s1 - s0)]
    if adj.get("angle"):  # enderezado manual: por bloques (sin el límite de ~2 GB de OpenCV)
        out = rotate_any(out, -float(adj["angle"]))
    if adj.get("rotate"):  # giro manual (↺/↻) por bloques
        out = rotate90_big(out, adj["rotate"])
    return out


def _geometry_and_mode(out, adj, color, dpi, geometric):
    dtype = out.dtype
    if geometric:
        if adj.get("dewarp"):
            from .restore import dewarp_text
            out, _ = dewarp_text(out)
        if adj.get("deskew"):
            ang = deskew_angle(out)
            if ang:
                fill = 255 if dtype == np.uint8 else 65535
                out = rotate_any(out, ang, fill=(fill, fill, fill) if out.ndim == 3 else fill)
        if adj.get("angle"):  # enderezado manual en grados (positivo = sentido horario)
            fill = 255 if dtype == np.uint8 else 65535
            out = rotate_any(out, -float(adj["angle"]), fill=(fill, fill, fill) if out.ndim == 3 else fill)
        if adj.get("rotate"):
            out = rotate90(out, adj["rotate"])
    if color == "bw":
        g8 = to_uint8(to_gray(out))
        out = to_bw(g8, dpi, adj.get("bw_threshold", 0))
    return out
