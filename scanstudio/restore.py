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
def _content_box(small_bgr):
    """Caja (x0, y0, x1, y1) normalizada del libro sobre la cama: lo que se distingue del fondo de los bordes.
    Si no hay un fondo claro alrededor (el libro llena el escaneo), la imagen completa."""
    h, w = small_bgr.shape[:2]
    lab = cv2.cvtColor(small_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    b = max(2, int(0.015 * min(h, w)))
    border = np.concatenate([lab[:b].reshape(-1, 3), lab[-b:].reshape(-1, 3),
                             lab[:, :b].reshape(-1, 3), lab[:, -b:].reshape(-1, 3)])
    bg = np.median(border, axis=0)
    spread = np.median(np.abs(border - bg), axis=0).sum()
    diff = np.abs(lab - bg).sum(axis=2)
    # papel casi del color del fondo: cuenta también el texto/bordes (gradiente), unido con un cierre amplio
    g = cv2.cvtColor(small_bgr, cv2.COLOR_BGR2GRAY)
    edges = cv2.morphologyEx(g, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)) > 40
    mask = ((diff > max(8.0, 3 * spread)) | edges).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    k = max(9, int(0.035 * max(h, w)) | 1)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8))
    n, lbl, stats, _ = cv2.connectedComponentsWithStats(mask)
    big = [i for i in range(1, n) if stats[i, cv2.CC_STAT_AREA] >= 0.01 * w * h]
    if not big:
        return 0.0, 0.0, 1.0, 1.0
    x = min(stats[i, cv2.CC_STAT_LEFT] for i in big)
    y = min(stats[i, cv2.CC_STAT_TOP] for i in big)
    bw = max(stats[i, cv2.CC_STAT_LEFT] + stats[i, cv2.CC_STAT_WIDTH] for i in big) - x
    bh = max(stats[i, cv2.CC_STAT_TOP] + stats[i, cv2.CC_STAT_HEIGHT] for i in big) - y
    if bw * bh < 0.25 * w * h or bw * bh > 0.97 * w * h:  # nada claro, o ya ocupa todo
        return 0.0, 0.0, 1.0, 1.0
    # sólo se recorta por los lados que de verdad son fondo de la cama (el libro puede llenar el escaneo por uno o
    # varios lados: entonces ese borde es papel, no fondo, y no se toca)
    thr = max(8.0, 3 * spread)

    def frac_bg(strip):
        if strip.size == 0:
            return 1.0
        return float(np.mean(np.abs(strip.reshape(-1, 3) - bg).sum(axis=1) < thr))

    def cut(outer, inner):
        # lado recortable: fuera de la caja hay fondo, y justo dentro el papel se distingue de ese fondo (si el
        # papel es del mismo color que el «fondo», el libro llena el escaneo y el margen no se toca)
        return frac_bg(outer) > 0.8 and frac_bg(inner) < 0.5
    m = 0.004
    X1, Y1 = x + bw, y + bh
    x0 = max(0.0, x / w - m) if cut(lab[:, :max(1, x)], lab[y:Y1, x:x + b]) else 0.0
    x1 = min(1.0, X1 / w + m) if cut(lab[:, min(w - 1, X1):], lab[y:Y1, max(0, X1 - b):X1]) else 1.0
    y0 = max(0.0, y / h - m) if cut(lab[:max(1, y)], lab[y:y + b, x:X1]) else 0.0
    y1 = min(1.0, Y1 / h + m) if cut(lab[min(h - 1, Y1):], lab[max(0, Y1 - b):Y1, x:X1]) else 1.0
    return float(x0), float(y0), float(x1), float(y1)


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
    small, _ = downscale(img, 1000)
    small = to_uint8(small)
    if small.ndim == 2:
        small = cv2.cvtColor(small, cv2.COLOR_GRAY2BGR)
    elif small.shape[2] == 4:
        small = np.ascontiguousarray(small[..., :3])
    H, W = small.shape[:2]
    x0, y0, x1, y1 = _content_box(small)
    reg = small[int(y0 * H):max(int(y0 * H) + 8, int(y1 * H)), int(x0 * W):max(int(x0 * W) + 8, int(x1 * W))]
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
    return {"axis": axis, "a": float(a), "b": float(b), "box": (x0, y0, x1, y1), "conf": bool(conf)}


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
    return g


def split_quads(g):
    """Dos cuadriláteros normalizados (TL, TR, BR, BL) a cada lado de la línea del lomo.
    g: dict de find_gutter (o ajustado a mano): axis, a, b (0..1 dentro de box), box."""
    x0, y0, x1, y1 = g["box"]
    a, b = g["a"], g["b"]
    if g["axis"] == "v":  # a: arriba, b: abajo
        ta, tb = x0 + a * (x1 - x0), x0 + b * (x1 - x0)
        return [[[x0, y0], [ta, y0], [tb, y1], [x0, y1]], [[ta, y0], [x1, y0], [x1, y1], [tb, y1]]]
    la, lb = y0 + a * (y1 - y0), y0 + b * (y1 - y0)  # a: izquierda, b: derecha
    return [[[x0, y0], [x1, y0], [x1, lb], [x0, la]], [[x0, la], [x1, lb], [x1, y1], [x0, y1]]]


def split_spread_q(img: np.ndarray, g=None):
    """Separa una página doble en dos. Devuelve (páginas, g, quads)."""
    from .processing import extract_quad
    g = g or find_gutter(img)
    quads = split_quads(g)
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
