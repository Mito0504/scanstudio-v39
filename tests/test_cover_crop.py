"""Portada de color sobre una cama con sombra (la tapa o el grosor del libro oscurecen un lado), y manchas del
papel viejo que el OCR toma por letras."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

import tests  # noqa: E402,F401
from scanstudio import restore as R, ocr_combo as O  # noqa: E402

FAILS = 0


def check(c, msg):
    global FAILS
    print(("OK   " if c else "FAIL ") + msg)
    FAILS += 0 if c else 1


def cover_on_shaded_bed(w=1700, h=2340, seed=3, sides_darker=False):
    rng = np.random.default_rng(seed)
    x = np.linspace(0, 1, w, dtype=np.float32)[None, :]
    if sides_darker:  # la tapa oscurece los bordes izquierdo y derecho (~20 puntos menos que arriba y abajo)
        bed = (175 - 18 * np.clip((x - 0.9) / 0.06, 0, 1) - 22 * np.clip((0.1 - x) / 0.1, 0, 1)
               + np.zeros((h, 1), np.float32))
    else:  # cama gris clara, más oscura hacia la izquierda y con sombra junto al libro
        bed = 150 + 25 * x + np.zeros((h, 1), np.float32)
    img = np.dstack([bed, bed, bed])
    x0, y0, x1, y1 = int(0.16 * w), int(0.14 * h), int(0.87 * w), int(0.89 * h)
    yy, xx = np.mgrid[0:h, 0:w]
    dist = np.maximum.reduce([x0 - xx, xx - x1, y0 - yy, yy - y1]).astype(np.float32)
    shadow = np.clip(1 - dist / (0.05 * w), 0, 1) * 30  # sombra del canto, ~5 % de ancho
    img -= (dist > 0)[..., None] * shadow[..., None]
    img[y0:y1, x0:x1] = (70, 75, 215)  # tapa roja (BGR)
    img = np.clip(img + rng.normal(0, 3, img.shape), 0, 255).astype(np.uint8)
    cv2.rectangle(img, (x0 + 140, y0 + 120), (x1 - 140, y1 - 160), (30, 30, 40), 8)
    cv2.putText(img, "TITULO", (x0 + 330, y0 + 700), cv2.FONT_HERSHEY_SIMPLEX, 4, (30, 30, 40), 10)
    return img, (x0 / w, y0 / h, x1 / w, y1 / h)


def main():
    img, (bx0, by0, bx1, by1) = cover_on_shaded_bed()
    g = R.find_gutter(img)
    q = np.asarray(R.single_page_quad(img, g))
    err = max(abs(q[:, 0].min() - bx0), abs(q[:, 0].max() - bx1), abs(q[:, 1].min() - by0),
              abs(q[:, 1].max() - by1))
    check(err < 0.012, f"portada sobre cama con sombra: recorte al borde de la tapa (error {err:.3f})")
    img, (bx0, by0, bx1, by1) = cover_on_shaded_bed(sides_darker=True)
    q = np.asarray(R.single_page_quad(img, R.find_gutter(img)))
    err = max(abs(q[:, 0].min() - bx0), abs(q[:, 0].max() - bx1), abs(q[:, 1].min() - by0),
              abs(q[:, 1].max() - by1))
    check(err < 0.012, f"cama más oscura a los lados que arriba y abajo: recorte en los 4 lados (error {err:.3f})")

    # OCR: manchas leídas como letras por un solo modelo, y una raya del marco leída como «-»
    def w(t, b, c=90, ln=(0, 0, 0)):
        return {"t": t, "b": b, "c": c, "ln": ln}
    title = [w("Conflictos", [100, 100, 700, 200])]
    hyps = [("A", 1.5, title + [w("p", [900, 600, 1100, 920], 40, (0, 0, 1))]),
            ("B", 1.4, title + [w("-", [720, 90, 750, 300], 50)]),
            ("C", 1.3, title + [w("-", [720, 90, 750, 300], 50)]),
            ("D", 1.0, title + [w("vs", [200, 1500, 280, 1540], 30, (0, 0, 2))]),
            ("E", 0.6, list(title))]
    res = O.combine(hyps, (1200, 2000))
    words = [x["t"] for ln in res["lines"] for x in ln["words"]]
    check(words == ["Conflictos"], f"manchas y rayas fuera del texto ({words})")
    # lo que casi todos leen se queda, aunque sea corto
    hyps = [(n, wt, title + [w("y", [720, 120, 760, 200])]) for n, wt in (("A", 1.5), ("B", 1.4), ("C", 1.0))]
    words = [x["t"] for ln in O.combine(hyps, (1200, 2000))["lines"] for x in ln["words"]]
    check(words == ["Conflictos", "y"], f"palabras cortas de verdad se conservan ({words})")
    print("FALLOS:", FAILS)
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
