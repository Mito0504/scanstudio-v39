"""Libros: detección del lomo (también girado, sin sombra o con guarda de color) y división manual.
python -m tests.test_book_split"""
import os
import sys
import time

sys.coinit_flags = 2
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

import tests  # noqa: E402,F401
from scanstudio import restore, v39  # noqa: E402
from scanstudio.gui import main_window as mw  # noqa: E402
from tests.test_restore import text_page  # noqa: E402

QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
FAILS = 0


def check(c, msg):
    global FAILS
    print(("OK   " if c else "FAIL ") + msg)
    FAILS += 0 if c else 1


def wait(app, cond, t=60):
    t0 = time.time()
    while not cond():
        app.processEvents()
        time.sleep(0.03)
        if time.time() - t0 > t:
            raise TimeoutError


def endpaper_spread():
    """Libro abierto colocado de lado: guarda roja arriba, página blanca con texto abajo, SIN sombra de lomo,
    sobre la cama (fondo gris claro). El lomo es horizontal, a mitad de la altura del libro."""
    page = cv2.cvtColor(cv2.rotate(text_page(1000, 700, seed=3), cv2.ROTATE_90_CLOCKWISE), cv2.COLOR_GRAY2BGR)
    red = np.zeros_like(page)
    red[:] = (60, 60, 215)
    rng = np.random.default_rng(1)
    red = np.clip(red.astype(np.int16) + rng.integers(-8, 8, red.shape), 0, 255).astype(np.uint8)
    book = np.vstack([red, page])  # 1400 alto x 1000 ancho: retrato
    bed = np.full((1700, 1250, 3), 226, np.uint8)
    bed[120:120 + book.shape[0], 90:90 + book.shape[1]] = book
    return bed, (90, 120, book.shape[1], book.shape[0])


def main():
    app = QApplication(sys.argv)
    bed, (bx, by, bw, bh) = endpaper_spread()
    g = restore.find_gutter(bed)
    y_cut = g["box"][1] + g["a"] * (g["box"][3] - g["box"][1])
    check(g["axis"] == "h" and abs(y_cut * bed.shape[0] - (by + bh / 2)) < 25,
          f"guarda de color sin sombra, libro girado: lomo horizontal a y={y_cut * bed.shape[0]:.0f} "
          f"(esperado {by + bh / 2:.0f}) {g}")
    check(abs(g["box"][0] * bed.shape[1] - bx) < 20 and abs(g["box"][2] * bed.shape[1] - (bx + bw)) < 20,
          "se recorta al libro (sin el fondo de la cama)")
    rot = cv2.rotate(bed, cv2.ROTATE_90_CLOCKWISE)
    check(restore.find_gutter(rot)["axis"] == "v", "mismo libro girado 90°: lomo vertical")
    pages, g2, qs = restore.split_spread_q(bed)
    check(len(pages) == 2 and abs(pages[0].shape[0] - bh / 2) < 30 and abs(pages[1].shape[0] - bh / 2) < 30,
          f"dos páginas de ≈ {bh // 2} px de alto: {[p.shape[:2] for p in pages]}")
    imgs, warn = mw.finish_scan(bed, "book", orient=False)
    check(len(imgs) == 2 and all(o.get("spread") for o in imgs.origins), f"modo libro: 2 páginas · {warn}")

    # --- división manual, sobre una página "importada" (una sola imagen sin dividir)
    w = mw.MainWindow()
    w.show()
    w.autosave_chk.setChecked(False)
    wait(app, lambda: not w.tasks.busy, 120)
    p = w._new_pages([bed], 300, "color", v39.default_adjustments())[0]
    w._select_page(p)
    wait(app, lambda: not w.tasks.busy)
    w._split_book()
    app.processEvents()
    check(w._split_edit is not None and w.view.split() is not None and w.banner.isVisible()
          and w.banner.accept_btn.text() == "Dividir en 2 páginas", "modo «Dividir páginas» con la línea del lomo")
    check(len(w.banner._extra_btns) == 2, "botones «Girar línea» y «Detectar lomo»")
    s = w.view.split()
    s["a"], s["b"] = 0.30, 0.34  # el usuario arrastra la línea (algo inclinada)
    w.view.set_split(s)
    w._suggest_accept()
    wait(app, lambda: not w.tasks.busy)
    check(w.batch.count() == 2, f"la página se dividió en 2 ({w.batch.count()} en el lote)")
    a = w.batch.item(0).data(0x0100)
    b = w.batch.item(1).data(0x0100)
    area = lambda q: q.raw.shape[0] * q.raw.shape[1]
    check(area(a) < 0.8 * area(b) and a.origin.get("spread") and
          a.origin["spread"]["id"] == b.origin["spread"]["id"], "división en la línea ajustada a mano")
    # mover después la división: se vuelve a mostrar la página doble y se sustituyen las dos páginas
    w._select_page(a)
    wait(app, lambda: not w.tasks.busy)
    w._split_book()
    app.processEvents()
    check(len(w._split_edit["pages"]) == 2 and abs(w.view.split()["a"] - 0.30) < 1e-6,
          "en páginas ya divididas se edita la división original")
    s = w.view.split()
    s["a"] = s["b"] = 0.5
    w.view.set_split(s)
    w._suggest_accept()
    wait(app, lambda: not w.tasks.busy)
    a, b = (w.batch.item(k).data(0x0100) for k in range(2))
    check(w.batch.count() == 2 and abs(area(a) - area(b)) < 0.03 * area(a), "división movida al centro: "
          f"{a.raw.shape[:2]} / {b.raw.shape[:2]} px")
    w._undo_action()
    app.processEvents()
    check(w.batch.count() == 2, "deshacer la división")
    # girar la línea
    w._select_page(w.batch.item(0).data(0x0100))
    wait(app, lambda: not w.tasks.busy)
    w._split_book()
    ax = w.view.split()["axis"]
    w._split_toggle_axis()
    check(w.view.split()["axis"] != ax, "«Girar línea» cambia el eje")
    w._suggest_dismiss()
    check(w._split_edit is None and w.view.split() is None, "Cancelar sale sin cambiar nada")
    w.close()
    print("\nFALLOS:", FAILS)
    return FAILS


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
