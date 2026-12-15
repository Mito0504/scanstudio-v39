"""Libro en serie: el primer escaneo es la portada («Escanear portada»), a 1200 ppp como imagen de archivo
(master + producción en la Galería, con los datos del libro); al libro va una copia a la resolución de las
páginas. python -m tests.test_book_cover"""
import glob
import os
import sys
import tempfile
import time

sys.coinit_flags = 2
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["SCANSTUDIO_SETTINGS"] = "ScanStudioV39_pruebas_portada"

import tests  # noqa: E402,F401
from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox  # noqa: E402

from scanstudio import catalog, series_store as store  # noqa: E402
from scanstudio.gui import book_dialog, main_window as mw  # noqa: E402

QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
QMessageBox.information = staticmethod(lambda *a, **k: QMessageBox.Ok)
FAILS = 0


def check(c, msg):
    global FAILS
    print(("OK   " if c else "FAIL ") + msg)
    FAILS += 0 if c else 1


def wait(app, cond, t=300):
    t0 = time.time()
    while not cond():
        app.processEvents()
        time.sleep(0.03)
        if time.time() - t0 > t:
            raise TimeoutError


def main():
    QSettings("ScanStudio", os.environ["SCANSTUDIO_SETTINGS"]).clear()
    store.clear()
    seen = {}

    def fake_exec(self):
        seen["chk"] = self.cover_chk is not None and self.cover_chk.isChecked()
        self.edits["title"].setText("Conflictos")
        self.edits["author"].setText("Obregón")
        return QDialog.Accepted
    book_dialog.BookInfoDialog.exec = fake_exec
    book_dialog.BookInfoDialog.cover = lambda self: bool(self.cover_chk and self.cover_chk.isChecked())
    mw.COVER_DPI = 300  # (en la prueba, más ligera: el simulador a 300 frente a 100 ppp de las páginas)
    app = QApplication(sys.argv)
    from scanstudio import proc
    proc.CANCEL.clear()
    w = mw.MainWindow()
    w.show()
    w.settings.setValue("guardar/pedir_datos", False)
    w.settings.setValue("libro/buscar_imagenes", False)
    w.autosave_chk.setChecked(False)
    w.folder_edit.setText(tempfile.mkdtemp(prefix="portada_"))
    sim = [i for i, b in enumerate(w.backends) if b.is_simulator][0]
    w.device_cb.setCurrentIndex(sim)
    w.preset_cb.setCurrentIndex(w._preset_by_area("book"))
    w.dpi_cb.setCurrentIndex(w.dpi_cb.findData(100))
    wait(app, lambda: not w.tasks.busy)
    w._scan()
    wait(app, lambda: not w._busy_flag and not w.tasks.busy)
    check(seen.get("chk"), "«Datos del libro»: la portada aparte viene marcada")
    check(w.series is not None and len(w.series) >= 1 and all(p.dpi == 100 for p in w.series),
          f"la portada entra al libro a la resolución de las páginas ({[p.dpi for p in w.series or []]})")
    check(w.series_bar.accept_btn.text().startswith("Escanear págs."),
          f"después de la portada: «{w.series_bar.accept_btn.text()}»")
    wait(app, lambda: not w.saves_pending)
    folder = os.path.join(catalog.root(), "Libros", "Conflictos - Obregón")
    masters = glob.glob(os.path.join(folder, "**", "*portada*"), recursive=True)
    check(any(m.lower().endswith(".pdf") for m in masters) and any("produccion" in m for m in masters),
          f"portada guardada como imagen de archivo: master y producción ({len(masters)} archivos)")
    imgs = catalog.search_images("portada")
    check(len(imgs) >= 1 and imgs[0]["dpi"] == 300 and "Conflictos" in imgs[0]["meta"].get("source", ""),
          f"la portada está en la Galería a 300 ppp con los datos del libro ({[i['dpi'] for i in imgs]})")
    n = len(w.series)
    w._scan()
    wait(app, lambda: not w._busy_flag and not w.tasks.busy)
    check(len(w.series) > n and all(p.dpi == 100 for p in w.series[n:]),
          "las páginas siguientes se escanean a la resolución elegida")
    check(len(catalog.search_images("portada")) == len(imgs), "sólo la primera es la portada")

    # al empezar otro libro, el botón de la barra dice «Escanear portada»
    w.series = None
    store.clear()
    w._series_start("book")
    check(w.series_bar.accept_btn.text() == "Escanear portada", f"botón: «{w.series_bar.accept_btn.text()}»")
    w.series = None
    store.clear()
    w.close()
    catalog.close()
    print("FALLOS:", FAILS)
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
