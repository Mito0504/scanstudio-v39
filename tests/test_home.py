"""Menú principal. python -m tests.test_home [carpeta_capturas]"""
import os
import sys
import tempfile
import time

sys.coinit_flags = 2
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tests  # noqa: E402,F401

os.environ.pop("SCANSTUDIO_NO_HOME", None)

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from scanstudio import v39  # noqa: E402
from scanstudio.gui import main_window as mw  # noqa: E402

QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
QMessageBox.exec = lambda self: 0
FAILS = 0


def check(c, msg):
    global FAILS
    print(("OK   " if c else "FAIL ") + msg)
    FAILS += 0 if c else 1


def pump(app, n=20):
    for _ in range(n):
        app.processEvents()
        time.sleep(0.02)


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="home_")
    app = QApplication(sys.argv)
    w = mw.MainWindow()
    w.settings.setValue("inicio/mostrar", True)
    w.close()
    w = mw.MainWindow()
    w.resize(1400, 860)
    w.show()
    pump(app)
    check(w._in_home() and not w.left_dock.isVisible() and not w._tb.isVisible(),
          "al abrir se muestra el menú principal (sin paneles ni barra)")
    check(len(w.home.tiles) == 9 and "compress" in w.home.tiles, f"{len(w.home.tiles)} funciones en el menú")
    w.grab().save(os.path.join(out, "home.png"))
    w.home.tiles["book"].click()
    pump(app)
    check(not w._in_home() and w.left_dock.isVisible() and w._tb.isVisible(), "elegir una función abre el espacio de trabajo")
    check(v39.PRESETS[w.preset_cb.currentIndex()].area == "book" and w.color_cb.currentData() == "color",
          f"«Escanear un libro» elige el perfil de libro, en color: {w.preset_cb.currentText()}")
    check(not any(w.adjust.get()[k] for k in ("gutter", "dewarp", "sharpen", "auto_levels", "doc_clean")),
          "el perfil de libro no aplica filtros")
    w.a_home.trigger()
    pump(app)
    check(w._in_home(), "el botón «Inicio» vuelve al menú")
    w.home.tiles["multi"].click()
    pump(app)
    check(v39.PRESETS[w.preset_cb.currentIndex()].area == "multi", "«Varias fotos» elige su perfil")
    w._show_home()
    import numpy as np
    w._new_pages([np.full((300, 400, 3), 200, np.uint8)], 300, "color", v39.default_adjustments())
    pump(app)
    check(not w._in_home(), "al llegar una página nueva se muestra el lote")
    w._show_home()
    check("Volver al lote (1 página)" in w.home.ws_btn.text(), w.home.ws_btn.text())
    w.home.show_chk.setChecked(False)
    check(w.settings.value("inicio/mostrar", True, type=bool) is False, "se puede desactivar al abrir")
    w.home.show_chk.setChecked(True)
    w.close()
    print("Capturas en", out)
    print("\nFALLOS:", FAILS)
    return FAILS


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
