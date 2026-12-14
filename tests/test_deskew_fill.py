"""Enderezado fino sin esquinas blancas: lo descubierto se rellena con el borde de la propia página.
python -m tests.test_deskew_fill"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tests  # noqa: E402,F401

import numpy as np  # noqa: E402

from scanstudio import processing  # noqa: E402

FAILS = 0


def check(c, msg):
    global FAILS
    print(("OK   " if c else "FAIL ") + msg)
    FAILS += 0 if c else 1


def paper(h, w, color, dtype=np.uint8, seed=0):
    rng = np.random.default_rng(seed)
    top = 65535 if dtype == np.uint16 else 255
    base = np.array(color, np.float64) * (top / 255.0)
    img = base + rng.normal(0, 6 * top / 255.0, (h, w, 3))
    img[:, :2] = base * 0.3  # filo oscuro del papel (no debe copiarse en las esquinas)
    return np.clip(img, 0, top).astype(dtype)


def corners(im, c):
    h, w = im.shape[:2]
    return [im[:c, :c], im[:c, w - c:], im[h - c:, :c], im[h - c:, w - c:]]


def main():
    for name, color in (("guarda roja", (60, 60, 215)), ("papel crema", (200, 220, 230))):
        for dtype in (np.uint8, np.uint16):
            img = paper(1400, 1000, color, dtype)
            top = 65535 if dtype == np.uint16 else 255
            for ang in (-0.7, 2.5):
                out = processing.rotate_any(img, ang, fill=(top, top, top))
                cs = corners(out, 12)
                white = sum(int((c.reshape(-1, 3).min(1) >= 0.97 * top).sum()) for c in cs)
                ref = np.median(img[20:200, 20:200].reshape(-1, 3), axis=0)
                diff = max(float(np.abs(np.median(c.reshape(-1, 3), axis=0) - ref).max()) for c in cs) / top * 255
                check(white == 0 and diff < 18 and out.shape == img.shape and out.dtype == img.dtype,
                      f"{name}, {np.dtype(dtype).name}, {ang:+.1f}°: esquinas del color del papel "
                      f"(blancos {white}, diferencia {diff:.1f})")
    # gris
    g = paper(800, 600, (180, 180, 180))[..., 0].copy()
    out = processing.rotate_any(g, 1.5, fill=255)
    check(out.ndim == 2 and int((out[:6, :6] >= 247).sum()) == 0, "escala de grises: sin esquinas blancas")
    # con transparencia: las esquinas siguen transparentes (fotos recortadas con forma)
    a = np.dstack([paper(400, 300, (150, 150, 150)), np.full((400, 300), 255, np.uint8)])
    out = processing.rotate_any(a, 3.0, fill=(255, 255, 255, 0))
    check(out[0, 0, 3] == 0, "imagen con transparencia: las esquinas quedan transparentes")
    # el interior no cambia respecto a un giro normal
    img = paper(900, 700, (200, 220, 230))
    out = processing.rotate_any(img, 1.0, fill=(255, 255, 255))
    import cv2
    M = cv2.getRotationMatrix2D((350, 450), 1.0, 1.0)
    plain = cv2.warpAffine(img, M, (700, 900), flags=cv2.INTER_CUBIC)
    check(np.array_equal(out[100:800, 100:600], plain[100:800, 100:600]), "el interior de la página queda intacto")
    print("\nFALLOS:", FAILS)
    return FAILS


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
