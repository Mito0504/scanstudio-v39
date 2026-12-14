"""Libro dividido: las páginas salen DERECHAS y en orden de lectura (izquierda primero), se ponga como se ponga el
libro sobre la cama. python -m tests.test_book_upright"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tests  # noqa: E402,F401

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from scanstudio import export, processing  # noqa: E402
from scanstudio.gui import main_window as mw  # noqa: E402

FAILS = 0
LINES = ["La historia de la patria", "se escribe con paciencia", "y con memoria de todos", "los que vinieron antes",
         "Capitulo primero del libro", "sobre la ciudad y el campo", "donde nacieron sus padres", "y trabajaron siempre"]


def check(c, msg):
    global FAILS
    print(("OK   " if c else "FAIL ") + msg)
    FAILS += 0 if c else 1


def page(color, w=850, h=1150):
    p = np.full((h, w, 3), color, np.uint8)
    for i, t in enumerate(LINES * 2):
        cv2.putText(p, t, (70, 120 + i * 60), cv2.FONT_HERSHEY_DUPLEX, 1.05, (25, 25, 25), 2, cv2.LINE_AA)
    return p


def spread_on_bed(turn):
    """Libro abierto derecho (izquierda crema, derecha azulada) girado `turn`° (horario) sobre la cama."""
    left, right = page((205, 225, 235)), page((235, 215, 195))
    book = np.hstack([left, np.full((left.shape[0], 6, 3), 90, np.uint8), right])
    book = processing.rotate90(book, turn)
    h, w = book.shape[:2]
    bed = np.full((h + 300, w + 300, 3), 212, np.uint8)
    bed[150:150 + h, 150:150 + w] = book
    return bed


def is_left(im):
    b, g, r = [float(x) for x in np.median(im.reshape(-1, 3)[::50], axis=0)]
    return r > b  # crema (izquierda) frente a azulada (derecha)


def main():
    if not export.find_tesseract():
        print("Sin Tesseract: no se puede comprobar la orientación por texto.\n\nFALLOS: 0")
        return 0
    for turn in (0, 90, 180, 270):
        img = spread_on_bed(turn)
        out, _warn = mw.finish_scan(img, "book", "", None, False, 0, None)  # «Girar automáticamente» apagado
        rots = {o["rot"] for o in out.origins}
        check(len(out) == 2 and rots == {(360 - turn) % 360},
              f"libro girado {turn}° en la cama: ambas páginas giradas {sorted(rots)}° para verse derechas")
        check(len(out) == 2 and is_left(out[0]) and not is_left(out[1]),
              f"  girado {turn}°: primero la página izquierda, después la derecha")
        check(all(im.shape[0] > im.shape[1] for im in out), f"  girado {turn}°: páginas verticales (derechas)")
        deg, conf = processing.detect_orientation(out[0])
        check(conf < 3.0 or deg == 0, f"  girado {turn}°: el texto de la primera página se lee derecho")
    # «Dividir páginas» a mano: mismo resultado
    img = spread_on_bed(90)
    from scanstudio.restore import find_gutter
    res = mw.split_book_job(img, find_gutter(img))
    check(len(res) == 2 and is_left(res[0]) and res.origins[0]["rot"] == 270 and res[0].shape[0] > res[0].shape[1],
          "«Dividir páginas»: derechas y la izquierda primero")
    print("\nFALLOS:", FAILS)
    return FAILS


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
