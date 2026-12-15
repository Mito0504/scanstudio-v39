"""Libros: una sola hoja sobre la cama (portada, contraportada, hoja suelta) no se divide en dos aunque se
escanee como libro; un libro abierto sí. python -m tests.test_book_single"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import tests  # noqa: E402,F401
from scanstudio import restore  # noqa: E402
from scanstudio.gui import main_window as mw  # noqa: E402
from tests.test_book_split import endpaper_spread  # noqa: E402
from tests.test_restore import text_page  # noqa: E402

FAILS = 0


def check(c, msg):
    global FAILS
    print(("OK   " if c else "FAIL ") + msg)
    FAILS += 0 if c else 1


def cover(sideways=True):
    """Tapa roja con marco y título grande centrado (cruza la línea donde se cortaría), sobre la cama; acostada
    (texto vertical) si sideways. Toca el borde de arriba de la cama, como en un escaneo real."""
    h, w = 1300, 900
    page = np.zeros((h, w, 3), np.uint8)
    page[:] = (70, 70, 210)
    rng = np.random.default_rng(4)
    page = np.clip(page.astype(np.int16) + rng.integers(-10, 10, page.shape), 0, 255).astype(np.uint8)
    cv2.rectangle(page, (90, 110), (w - 90, h - 110), (25, 25, 25), 7)
    for k, (txt, sc) in enumerate((("CONFLICTOS", 2.4), ("MILITARES Y", 2.4), ("POLITICOS", 2.4), ("1951", 1.4))):
        (tw, _th), _ = cv2.getTextSize(txt, cv2.FONT_HERSHEY_DUPLEX, sc, 5)
        cv2.putText(page, txt, ((w - tw) // 2, 520 + 110 * k + (200 if k == 3 else 0)), cv2.FONT_HERSHEY_DUPLEX,
                    sc, (20, 20, 20), 5)
    if sideways:
        page = cv2.rotate(page, cv2.ROTATE_90_COUNTERCLOCKWISE)
    ph, pw = page.shape[:2]
    bed = np.full((int(ph * 1.5), int(pw * 1.15), 3), 224, np.uint8)
    x0 = int(pw * 0.06)
    bed[0:ph, x0:x0 + pw] = page
    return bed, (x0, 0, pw, ph)


def loose_page():
    """Una hoja de texto sola (sin lomo), derecha, sobre la cama."""
    page = cv2.cvtColor(text_page(1400, 1000, seed=7), cv2.COLOR_GRAY2BGR)
    bed = np.full((1800, 1300, 3), 226, np.uint8)
    bed[150:1550, 140:1140] = page
    return bed


def open_book():
    """Libro abierto con sombra en el lomo (dos páginas de texto lado a lado)."""
    left, right = text_page(1400, 1000, seed=1), text_page(1400, 1000, seed=2)
    spread = np.hstack([left, right]).astype(np.float32)
    xx = np.arange(2000, dtype=np.float32)
    spread *= (1.0 - 0.45 * np.exp(-((xx - 1000) / 45.0) ** 2))[None, :]
    spread = cv2.cvtColor(spread.astype(np.uint8), cv2.COLOR_GRAY2BGR)
    bed = np.full((1700, 2300, 3), 226, np.uint8)
    bed[150:1550, 150:2150] = spread
    return bed


def main():
    _app = QApplication.instance() or QApplication(sys.argv)  # noqa: F841
    bed, (x0, y0, pw, ph) = cover()
    one, info = restore.single_page(bed)
    check(one, f"tapa acostada (título y marco cruzan el centro, sin lomo): una sola hoja {info}")
    imgs, warn, used = mw._crop_scan(bed, "book")
    q = np.asarray(used[0][1]) * [bed.shape[1], bed.shape[0]]
    check(len(imgs) == 1 and "una sola página" in warn, f"modo libro: no se divide ({len(imgs)}; {warn})")
    check(abs(q[:, 0].min() - x0) < 25 and abs(q[:, 0].max() - (x0 + pw)) < 25 and abs(q[:, 1].max() - ph) < 25,
          f"recortada a su borde: {np.round(q).tolist()} (esperado x {x0}–{x0 + pw}, y 0–{ph})")
    out, warn = mw.finish_scan(bed, "book", "", None, False, 0)
    check(len(out) == 1 and not (out.origins[0].get("spread")), "sin datos de página doble (se puede dividir a mano)")

    one, info = restore.single_page(cover(sideways=False)[0])
    check(one, f"tapa derecha: una sola hoja {info}")
    one, info = restore.single_page(loose_page())
    check(one, f"hoja de texto suelta: una sola hoja {info}")

    for name, img in (("libro abierto con sombra en el lomo", open_book()),
                      ("guarda roja junto a página blanca", endpaper_spread()[0])):
        one, info = restore.single_page(img)
        check(not one, f"{name}: dos páginas {info}")
        imgs, warn, _used = mw._crop_scan(img, "book")
        check(len(imgs) == 2, f"{name}: se divide en 2 ({warn})")
    print("FALLOS:", FAILS)
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
