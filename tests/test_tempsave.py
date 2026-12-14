"""Temporales de lo ya guardado: se borran del disco (sin esperar a las 24 h). python -m tests.test_tempsave"""
import os
import sys
import tempfile
import time

sys.coinit_flags = 2
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

import tests  # noqa: E402,F401
from scanstudio import scanner, tempclean, v39  # noqa: E402
from scanstudio.gui import main_window as mw  # noqa: E402
from scanstudio.gui.stitch_wizard import tiles_root  # noqa: E402

QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
QMessageBox.exec = lambda self: 0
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


def disk_image(v):
    """Imagen respaldada por un archivo temporal (como los escaneos grandes)."""
    old = scanner.RAM_LIMIT
    scanner.RAM_LIMIT = 1000
    try:
        a = scanner._big_array((2000, 2600, 3), np.uint8)  # mayor que la miniatura (como los reales)
    finally:
        scanner.RAM_LIMIT = old
    a[:] = v
    return a


def main():
    app = QApplication(sys.argv)
    w = mw.MainWindow()
    w.show()
    w.autosave_chk.setChecked(False)
    out = tempfile.mkdtemp(prefix="scanstudio_salida_")
    w.folder_edit.setText(out)
    wait(app, lambda: not w.tasks.busy, 120)

    a, b = disk_image(120), disk_image(200)
    fa, fb = a.filename, b.filename
    check(tempclean.is_managed(fa) and os.path.exists(fa), "escaneo grande en un archivo temporal")
    tiles = os.path.join(tiles_root(), "2099-01-01 000000")
    os.makedirs(tiles)
    open(os.path.join(tiles, "toma_1.tif"), "wb").write(b"x" * 1000)
    pa, pb = w._new_pages([a, b], 300, "color", v39.default_adjustments())
    pa.tile_dir = tiles
    del a, b
    check(not tempclean.is_managed(out) and not tempclean.is_managed(os.path.expanduser("~")),
          "sólo se consideran temporales las carpetas de ScanStudio")

    w._save_pages([pa], silent=True)
    wait(app, lambda: pa.saved_path and not w.saves_pending)
    for _ in range(20):
        app.processEvents()
        time.sleep(0.03)
    check(os.path.isfile(pa.saved_path), f"página guardada: {os.path.basename(pa.saved_path)}")
    check(not os.path.exists(tiles), "las tomas de la unión se borran al guardar la unión")
    check(os.path.exists(fa), "el escaneo de una página guardada que SIGUE en el lote no se borra todavía")
    check(fa in w._to_release, "queda apuntado para borrarse")

    # quitar la página del lote -> se borra su temporal; la no guardada conserva el suyo
    w._select_page(pa)
    wait(app, lambda: not w.tasks.busy)
    w._undo.clear()
    w._redo.clear()
    w.batch.clearSelection()
    w._item_for(pa).setSelected(True)
    w._delete_pages()
    w._undo.clear()
    w.current = None
    del pa
    w._sweep_temps()
    check(not os.path.exists(fa), "al quitar del lote la página guardada, su escaneo temporal se borra")
    check(os.path.exists(fb), "la página SIN guardar conserva su temporal")

    # al salir: lo guardado que seguía abierto queda apuntado y se borra en el siguiente repaso
    w._save_pages([pb], silent=True)
    wait(app, lambda: pb.saved_path and not w.saves_pending)
    w._note_saved_temps(pb)
    tempclean.mark_for_deletion(sorted(w._to_release))
    import json
    led = json.load(open(tempclean.ledger_path(), encoding="utf-8"))
    check(fb in led.get("borrar", []), "al salir, lo pendiente queda en la lista de borrado")
    w.batch.clear()
    w._undo.clear()
    w._redo.clear()
    w.current = None
    w._to_release = set()
    del pb
    w.view.set_image(None)
    from PySide6.QtCore import QCoreApplication, QEvent
    for _ in range(5):
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)  # (lo que hace el bucle de eventos real)
    import gc
    gc.collect()
    tempclean.tick()
    check(not os.path.exists(fb), "y se borra en cuanto deja de estar en uso (al cerrar / al abrir)")
    check(tempclean.delete_now([os.path.expanduser("~")]) == [] and os.path.isdir(os.path.expanduser("~")),
          "nunca borra algo que no sea un temporal de ScanStudio")
    w.close()
    print("\nFALLOS:", FAILS)
    return FAILS


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
