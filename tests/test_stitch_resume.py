"""Escaneo por partes: cancelar una toma, toma a medias (reanudar), continuar más tarde.
python -m tests.test_stitch_resume"""
import os
import sys
import time

sys.coinit_flags = 2
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402
from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox  # noqa: E402

import tests  # noqa: E402,F401
from scanstudio import tempclean  # noqa: E402
from scanstudio.gui import stitch_wizard as sw  # noqa: E402
from scanstudio.gui.widgets import TaskManager  # noqa: E402
from scanstudio.scanner import ScanCancelled  # noqa: E402
from tests.test_stitch_wizard import FakeScanner, photo16  # noqa: E402

CHOICE = {"text": ""}
SEEN = []


def fake_exec(box):
    SEEN.append(box.text())
    for b in box.buttons():
        if CHOICE["text"] and CHOICE["text"] in b.text():
            b.click()
            return 0
    return 0


QMessageBox.exec = fake_exec
QMessageBox.information = staticmethod(lambda *a, **k: SEEN.append(a[2] if len(a) > 2 else ""))
QMessageBox.warning = staticmethod(lambda *a, **k: SEEN.append(a[2] if len(a) > 2 else ""))
QInputDialog.getItem = staticmethod(lambda parent, t, l, items, *a, **k: (items[0], True))
FAILS = 0


def check(c, msg):
    global FAILS
    print(("OK   " if c else "FAIL ") + msg)
    FAILS += 0 if c else 1


def wait(app, cond, t=180):
    t0 = time.time()
    while not cond():
        app.processEvents()
        time.sleep(0.02)
        if time.time() - t0 > t:
            raise TimeoutError


class Resumable(FakeScanner):
    """Como FakeScanner, pero la 3.ª toma se detiene a mitad (se puede reanudar) y en modo «block» espera a
    que se cancele."""

    def __init__(self, img):
        super().__init__(img)
        self.resume_state = None
        self.mode = ""
        self.resumed = 0

    def can_resume(self):
        return self.resume_state is not None

    def resume_info(self):
        return "escaneado 50 %"

    def resume_meta(self):
        return (self.resume_state or {}).get("meta")

    def set_resume_meta(self, meta):
        if self.resume_state is not None:
            self.resume_state["meta"] = meta

    def _clear_resume(self):
        self.resume_state = None

    def acquire(self, req, progress=None):
        from scanstudio.proc import CANCEL
        self.resume_state = None
        self.last_warning = ""
        if self.mode == "block":
            while not CANCEL.is_set():
                time.sleep(0.05)
            raise ScanCancelled("Escaneo cancelado.")
        t = self.tiles[self.k % 4]
        if self.k == 2 and self.mode == "partial":
            self.resume_state = {"meta": None}
            self.last_warning = "Escaneo INCOMPLETO: se recuperó el 50 %."
            return t[: t.shape[0] // 2]
        self.k += 1
        return t

    def resume(self, progress=None):
        self.resumed += 1
        self.resume_state = None
        self.last_warning = ""
        t = self.tiles[self.k % 4]
        self.k += 1
        return t


def main():
    app = QApplication(sys.argv)
    tasks = TaskManager()
    sc = Resumable(photo16())
    idx22 = None

    def new_dialog():
        nonlocal idx22
        d = sw.StitchWizard(None, sc, tasks, dpi=1200, color="color", depth=16)
        idx22 = [k for k in range(d.layout_cb.count()) if tuple(d.layout_cb.itemData(k)) == (2, 2)][0]
        d.layout_cb.setCurrentIndex(idx22)
        d.show()
        return d

    dlg = new_dialog()
    dlg._start()
    for k in range(2):
        dlg._scan()
        wait(app, lambda: not dlg._is_busy and len(dlg.images) == k + 1)
    # --- cancelar una toma en curso
    sc.mode = "block"
    dlg._scan()
    wait(app, lambda: dlg.cancel_scan_btn.isVisible())
    check(dlg.cancel_scan_btn.isEnabled(), "botón «Cancelar escaneo» visible mientras escanea")
    dlg._cancel_scan()
    wait(app, lambda: not dlg._is_busy)
    check(len(dlg.images) == 2 and "cancelada" in dlg.status.text() and not dlg.cancel_scan_btn.isVisible(),
          f"cancelada: se conservan las 2 tomas ({dlg.status.text()})")
    # --- la 3.ª toma se detiene a mitad -> «Continuar más tarde»
    sc.mode = "partial"
    CHOICE["text"] = "Continuar más tarde"
    dlg._scan()
    wait(app, lambda: not dlg._is_busy and not dlg.isVisible())
    d = dlg.session_dir
    s = sw.read_session(d)
    check(len(dlg.images) == 2 and s and s["tiles"] == 2 and s["pending"] and (s["rows"], s["cols"]) == (2, 2),
          f"toma a medias -> guardada para continuar más tarde ({s})")
    check(any("Toma incompleta" in x or "se detuvo" in x for x in SEEN), "se ofrece reanudar / más tarde / repetir")
    check(os.path.normcase(d) not in {os.path.normcase(p) for p in tempclean.managed_items()},
          "una sesión guardada no caduca (no está entre los temporales)")
    # --- otro día: continuar el escaneo guardado y reanudar la toma a medias
    dlg2 = new_dialog()
    dlg2.layout_cb.setCurrentIndex(0)
    check(dlg2.continue_btn.isEnabled() or bool(sw.list_sessions()), "botón «Continuar un escaneo guardado…»")
    sc.mode = ""
    CHOICE["text"] = "Reanudar ahora"
    dlg2._continue_session()
    wait(app, lambda: len(dlg2.images) == 3 and not dlg2._is_busy)
    check(dlg2.session_dir == d and sc.resumed == 1 and dlg2.layout_cb.currentIndex() == idx22,
          "continúa la sesión: carga 2 tomas, restaura la distribución y reanuda la toma a medias")
    check(dlg2.images[2].shape == sc.tiles[2].shape, "la toma reanudada queda completa")
    dlg2._scan()
    wait(app, lambda: dlg2.result is not None and not dlg2._is_busy, 300)
    check(dlg2.result.image.mean() > 0, "unión de las 4 tomas")
    dlg2.done = lambda r: None
    dlg2.accept()
    check(not os.path.exists(os.path.join(d, sw.SESSION_FILE)), "al terminar, la sesión deja de estar guardada")
    print("\nFALLOS:", FAILS)
    return FAILS


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
