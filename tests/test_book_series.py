"""Libro en serie por defecto: «Terminar libro», pausa y continuar después (también tras cerrar la app).
python -m tests.test_book_series"""
import glob
import os
import sys
import tempfile
import time

sys.coinit_flags = 2
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["SCANSTUDIO_SETTINGS"] = "ScanStudioV39_pruebas_libro_serie"  # propia: deja el perfil «libro»

import tests  # noqa: E402,F401
from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from scanstudio import series_store as store  # noqa: E402
from scanstudio.gui import main_window as mw  # noqa: E402

QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
QMessageBox.information = staticmethod(lambda *a, **k: QMessageBox.Ok)
QMessageBox.exec = lambda self: 0
FAILS = 0
OFFER = {"answer": "resume", "asked": 0}


def check(c, msg):
    global FAILS
    print(("OK   " if c else "FAIL ") + msg)
    FAILS += 0 if c else 1


def wait(app, cond, t=120):
    t0 = time.time()
    while not cond():
        app.processEvents()
        time.sleep(0.03)
        if time.time() - t0 > t:
            raise TimeoutError


def fake_offer(self):
    OFFER["asked"] += 1
    if OFFER["answer"] == "discard":
        store.clear()
    return OFFER["answer"]


mw.MainWindow._series_offer = fake_offer


def window(app, out):
    from scanstudio import proc
    proc.CANCEL.clear()  # (en las pruebas se abren varias ventanas en el mismo proceso)
    proc.SAVE_CANCEL.clear()
    w = mw.MainWindow()
    w.show()
    w.settings.setValue("guardar/pedir_datos", False)
    w.autosave_chk.setChecked(False)
    w.folder_edit.setText(out)
    sim = [i for i, b in enumerate(w.backends) if b.is_simulator][0]
    w.device_cb.setCurrentIndex(sim)
    w.preset_cb.setCurrentIndex(w._preset_by_area("book"))
    w.dpi_cb.setCurrentIndex(w.dpi_cb.findData(100))
    wait(app, lambda: not w.tasks.busy)
    return w


def scan(app, w):
    w._scan()
    wait(app, lambda: not w._busy_flag and not w.tasks.busy)


def main():
    QSettings("ScanStudio", os.environ["SCANSTUDIO_SETTINGS"]).clear()
    store.clear()
    app = QApplication(sys.argv)
    out = tempfile.mkdtemp(prefix="libro_serie_")
    w = window(app, out)
    check(w.book_series_chk.isChecked(), "por defecto los libros se escanean en serie")
    scan(app, w)
    check(w.series is not None and w.series_kind == "book" and len(w.series) == 2,
          f"el primer escaneo del libro empieza la serie ({0 if w.series is None else len(w.series)} páginas)")
    check(w.series_bar.isVisible() and "Terminar libro" in w.series_bar.ignore_btn.text()
          and "3–4" in w.series_bar.accept_btn.text() and w.series_bar.off_btn.text() == "Pausar", f"botones: «{w.series_bar.accept_btn.text()}» / "
          f"«{w.series_bar.ignore_btn.text()}» / «{w.series_bar.off_btn.text()}»")
    scan(app, w)
    check(len(w.series) == 4, "el segundo escaneo se añade al mismo libro (4 páginas)")
    d = store.load()
    check(d is not None and len(d["pages"]) == 4 and d["kind"] == "book", "la serie se guarda sola en disco")

    # con el libro en curso, otro perfil cambia el área a la cama completa o a una selección: igual se recorta
    w.area_cb.setCurrentIndex(w.area_cb.findData("bed"))
    scan(app, w)
    check(len(w.series) == 6 and all(p.raw.shape[1] < 0.75 * w.series[0].origin["src"].shape[1]
                                     for p in w.series[4:]),
          f"área «Cama completa» con el libro en curso: se recorta y divide igual ({len(w.series)} páginas)")
    w.area_cb.setCurrentIndex(w.area_cb.findData("book"))
    for p in w.series[4:]:  # (se quitan para que el resto de la prueba no cambie)
        for k in range(w.batch.count()):
            if w.batch.item(k).data(mw.Qt.UserRole) is p:
                w.batch.takeItem(k)
                break
    del w.series[4:]
    w._series_store([])
    w._series_update()

    # pausa y cierre de la app: no se pierde
    w.series_bar.off_btn.click()
    check(w.series is None and not w.series_bar.isVisible() and store.load() is not None,
          "«Pausar»: la barra se oculta y la serie sigue guardada")
    names = [p.name for p in w._pages()]
    asked = []
    QMessageBox.question = staticmethod(lambda *a, **k: (asked.append(a[2]), QMessageBox.Yes)[1])
    w.close()
    check(not any("sin guardar" in q for q in asked), "al cerrar no se avisa de páginas perdidas: la serie se conserva")
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)

    # al volver a abrir: se ofrece continuar
    OFFER["asked"] = 0
    w = window(app, out)
    wait(app, lambda: OFFER["asked"] > 0 or w.series is not None, 5)
    check(OFFER["asked"] == 1 and w.series is not None and len(w.series) == 4 and w.series_kind == "book",
          "al abrir ScanStudio se ofrece continuar el libro y se cargan sus 4 páginas")
    check([p.name for p in w._pages()] == names, "mismas páginas y en el mismo orden")
    scan(app, w)
    check(len(w.series) == 6, "se sigue escaneando el mismo libro (6 páginas)")

    # terminar: PDF y la serie pendiente se borra
    w.series_bar.ignore_btn.click()
    wait(app, lambda: not w.saves_pending and store.load() is None, 120)
    pdfs = glob.glob(os.path.join(out, "*.pdf"))
    import pypdfium2 as pdfium
    n = len(pdfium.PdfDocument(pdfs[0])) if pdfs else 0
    check(len(pdfs) == 1 and n == 6 and w.series is None and store.load() is None,
          f"«Terminar libro»: PDF de {n} páginas y ya no queda serie pendiente")

    # «Más tarde» al empezar otro libro: la pendiente se conserva y no se vuelve a preguntar
    scan(app, w)
    w.series_bar.off_btn.click()
    keep = len(store.load()["pages"])
    for p in w._pages():
        p.series_paused = False
        p.saved_path = "x"
    w.close()
    OFFER.update(answer="later", asked=0)
    w = window(app, out)
    wait(app, lambda: OFFER["asked"] > 0, 5)
    scan(app, w)
    scan(app, w)
    check(store.load() is not None and len(store.load()["pages"]) == keep and w.series is None,
          "«Más tarde»: la serie pendiente no se toca y los escaneos van sueltos")
    check(OFFER["asked"] == 2, f"sólo se vuelve a preguntar una vez al escanear ({OFFER['asked']} veces)")

    # descartar
    OFFER.update(answer="discard")
    w._series_later = False
    scan(app, w)
    check(w.series is not None and len(w.series) == 2 and len(store.load()["pages"]) == 2,
          "«Descartar»: se borra la pendiente y empieza un libro nuevo")
    for p in w._pages():
        p.saved_path = "x"
        p.series_paused = False
    w.series = None
    store.clear()
    w.close()
    print("\nFALLOS:", FAILS)
    return FAILS


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
