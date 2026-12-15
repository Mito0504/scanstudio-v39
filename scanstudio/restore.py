"""Restauración de originales antiguos: doble pasada girada, rayas y grietas, libros (páginas dobles,
sombra del lomo y curvatura de líneas). Todas las funciones aceptan uint8 o uint16 y devuelven el mismo tipo."""
from __future__ import annotations

import cv2
import numpy as np

from .imgio import downscale, from_float, to_float, to_gray, to_uint8


# ============================================================ doble pasada 180° ===
def combine_rotated_pair(a: np.ndarray, b: np.ndarray, progress=None):
    """Combina dos escaneos del mismo original, el segundo con la foto girada 180°.

    La luz del sensor CIS llega de lados opuestos en cada pasada: la textura del papel (seda, perla),
    los reflejos y el relieve se invierten y se cancelan al promediar. El polvo, que sólo aparece en una
    de las dos pasadas, se descarta eligiendo el píxel más coherente con su entorno.
    Devuelve (imagen_combinada, informe)."""
    from . import stitching
    if progress:
        progress("Alineando la segunda pasada…")
    b = cv2.rotate(b, cv2.ROTATE_180)
    ta = stitching.prepare_tile(a)
    tb = stitching.prepare_tile(b)
    scale = min(1.0, stitching.REG_MAX_SIDE / max(max(ta.image.shape[:2]), max(tb.image.shape[:2])))
    fa, fb = stitching._Feat(ta, scale), stitching._Feat(tb, scale)
    M, inl = stitching._match(fa, fb)  # tb -> ta
    if M is None:
        raise ValueError("No se pudo alinear la segunda pasada: ¿se giró la foto 180° y quedó dentro del área?")
    ref_scale = min(1.0, 2 * scale)
    M, _ = stitching._refine_ecc(ta, tb, M, ref_scale)
    # coordenadas de recorte -> coordenadas de las imágenes completas
    Oa = np.array([[1, 0, -ta.offset[0]], [0, 1, -ta.offset[1]], [0, 0, 1]], np.float64)
    Ob = np.array([[1, 0, -tb.offset[0]], [0, 1, -tb.offset[1]], [0, 0, 1]], np.float64)
    full = np.linalg.inv(Oa) @ np.vstack([M, [0, 0, 1]]) @ Ob
    h, w = a.shape[:2]
    bw = cv2.warpAffine(b, full[:2], (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)
    valid = cv2.warpAffine(np.full(b.shape[:2], 255, np.uint8), full[:2], (w, h), flags=cv2.INTER_NEAREST)
    valid = cv2.erode(valid, np.ones((5, 5), np.uint8)) > 0
    if progress:
        progress("Quitando polvo y rayas comparando las dos pasadas…")
    # La 1.ª pasada se conserva INTACTA: no se promedia (promediar dos escaneos con medio píxel de desajuste
    # suaviza toda la imagen). Sólo se sustituyen los píxeles que la comparación física demuestra que son un
    # defecto: el polvo/las rayas proyectan sombra distinta según de qué lado llega la luz del CIS (o están en
    # el cristal, que no gira con la foto), así que aparecen en una sola pasada.
    fa_, fb_ = to_float(a), to_float(bw)
    ga, gb = _lum(fa_), _lum(fb_)
    diff = np.abs(ga - gb)
    # en los bordes con contraste el desajuste subpíxel también produce diferencias: no son defectos
    lum8 = to_uint8(from_float((ga + gb) * 0.5, np.uint16))
    grad = cv2.morphologyEx(lum8, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)).astype(np.float32) / 255.0
    defect = (diff > 0.07 + 0.6 * grad) & valid
    # sólo motas y trazos (no zonas grandes, que serían un reflejo o un desajuste)
    n, lab, stats, _ = cv2.connectedComponentsWithStats(defect.astype(np.uint8), connectivity=8)
    if n > 1:
        dpi_guess = max(a.shape[:2]) / 11.0  # (≈ ppp si la foto ocupa la cama; sólo para dar un orden de tamaño)
        max_area = max(30, (2.0 / 25.4 * dpi_guess) ** 2)  # ~2 mm²
        w_, h_ = stats[1:, cv2.CC_STAT_WIDTH], stats[1:, cv2.CC_STAT_HEIGHT]
        area = stats[1:, cv2.CC_STAT_AREA]
        thin = area <= 0.35 * w_ * h_  # trazo alargado/delgado (raya)
        keep = np.zeros(n, bool)
        keep[1:] = (area <= max_area) | thin
        defect = keep[lab]
    defect = cv2.dilate(defect.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0  # incluye el halo del defecto
    # en el defecto, la pasada más clara en zonas claras / más oscura… = la que menos se aparta del entorno
    ref = cv2.medianBlur(lum8, 5).astype(np.float32) / 255.0
    use_b = np.abs(gb - ref) < np.abs(ga - ref)
    replace = defect & use_b
    out = np.where((replace if fa_.ndim == 2 else replace[..., None]), fb_, fa_)
    ang = np.degrees(np.arctan2(full[1, 0], full[0, 0]))
    pct = 100.0 * replace.mean()
    info = (f"Pasadas alineadas ({inl} coincidencias, giro residual {ang:+.2f}°); polvo y rayas: "
            f"{pct:.2f} % de los píxeles sustituidos por los de la otra pasada, el resto intacto")
    return from_float(out, a.dtype), info


def _lum(f):
    return f if f.ndim == 2 else cv2.cvtColor(f, cv2.COLOR_BGR2GRAY)


# ============================================================ rayas y grietas ===
def remove_scratches(img: np.ndarray, level: int, dpi: int) -> np.ndarray:
    """Detecta trazos finos y alargados (rayas, grietas de emulsión) y los rellena con el entorno."""
    if not level:
        return img
    work, s = downscale(img, int(max(img.shape[:2]) * min(1.0, 600 / max(dpi, 1))))
    g = to_uint8(to_gray(work))
    eff_dpi = dpi * s
    # trazos claros (top-hat) y oscuros (black-hat) más finos que ~0.6 mm
    d = int(max(7, eff_dpi / 25.4 * 0.6)) | 1
    disk = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (d, d))
    bright = cv2.morphologyEx(g, cv2.MORPH_TOPHAT, disk)
    dark = cv2.morphologyEx(g, cv2.MORPH_BLACKHAT, disk)
    thr = {1: 40, 2: 28, 3: 18}[int(level)]
    cand = ((bright > thr) | (dark > thr)).astype(np.uint8)
    # sólo sobreviven trazos largos y rectos (rayas): apertura con segmentos cada 5°
    # largo mínimo: más que el trazo de una letra o un detalle normal (5 / 3.5 / 2.5 mm)
    L = int(max(15, eff_dpi / 25.4 * {1: 5.0, 2: 3.5, 3: 2.5}[int(level)]))
    thick = cv2.dilate(cand, np.ones((3, 3), np.uint8))  # tolera rayas de 1 px y ángulos intermedios
    lines = np.zeros_like(cand)
    for ang in np.arange(0, 180, 5):
        k = np.zeros((L, L), np.uint8)
        c = (L - 1) / 2
        dx, dy = np.cos(np.radians(ang)) * c, np.sin(np.radians(ang)) * c
        cv2.line(k, (int(round(c - dx)), int(round(c - dy))), (int(round(c + dx)), int(round(c + dy))), 1, 1)
        lines |= cv2.morphologyEx(thick, cv2.MORPH_OPEN, k)
    # el trazo completo, incluidos sus bordes suavizados
    mask = cv2.dilate(lines & cand, np.ones((3, 3), np.uint8)) * 255
    if not mask.any():
        return img
    mask = cv2.dilate(mask, np.ones((3, 3), np.uint8))
    if s < 1:
        mask = cv2.resize(mask, (img.shape[1], img.shape[0]), interpolation=cv2.INTER_NEAREST)
        mask = cv2.dilate(mask, np.ones((3, 3), np.uint8))
    radius = max(3, int(dpi / 150))
    if img.dtype == np.uint8 and (img.ndim == 2 or img.shape[2] == 3):
        return cv2.inpaint(img, mask, radius, cv2.INPAINT_TELEA)
    # 16 bits: rellenar canal por canal (inpaint admite 16U de 1 canal)
    chans = [img] if img.ndim == 2 else cv2.split(img)
    out = [cv2.inpaint(c, mask, radius, cv2.INPAINT_TELEA) for c in chans]
    return out[0] if img.ndim == 2 else cv2.merge(out)


def scratch_mask_preview(img, level, dpi):
    """Para pruebas: número de píxeles que se rellenarían."""
    return int((remove_scratches(img, level, dpi) != img).any(axis=-1).sum()) if img.ndim == 3 else \
        int((remove_scratches(img, level, dpi) != img).sum())


# ============================================================ libros ===
def _order_quad(pts):
    """4 puntos -> (TL, TR, BR, BL)."""
    pts = np.asarray(pts, np.float64).reshape(4, 2)
    s, d = pts.sum(1), pts[:, 0] - pts[:, 1]
    return np.array([pts[np.argmin(s)], pts[np.argmax(d)], pts[np.argmax(s)], pts[np.argmin(d)]])


FULL_Q = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]


def _paper_mask(small_bgr):
    """Máscara (uint8 0/1) de lo que NO es la cama del escáner, y qué lados del escaneo son cama
    (dict top/bottom/left/right -> bool). Fondo = color de los bordes; el papel casi del color del fondo se
    reconoce por sus bordes y su texto. El polvo, las motas y las rayas finas de la cama se descartan."""
    h, w = small_bgr.shape[:2]
    blur = cv2.GaussianBlur(small_bgr, (0, 0), max(1.0, min(h, w) / 600))
    lab = cv2.cvtColor(blur, cv2.COLOR_BGR2LAB).astype(np.float32)
    b = max(3, int(0.012 * min(h, w)))
    strips = {"top": lab[:b], "bottom": lab[-b:], "left": lab[:, :b], "right": lab[:, -b:]}
    # la cama: el color uniforme que comparten al menos dos lados del escaneo (una página que toca un borde
    # también es uniforme, pero las dos páginas de un libro recortado no son del mismo color que la cama de los
    # otros lados)
    med = {k: np.median(v.reshape(-1, 3), axis=0) for k, v in strips.items()}
    mad = {k: float(np.median(np.abs(v.reshape(-1, 3) - med[k]), axis=0).sum()) for k, v in strips.items()}
    thr_k = {k: min(25.0, max(10.0, 4.0 * mad[k])) for k in strips}
    uniform = [k for k, v in strips.items()
               if float(np.mean(np.abs(v.reshape(-1, 3) - med[k]).sum(1) < thr_k[k])) > 0.75]
    best = []
    # (la luz de la cama cambia de un borde a otro, por la sombra de la tapa: la luminosidad cuenta la mitad que
    # el color; una página blanca o de color sigue siendo distinta de la cama gris)
    def side_dist(m1, m2):
        d = np.abs(m1 - m2)
        return 0.5 * float(d[0]) + float(d[1]) + float(d[2])
    for k in uniform:
        grp = [j for j in uniform if side_dist(med[j], med[k]) < max(thr_k[k], thr_k[j], 14.0)]
        if len(grp) > len(best):
            best = grp
    sides = {k: k in best and len(best) >= 2 for k in strips}
    if len(best) < 2:
        return np.ones((h, w), np.uint8), sides
    bg = np.mean([med[k] for k in best], axis=0)
    spread = float(np.median([mad[k] for k in best]))
    thr = max(10.0, 4.0 * spread)
    # la cama no es pareja (la tapa o el grosor del libro le hacen sombra hacia un lado): el fondo esperado en
    # cada punto se interpola de los cuatro bordes, no un único color
    diff = np.abs(lab - _bed_field(lab, strips, best, bg)).sum(axis=2)
    gray = cv2.cvtColor(blur, cv2.COLOR_BGR2GRAY)
    # bordes finos (el canto del papel): sólo cierran huecos pequeños del contorno; el texto suelto no forma una
    # mancha (si no, una página blanca sobre cama blanca se recortaría al bloque de texto, sin márgenes)
    edges = cv2.Canny(gray, 30, 80)
    edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8)) > 0
    mask = ((diff > thr) | edges).astype(np.uint8)
    # quita motas y rayas finas (más estrechas que ~1.5 % del escaneo)
    ko = max(3, int(0.015 * min(h, w)) | 1)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((ko, ko), np.uint8))
    # rellena huecos (páginas blancas como la cama, rodeadas de su borde)
    ff = np.pad(mask, 1).copy()
    cv2.floodFill(ff, None, (0, 0), 2)
    mask = (ff[1:-1, 1:-1] != 2).astype(np.uint8)
    return mask, sides


def _bed_field(lab, strips, bed_sides, bg):
    """Color esperado de la cama en cada punto (h, w, 3): interpolación de Coons entre los perfiles de los cuatro
    bordes (mediana por posición, suavizada). Un lado que no es cama, o un tramo de borde tapado por el
    libro, toma el color medio de la cama."""
    h, w = lab.shape[:2]
    prof = {}
    for k, st in strips.items():
        n = w if k in ("top", "bottom") else h
        if k not in bed_sides:
            prof[k] = np.tile(bg, (n, 1)).astype(np.float32)
            continue
        p = np.median(st, axis=0 if k in ("top", "bottom") else 1).astype(np.float32)  # (n, 3)
        bad = np.abs(p - bg).sum(1) > 40.0  # el libro toca ese borde: ahí no se ve la cama
        p[bad] = bg
        kk = max(3, (n // 8) | 1)
        p = np.stack([cv2.medianBlur(np.ascontiguousarray(p[:, c]).reshape(-1, 1).astype(np.uint8), 5).ravel()
                      .astype(np.float32) if False else
                      cv2.blur(p[:, c].reshape(1, -1), (kk, 1), borderType=cv2.BORDER_REPLICATE).ravel()
                      for c in range(3)], 1)
        prof[k] = p
    u = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :, None]
    v = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None, None]
    T, B = prof["top"][None], prof["bottom"][None]
    L, R = prof["left"][:, None], prof["right"][:, None]
    tl = (T[0, 0] + L[0, 0]) / 2
    tr = (T[0, -1] + R[0, 0]) / 2
    bl = (B[0, 0] + L[-1, 0]) / 2
    br = (B[0, -1] + R[-1, 0]) / 2
    return ((1 - v) * T + v * B + (1 - u) * L + u * R
            - ((1 - u) * (1 - v) * tl + u * (1 - v) * tr + (1 - u) * v * bl + u * v * br))


def _big_components(mask, min_frac):
    h, w = mask.shape
    n, lbl, stats, _ = cv2.connectedComponentsWithStats(mask)
    keep = [i for i in range(1, n) if stats[i, cv2.CC_STAT_AREA] >= min_frac * w * h]
    return np.isin(lbl, keep).astype(np.uint8) if keep else np.zeros_like(mask)


def _rect_of(mask, sides=None):
    """Rectángulo girado (TL, TR, BR, BL, normalizado) que contiene lo marcado. Los lados del escaneo que no son
    cama (el libro sale por ahí) se incluyen enteros."""
    h, w = mask.shape
    ys, xs = np.nonzero(mask)
    if len(xs) < 50:
        return None
    pts = np.column_stack([xs, ys]).astype(np.float32)
    hull = cv2.convexHull(pts).reshape(-1, 2)
    extra = []
    if sides:
        x0, x1, y0, y1 = hull[:, 0].min(), hull[:, 0].max(), hull[:, 1].min(), hull[:, 1].max()
        if not sides["top"]:
            extra += [[x0, 0], [x1, 0]]
        if not sides["bottom"]:
            extra += [[x0, h - 1], [x1, h - 1]]
        if not sides["left"]:
            extra += [[0, y0], [0, y1]]
        if not sides["right"]:
            extra += [[w - 1, y0], [w - 1, y1]]
    if extra:
        hull = np.vstack([hull, np.array(extra, np.float32)])
    box = cv2.boxPoints(cv2.minAreaRect(hull.astype(np.float32)))
    q = _order_quad(box) / [w - 1, h - 1]
    return np.clip(q, 0.0, 1.0)


def _book_quad(small_bgr):
    """Contorno del libro abierto (TL, TR, BR, BL normalizado) y la máscara del papel."""
    mask, sides = _paper_mask(small_bgr)
    if sum(sides.values()) < 2:  # el libro llena el escaneo
        return np.array(FULL_Q), None
    big = _big_components(mask, 0.03)
    q = _rect_of(big, sides)
    if q is None:
        return np.array(FULL_Q), None
    area = cv2.contourArea(q.astype(np.float32))
    if area < 0.12 or area > 0.97:  # nada claro, o ya ocupa todo
        return np.array(FULL_Q), (None if area > 0.97 else None)
    return q, big


def book_outline(img):
    """Contorno del libro abierto sobre la cama (TL, TR, BR, BL normalizado) o None si llena la imagen / no se ve."""
    q, _ = _book_quad(_small_bgr(img))
    if np.allclose(q, FULL_Q):
        return None
    return q


def _content_box(small_bgr):
    """Compatibilidad: caja (x0, y0, x1, y1) del contorno del libro."""
    q, _ = _book_quad(small_bgr)
    return float(q[:, 0].min()), float(q[:, 1].min()), float(q[:, 0].max()), float(q[:, 1].max())


def _gutter_scores(region, axis):
    """Puntuación del lomo en cada posición a lo largo del eje (0..n-1) y n: sombra/pliegue (valle oscuro),
    cambio de página (salto de color o de brillo, p. ej. guarda de color junto a página blanca) y margen interior
    sin texto. Se penaliza alejarse del centro."""
    g = cv2.cvtColor(region, cv2.COLOR_BGR2GRAY).astype(np.float32)
    lab = cv2.cvtColor(region, cv2.COLOR_BGR2LAB).astype(np.float32)
    along = 0 if axis == "v" else 1  # 'v': perfil por columnas
    prof = g.mean(axis=along)
    col = lab.mean(axis=along)  # (n, 3)
    gx = np.abs(cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)) + np.abs(cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3))
    energy = gx.mean(axis=along)
    n = len(prof)
    sm = lambda v, s: cv2.GaussianBlur(v.reshape(1, -1).astype(np.float32), (0, 0), max(1.0, s)).ravel()
    prof = sm(prof, n / 200)
    energy = sm(energy, n / 120)
    col = np.stack([sm(col[:, c], n / 200) for c in range(3)], 1)
    s1, s2 = max(2, int(n * 0.012)), max(4, int(n * 0.05))
    idx = np.arange(n)
    lo_i = np.clip(idx - s2, 0, n - 1)
    hi_i = np.clip(idx + s2, 0, n - 1)
    lo_n = np.clip(idx - s1, 0, n - 1)
    hi_n = np.clip(idx + s1, 0, n - 1)
    # valle: más oscuro que los dos lados (a corta distancia)
    side = np.minimum(np.array([prof[a:b + 1].mean() for a, b in zip(lo_i, lo_n)]),
                      np.array([prof[a:b + 1].mean() for a, b in zip(hi_n, hi_i)]))
    valley = np.maximum(0.0, side - prof)
    # salto: color medio a cada lado distinto
    cs = np.cumsum(np.vstack([np.zeros((1, 3)), col]), 0)
    left = (cs[idx] - cs[lo_i]) / np.maximum(1, idx - lo_i)[:, None]
    right = (cs[hi_i + 1] - cs[idx + 1]) / np.maximum(1, hi_i - idx)[:, None]
    step = np.linalg.norm(left - right, axis=1)
    # margen sin texto (el lomo queda entre los márgenes interiores de las dos páginas)
    med = float(np.median(energy)) + 1e-3
    gap = np.clip(1.0 - energy / med, 0.0, 1.0)
    center = np.abs(idx / max(1, n - 1) - 0.5)
    win = (idx >= 0.3 * n) & (idx <= 0.7 * n)
    # cada indicio, relativo a su máximo en la zona central: el pico queda en su sitio exacto (sin mesetas)
    vmax = max(12.0, float(valley[win].max())) if win.any() else 12.0
    smax = max(30.0, float(step[win].max())) if win.any() else 30.0
    score = 1.5 * valley / vmax + 1.5 * step / smax + 0.35 * gap - 2.0 * center
    two_colors = False
    if smax >= 40.0 and win.any():
        # ¿las dos páginas son de distinto color? (lejos del pliegue: la sombra del lomo no cuenta)
        i0 = int(np.flatnonzero(win)[np.argmax(step[win])])
        a0, a1 = max(0, i0 - int(0.18 * n)), max(1, i0 - int(0.05 * n))
        b0, b1 = min(n - 1, i0 + int(0.05 * n)), min(n, i0 + int(0.18 * n))
        if a1 > a0 and b1 > b0:
            two_colors = float(np.linalg.norm(col[a0:a1].mean(0) - col[b0:b1].mean(0))) >= 30.0
    if two_colors:
        # cambio de página muy marcado (p. ej. guarda de color junto a página blanca): manda el borde EXACTO del
        # salto de color, medido a escala corta; las líneas oscuras de un marco o un renglón no lo desplazan
        left_n = (cs[idx] - cs[lo_n]) / np.maximum(1, idx - lo_n)[:, None]
        right_n = (cs[hi_n + 1] - cs[idx + 1]) / np.maximum(1, hi_n - idx)[:, None]
        step_n = np.linalg.norm(left_n - right_n, axis=1)
        nmax = max(1e-3, float(step_n[win].max()))
        score = 2.0 * step_n / nmax + 0.5 * step / smax + 0.15 * valley / vmax - 1.0 * center
    score[~win] = -9
    return score, valley, step, gap


def find_gutter(img: np.ndarray):
    """Busca el lomo de un libro abierto.

    El eje se elige por la forma del libro (dos páginas juntas: el lomo corta el lado LARGO); sólo si es casi
    cuadrado se comparan los dos ejes. La posición combina sombra del pliegue, cambio de página y margen sin texto,
    y se mide por separado en las dos mitades para seguir un lomo algo inclinado.
    Devuelve dict(axis 'v'|'h', a, b, box, conf) — a y b: posición del lomo (0..1 dentro de la caja) en un extremo
    y en el otro; box: caja del libro normalizada (x0, y0, x1, y1); conf: True si hay indicios claros
    (si no, se propone el centro)."""
    small = _small_bgr(img)
    quad, mask = _book_quad(small)
    # el libro, enderezado y recortado (así el lomo queda recto aunque el libro esté torcido en la cama)
    reg = _book_region(small, quad)
    rh, rw = reg.shape[:2]
    ratio = max(rw, rh) / max(1, min(rw, rh))
    axes = ["v" if rw >= rh else "h"] if ratio >= 1.15 else ["v", "h"]
    best = None
    for axis in axes:
        score, valley, step, gap = _gutter_scores(reg, axis)
        i = int(np.argmax(score))
        n = len(score)
        strength = float(min(valley[i] / 12.0, 1.5) + min(step[i] / 30.0, 1.5) + 0.6 * gap[i])
        if best is None or strength > best[2]:
            best = (axis, i / max(1, n - 1), strength, n)
    axis, pos, strength, n = best
    conf = strength >= 0.45
    if not conf:
        pos = 0.5
    # inclinación: la misma búsqueda en cada mitad, cerca de la posición global
    a = b = pos
    if conf:
        ends = []
        for half in (0, 1):
            if axis == "v":
                part = reg[:rh // 2] if half == 0 else reg[rh // 2:]
            else:
                part = reg[:, :rw // 2] if half == 0 else reg[:, rw // 2:]
            sc = _gutter_scores(part, axis)[0]
            m = len(sc)
            c, d = int(pos * (m - 1)), max(2, int(0.025 * m))
            win = sc[max(0, c - d):c + d + 1]
            ends.append((max(0, c - d) + int(np.argmax(win))) / max(1, m - 1) if len(win) else pos)
        a0, b0 = ends  # posiciones en el centro de cada mitad -> se extrapolan a los extremos
        a, b = a0 - (b0 - a0) / 2, b0 + (b0 - a0) / 2
        if abs(a - b) > 0.06:  # demasiado inclinado para ser un lomo: recto
            a = b = pos
    q = [[float(x), float(y)] for x, y in quad]
    box = (min(p[0] for p in q), min(p[1] for p in q), max(p[0] for p in q), max(p[1] for p in q))
    return {"axis": axis, "a": float(a), "b": float(b), "box": box, "quad": q, "conf": bool(conf)}


def _book_region(small, quad):
    """El contorno del libro (TL, TR, BR, BL normalizado) enderezado y recortado de la imagen reducida."""
    H, W = small.shape[:2]
    qp = np.asarray(quad, np.float64) * [W - 1, H - 1]
    rw = int(max(8, np.linalg.norm(qp[1] - qp[0]), np.linalg.norm(qp[2] - qp[3])))
    rh = int(max(8, np.linalg.norm(qp[3] - qp[0]), np.linalg.norm(qp[2] - qp[1])))
    M = cv2.getPerspectiveTransform(qp.astype(np.float32),
                                    np.float32([[0, 0], [rw - 1, 0], [rw - 1, rh - 1], [0, rh - 1]]))
    return cv2.warpPerspective(small, M, (rw, rh), flags=cv2.INTER_AREA, borderMode=cv2.BORDER_REPLICATE)


SPINE_VALLEY, SPINE_STEP, SINGLE_CROSSINGS, SINGLE_BLANK = 35.0, 12.0, 4, 0.015


def single_page(img, g=None):
    """¿Hay UNA sola página sobre la cama (p. ej. la portada o la contraportada) aunque se escanee como libro?

    En un libro abierto el lomo se nota (sombra del pliegue o cambio de hoja) y nada lo cruza: a cada lado
    hay un margen interior. En una sola hoja no hay pliegue y el contenido (título, marco, renglones) pasa de
    un lado a otro de la línea donde se cortaría. Devuelve (es_una, datos)."""
    g = g or find_gutter(img)
    small = _small_bgr(img)
    reg = _book_region(small, g_quad(g))
    if g["axis"] == "h":
        reg = cv2.transpose(reg)
    h, w = reg.shape[:2]
    info = {"conf": bool(g.get("conf"))}
    if w < 60 or h < 60:
        return False, info
    c = int(np.clip((g["a"] + g["b"]) / 2, 0.05, 0.95) * (w - 1))
    _sc, valley, step, _gap = _gutter_scores(reg, "v")
    i = min(len(valley) - 1, c)
    info["valley"], info["step"] = float(valley[i]), float(step[i])
    # trazos que cruzan la línea (sin contar la línea del pliegue, que la recorre casi entera)
    gray = cv2.cvtColor(reg, cv2.COLOR_BGR2GRAY)
    bs = max(15, (w // 25) | 1)
    ink = (gray.astype(np.float32) < cv2.blur(gray, (bs, bs)).astype(np.float32) - 18).astype(np.uint8)
    ink = ink[int(0.06 * h):int(0.94 * h)]
    d = max(2, int(0.008 * w))
    x0 = max(0, c - 4 * d)
    strip = np.ascontiguousarray(ink[:, x0:c + 4 * d + 1])
    xs = c - x0
    n, _lab, st, _ = cv2.connectedComponentsWithStats(strip, connectivity=8)
    crossings = sum(1 for k in range(1, n) if st[k, 0] <= xs - d and st[k, 0] + st[k, 2] >= xs + d
                    and st[k, 4] >= 6 and st[k, 3] < 0.5 * strip.shape[0])
    info["crossings"] = int(crossings)
    # franja en blanco alrededor de la línea: en un libro son los dos márgenes interiores (ancha); dentro de
    # una hoja, sólo el espacio entre dos renglones o columnas (estrecha)
    dens = cv2.blur(ink.mean(axis=0).astype(np.float32).reshape(1, -1), (max(3, d), 1)).ravel()
    core = dens[int(0.1 * w):int(0.9 * w)]
    ref = float(np.percentile(core, 75)) if core.size else 0.0
    if ref > 0.01:
        texty = dens > 0.35 * ref
        e = max(2, int(0.02 * w))  # (sin la franja del propio pliegue: su sombra cuenta como «tinta»)
        lft = np.flatnonzero(texty[:max(0, c - e)][::-1])
        rgt = np.flatnonzero(texty[c + e:])
        lw = int(lft[0]) if lft.size else max(0, c - e)
        rw_ = int(rgt[0]) if rgt.size else max(0, w - c - e)
        info["blank"] = float((lw + rw_) / w)
    else:
        info["blank"] = 1.0  # (casi sin texto)
    spine = info["valley"] >= SPINE_VALLEY or info["step"] >= SPINE_STEP
    single = not spine and (crossings >= SINGLE_CROSSINGS or not g.get("conf") or info["blank"] < SINGLE_BLANK)
    return bool(single), info


def single_page_quad(img, g):
    """Contorno de la hoja suelta (TL, TR, BR, BL normalizado), ajustado a su borde."""
    q = g_quad(g)
    if np.allclose(q, FULL_Q, atol=1e-3):
        return [[float(x), float(y)] for x, y in q]
    q = refine_page_quad(img, q)
    return [[float(x), float(y)] for x, y in np.asarray(q)]


def _small_bgr(img, side=1000):
    small, _ = downscale(img, side)
    small = to_uint8(small)
    if small.ndim == 2:
        small = cv2.cvtColor(small, cv2.COLOR_GRAY2BGR)
    elif small.shape[2] == 4:
        small = np.ascontiguousarray(small[..., :3])
    return small


def g_quad(g):
    """Contorno del libro de g (TL, TR, BR, BL normalizado); los g antiguos sólo tienen «box»."""
    if g.get("quad"):
        return np.asarray(g["quad"], np.float64)
    x0, y0, x1, y1 = g["box"]
    return np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], np.float64)


def split_ends(g):
    """Extremos de la línea de corte: a sobre el lado de arriba (lomo vertical) o el izquierdo (horizontal), b
    sobre el opuesto."""
    q = g_quad(g)
    if g["axis"] == "v":
        return q[0] + g["a"] * (q[1] - q[0]), q[3] + g["b"] * (q[2] - q[3])
    return q[0] + g["a"] * (q[3] - q[0]), q[1] + g["b"] * (q[2] - q[1])


def split_param(g, pt, which="a"):
    """Posición (0..1) de un punto proyectado sobre el lado de «a», el de «b» o su promedio («line»)."""
    q = g_quad(g)
    if g["axis"] == "v":
        e = {"a": (q[0], q[1]), "b": (q[3], q[2])}
    else:
        e = {"a": (q[0], q[3]), "b": (q[1], q[2])}
    if which == "line":
        e["line"] = ((e["a"][0] + e["b"][0]) / 2, (e["a"][1] + e["b"][1]) / 2)
    p0, p1 = e[which]
    d = p1 - p0
    return float(np.dot(np.asarray(pt, np.float64) - p0, d) / max(1e-12, np.dot(d, d)))


def gutter_in_box(img: np.ndarray, box):
    """find_gutter dentro de una zona (x0, y0, x1, y1) normalizada de img; la caja devuelta es relativa a img."""
    h, w = img.shape[:2]
    bx0, by0, bx1, by1 = box
    X0, Y0 = int(round(bx0 * w)), int(round(by0 * h))
    X1, Y1 = max(X0 + 8, int(round(bx1 * w))), max(Y0 + 8, int(round(by1 * h)))
    g = find_gutter(img[Y0:Y1, X0:X1])
    gx0, gy0, gx1, gy1 = g["box"]
    bw, bh = (X1 - X0) / w, (Y1 - Y0) / h
    g["box"] = (X0 / w + gx0 * bw, Y0 / h + gy0 * bh, X0 / w + gx1 * bw, Y0 / h + gy1 * bh)
    g["quad"] = [[X0 / w + x * bw, Y0 / h + y * bh] for x, y in g["quad"]]
    return g


def split_quads(g, img=None):
    """Dos cuadriláteros normalizados (TL, TR, BR, BL), uno por página, a cada lado de la línea del lomo.
    g: dict de find_gutter (o ajustado a mano). Con img, cada página se ajusta a su propio borde (las dos hojas no
    siempre coinciden con la tapa ni entre sí)."""
    q = g_quad(g)
    A, B = split_ends(g)
    if g["axis"] == "v":  # A arriba, B abajo
        halves = [np.array([q[0], A, B, q[3]]), np.array([A, q[1], q[2], B])]
    else:  # A izquierda, B derecha
        halves = [np.array([q[0], q[1], B, A]), np.array([A, B, q[2], q[3]])]
    if img is not None and g.get("fit", True):
        halves = _fit_pages(img, halves)
        halves = [refine_page_quad(img, hq, spine=(A, B)) for hq in halves]
        ln = _spine_between_colors(img, halves, A, B)
        if ln is not None:  # páginas de distinto color: el lomo exacto es donde cambia el color
            halves = [_replace_side(hq, ln[0], ln[1], A, B) for hq in halves]
    return [[[float(x), float(y)] for x, y in hq] for hq in halves]


def _fit_pages(img, halves):
    """Ajusta cada mitad al papel que contiene (rectángulo girado). Si no se distingue bien, la mitad tal cual."""
    small = _small_bgr(img)
    h, w = small.shape[:2]
    mask, _ = _paper_mask(small)
    out = []
    for hq in halves:
        poly = np.zeros((h, w), np.uint8)
        cv2.fillPoly(poly, [np.round(np.asarray(hq) * [w - 1, h - 1]).astype(np.int32)], 1)
        part = mask & poly
        # sin la tira fina de la otra hoja que pueda quedar junto al lomo (si es más ancha que esta)
        ko = max(3, int(0.04 * min(h, w)) | 1)
        part = _big_components(cv2.morphologyEx(part, cv2.MORPH_OPEN, np.ones((ko, ko), np.uint8)), 0.02)
        r = _rect_of(part)
        ha = cv2.contourArea((np.asarray(hq) * [w, h]).astype(np.float32))
        ra = cv2.contourArea((r * [w, h]).astype(np.float32)) if r is not None else 0.0
        out.append(r if r is not None and 0.55 * ha <= ra <= 1.02 * ha else np.asarray(hq))
    return out


def _line_through(p, q):
    return np.cross([p[0], p[1], 1.0], [q[0], q[1], 1.0])


def _chroma_features(bgr):
    """Cromaticidad (proporción B:G:R, ×100) e intensidad. Una sombra multiplica los tres canales por igual:
    cambia la intensidad pero no la cromaticidad; otra hoja, la tapa o la cama sí la cambian."""
    f = cv2.GaussianBlur(bgr, (0, 0), 1.2).astype(np.float32) + 1.0
    s_ = f.sum(axis=2)
    return np.dstack([100.0 * f[..., 2] / s_, 100.0 * f[..., 1] / s_]), s_ / 3.0


def _spine_between_colors(img, halves, A, B, frac=0.08, bins=48):
    """Lomo entre dos páginas de distinto color: la recta que mejor separa los píxeles «como la página 1» de
    los «como la página 2» (cromaticidad, que no cambia con la sombra del lomo). Devuelve la recta como dos
    puntos normalizados (P, Q) o None si las páginas son del mismo color o no hay una separación clara."""
    small = _small_bgr(img, 2400)
    sh, sw = small.shape[:2]
    S = np.float32([sw - 1, sh - 1])
    a, b = np.float32(A) * S, np.float32(B) * S
    L = float(np.linalg.norm(b - a))
    if L < 50:
        return None
    d = (b - a) / L
    n = np.float32([-d[1], d[0]])
    # lado de cada página respecto de la línea
    c0 = np.asarray(halves[0], np.float32).mean(0) * S
    if float(np.dot(c0 - a, n)) > 0:
        n = -n  # n apunta de la página 0 hacia la página 1
    page_h = min(float(np.linalg.norm((np.asarray(h, np.float32).mean(0) * S) - a)) for h in halves)
    H = max(12, int(frac * 2 * page_h))
    Lw = int(round(L))
    src = np.float32([a - n * H, b - n * H, b + n * H, a + n * H])
    dst = np.float32([[0, 0], [Lw - 1, 0], [Lw - 1, 2 * H - 1], [0, 2 * H - 1]])
    M = cv2.getPerspectiveTransform(src, dst)
    strip = cv2.warpPerspective(small, M, (Lw, 2 * H), flags=cv2.INTER_AREA, borderMode=cv2.BORDER_REPLICATE)
    chrom, inten = _chroma_features(strip)
    # filas 0..2H: página 0 arriba, página 1 abajo; color de cada una lejos del lomo
    r = max(3, int(0.3 * H))
    u0, u1 = int(0.05 * Lw), int(0.95 * Lw)
    ca = np.median(chrom[:r, u0:u1].reshape(-1, 2), axis=0)
    cb = np.median(chrom[-r:, u0:u1].reshape(-1, 2), axis=0)
    sep = float(np.linalg.norm(ca - cb))
    spread = float(np.median(np.linalg.norm(chrom[:r, u0:u1].reshape(-1, 2) - ca, axis=1)))
    if sep < max(3.0, 4.0 * spread):
        return None  # mismo color: el pliegue lo resuelve el ajuste de cada página
    da = np.linalg.norm(chrom - ca, axis=2)
    db = np.linalg.norm(chrom - cb, axis=2)
    like_b = (db < da).astype(np.float32)
    valid = (inten > 0.25 * float(np.median(inten))) & (np.minimum(da, db) < 0.75 * sep)  # sin negros ni intrusos
    edges = np.linspace(u0, u1, bins + 1).astype(int)
    xs, ys = [], []
    for i in range(bins):
        x0, x1 = edges[i], max(edges[i] + 1, edges[i + 1])
        vb = (like_b[:, x0:x1] * valid[:, x0:x1]).sum(1)
        va = ((1 - like_b[:, x0:x1]) * valid[:, x0:x1]).sum(1)
        if (va + vb).sum() < 0.3 * (x1 - x0) * 2 * H:
            continue
        # fila que minimiza los mal clasificados: «como 1» debajo + «como 0» encima
        cost = np.concatenate([[0.0], np.cumsum(vb)]) + (va.sum() - np.concatenate([[0.0], np.cumsum(va)]))
        y = int(np.argmin(cost))
        if r <= y <= 2 * H - r:
            xs.append((x0 + x1) / 2.0)
            ys.append(float(y))
    res = _robust_line(xs, ys, Lw, bins, max_slope=0.05)
    if res is None:
        return None
    a_, b_, _ = res
    pts = np.float32([[0, a_], [Lw - 1, a_ + b_ * (Lw - 1)]]).reshape(-1, 1, 2)
    P, Q = cv2.perspectiveTransform(pts, np.linalg.inv(M)).reshape(-1, 2) / S
    return P, Q


def _replace_side(q, P, Q, A, B):
    """Sustituye el lado del cuadrilátero q más cercano a la línea AB por la recta PQ (normalizados)."""
    q = np.asarray(q, np.float64)
    A, B = np.asarray(A, float), np.asarray(B, float)
    nrm = np.array([B[1] - A[1], A[0] - B[0]])
    nrm /= max(1e-9, np.linalg.norm(nrm))
    k = int(np.argmin([abs(np.dot((q[i] + q[(i + 1) % 4]) / 2 - A, nrm)) for i in range(4)]))
    new = _line_through(P, Q)
    prev = _line_through(q[(k - 1) % 4], q[k])
    nxt = _line_through(q[(k + 1) % 4], q[(k + 2) % 4])
    out = q.copy()
    for idx, other in ((k, prev), ((k + 1) % 4, nxt)):
        x = np.cross(new, other)
        if abs(x[2]) < 1e-12:
            return np.asarray(q, np.float32)
        out[idx] = (x[0] / x[2], x[1] / x[2])
    if not cv2.isContourConvex(out.astype(np.float32).reshape(-1, 1, 2)):
        return np.asarray(q, np.float32)
    return np.clip(out, 0, 1).astype(np.float32)


def _robust_line(xs, ys, w, bins, max_slope=0.08):
    """Recta y = a + b·x por los puntos (RANSAC determinista + mínimos cuadrados). None si no hay consenso."""
    xs, ys = np.asarray(xs, float), np.asarray(ys, float)
    n = len(xs)
    if n < 0.35 * bins:
        return None
    tol = max(1.5, 0.003 * w)
    best_in = None
    for i in range(n):
        for j in range(i + 1, n, max(1, n // 16)):
            if xs[j] == xs[i]:
                continue
            b = (ys[j] - ys[i]) / (xs[j] - xs[i])
            if abs(b) > max_slope:
                continue
            a = ys[i] - b * xs[i]
            inl = np.abs(ys - (a + b * xs)) <= tol
            if best_in is None or inl.sum() > best_in.sum():
                best_in = inl
    if best_in is None or best_in.sum() < max(0.5 * n, 0.3 * bins):
        return None
    b, a = np.polyfit(xs[best_in], ys[best_in], 1)
    return float(a), float(b), best_in


def _fold_line(inten, m, bins=48):
    """Lomo entre dos hojas del mismo papel: la línea más oscura del pliegue cerca del borde actual (fila m).
    Devuelve (a, b) o None si no hay un valle claro."""
    h, w = inten.shape
    band = inten[:min(h, 2 * m + 1)]
    sm = cv2.GaussianBlur(band, (0, 0), 1.5)
    edges = np.linspace(int(0.04 * w), int(0.96 * w), bins + 1).astype(int)
    xs, ys = [], []
    for i in range(bins):
        x0, x1 = edges[i], max(edges[i] + 1, edges[i + 1])
        prof = sm[:, x0:x1].mean(axis=1)
        j = int(np.argmin(prof))
        if 2 <= j <= len(prof) - 3 and prof[j] < 0.85 * float(np.median(prof)):
            xs.append((x0 + x1) / 2.0)
            ys.append(float(j))
    r = _robust_line(xs, ys, w, bins)
    return None if r is None else r[:2]


def _edge_depth(chrom, inten, m, depth, bins=48, lum=(0.3, 1.3), sharp_check=True, ref_beyond=True, ref_deep=False):
    """Borde «de arriba» de una página en una vista rectificada y AMPLIADA: el borde actual está en la fila m
    y por encima hay m filas de lo que rodea a la página. Para cada tramo busca, desde fuera, la primera fila
    desde la que todo es papel de esta página (mismo tono que más adentro; la luz puede variar: sombras). Ajusta
    una recta (puede estar inclinada) descartando puntos sueltos. Devuelve (a, b) con y = a + b·x, o None si
    no hay un borde claro (p. ej. al lado hay otra hoja del mismo papel): entonces se deja el borde actual."""
    h, w = inten.shape
    D = max(m + 8, min(h - 8, int(depth)))
    k = max(3, int(0.006 * h))
    m0, m1 = int(0.04 * w), int(0.96 * w)
    edges = np.linspace(m0, m1, bins + 1).astype(int)
    xs, ys, thrs = [], [], []
    for i in range(bins):
        x0, x1 = edges[i], max(edges[i] + 1, edges[i + 1])
        c = chrom[:D + k, x0:x1]
        it = inten[:D + k, x0:x1]
        lo = m + int(0.5 * (D - m))
        # color del papel: justo después de la zona de búsqueda (así no lo contamina una franja por recortar)
        r0, r1 = ((D if ref_deep else lo), min(h, D + max(8, int(0.8 * (D - m))))) if ref_beyond else (lo, D + k)
        ic, ii = chrom[r0:r1, x0:x1].reshape(-1, 2), inten[r0:r1, x0:x1].ravel()
        bright = ii >= np.percentile(ii, 40)  # papel, no tinta
        if bright.sum() < 10:
            continue
        cref = np.median(ic[bright], axis=0)
        iref = float(np.median(ii[bright]))
        spread = float(np.median(np.linalg.norm(ic[bright] - cref, axis=1)))
        thr = max(1.6, 3.0 * spread)
        ratio = it / max(1.0, iref)
        paperish = (np.linalg.norm(c - cref, axis=2) < thr) & (ratio > lum[0]) & (ratio < lum[1])
        # el mayor salto «fuera → papel» (ventana arriba frente a ventana abajo): resiste textura y manchas
        f = paperish.mean(axis=1)
        cs_ = np.concatenate([[0.0], np.cumsum(f)])
        W = max(3, k)
        yv = np.arange(1, D)
        above = (cs_[yv] - cs_[np.maximum(0, yv - W)]) / np.minimum(yv, W)
        below = (cs_[np.minimum(len(f), yv + W)] - cs_[yv]) / np.maximum(1, np.minimum(len(f), yv + W) - yv)
        score = below - above
        # candidatos: saltos claros a papel; vale el más exterior tras el cual TODO es papel hasta el interior
        # (si después viene la tapa u otra franja, ése no era el borde de la página)
        rows_ok = f > 0.5
        cand = np.flatnonzero((score > 0.4) & (below > 0.7))
        if cand.size:
            # máximos locales: un salto ocupa varias filas seguidas
            groups = np.split(cand, np.flatnonzero(np.diff(cand) > 1) + 1)
            for grp in groups:
                y = int(yv[grp[np.argmax(score[grp])]])
                if y >= lo or rows_ok[y:lo].mean() >= 0.85:
                    xs.append((x0 + x1) / 2.0)
                    ys.append(float(y))
                    thrs.append(thr)
                    break
    res = _robust_line(xs, ys, w, bins)
    if res is None:
        return None
    a, b, best_in = res
    xs = np.asarray(xs, float)
    # ¿es un borde de verdad? cambio brusco de tono o de luz justo en la recta (la sombra del lomo es gradual)
    sharp = 0
    tot = 0
    thr_m = float(np.median(thrs))
    for x in xs[best_in]:
        xi = int(x)
        y = int(round(a + b * x))
        if y < 4 or y + 5 > h:
            continue
        sl = slice(max(0, xi - 3), xi + 4)
        co, ci = chrom[y - 4:y - 1, sl].reshape(-1, 2).mean(0), chrom[y + 2:y + 5, sl].reshape(-1, 2).mean(0)
        io, ii = float(inten[y - 4:y - 1, sl].mean()), float(inten[y + 2:y + 5, sl].mean())
        tot += 1
        sharp += np.linalg.norm(co - ci) > 1.5 * thr_m or abs(io - ii) > 0.2 * max(ii, 1.0)
    if sharp_check and tot and sharp < 0.5 * tot:
        return None
    return float(a), float(b)


def refine_page_quad(img, q, side=1400, margin=0.04, spine=None):
    """Ajuste fino de los 4 bordes de una página: busca el borde real a ambos lados del actual (puede recortar
    o ampliar), aunque el cambio de hoja esté inclinado o haya sombra del lomo. Quita la franja de la otra hoja,
    la tapa y las bandas oscuras de fuera de la cama. Devuelve el cuadrilátero normalizado (TL, TR, BR, BL);
    el mismo si no hay nada claro. spine: (A, B) normalizados, la línea del lomo: en ese lado la luz puede
    cambiar mucho (sombra del lomo); en los demás sólo un poco (borde algo curvado)."""
    q = np.asarray(q, np.float32)
    small = _small_bgr(img, 2400)
    sh, sw = small.shape[:2]
    src = q * np.float32([sw - 1, sh - 1])
    wt = (np.linalg.norm(src[1] - src[0]) + np.linalg.norm(src[2] - src[3])) / 2
    ht = (np.linalg.norm(src[3] - src[0]) + np.linalg.norm(src[2] - src[1])) / 2
    if wt < 40 or ht < 40:
        return q
    sc = min(1.0, side / max(wt, ht))
    rw, rh = max(40, int(round(wt * sc))), max(40, int(round(ht * sc)))
    mx, my = max(4, int(margin * rw)), max(4, int(margin * rh))
    RW, RH = rw + 2 * mx, rh + 2 * my
    dst = np.float32([[mx, my], [mx + rw - 1, my], [mx + rw - 1, my + rh - 1], [mx, my + rh - 1]])
    M = cv2.getPerspectiveTransform(src, dst)
    rect = cv2.warpPerspective(small, M, (RW, RH), flags=cv2.INTER_AREA, borderMode=cv2.BORDER_REPLICATE)
    chrom, inten = _chroma_features(rect)
    # cada lado se mide como «borde de arriba» de la vista girada; backs[k] vuelve a la rectificada
    backs = {0: lambda x, y: (x, y),                    # arriba
             1: lambda x, y: (RW - 1 - y, x),           # derecha
             2: lambda x, y: (RW - 1 - x, RH - 1 - y),  # abajo
             3: lambda x, y: (y, RH - 1 - x)}           # izquierda
    border = {0: ((0, my), (RW - 1, my)), 1: ((mx + rw - 1, 0), (mx + rw - 1, RH - 1)),
              2: ((0, my + rh - 1), (RW - 1, my + rh - 1)), 3: ((mx, 0), (mx, RH - 1))}
    spine_k = None
    if spine is not None:  # lado más cercano a la línea del lomo (k: 0 arriba, 1 derecha, 2 abajo, 3 izquierda)
        A_, B_ = (np.float32(p_) * np.float32([sw - 1, sh - 1]) for p_ in spine)
        n_ = np.float32([B_[1] - A_[1], A_[0] - B_[0]])
        n_ /= max(1e-6, float(np.linalg.norm(n_)))
        mids = [(src[0] + src[1]) / 2, (src[1] + src[2]) / 2, (src[2] + src[3]) / 2, (src[3] + src[0]) / 2]
        spine_k = int(np.argmin([abs(float(np.dot(mp - A_, n_))) for mp in mids]))
    L_ = {}
    for k in range(4):
        m = my if k in (0, 2) else mx
        inner = rh if k in (0, 2) else rw
        cv_ = np.ascontiguousarray(np.rot90(chrom, k))
        iv = np.ascontiguousarray(np.rot90(inten, k))
        at_spine = k == spine_k
        # el borde ya está cerca: no se recorta más de un 5 % de la página
        e = _edge_depth(cv_, iv, m, m + 0.05 * inner,
                        lum=(0.3, 1.3) if at_spine else (0.6, 1.25), sharp_check=at_spine,
                        ref_beyond=not at_spine)
        if e is not None and not at_spine and abs(e[1]) > 0.035:  # más inclinado que la página: no es su borde
            e = None
        if e is None and not at_spine:
            # la sombra que el canto del libro echa sobre la cama puede ser más ancha: se busca hasta un 8 %
            # adentro, con el color del papel tomado más allá de esa franja
            e = _edge_depth(cv_, iv, m, m + 0.08 * inner, lum=(0.6, 1.25), sharp_check=False, ref_deep=True)
            if e is not None and abs(e[1]) > 0.035:
                e = None
        if e is None and at_spine:  # dos hojas del mismo papel: el fondo del pliegue
            e = _fold_line(iv, m)
        if e is None:
            L_[k] = _line_through(*border[k])
        else:
            a_, b_ = e
            vw = iv.shape[1]
            L_[k] = _line_through(backs[k](0.0, a_), backs[k](vw - 1.0, a_ + b_ * (vw - 1.0)))
    corners = []
    for t, u in ((0, 3), (0, 1), (2, 1), (2, 3)):  # TL, TR, BR, BL
        x = np.cross(L_[t], L_[u])
        if abs(x[2]) < 1e-9:
            return q
        corners.append((x[0] / x[2], x[1] / x[2]))
    corners = np.float32(corners)
    area = cv2.contourArea(corners)
    if not cv2.isContourConvex(corners.reshape(-1, 1, 2)) or not 0.75 * rw * rh <= area <= 1.2 * rw * rh:
        return q
    pts = cv2.perspectiveTransform(corners.reshape(-1, 1, 2), np.linalg.inv(M)).reshape(-1, 2)
    return np.clip(pts / np.float32([sw - 1, sh - 1]), 0.0, 1.0).astype(np.float32)


def split_spread_q(img: np.ndarray, g=None):
    """Separa una página doble en dos. Devuelve (páginas, g, quads)."""
    from .processing import extract_quad
    g = g or find_gutter(img)
    quads = split_quads(g, img)
    return [extract_quad(img, q, inset_px=0) for q in quads], g, quads


def split_spread(img: np.ndarray):
    """Compatibilidad: (páginas, eje)."""
    pages, g, _ = split_spread_q(img)
    return pages, g["axis"]


def flatten_illumination(f: np.ndarray) -> np.ndarray:
    """Quita sombras amplias (lomo, bordes curvados) dividiendo por el papel estimado. f en 0..1."""
    small, _ = downscale(f, 700)
    k = max(15, int(max(small.shape[:2]) / 18) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    bg = cv2.morphologyEx(small, cv2.MORPH_CLOSE, kernel)
    bg = cv2.GaussianBlur(bg, (0, 0), k / 2)
    bg = cv2.resize(bg, (f.shape[1], f.shape[0]), interpolation=cv2.INTER_LINEAR)
    paper = float(np.percentile(bg, 95))
    return np.clip(f * (paper / np.maximum(bg, 0.04)), 0, 1)


def dewarp_text(img: np.ndarray, bands: int = 28, zones: int = 5, max_shift_frac: float = 0.06):
    """Endereza líneas de texto curvadas cerca del lomo (desplazamiento vertical que varía a lo ancho).

    Mide, en franjas verticales, cuánto se desplazan los renglones respecto a la franja de referencia
    (la más alejada del lomo) mediante correlación de los perfiles de filas, y deshace ese desplazamiento.
    Devuelve (imagen, desplazamiento_máximo_px). Si no hay texto suficiente devuelve la imagen intacta."""
    small, s = downscale(img, 1600)
    small = to_uint8(to_gray(small))
    h, w = small.shape
    _, ink = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    if ink.mean() < 2 or ink.mean() > 120:
        return img, 0.0
    bw = w // bands
    zh = h // zones
    if bw < 8 or zh < 40:
        return img, 0.0
    max_shift = max_shift_frac * h
    dens = [ink[:, i * bw:(i + 1) * bw].mean() for i in range(bands)]
    shifts = np.full((zones, bands), np.nan, np.float32)
    for z in range(zones):
        y0, y1 = z * zh, (z + 1) * zh if z < zones - 1 else h
        profs = [ink[y0:y1, i * bw:(i + 1) * bw].sum(axis=1).astype(np.float32) for i in range(bands)]
        # referencia: franja con más texto en esta zona (normalmente lejos del lomo)
        ref_i = int(np.argmax([p.std() for p in profs]))
        ref = profs[ref_i] - profs[ref_i].mean()
        if ref.std() < 1e-3:
            continue
        shifts[z, ref_i] = 0.0
        # propagar desde la referencia hacia los lados (franjas vecinas se parecen más)
        for direction in (1, -1):
            prev = ref
            acc = 0.0
            i = ref_i + direction
            while 0 <= i < bands:
                p = profs[i] - profs[i].mean()
                if p.std() < 1e-3 or dens[i] < 1:
                    i += direction
                    continue
                d = _xcorr_shift(prev, p, int(max_shift / 4) + 2)
                if d is None:
                    break
                acc += d
                if abs(acc) > max_shift:
                    break
                shifts[z, i] = acc
                prev = p
                i += direction
    if np.isnan(shifts).all():
        return img, 0.0
    # suavizado: por zona, ajuste polinómico en x; luego interpolación entre zonas
    xs = (np.arange(bands) + 0.5) * bw
    fit = np.zeros((zones, w), np.float32)
    xx = np.arange(w, dtype=np.float32)
    good_zones = []
    for z in range(zones):
        ok = ~np.isnan(shifts[z])
        if ok.sum() >= 5:
            c = np.polyfit(xs[ok], shifts[z, ok], 3)
            fit[z] = np.polyval(c, xx)
            fit[z] -= np.median(fit[z])
            good_zones.append(z)
    if not good_zones:
        return img, 0.0
    for z in range(zones):  # zonas sin datos: copiar la zona válida más cercana
        if z not in good_zones:
            fit[z] = fit[min(good_zones, key=lambda q: abs(q - z))]
    zc = (np.arange(zones) + 0.5) * zh
    H, W = img.shape[:2]
    # campo de desplazamiento a resolución reducida -> resolución completa
    field = np.empty((h, w), np.float32)
    yy = np.arange(h, dtype=np.float32)
    for x in range(w):
        field[:, x] = np.interp(yy, zc, fit[:, x])
    field = cv2.resize(field, (W, H), interpolation=cv2.INTER_LINEAR) / s
    max_disp = float(np.abs(field).max())
    if max_disp < 1.0:
        return img, max_disp
    map_x, map_y = np.meshgrid(np.arange(W, dtype=np.float32), np.arange(H, dtype=np.float32))
    map_y = map_y - field  # el renglón de la franja i está desplazado +field respecto a la referencia
    out = cv2.remap(img, map_x, map_y, interpolation=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    return out, max_disp


def _xcorr_shift(a, b, maxs):
    """Desplazamiento (subpíxel) que lleva el perfil b a coincidir con a."""
    n = len(a)
    best, best_d = -1e18, 0
    vals = {}
    for d in range(-maxs, maxs + 1):
        if d >= 0:
            v = float(np.dot(a[d:], b[:n - d]))
        else:
            v = float(np.dot(a[:n + d], b[-d:]))
        vals[d] = v
        if v > best:
            best, best_d = v, d
    if best <= 0:
        return None
    # refinamiento parabólico
    if -maxs < best_d < maxs:
        y0, y1, y2 = vals[best_d - 1], vals[best_d], vals[best_d + 1]
        den = y0 - 2 * y1 + y2
        if den != 0:
            return best_d + 0.5 * (y0 - y2) / den
    return float(best_d)
