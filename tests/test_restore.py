"""Pruebas de restauración (sin hardware): python -m tests.test_restore"""
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from scanstudio import restore  # noqa: E402
from scanstudio.scanner import SimulatedScanner  # noqa: E402

FAILS = 0


def check(cond, msg):
    global FAILS
    print(("OK   " if cond else "FAIL ") + msg)
    FAILS += 0 if cond else 1


def photo():
    return cv2.resize(SimulatedScanner.virtual_photo()[200:1000, 300:1400], None, fx=0.8, fy=0.8,
                      interpolation=cv2.INTER_AREA)


def on_bed(img, angle, dx, dy, bed=(1100, 1300)):
    h, w = img.shape[:2]
    M = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    M[0, 2] += dx
    M[1, 2] += dy
    return cv2.warpAffine(img, M, (bed[1], bed[0]), borderValue=(244, 244, 244))


def test_double_pass():
    clean = photo()
    rng = np.random.default_rng(3)
    yy, xx = np.mgrid[0:clean.shape[0], 0:clean.shape[1]]
    texture = (np.sin(xx * 0.9) * np.sin(yy * 0.9) * 14).astype(np.float32)  # relieve del papel «seda»
    pa = np.clip(clean + texture[..., None], 0, 255).astype(np.uint8)
    pb = np.clip(clean - texture[..., None], 0, 255).astype(np.uint8)  # luz desde el lado opuesto
    for _ in range(40):  # polvo distinto en cada pasada
        for p in (pa, pb):
            cv2.circle(p, (int(rng.integers(0, p.shape[1])), int(rng.integers(0, p.shape[0]))),
                       int(rng.integers(1, 3)), (250, 250, 250), -1)
    a = on_bed(pa, 0.4, 60, 70)
    b = on_bed(cv2.rotate(pb, cv2.ROTATE_180), -0.6, 95, 52)  # foto girada 180° y algo movida
    ref = on_bed(clean, 0.4, 60, 70)
    out, info = restore.combine_rotated_pair(a, b)
    m = on_bed(np.full(clean.shape[:2], 255, np.uint8), 0.4, 60, 70) > 0
    m = cv2.erode(m.astype(np.uint8), np.ones((15, 15), np.uint8)) > 0
    # ya no se promedian las pasadas (eso suavizaba la imagen): sólo se sustituye el polvo de la pasada A
    da = np.abs(a.astype(np.float32) - ref).max(axis=2)
    dust = m & (da > 60)
    e_a = da[dust].mean()
    e_o = np.abs(out.astype(np.float32) - ref).max(axis=2)[dust].mean()
    same = (out == a).all(axis=2)[m & ~cv2.dilate(dust.astype(np.uint8), np.ones((9, 9), np.uint8)).astype(bool)].mean()
    check(e_o < e_a * 0.5, f"doble pasada: polvo {e_a:.1f} → {e_o:.1f} niveles ({info})")
    check(same > 0.8, f"doble pasada: {same:.0%} de los píxeles sin polvo quedan idénticos a la 1.ª pasada")


def natural_photo(h=640, w=860, seed=5):
    """Foto «natural»: manchas suaves, degradados, grano y algo de texto; sin líneas rectas largas."""
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    img = np.zeros((h, w, 3), np.float32)
    for c in range(3):
        img[..., c] = 90 + 60 * np.sin(xx / 97 + c) * np.cos(yy / 131 - c)
    for _ in range(25):
        cx, cy, r = rng.integers(0, w), rng.integers(0, h), rng.integers(20, 90)
        img += (np.exp(-((xx - cx) ** 2 + (yy - cy) ** 2) / (2 * r * r))[..., None] *
                rng.uniform(-60, 60, 3)).astype(np.float32)
    img = np.clip(img + rng.normal(0, 3, img.shape), 0, 255).astype(np.uint8)
    for i in range(4):
        cv2.putText(img, "Familia 1958", (40 + i * 120, 120 + i * 130), cv2.FONT_HERSHEY_SIMPLEX, 1.0,
                    (30, 30, 30), 2, cv2.LINE_AA)
    return img


def test_scratches():
    clean = natural_photo()
    dirty = clean.copy()
    cv2.line(dirty, (30, 40), (700, 520), (245, 245, 245), 2, cv2.LINE_AA)
    cv2.line(dirty, (50, 600), (820, 380), (20, 20, 20), 2, cv2.LINE_AA)
    cv2.line(dirty, (400, 10), (430, 630), (235, 235, 235), 1, cv2.LINE_AA)
    lines = np.any(dirty != clean, axis=2)
    out = restore.remove_scratches(dirty, 2, 300)
    e_before = np.abs(dirty.astype(np.float32) - clean)[lines].mean()
    e_after = np.abs(out.astype(np.float32) - clean)[lines].mean()
    other = ~cv2.dilate(lines.astype(np.uint8), np.ones((9, 9), np.uint8)).astype(bool)
    e_other = np.abs(out.astype(np.float32) - clean)[other].mean()
    check(e_after < e_before * 0.5, f"rayas: error en las rayas {e_before:.1f} → {e_after:.1f} niveles")
    check(e_other < 1.5, f"rayas: resto de la foto casi intacto (cambio medio {e_other:.2f} niveles)")
    out16 = restore.remove_scratches(dirty.astype(np.uint16) * 257, 2, 300)
    check(out16.dtype == np.uint16, "rayas: conserva 16 bits")


def text_page(h=1400, w=1000, seed=0):
    rng = np.random.default_rng(seed)
    page = np.full((h, w), 238, np.uint8)
    y = 90
    while y < h - 90:
        x = 80
        while x < w - 120:
            ww = int(rng.integers(20, 90))
            cv2.putText(page, "m" * max(1, ww // 18), (x, y), cv2.FONT_HERSHEY_SIMPLEX, 0.75, 30, 2)
            x += ww + 18
        y += 38
    return page


def line_score(img):
    """Nitidez de los renglones: varianza del perfil de filas por zonas (renglones rectos = más alta)."""
    g = img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    _, ink = cv2.threshold(g, 0, 1, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    return float(np.mean([ink[:, i:i + 200].sum(axis=1).var() for i in range(0, g.shape[1] - 200, 100)]))


def test_book():
    left, right = text_page(seed=1), text_page(seed=2)
    h, w = left.shape
    spread = np.hstack([left, right]).astype(np.float32)
    xx = np.arange(2 * w, dtype=np.float32)
    shade = 1 - 0.55 * np.exp(-((xx - w) / 70.0) ** 2)  # sombra del lomo
    spread = np.clip(spread * shade[None, :], 0, 255).astype(np.uint8)
    pages, axis = restore.split_spread(spread)
    check(axis == "v" and len(pages) == 2 and abs(pages[0].shape[1] - w) < 40,
          f"libro: lomo detectado (eje {axis}), páginas de {[p.shape[1] for p in pages]} px (esperado ≈{w})")
    # sombra
    f = pages[1].astype(np.float32) / 255
    flat = restore.flatten_illumination(f)
    paper_edge = np.percentile(f[:, :40], 90)
    paper_flat = np.percentile(flat[:, :40], 90)
    check(paper_flat > paper_edge + 0.15, f"libro: sombra del lomo aclarada ({paper_edge:.2f} → {paper_flat:.2f})")
    # curvatura: renglones que se doblan cerca del lomo (x = 0 en la página derecha)
    page = text_page(seed=4)
    X = np.arange(w, dtype=np.float32)
    Y = np.arange(h, dtype=np.float32)
    disp = 26 * np.exp(-X / 220.0)[None, :] * ((Y - h / 2) / (h / 2))[:, None]  # abanico
    mx, my = np.meshgrid(X, Y)
    curved = cv2.remap(page, mx, (my + disp).astype(np.float32), cv2.INTER_LINEAR,
                       borderMode=cv2.BORDER_REPLICATE)
    fixed, maxd = restore.dewarp_text(curved)
    s0, s1, s2 = line_score(page), line_score(curved), line_score(fixed)
    rec = (s2 - s1) / max(1e-6, s0 - s1)
    check(rec > 0.6, f"libro: renglones enderezados, recupera {100 * rec:.0f} % (nitidez recto {s0:.0f} / "
                     f"curvado {s1:.0f} / corregido {s2:.0f}; desplazamiento máx. {maxd:.1f}px)")
    sane = restore.dewarp_text(page)[0]
    check(line_score(sane) > s0 * 0.95, "libro: una página recta no se estropea")


if __name__ == "__main__":
    test_double_pass()
    test_scratches()
    test_book()
    print("\nFALLOS:", FAILS)
    sys.exit(FAILS)
