"""Funciones nuevas a través de la interfaz: python -m tests.test_features"""
import os
import sys
import tempfile
import time

sys.coinit_flags = 2
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from scanstudio import v39  # noqa: E402
from scanstudio.gui import main_window as mw  # noqa: E402
from tests.test_restore import natural_photo, text_page  # noqa: E402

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


def main():
    app = QApplication(sys.argv)
    w = mw.MainWindow()
    w.show()
    out = tempfile.mkdtemp(prefix="feat_")
    w.folder_edit.setText(out)
    w.autosave_chk.setChecked(False)
    wait(app, lambda: not w.tasks.busy, 120)

    # --- modo libro: una página doble se separa en dos
    import cv2
    left, right = text_page(seed=1), text_page(seed=2)
    spread = np.hstack([left, right]).astype(np.float32)
    xx = np.arange(spread.shape[1], dtype=np.float32)
    spread = np.clip(spread * (1 - 0.55 * np.exp(-((xx - left.shape[1]) / 70.0) ** 2))[None, :], 0, 255)
    imgs, warn = mw.finish_scan(cv2.cvtColor(spread.astype(np.uint8), cv2.COLOR_GRAY2BGR), "book")
    check(len(imgs) == 2, f"libro: {len(imgs)} páginas · {warn}")

    # --- metadatos: plantilla -> página nueva -> archivos
    w.meta_panel.set({"title": "Boda de los abuelos", "date": "ca. 1958-07-14", "place": "Guadalajara, Jalisco",
                      "people": "María López, José Pérez", "source": "Álbum familiar 2", "rights": "Familia Pérez"})
    w._meta_changed()  # sin página seleccionada: es la plantilla
    pages = w._new_pages([natural_photo()], 600, "color", v39.default_adjustments())
    p = pages[0]
    check(p.meta.get("place") == "Guadalajara, Jalisco", "metadatos: la página nueva hereda la plantilla")
    for k, cb in w.format_checks.items():
        cb.setChecked(k in ("jpg", "tiff", "png", "pdf"))
    w.ocr_chk.setChecked(False)
    w._saved = lambda paths, pages, silent, single=False: (setattr(w, "_last", paths), w._set_busy(False))
    w._last = None
    w._save_pages([p])
    wait(app, lambda: w._last is not None, 60)
    files = {os.path.splitext(f)[1]: f for f in w._last["paths"][0]}
    jpg = Image.open(files[".jpg"])
    xmp = jpg.info.get("xmp", b"")
    xmp = xmp.decode("utf-8", "replace") if isinstance(xmp, bytes) else str(xmp)
    exif = jpg.getexif()
    check("Boda de los abuelos" in xmp and "María López" in xmp and "1958-07-14" in xmp,
          "metadatos: XMP en JPEG con título, personas y fecha ISO")
    xp_title = bytes(exif.get(0x9C9B, b"")).decode("utf-16-le", "ignore").strip("\0")
    check(xp_title == "Boda de los abuelos", f"metadatos: título visible en el Explorador de Windows ({xp_title!r})")
    tif = Image.open(files[".tif"])
    tx = tif.tag_v2.get(700, b"")
    tx = tx.decode("utf-8", "replace") if isinstance(tx, bytes) else str(tx)
    check(tif.tag_v2.get(33432) == "Familia Perez" and "Familia Pérez" in tx,
          "metadatos: Copyright en TIFF (ASCII) y texto completo con acentos en su XMP")
    pdf_txt = open(files[".pdf"], "rb").read()
    check(b"Boda de los abuelos" in pdf_txt or "Boda de los abuelos".encode("utf-16-be") in pdf_txt,
          "metadatos: título en las propiedades del PDF")

    # --- deshacer / rehacer
    w._select_page(p)
    wait(app, lambda: not w.tasks.busy, 30)
    n_undo = len(w._undo)
    w._rotate(90)
    check(p.adj["rotate"] == 90 and len(w._undo) == n_undo + 1, "deshacer: girar registra un paso")
    w._undo_action()
    check(w._pages()[-1].adj["rotate"] == 0, "deshacer: Ctrl+Z vuelve a 0°")
    w._redo_action()
    check(w._pages()[-1].adj["rotate"] == 90, "rehacer: Ctrl+Y vuelve a 90°")
    n = w.batch.count()
    w.batch.setCurrentRow(n - 1)
    w.batch.item(n - 1).setSelected(True)
    w._delete_pages()
    check(w.batch.count() == n - 1, "deshacer: página eliminada")
    w._undo_action()
    check(w.batch.count() == n, "deshacer: la página eliminada vuelve")

    # --- antes / después
    w._select_page(w._pages()[-1])
    wait(app, lambda: not w.tasks.busy, 30)
    w.a_compare.setChecked(True)
    check(w.view.has_image(), "antes/después: muestra el original")
    w.a_compare.setChecked(False)

    # --- cancelar un guardado largo
    from scanstudio.proc import CANCEL
    heavy = v39.default_adjustments()
    heavy.update(denoise=60, sharpen=80, auto_levels=True)
    bigpages = w._new_pages([np.tile(natural_photo(), (4, 4, 1))] * 6, 600, "color", heavy)
    w._last = None
    w._bg_last_error = ""
    w._save_pages(bigpages)
    check(not w._busy_flag and w.a_scan.isEnabled() and w.saves_pending,
          "guardado en segundo plano: se puede seguir escaneando mientras se guarda")
    t0 = time.time()
    while time.time() - t0 < 0.8:  # cancelar a mitad del trabajo
        app.processEvents()
        time.sleep(0.02)
    w._cancel()  # el «Cancelar» del escaneo NO detiene los guardados
    for _ in range(10):
        app.processEvents()
        time.sleep(0.02)
    check(w.saves_pending, "el «Cancelar» del escaneo no interrumpe el guardado en segundo plano")
    CANCEL.clear()
    w._cancel_saves()  # su propio botón «✕»
    wait(app, lambda: not w.saves_pending, 60)
    check("cancel" in w._bg_last_error.lower(), f"cancelar el guardado: detenido ({w._bg_last_error[:40]})")

    print("\nFALLOS:", FAILS)
    w._pages()  # noqa
    for pg in w._pages():
        pg.saved_path = "x"
    w.close()
    app.quit()
    return FAILS


if __name__ == "__main__":
    sys.exit(main())
