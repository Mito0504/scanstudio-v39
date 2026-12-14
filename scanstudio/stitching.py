"""Unión de varias tomas de una fotografía grande escaneada por partes.

En un escáner plano todas las tomas tienen la misma escala (misma resolución) y sólo
cambian rotación y desplazamiento, así que se usa un modelo rígido (euclidiano):
  1. detección del fondo de la cama en cada toma (para ignorar zonas sin foto)
  2. puntos SIFT + RANSAC (modelo rígido) entre todos los pares
  3. árbol de expansión máxima por número de coincidencias, refinamiento subpíxel ECC
  4. compensación de ganancia por canal en las zonas solapadas
  5. fusión por franjas (memoria acotada) con pesos de distancia al borde
  6. recorte al rectángulo interior máximo o a la envolvente
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, List, Optional

import cv2
import numpy as np

from .imgio import downscale, to_gray, to_uint8

REG_MAX_SIDE = 1800


@dataclass
class Tile:
    image: np.ndarray                 # imagen recortada a su contenido (tipo nativo)
    mask_small: np.ndarray            # máscara de contenido (uint8) a escala `mask_scale`
    mask_scale: float
    offset: tuple = (0, 0)            # recorte aplicado respecto a la toma original


@dataclass
class StitchResult:
    image: np.ndarray
    report: List[str] = field(default_factory=list)
    transforms: List[np.ndarray] = field(default_factory=list)
    ok: bool = True
    inner_quad: Optional[list] = None  # rectángulo interior sin bordes vacíos (normalizado al resultado)


class StitchError(Exception):
    pass


# --------------------------------------------------------- fondo de la cama ---
def content_mask(img: np.ndarray, detect_background=True, max_side=900):
    small, s = downscale(img, max_side)
    small = to_uint8(small)
    if small.ndim == 2:
        small = cv2.cvtColor(small, cv2.COLOR_GRAY2BGR)
    h, w = small.shape[:2]
    full = np.full((h, w), 255, np.uint8)
    if not detect_background:
        return cv2.erode(full, np.ones((3, 3), np.uint8)), s
    lab = cv2.cvtColor(cv2.GaussianBlur(small, (5, 5), 0), cv2.COLOR_BGR2LAB).astype(np.float32)
    b = max(3, int(0.012 * max(h, w)))
    strips = {"top": lab[:b], "bottom": lab[-b:], "left": lab[:, :b], "right": lab[:, -b:]}
    seeds = np.zeros((h, w), np.uint8)
    colors = []
    for name, st in strips.items():
        px = st.reshape(-1, 3)
        med = np.median(px, axis=0)
        near = np.linalg.norm(px - med, axis=1) < 8
        if near.mean() > 0.85 and px.std(axis=0).mean() < 7:
            colors.append(med)
            if name == "top":
                seeds[:b] = 1
            elif name == "bottom":
                seeds[-b:] = 1
            elif name == "left":
                seeds[:, :b] = 1
            else:
                seeds[:, -b:] = 1
    if not colors:
        return cv2.erode(full, np.ones((5, 5), np.uint8)), s
    cand = np.zeros((h, w), bool)
    for c in colors:
        cand |= np.linalg.norm(lab - c, axis=2) < 11
    cand = cand.astype(np.uint8)
    n, labels = cv2.connectedComponents(cand, connectivity=4)
    seed_labels = np.unique(labels[(seeds > 0) & (cand > 0)])
    seed_labels = seed_labels[seed_labels > 0]
    bg = np.isin(labels, seed_labels)
    mask = (~bg).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    if n <= 1:
        return cv2.erode(full, np.ones((5, 5), np.uint8)), s
    biggest = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    mask = (labels == biggest).astype(np.uint8) * 255
    # rellenar huecos (zonas claras de la foto dentro del contorno)
    cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    mask = np.zeros_like(mask)
    cv2.drawContours(mask, cnts, -1, 255, -1)
    mask = cv2.erode(mask, np.ones((5, 5), np.uint8))  # evita el filo del papel y del CIS
    return mask, s


def prepare_tile(img: np.ndarray, detect_background=True) -> Tile:
    mask, s = content_mask(img, detect_background)
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        raise StitchError("La toma parece vacía: no se detectó la fotografía sobre la cama.")
    pad = 4
    x0, x1 = max(0, xs.min() - pad), min(mask.shape[1], xs.max() + pad + 1)
    y0, y1 = max(0, ys.min() - pad), min(mask.shape[0], ys.max() + pad + 1)
    X0, Y0 = int(x0 / s), int(y0 / s)
    X1, Y1 = min(img.shape[1], int(np.ceil(x1 / s))), min(img.shape[0], int(np.ceil(y1 / s)))
    crop = img[Y0:Y1, X0:X1]
    if crop.nbytes <= 300 * 1024 * 1024:  # tomas normales: copia compacta en RAM
        crop = np.ascontiguousarray(crop)
    # (tomas enormes, p. ej. 4800 ppp: se quedan como vista del archivo en disco; se leen por bloques)
    # Máscara a la escala de la imagen recortada (misma s)
    msk = mask[y0:y1, x0:x1]
    target = (max(1, int(round(crop.shape[1] * s))), max(1, int(round(crop.shape[0] * s))))
    msk = cv2.resize(msk, target, interpolation=cv2.INTER_NEAREST)
    return Tile(crop, msk, s, (X0, Y0))


# --------------------------------------------------------- registro -----------
def _small_gray(img, scale):
    """Gris de 8 bits a la escala dada SIN convertir la imagen completa (tomas de varios GB)."""
    h, w = img.shape[:2]
    if scale < 1:
        img, _ = downscale(img, max(1, int(round(max(h, w) * scale))))
    return to_uint8(to_gray(np.ascontiguousarray(img)))


class _Feat:
    def __init__(self, tile: Tile, scale: float):
        small = _small_gray(tile.image, scale)
        scale = small.shape[1] / tile.image.shape[1]  # escala real tras redondear
        small = cv2.createCLAHE(2.0, (8, 8)).apply(small)
        m = cv2.resize(tile.mask_small, (small.shape[1], small.shape[0]), interpolation=cv2.INTER_NEAREST)
        sift = cv2.SIFT_create(nfeatures=8000, contrastThreshold=0.02)
        kp, des = sift.detectAndCompute(small, m)
        self.pts = np.array([k.pt for k in kp], np.float32).reshape(-1, 2) / scale if kp else np.zeros((0, 2), np.float32)
        self.des = des
        self.scale = scale


def _rigid_from(M):
    A = M[:, :2]
    sc = np.sqrt(abs(np.linalg.det(A)))
    R = A / max(sc, 1e-9)
    return np.hstack([R, M[:, 2:3]]), sc


def _match(fa: _Feat, fb: _Feat):
    """Transformación que lleva coordenadas de b a coordenadas de a. Devuelve (M 2×3, inliers)."""
    if fa.des is None or fb.des is None or len(fa.des) < 8 or len(fb.des) < 8:
        return None, 0
    matcher = cv2.FlannBasedMatcher(dict(algorithm=1, trees=5), dict(checks=80))
    knn = matcher.knnMatch(fb.des, fa.des, k=2)
    good = [m for m, *rest in knn if rest and m.distance < 0.75 * rest[0].distance]
    if len(good) < 10:
        return None, len(good)
    src = fb.pts[[m.queryIdx for m in good]]
    dst = fa.pts[[m.trainIdx for m in good]]
    thr = 2.5 / fa.scale
    M, inl = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC, ransacReprojThreshold=thr,
                                         maxIters=8000, confidence=0.999)
    if M is None:
        return None, 0
    n_in = int(inl.sum())
    M, sc = _rigid_from(M)
    if abs(sc - 1) > 0.05 or n_in < 12:
        return None, n_in
    # reajuste rígido por mínimos cuadrados con los inliers
    sel = inl.ravel() > 0
    M = _fit_rigid(src[sel], dst[sel])
    return M, n_in


def _fit_rigid(src, dst):
    cs, cd = src.mean(0), dst.mean(0)
    H = (src - cs).T @ (dst - cd)
    U, _, Vt = np.linalg.svd(H)
    R = Vt.T @ U.T
    if np.linalg.det(R) < 0:
        Vt[1] *= -1
        R = Vt.T @ U.T
    t = cd - R @ cs
    return np.hstack([R, t[:, None]]).astype(np.float64)


def _to3(M):
    return np.vstack([M, [0, 0, 1]])


def _refine_ecc(ta: Tile, tb: Tile, M_ba, scale):
    """Refinamiento subpíxel con ECC (modelo euclidiano)."""
    def prep(t):
        g = _small_gray(t.image, scale)
        m = cv2.resize(t.mask_small, (g.shape[1], g.shape[0]), interpolation=cv2.INTER_NEAREST)
        return g.astype(np.float32) / 255.0, m
    A, ma = prep(ta)
    B, mb = prep(tb)
    S = np.diag([scale, scale, 1.0])
    M_small = S @ _to3(M_ba) @ np.linalg.inv(S)          # b_small -> a_small
    warp = np.linalg.inv(M_small)[:2].astype(np.float32)  # a_small -> b_small
    try:
        crit = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 80, 1e-6)
        _, warp = cv2.findTransformECC(A, B, warp, cv2.MOTION_EUCLIDEAN, crit, mb, 5)
    except cv2.error:
        return M_ba, False
    M_new_small = np.linalg.inv(_to3(warp.astype(np.float64)))
    M_new = (np.linalg.inv(S) @ M_new_small @ S)[:2]
    # aceptar sólo correcciones pequeñas
    h, w = tb.image.shape[:2]
    corners = np.array([[0, 0, 1], [w, 0, 1], [w, h, 1], [0, h, 1]], np.float64).T
    delta = np.abs(_to3(M_new) @ corners - _to3(M_ba) @ corners).max()
    if delta > 6.0 / scale:
        return M_ba, False
    return M_new, True


def quick_overlap(new_img: np.ndarray, previous: List[np.ndarray], detect_background=True) -> int:
    """Comprobación rápida de solapamiento para el asistente (máximo nº de coincidencias)."""
    if not previous:
        return -1
    tiles = [prepare_tile(i, detect_background) for i in [new_img] + previous]
    scale = min(1.0, 700.0 / max(max(t.image.shape[:2]) for t in tiles))
    feats = [_Feat(t, scale) for t in tiles]
    best = 0
    for f in feats[1:]:
        _, n = _match(f, feats[0])
        best = max(best, n)
    return best


# --------------------------------------------------------- composición --------
def _max_inner_rect(mask):
    """Rectángulo axial máximo dentro de la máscara (algoritmo del histograma)."""
    h, w = mask.shape
    heights = np.zeros(w, np.int32)
    best = (0, 0, 0, 0, 0)  # área, x, y, w, h
    for y in range(h):
        row = mask[y] > 0
        heights = np.where(row, heights + 1, 0)
        stack = []
        for x in range(w + 1):
            cur = heights[x] if x < w else 0
            start = x
            while stack and stack[-1][1] >= cur:
                sx, sh = stack.pop()
                area = sh * (x - sx)
                if area > best[0]:
                    best = (area, sx, y - sh + 1, x - sx, sh)
                start = sx
            stack.append((start, cur))
    return best[1:]


def stitch(images: List[np.ndarray], exposure=True, refine=True, crop="inner",
           detect_background=True, progress: Optional[Callable[[str, float], None]] = None) -> StitchResult:
    def say(msg, frac):
        if progress:
            progress(msg, frac)

    n = len(images)
    if n < 2:
        raise StitchError("Se necesitan al menos dos tomas.")
    if len({i.ndim for i in images}) != 1 or len({i.dtype for i in images}) != 1:
        raise StitchError("Todas las tomas deben tener el mismo modo de color y profundidad.")
    say("Detectando la fotografía en cada toma…", 0.02)
    tiles = [prepare_tile(i, detect_background) for i in images]
    max_side = max(max(t.image.shape[:2]) for t in tiles)
    scale = min(1.0, REG_MAX_SIDE / max_side)
    say("Buscando puntos característicos…", 0.08)
    feats = []
    for k, t in enumerate(tiles):
        feats.append(_Feat(t, scale))
        say(f"Puntos característicos: toma {k + 1}/{n}", 0.08 + 0.2 * (k + 1) / n)

    pair = {}
    total = n * (n - 1) // 2
    done = 0
    for i in range(n):
        for j in range(i + 1, n):
            M, inl = _match(feats[i], feats[j])   # j -> i
            if M is not None:
                pair[(i, j)] = (M, inl)
                pair[(j, i)] = (np.linalg.inv(_to3(M))[:2], inl)
            done += 1
            say(f"Emparejando tomas ({done}/{total})…", 0.28 + 0.22 * done / total)

    # árbol de expansión máxima desde la toma con más conexiones
    strength = [sum(v[1] for (a, b), v in pair.items() if a == i) for i in range(n)]
    root = int(np.argmax(strength))
    T = {root: np.eye(3)}
    parent = {root: None}
    report = []
    while len(T) < n:
        best = None
        for (a, b), (M, inl) in pair.items():
            if a in T and b not in T and (best is None or inl > best[3]):
                best = (a, b, M, inl)
        if best is None:
            missing = [str(k + 1) for k in range(n) if k not in T]
            raise StitchError("No se encontró suficiente solapamiento para la(s) toma(s) "
                              + ", ".join(missing) + ". Repita esas tomas con ≥ 30 % de solapamiento.")
        a, b, M, inl = best
        if refine:
            ref_scale = min(1.0, 2 * scale, 3000.0 / max(max(tiles[a].image.shape[:2]), max(tiles[b].image.shape[:2])))
            M, refined = _refine_ecc(tiles[a], tiles[b], M, ref_scale)
        else:
            refined = False
        T[b] = T[a] @ _to3(M)
        parent[b] = a
        ang = np.degrees(np.arctan2(T[b][1, 0], T[b][0, 0]))
        report.append(f"Toma {b + 1} → toma {a + 1}: {inl} coincidencias, giro {ang:+.2f}°"
                      + (", ajuste subpíxel" if refined else ""))
    say("Alineación completa.", 0.55)

    # ganancias por canal
    ch = 1 if tiles[0].image.ndim == 2 else 3
    gains = {root: np.ones(ch, np.float32)}
    if exposure:
        order = sorted(T.keys(), key=lambda k: 0 if parent[k] is None else 1)
        pending = [k for k in T if parent[k] is not None]
        while pending:
            for k in list(pending):
                p = parent[k]
                if p not in gains:
                    continue
                gains[k] = gains[p] * _overlap_gain(tiles[p], tiles[k], np.linalg.inv(T[p]) @ T[k])
                pending.remove(k)
        del order
    else:
        for k in T:
            gains[k] = np.ones(ch, np.float32)

    # lienzo
    corners_all = []
    for k, t in enumerate(tiles):
        h, w = t.image.shape[:2]
        c = np.array([[0, 0, 1], [w, 0, 1], [w, h, 1], [0, h, 1]], np.float64).T
        corners_all.append((T[k] @ c)[:2].T)
    allc = np.vstack(corners_all)
    minx, miny = np.floor(allc.min(0))
    maxx, maxy = np.ceil(allc.max(0))
    O = np.array([[1, 0, -minx], [0, 1, -miny], [0, 0, 1]])
    W, H = int(maxx - minx), int(maxy - miny)
    _check_size(W, H, tiles)

    # máscaras de unión a baja resolución para el recorte
    ls = min(1.0, 1200.0 / max(W, H))
    union = np.zeros((max(1, int(H * ls)), max(1, int(W * ls))), np.uint8)
    Sl = np.diag([ls, ls, 1.0])
    for k, t in enumerate(tiles):
        Sm = np.diag([1 / t.mask_scale, 1 / t.mask_scale, 1.0])
        A = (Sl @ O @ T[k] @ Sm)[:2]
        union = np.maximum(union, cv2.warpAffine(t.mask_small, A, (union.shape[1], union.shape[0]),
                                                 flags=cv2.INTER_NEAREST))
    inner_rect = None
    try:
        small_u, us = downscale(union, 420)
        small_u = cv2.erode((small_u > 127).astype(np.uint8), np.ones((3, 3), np.uint8))
        x, y, w, h = _max_inner_rect(small_u)
        f = 1.0 / (ls * us)
        inner_rect = (max(0, int(np.ceil((x + 1) * f))), max(0, int(np.ceil((y + 1) * f))),
                      min(W, int((x + w - 1) * f)), min(H, int((y + h - 1) * f)))
    except Exception:  # noqa: BLE001
        if crop == "inner":
            raise
    if crop == "inner":
        cx0, cy0, cx1, cy1 = inner_rect
    else:
        ys, xs = np.nonzero(union)
        cx0, cy0 = int(xs.min() / ls), int(ys.min() / ls)
        cx1, cy1 = min(W, int((xs.max() + 1) / ls)), min(H, int((ys.max() + 1) / ls))
    cx0, cy0 = max(0, cx0), max(0, cy0)
    cx1, cy1 = min(W, cx1), min(H, cy1)
    inner_quad = None  # rectángulo interior (sin bordes vacíos), normalizado al resultado: sugerencia de recorte
    if inner_rect and cx1 > cx0 and cy1 > cy0:
        ix0, iy0, ix1, iy1 = inner_rect
        nx0, ny0 = (ix0 - cx0) / (cx1 - cx0), (iy0 - cy0) / (cy1 - cy0)
        nx1, ny1 = (ix1 - cx0) / (cx1 - cx0), (iy1 - cy0) / (cy1 - cy0)
        nx0, ny0, nx1, ny1 = (min(1.0, max(0.0, v)) for v in (nx0, ny0, nx1, ny1))
        if nx1 > nx0 and ny1 > ny0:
            inner_quad = [[nx0, ny0], [nx1, ny0], [nx1, ny1], [nx0, ny1]]
    OW, OH = cx1 - cx0, cy1 - cy0
    if OW < 16 or OH < 16:
        raise StitchError("El resultado del recorte es demasiado pequeño; pruebe el modo 'envolvente'.")
    C = np.array([[1, 0, -cx0], [0, 1, -cy0], [0, 0, 1]]) @ O

    # pesos: distancia al borde del contenido (a escala de máscara)
    dists = []
    for t in tiles:
        # distancia al borde del contenido Y al borde de la toma: si la foto cubre la toma entera (lo normal al
        # escanear por partes algo más grande que la cama) la máscara no tiene ceros y OpenCV devuelve una
        # distancia «infinita" -> pesos inf -> NaN -> resultado NEGRO. Con un marco de ceros nunca ocurre.
        m = cv2.copyMakeBorder(t.mask_small, 1, 1, 1, 1, cv2.BORDER_CONSTANT, value=0)
        d = cv2.distanceTransform(m, cv2.DIST_L2, 5)[1:-1, 1:-1].astype(np.float32)
        d = np.nan_to_num(d, nan=0.0, posinf=0.0) / np.float32(t.mask_scale)
        d = np.minimum(d, np.float32(1e6))  # (pesos finitos siempre: w = d³ < 1e18)
        dists.append(d)

    dtype = tiles[0].image.dtype
    maxv = 65535.0 if dtype == np.uint16 else 255.0

    def fuse(gains, label=""):
        from .scanner import _big_array
        out = _big_array((OH, OW) if ch == 1 else (OH, OW, ch), dtype)  # en disco si es enorme
        colw = min(OW, BLOCK_COLS)
        band = int(max(64, min(OH, 60e6 // max(1, colw * ch))))
        bboxes = []
        for k, t in enumerate(tiles):
            c = (C @ np.vstack([corners_all[k].T, np.ones(4)]))[:2]
            bboxes.append((int(np.floor(c[0].min())), int(np.floor(c[1].min())),
                           int(np.ceil(c[0].max())), int(np.ceil(c[1].max()))))
        y0 = 0
        while y0 < OH:
            y1 = min(OH, y0 + band)
            bh = y1 - y0
            for c0 in range(0, OW, colw):
                c1 = min(OW, c0 + colw)
                bw = c1 - c0
                acc = np.zeros((bh, bw, ch), np.float32)
                wsum = np.zeros((bh, bw), np.float32)
                for k, t in enumerate(tiles):
                    bx0, by0, bx1, by1 = bboxes[k]
                    if by1 < y0 or by0 > y1 or bx1 < c0 or bx0 > c1:
                        continue
                    xa, xb = max(c0, bx0), min(c1, bx1)
                    if xb <= xa:
                        continue
                    Tb = np.array([[1, 0, -xa], [0, 1, -y0], [0, 0, 1]]) @ C @ T[k]  # toma -> bloque
                    img_w = _warp_region(t.image, Tb, (xb - xa, bh))
                    if img_w is None:
                        continue
                    Sm = np.diag([1 / t.mask_scale, 1 / t.mask_scale, 1.0])
                    dw = cv2.warpAffine(dists[k], (Tb @ Sm)[:2], (xb - xa, bh), flags=cv2.INTER_LINEAR,
                                        borderMode=cv2.BORDER_CONSTANT, borderValue=0)
                    w3 = dw * dw * dw
                    img_f = img_w.astype(np.float32).reshape(bh, xb - xa, ch) * gains[k].reshape(1, 1, ch)
                    acc[:, xa - c0:xb - c0] += img_f * w3[..., None]
                    wsum[:, xa - c0:xb - c0] += w3
                empty = ~(wsum > 1e-6)  # (también NaN)
                res = np.nan_to_num(acc / np.maximum(wsum, 1e-6)[..., None], nan=0.0, posinf=maxv, neginf=0.0)
                res[empty] = maxv
                res = np.clip(res + 0.5, 0, maxv).astype(dtype)
                out[y0:y1, c0:c1] = res[..., 0] if ch == 1 else res
                del acc, wsum, res
            say(f"Fusionando{label}… {int(100 * y1 / OH)} %", 0.6 + 0.38 * y1 / OH)
            y0 = y1
        if isinstance(out, np.memmap):
            out.flush()

        return out

    from .proc import log
    tile_stats = [_stats(t.image, t.mask_small) for t in tiles]
    log("Unión: tomas " + " | ".join(f"{k + 1}: {s}" for k, s in enumerate(tile_stats))
        + " · ganancias " + ", ".join(f"{k + 1}: {np.round(g, 3).tolist()}" for k, g in sorted(gains.items()))
        + f" · lienzo {OW}×{OH} desde ({cx0},{cy0})")
    out = fuse(gains)
    content = (float(np.mean([s["media"] for s in tile_stats])) if tile_stats else 0.0,
               float(np.mean([s["negro_%"] for s in tile_stats])) if tile_stats else 0.0)
    r = _stats(out)
    log(f"Unión: resultado {r}")
    if _looks_empty(r, content, maxv):
        # el resultado no se parece a las tomas (negro/vacío): se repite sin igualar exposición
        log("Unión: resultado casi vacío; se repite sin igualar exposición.")
        del out  # (libera la memoria del intento fallido antes del segundo)
        out = fuse({k: np.ones(ch, np.float32) for k in gains}, " (2.º intento)")
        r = _stats(out)
        log(f"Unión: 2.º intento {r}")
        if _looks_empty(r, content, maxv):
            raise StitchError("La unión salió vacía (negra) aunque las tomas tienen imagen. Las tomas se guardaron; pruebe «Envolvente completa» o «Unir archivos ya escaneados». Detalle en registro.txt.")
        report.append("Exposición sin igualar (el ajuste automático daba un resultado vacío).")
    report.append(f"Resultado: {OW} × {OH} px a partir de {n} tomas.")
    say("Listo.", 1.0)
    return StitchResult(out, report, [C @ T[k] for k in range(n)], inner_quad=inner_quad)


BLOCK_COLS = 12000  # ancho máximo de cada bloque de la fusión (OpenCV: < 32767 px y < 2 GB)


def _check_size(W, H, tiles):
    """El resultado cabe en el disco (se escribe en un archivo temporal si es enorme)."""
    import shutil
    import tempfile
    im = tiles[0].image
    ch = 1 if im.ndim == 2 else im.shape[2]
    need = W * H * ch * im.dtype.itemsize
    # sin límite de tamaño: el resultado se escribe en disco por bloques; sólo hace falta espacio libre
    free =shutil.disk_usage(tempfile.gettempdir()).free
    if need > 0.9 * free:
        raise StitchError(f"No hay espacio en disco para el resultado: necesita {need / 1e9:.1f} GB y hay "
                          f"{free / 1e9:.1f} GB libres.")


def _warp_region(src, M, size):
    """warpAffine leyendo SÓLO la zona de la toma que cae en el bloque (las tomas enormes pueden estar en disco
    y medir varios GB: OpenCV no admite más de ~2 GB ni lados de más de 32767 px). M: toma -> bloque (3×3)."""
    w, h = size
    inv = np.linalg.inv(M)
    c = inv @ np.array([[0, w, w, 0], [0, 0, h, h], [1, 1, 1, 1]], np.float64)
    sx0, sy0 = int(np.floor(c[0].min())) - 2, int(np.floor(c[1].min())) - 2
    sx1, sy1 = int(np.ceil(c[0].max())) + 3, int(np.ceil(c[1].max())) + 3
    H0, W0 = src.shape[:2]
    sx0, sy0, sx1, sy1 = max(0, sx0), max(0, sy0), min(W0, sx1), min(H0, sy1)
    if sx1 <= sx0 or sy1 <= sy0:
        return None
    region = np.ascontiguousarray(src[sy0:sy1, sx0:sx1])
    Ml = M @ np.array([[1, 0, sx0], [0, 1, sy0], [0, 0, 1]], np.float64)  # zona -> bloque
    return cv2.warpAffine(region, Ml[:2], (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT,
                          borderValue=0)


def _stats(img, mask=None):
    """Valores de una imagen (muestra reducida, sin cargarla entera): media/mín/máx y % de negro."""
    step = max(1, int(max(img.shape[:2]) / 600))
    s = np.asarray(img[::step, ::step])
    if mask is not None and mask.size:
        m = cv2.resize(mask, (s.shape[1], s.shape[0]), interpolation=cv2.INTER_NEAREST) > 0
        if m.any():
            s = s[m]
    s = s.astype(np.float64)
    full = 65535.0 if img.dtype == np.uint16 else 255.0
    lum = s.max(-1) if s.ndim >= 2 and s.shape[-1] in (3, 4) and img.ndim == 3 else s
    return {"dtype": str(img.dtype), "forma": list(img.shape), "media": round(float(s.mean()), 1),
            "min": round(float(s.min()), 1), "max": round(float(s.max()), 1),
            "negro_%": round(float((lum < 0.03 * full).mean() * 100), 1)}


def _looks_empty(r, content, maxv):
    """Resultado negro/oscurecido que no se parece a las tomas (que sí tienen imagen).
    content: (media de las tomas, % de negro de las tomas)."""
    mean, black = content
    return mean > 0.06 * maxv and (r["media"] < 0.35 * mean or r["negro_%"] > min(97.0, black + 40.0))


def _overlap_gain(ta: Tile, tb: Tile, M_ba3):
    """Ganancia por canal para igualar b con a en su zona común."""
    s = 400.0 / max(ta.image.shape[:2])
    s = min(1.0, s)

    def small(t):
        im = to_uint8(np.ascontiguousarray(downscale(t.image, int(max(t.image.shape[:2]) * s))[0]))
        m = cv2.resize(t.mask_small, (im.shape[1], im.shape[0]), interpolation=cv2.INTER_NEAREST)
        return im.astype(np.float32), m
    A, ma = small(ta)
    B, mb = small(tb)
    sa = A.shape[1] / ta.image.shape[1]
    sb = B.shape[1] / tb.image.shape[1]
    M = np.diag([sa, sa, 1]) @ M_ba3 @ np.diag([1 / sb, 1 / sb, 1])
    Bw = cv2.warpAffine(B, M[:2], (A.shape[1], A.shape[0]))
    mw = cv2.warpAffine(mb, M[:2], (A.shape[1], A.shape[0]), flags=cv2.INTER_NEAREST)
    ov = (ma > 0) & (mw > 0)
    ov = cv2.erode(ov.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    if ov.sum() < 200:
        return np.ones(1 if A.ndim == 2 else 3, np.float32)
    if A.ndim == 2:
        A, Bw = A[..., None], Bw[..., None]
    g = np.array([A[..., c][ov].mean() / max(Bw[..., c][ov].mean(), 1e-3) for c in range(A.shape[2])],
                 np.float32)
    g = np.where(np.isfinite(g) & (g > 0), g, 1.0).astype(np.float32)  # nunca NaN/0
    return np.clip(g, 0.85, 1.18)
