"""Inicio y fin de cada página de un libro abierto sobre la cama (con polvo, rayas del sensor, inclinado, páginas
de distinto tamaño). python -m tests.test_book_bounds"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from scanstudio import restore  # noqa: E402

FAILS = 0


def check(c, msg):
    global FAILS
    print(("OK   " if c else "FAIL ") + msg)
    FAILS += 0 if c else 1


def page(w, h, color, seed):
    rng = np.random.default_rng(seed)
    p = np.zeros((h, w, 3), np.uint8)
    p[:] = color
    for y in range(int(h * 0.12), int(h * 0.88), 34):
        x = int(w * 0.12)
        while x < w * 0.85:
            ww = int(rng.integers(20, 80))
            cv2.putText(p, "m" * max(1, ww // 18), (x, y), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (40, 40, 40), 2)
            x += ww + 16
    return p


def bed(H, W, dark=False):
    rng = np.random.default_rng(7)
    if dark:
        b = rng.normal(25, 6, (H, W, 3))
    else:
        b = rng.normal(208, 3, (H, W, 3)) + np.linspace(-6, 6, W)[None, :, None]
        for x in rng.integers(0, W, 12):  # rayas finas del sensor
            b[:, x:x + 2] -= 18
        for _ in range(60):  # polvo
            cv2.circle(b, (int(rng.integers(0, W)), int(rng.integers(0, H))), int(rng.integers(1, 4)), (120,) * 3, -1)
    return np.clip(b, 0, 255).astype(np.uint8)


def compose(pages_wh, colors, angle, off, dark=False, shadow=True):
    """Dos páginas, una encima de otra (lomo horizontal), sobre la cama. Devuelve imagen y cuadriláteros reales."""
    H, W = 2400, 1750
    (w1, h1), (w2, h2) = pages_wh
    cw, ch = max(w1, w2), h1 + h2
    canvas = np.zeros((ch, cw, 3), np.uint8)
    mask = np.zeros((ch, cw), np.uint8)
    x1, x2 = (cw - w1) // 2, (cw - w2) // 2
    canvas[:h1, x1:x1 + w1] = page(w1, h1, colors[0], 1)
    canvas[h1:, x2:x2 + w2] = page(w2, h2, colors[1], 2)
    canvas[h1 - 6:h1 + 6, :] = (canvas[h1 - 6:h1 + 6, :] * 0.8).astype(np.uint8)  # sombra del lomo
    mask[:h1, x1:x1 + w1] = 255
    mask[h1:, x2:x2 + w2] = 255
    truth = [np.array([[x1, 0], [x1 + w1, 0], [x1 + w1, h1], [x1, h1]], float),
             np.array([[x2, h1], [x2 + w2, h1], [x2 + w2, ch], [x2, ch]], float)]
    M = cv2.getRotationMatrix2D((cw / 2, ch / 2), angle, 1.0)
    M[:, 2] += [off[0] - cw / 2 + W / 2, off[1] - ch / 2 + H / 2]
    img = bed(H, W, dark)
    wm = cv2.warpAffine(mask, M, (W, H))
    if shadow:
        ring = cv2.dilate(wm, np.ones((5, 5), np.uint8)) - wm
        img[ring > 0] = (img[ring > 0] * 0.75).astype(np.uint8)
    wc = cv2.warpAffine(canvas, M, (W, H))
    img[wm > 0] = wc[wm > 0]
    return img, [cv2.transform(t.reshape(-1, 1, 2), M).reshape(-1, 2) / [W, H] for t in truth]


def iou(qa, qb, n=800):
    a, b = np.zeros((n, n), np.uint8), np.zeros((n, n), np.uint8)
    cv2.fillPoly(a, [(np.asarray(qa) * n).astype(np.int32)], 1)
    cv2.fillPoly(b, [(np.asarray(qb) * n).astype(np.int32)], 1)
    return (a & b).sum() / max(1, (a | b).sum())


def main():
    red, cream, white = (70, 60, 220), (215, 228, 236), (238, 240, 242)
    cases = [
        ("guarda roja + página crema, centrado", [(1100, 760), (1100, 760)], (red, cream), 0, (0, 0), False),
        ("inclinado 2°", [(1100, 760), (1100, 760)], (red, cream), 2, (60, -90), False),
        ("en una esquina de la cama", [(1000, 700), (1000, 700)], (cream, white), -1, (-260, -400), False),
        ("hojas de distinto tamaño", [(1100, 760), (1000, 740)], (red, white), 0.7, (20, 30), False),
        ("sin tapa (fondo negro)", [(1100, 760), (1100, 760)], (white, white), 1.2, (30, -40), True),
    ]
    for name, wh, cols, ang, off, dark in cases:
        img, truth = compose(wh, cols, ang, off, dark)
        _, g, qs = restore.split_spread_q(img)
        sc = [max(iou(q, t) for t in truth) for q in qs]
        check(g["axis"] == "h" and min(sc) > 0.93, f"{name}: lomo {g['axis']}, páginas IoU {sc[0]:.3f} / {sc[1]:.3f}")
    # recortado ya al libro: no se recorta más (ni a la mancha del texto)
    img, _ = compose([(1100, 760), (1100, 760)], (white, white), 0, (0, 0))
    H, W = img.shape[:2]
    tight = img[H // 2 - 760:H // 2 + 760, W // 2 - 550:W // 2 + 550]
    g = restore.find_gutter(tight)
    q = restore.g_quad(g)
    check(q.min() < 0.02 and q.max() > 0.98, f"escaneo ya recortado al libro: se conserva entero {np.round(q, 2).tolist()}")
    slanted_spine_and_cover()
    print("\nFALLOS:", FAILS)
    return FAILS


def slanted_spine_and_cover():
    """Ajuste fino: el cambio de hoja está INCLINADO respecto del libro (guarda roja junto a página crema) y bajo
    la página roja asoma la tapa (naranja, casi del mismo tono). Cada página debe recortarse por su borde real."""
    rng = np.random.default_rng(3)
    H, W = 1900, 1400
    img = bed(H, W)
    x0, x1, y0, y1 = 100, 1300, 100, 1780
    yb = lambda x: 950 + 0.025 * (x - x0)  # noqa: E731 - cambio de hoja inclinado
    yy, xx = np.mgrid[0:H, 0:W]
    book = (xx >= x0) & (xx < x1) & (yy >= y0) & (yy < y1)
    cover = (xx >= x0 - 14) & (xx < x1 + 14) & (yy >= y0 - 14) & (yy < y1 + 22)
    ring = cv2.dilate(cover.astype(np.uint8), np.ones((7, 7), np.uint8)).astype(bool) & ~cover
    img[ring] = (img[ring] * 0.6).astype(np.uint8)
    img[cover] = (40, 110, 235)  # tapa naranja
    top = book & (yy < yb(xx))
    img[top] = (200, 222, 232)
    img[book & ~top] = (75, 70, 205)  # guarda roja
    img = np.clip(img.astype(np.int16) + rng.integers(-6, 7, img.shape), 0, 255).astype(np.uint8)
    for y in range(180, 880, 40):  # renglones en la página crema
        cv2.line(img, (250, y), (1150, y), (50, 50, 50), 3)
    _, g, qs = restore.split_spread_q(img)
    truth = [np.float32([[x0, y0], [x1, y0], [x1, yb(x1)], [x0, yb(x0)]]),
             np.float32([[x0, yb(x0)], [x1, yb(x1)], [x1, y1], [x0, y1]])]
    for name, t in zip(("crema (arriba)", "roja (abajo)"), truth):
        q = min(qs, key=lambda q: np.abs(np.asarray(q) * [W - 1, H - 1] - t).max())
        err = float(np.abs(np.asarray(q) * [W - 1, H - 1] - t).max())
        check(err <= 6.0, f"lomo inclinado y tapa: página {name}, esquinas a {err:.1f} px (≤ 6)")


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
