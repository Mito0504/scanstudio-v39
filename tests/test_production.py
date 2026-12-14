"""Master + copia de producción PNG (tamaño máximo elegible) y perfiles propios.
python -m tests.test_production"""
import glob
import os
import sys
import tempfile
import time

sys.coinit_flags = 2
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox  # noqa: E402

import tests  # noqa: E402,F401
from scanstudio import v39  # noqa: E402
from scanstudio.gui import main_window as mw  # noqa: E402

QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
QMessageBox.information = staticmethod(lambda *a, **k: QMessageBox.Ok)
QMessageBox.exec = lambda self: 0
NAME = {"v": "Mis fotos de archivo"}
QInputDialog.getText = staticmethod(lambda *a, **k: (NAME["v"], True))
FAILS = 0


def check(c, msg):
    global FAILS
    print(("OK   " if c else "FAIL ") + msg)
    FAILS += 0 if c else 1


def wait(app, cond, t=120):
    t0 = time.time()
    while not cond():
        app.processEvents()
        time.sleep(0.02)
        if time.time() - t0 > t:
            raise TimeoutError


def xmp_of(path):
    from PIL import Image
    x = Image.open(path).info.get("xmp", b"")
    x = x.decode("utf-8", "ignore") if isinstance(x, bytes) else str(x)
    if not x and os.path.exists(os.path.splitext(path)[0] + ".xmp"):
        x = open(os.path.splitext(path)[0] + ".xmp", encoding="utf-8", errors="ignore").read()
    return x


def reset_settings():
    """Deja la configuración de pruebas como estaba: las demás pruebas guardan sin copia de producción."""
    from PySide6.QtCore import QSettings
    st = QSettings("ScanStudio", os.environ["SCANSTUDIO_SETTINGS"])
    for k in ("produccion", "produccion_px", "preset_propio", "perfiles_propios", "preset"):
        st.remove(k)
    st.sync()


def main():
    app = QApplication(sys.argv)
    reset_settings()
    try:
        return run(app)
    finally:
        reset_settings()


def run(app):
    w = mw.MainWindow()
    w.settings.setValue("guardar/pedir_datos", False)
    w.settings.remove("perfiles_propios")
    w.autosave_chk.setChecked(False)
    out = tempfile.mkdtemp(prefix="scanstudio_produccion_")
    w.folder_edit.setText(out)
    for k, cb in w.format_checks.items():
        cb.setChecked(k in ("tiff", "jpg"))
    wait(app, lambda: not w.tasks.busy)

    # ---- master + producción
    w.prod_chk.setChecked(True)
    check(w.prod_sp.value() == 3840 and w.prod_cb.currentData() == 3840, "tamaño de producción por defecto: 4K")
    big = np.zeros((6000, 4500, 3), np.uint16)
    big[:] = (20000, 30000, 50000)
    cv2.circle(big, (2000, 3000), 900, (60000, 1000, 1000), -1)
    p, = w._new_pages([big], 1200, "color", v39.default_adjustments())
    w._save_pages([p], silent=True)
    wait(app, lambda: p.saved_path and not w.saves_pending)
    names = sorted(os.path.basename(f) for f in glob.glob(os.path.join(out, "*")))
    masters = [n for n in names if "_master." in n and not n.endswith(".xmp")]
    prods = [n for n in names if n.endswith("_produccion.png")]
    check(len(masters) == 2 and len(prods) == 1, f"master TIFF + JPEG y una copia de producción: {names}")
    check(masters and masters[0].rsplit("_master", 1)[0] == prods[0].rsplit("_produccion", 1)[0] if prods else False,
          "el master y su copia de producción comparten el nombre")
    tif = cv2.imread(os.path.join(out, [m for m in masters if m.endswith(".tif")][0]), cv2.IMREAD_UNCHANGED)
    png = cv2.imread(os.path.join(out, prods[0]), cv2.IMREAD_UNCHANGED) if prods else None
    check(tif is not None and tif.shape[:2] == (6000, 4500) and tif.dtype == np.uint16,
          "el master conserva la resolución completa y los 16 bits")
    check(png is not None and max(png.shape[:2]) == 3840 and png.dtype == np.uint8,
          f"producción: PNG de 8 bits con el lado mayor en 4K ({png.shape[1]} × {png.shape[0]})")
    check("master" in xmp_of(os.path.join(out, masters[0])), "el master lleva la etiqueta «master»")
    check(p.save_complete, "la página cuenta como guardada por completo")

    # tamaño libre y nunca se agranda
    w.prod_cb.setCurrentIndex(w.prod_cb.findData(0))
    w.prod_sp.setValue(1000)
    check(w.prod_cb.currentData() == 0 and w._production() == {"max_side": 1000}, "tamaño libre (1000 px)")
    small = np.full((800, 600, 3), 120, np.uint8)
    p2, = w._new_pages([small], 300, "color", v39.default_adjustments())
    w._save_pages([p2], silent=True)
    wait(app, lambda: p2.saved_path and not w.saves_pending)
    prod2 = [f for f in p2.saved_paths if f.endswith("_produccion.png")]
    im2 = cv2.imread(prod2[0]) if prod2 else None
    check(im2 is not None and im2.shape[:2] == (800, 600), "una imagen más pequeña que el máximo no se agranda")

    # sin la opción: como siempre (sin «_master» ni copia)
    w.prod_chk.setChecked(False)
    p3, = w._new_pages([small], 300, "color", v39.default_adjustments())
    w._save_pages([p3], silent=True)
    wait(app, lambda: p3.saved_path and not w.saves_pending)
    check("_master" not in p3.saved_path and not any(f.endswith("_produccion.png") for f in p3.saved_paths),
          f"sin la opción se guarda como siempre: {os.path.basename(p3.saved_path)}")

    # ---- perfiles propios
    w.preset_cb.setCurrentIndex([x.name for x in v39.PRESETS].index("Fotografía de archivo (48 bits)"))
    w.dpi_cb.setCurrentIndex(max(0, w.dpi_cb.findData(800)))
    w.prod_chk.setChecked(True)
    w.prod_sp.setValue(2560)
    w.quality_sp.setValue(77)
    w._own_save_as()
    i = w.preset_cb.findData(mw.OWN + "Mis fotos de archivo")
    check(i > len(v39.PRESETS) and w.preset_cb.currentIndex() == i, "el perfil propio aparece en la lista «Perfil»")
    w.preset_cb.setCurrentIndex(0)
    check(w.dpi_cb.currentData() != 800 or not w.prod_chk.isChecked(), "otro perfil cambia la configuración")
    w.preset_cb.setCurrentIndex(i)
    check(w.dpi_cb.currentData() == 800 and w.prod_chk.isChecked() and w.prod_sp.value() == 2560
          and w.quality_sp.value() == 77, "elegir el perfil propio restaura resolución, producción y calidad")
    check(w._base_preset().name == "Fotografía de archivo (48 bits)", "recuerda en qué perfil se basa")
    w._reset_adjust()  # no falla con un perfil propio
    w._save_settings()
    w.close()

    w2 = mw.MainWindow()
    check(w2._own_name() == "Mis fotos de archivo" and w2.dpi_cb.currentData() == 800,
          "al volver a abrir sigue elegido el perfil propio")
    NAME["v"] = "Archivo 800"
    w2._own_rename("Mis fotos de archivo")
    check(w2._own_name() == "Archivo 800" and "Mis fotos de archivo" not in w2._own_presets(), "renombrar")
    w2.quality_sp.setValue(81)
    w2._own_store("Archivo 800", update=True)
    check(w2._own_presets()["Archivo 800"]["config"]["quality_sp"] == 81, "actualizar con la configuración actual")
    w2._own_delete("Archivo 800")
    check(not w2._own_presets() and w2.preset_cb.count() == len(v39.PRESETS), "eliminar")
    w2.close()
    print("\nFALLOS:", FAILS)
    return FAILS


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
