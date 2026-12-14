"""Configuraciones guardadas y predeterminada al abrir: python -m tests.test_config"""
import json
import os
import sys
import time

sys.coinit_flags = 2
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tests  # noqa: E402,F401
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from scanstudio.gui import main_window as mw  # noqa: E402

QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
QMessageBox.information = staticmethod(lambda *a, **k: None)
FAILS = 0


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
    w.show()
    wait(app, lambda: not w.tasks.busy, 120)
    s = w.settings
    s.sync()
    backup = {k: s.value(k) for k in s.allKeys()}  # se restaura al final: no contaminar las demás pruebas
    s.remove("configuraciones")
    s.setValue("config_predeterminada", "")
    # una configuración concreta
    w.preset_cb.setCurrentIndex(5)  # «Fotografía de archivo (48 bits)»
    w.dpi_cb.setCurrentIndex(w.dpi_cb.findData(200))
    for k, cb in w.format_checks.items():
        cb.setChecked(k in ("tiff", "jxl"))
    w.double_chk.setChecked(True)
    w.quality_sp.setValue(97)
    w.pattern_edit.setText("Archivo_{fecha}_{n:03d}")
    a = w.adjust.get()
    a["saturation"] = 15
    w.adjust.set(a)
    s.setValue("configuraciones/Archivo familiar", json.dumps(w._config_get()))
    check("Archivo familiar" in w._configs(), "configuración guardada con nombre")
    # cambiar todo
    w.preset_cb.setCurrentIndex(0)
    w.dpi_cb.setCurrentIndex(w.dpi_cb.findData(300))
    for k, cb in w.format_checks.items():
        cb.setChecked(k == "pdf")
    w.double_chk.setChecked(False)
    w.quality_sp.setValue(80)
    w.pattern_edit.setText("x")
    w._config_use("Archivo familiar")
    check(w.preset_cb.currentIndex() == 5 and w.dpi_cb.currentData() == 200, "aplica perfil y resolución")
    check(w._formats() == ["tiff", "jxl"] or sorted(w._formats()) == ["jxl", "tiff"], f"aplica formatos {w._formats()}")
    check(w.double_chk.isChecked() and w.quality_sp.value() == 97 and w.pattern_edit.text().startswith("Archivo"),
          "aplica opciones, calidad y nombre")
    check(w.adjust.get()["saturation"] == 15, "aplica los ajustes")
    # predeterminada al abrir
    w._config_set_default("Archivo familiar")
    w.preset_cb.setCurrentIndex(0)
    w.dpi_cb.setCurrentIndex(w.dpi_cb.findData(300))
    w.close()
    w2 = mw.MainWindow()
    w2.show()
    wait(app, lambda: not w2.tasks.busy, 120)
    check(w2.dpi_cb.currentData() == 200 and w2.double_chk.isChecked(),
          "al abrir se carga la configuración predeterminada")
    # un perfil de fábrica como predeterminado
    w2._config_set_default("perfil:0")
    w2.close()
    w3 = mw.MainWindow()
    check(w3.preset_cb.currentIndex() == 0, "un perfil también puede ser el predeterminado")
    w3._fill_config_menu()
    titles = [a.text() for a in w3._config_menu.actions()]
    check(any("Guardar la configuración" in x for x in titles) and any("Predeterminada" in x for x in titles),
          f"menú Configuración: {titles}")
    w3.close()
    s.clear()
    for k, v in backup.items():
        s.setValue(k, v)
    s.setValue("double_pass", False)
    s.remove("configuraciones")
    s.setValue("config_predeterminada", "")
    s.sync()
    print("\nFALLOS:", FAILS)
    return FAILS


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
