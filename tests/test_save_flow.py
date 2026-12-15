"""Guardar con datos de archivo, sin copias; sobrescribir o guardar como nuevo tras modificar; descartar un
escaneo incompleto; escanear sólo la zona marcada en la vista previa. python -m tests.test_save_flow"""
import glob
import os
import sys
import tempfile
import time

sys.coinit_flags = 2
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox  # noqa: E402

import tests  # noqa: E402,F401
from scanstudio import v39  # noqa: E402
from scanstudio.gui import main_window as mw  # noqa: E402
from scanstudio.gui import save_dialog  # noqa: E402

QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
QMessageBox.information = staticmethod(lambda *a, **k: QMessageBox.Ok)
QMessageBox.exec = lambda self: 0
FAILS = 0
DLG = {"meta": {}, "overwrite": True, "seen": 0, "changed": 0}


def fake_exec(self):
    DLG["seen"] += 1
    DLG["changed"] = 1 if self.overwrite is not None else 0
    for k, v in DLG["meta"].items():
        self.edits[k].setText(v) if hasattr(self.edits[k], "setText") else self.edits[k].setPlainText(v)
    if self.overwrite is not None:
        (self.overwrite if DLG["overwrite"] else self.as_new).setChecked(True)
    return QDialog.Accepted


save_dialog.SaveDialog.exec = fake_exec


def check(c, msg):
    global FAILS
    print(("OK   " if c else "FAIL ") + msg)
    FAILS += 0 if c else 1


def wait(app, cond, t=60):
    t0 = time.time()
    while not cond():
        app.processEvents()
        time.sleep(0.02)
        if time.time() - t0 > t:
            raise TimeoutError


def main():
    app = QApplication(sys.argv)
    w = mw.MainWindow()
    w.settings.setValue("guardar/pedir_datos", True)
    w.autosave_chk.setChecked(False)
    out = tempfile.mkdtemp(prefix="scanstudio_guardar_")
    w.folder_edit.setText(out)
    for k, cb in w.format_checks.items():
        cb.setChecked(k == "jpg")
    wait(app, lambda: not w.tasks.busy, 120)
    files = lambda: sorted(glob.glob(os.path.join(out, "*.jpg")))  # noqa: E731

    img = np.zeros((400, 300, 3), np.uint8)
    img[:] = (90, 140, 200)
    p, = w._new_pages([img], 300, "color", v39.default_adjustments())
    DLG["meta"] = {"title": "Carta de la abuela", "date": "1958"}
    w._save_pages([p])
    wait(app, lambda: p.saved_path and not w.saves_pending)
    check(DLG["seen"] == 1 and p.meta.get("title") == "Carta de la abuela", "al guardar se piden los datos de archivo")
    from PIL import Image
    xmp = Image.open(p.saved_path).info.get("xmp", b"")
    xmp = xmp.decode("utf-8", "ignore") if isinstance(xmp, bytes) else str(xmp)
    check("Carta de la abuela" in xmp, "los datos van DENTRO del archivo guardado")
    check(len(files()) == 1, f"un solo archivo: {[os.path.basename(f) for f in files()]}")

    w._save_pages([p])  # sin cambios: no se duplica
    for _ in range(20):
        app.processEvents()
    check(len(files()) == 1 and not w.saves_pending, "guardar otra vez sin cambios NO crea otra copia")

    first = p.saved_path
    t0 = os.path.getmtime(first)
    time.sleep(1.1)
    p.adj = dict(p.adj, brightness=30)
    DLG.update(meta={}, overwrite=True)
    w._save_pages([p])
    wait(app, lambda: not w.saves_pending)
    check(DLG["changed"] == 1, "modificada después de guardar: se pregunta sobrescribir o guardar como nuevo")
    check(len(files()) == 1 and p.saved_path == first and os.path.getmtime(first) > t0,
          "«Sobrescribir» sustituye el archivo anterior (mismo nombre, sin copias)")
    check(not glob.glob(os.path.join(out, "*scanstudio-nuevo*")), "sin restos del archivo provisional")

    p.meta["place"] = "San José"
    DLG.update(overwrite=False)
    w._save_pages([p])
    wait(app, lambda: not w.saves_pending)
    check(len(files()) == 2 and p.saved_path != first, "«Guardar como nuevo» conserva el anterior")

    # escaneo incompleto descartado: sale del lote y su archivo se borra (a la Papelera)
    trashed = []
    w._trash = lambda paths: (trashed.extend(paths), [os.remove(x) for x in paths if os.path.exists(x)],
                              len(paths))[2]

    class FakeBackend:
        def can_resume(self):
            return True

        def _clear_resume(self):
            self.cleared = True

        def resume_info(self):
            return "prueba"
    fb = FakeBackend()
    real_backend = w.backend
    w.backend = lambda: fb
    part, = w._new_pages([img[:150]], 300, "color", v39.default_adjustments())
    w._save_pages([part], silent=True)
    wait(app, lambda: part.saved_path and not w.saves_pending)
    w._resume_ctx = {"pages": [part]}
    n_before = len(files())
    w._discard_resume(ask=False)
    check(getattr(fb, "cleared", False) and w._item_for(part) is None, "descartar quita lo incompleto del lote")
    check(len(files()) == n_before - 1 and part.saved_path in trashed, "y borra su archivo guardado")
    # se descarta mientras aún se guarda: se borra al terminar
    part2, = w._new_pages([img[:120]], 300, "color", v39.default_adjustments())
    w._save_pages([part2], silent=True)
    w._resume_ctx = {"pages": [part2]}
    w._discard_resume(ask=False)
    wait(app, lambda: part2.saved_path and not w.saves_pending)
    check(part2.saved_path in trashed and not os.path.exists(part2.saved_path),
          "descartado mientras se guardaba: el archivo se borra al terminar de guardarse")

    w.backend = real_backend
    # vista previa: zona marcada en «cama completa» -> sólo esa zona
    w._show_preview()
    w.area_cb.setCurrentIndex(w.area_cb.findData("bed"))
    w.preview_img = np.full((600, 430, 3), 220, np.uint8)
    w._show_preview()
    w.view.set_selection((0.1, 0.2, 0.3, 0.25))
    bw, bh = w._bed_mm()
    a = w._area_mm()
    check(a is not None and abs(a[2] - 0.3 * bw) < 0.5 and abs(a[3] - 0.25 * bh) < 0.5,
          f"zona marcada en la vista previa: se escanea sólo {a[2]:.0f} × {a[3]:.0f} mm de {bw:.0f} × {bh:.0f}")
    w.view.set_selection(None)
    check(w._area_mm() is None, "sin zona marcada: la cama completa")
    # libro: aunque la vista previa detecte el libro más pequeño, se escanea la cama completa (no se corta)
    w.area_cb.setCurrentIndex(w.area_cb.findData("book"))
    w.preview_quads = [np.array([[0.2, 0.2], [0.7, 0.2], [0.7, 0.7], [0.2, 0.7]], np.float32)]
    check(w._area_mm() is None, "libro detectado en la vista previa: se escanea la cama completa")
    w.close()
    print("\nFALLOS:", FAILS)
    return FAILS


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
