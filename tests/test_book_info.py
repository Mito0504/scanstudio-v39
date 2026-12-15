"""Datos del libro: se piden al empezar, van a los metadatos de las páginas y del PDF (también editorial, fecha
y dimensiones medias), dan nombre al PDF, se conservan al pausar y se pueden corregir.
python -m tests.test_book_info"""
import glob
import os
import sys
import tempfile

sys.coinit_flags = 2
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["SCANSTUDIO_SETTINGS"] = "ScanStudioV39_pruebas_libro_datos"

import tests  # noqa: E402,F401
from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox  # noqa: E402

from scanstudio import series_store as store  # noqa: E402
from scanstudio.gui import book_dialog  # noqa: E402
from tests.test_book_series import check, scan, wait, window  # noqa: E402
import tests.test_book_series as tbs  # noqa: E402

QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
INFO = {"title": "Conflictos militares y políticos de Costa Rica", "author": "Rafael Obregón Loría",
        "publisher": "Imprenta La Nación", "date": "1951"}
ASKED = []


def fake_exec(self):
    ASKED.append(self.windowTitle())
    for k, e in self.edits.items():
        e.setText(DATA.get(k, ""))
    return QDialog.Accepted


DATA = dict(INFO)


def main():
    QSettings("ScanStudio", os.environ["SCANSTUDIO_SETTINGS"]).clear()
    store.clear()
    book_dialog.BookInfoDialog.exec = fake_exec
    app = QApplication.instance() or QApplication(sys.argv)
    out = tempfile.mkdtemp(prefix="libro_datos_")
    w = window(app, out)
    scan(app, w)
    check(len(ASKED) == 1 and w.book_info == INFO, f"al empezar el libro se piden sus datos ({w.book_info})")
    p = w.series[0]
    check(p.meta.get("title") == INFO["title"] and p.meta.get("creator") == INFO["author"]
          and p.meta.get("publisher") == INFO["publisher"] and p.meta.get("date") == "1951",
          f"las páginas llevan los datos del libro ({p.meta})")
    check(INFO["title"] in w.series_bar.text.text(), "la barra del libro muestra el título")
    scan(app, w)
    check(len(ASKED) == 1, "no se vuelve a preguntar en el mismo libro")
    check((store.load() or {}).get("info") == INFO, "los datos se guardan con la serie (para continuar después)")

    # corregir los datos: todas las páginas se actualizan
    DATA["publisher"] = "Imprenta Nacional"
    w._edit_book_info()
    check(all(x.meta.get("publisher") == "Imprenta Nacional" for x in w.series),
          "«Datos del libro…»: la corrección llega a todas las páginas ya escaneadas")

    # pausar y retomar: siguen los datos
    w.series_bar.off_btn.click()
    w.book_info = {}
    tbs.OFFER.update(answer="resume", asked=0)
    w._series_start("book")
    check(w.book_info.get("title") == INFO["title"], "al continuar el libro se recuperan sus datos")

    # terminar: nombre «Título - Autor.pdf», propiedades y dimensiones medias
    w.series_bar.ignore_btn.click()
    wait(app, lambda: not w.saves_pending and store.load() is None, 180)
    pdfs = glob.glob(os.path.join(out, "*.pdf"))
    want = os.path.join(out, "Conflictos militares y políticos de Costa Rica - Rafael Obregón Loría.pdf")
    check(pdfs == [want], f"nombre del PDF: «Título - Autor» ({[os.path.basename(x) for x in pdfs]})")
    import pikepdf
    with pikepdf.open(want) as pdf:
        info = {str(k): str(v) for k, v in pdf.docinfo.items()}
        with pdf.open_metadata() as x:
            xmp = {"title": str(x.get("dc:title")), "creator": list(x.get("dc:creator") or []),
                   "publisher": list(x.get("dc:publisher") or []), "date": list(x.get("dc:date") or [])}
    check(info.get("/Title") == INFO["title"] and info.get("/Author") == INFO["author"],
          f"título y autor en las propiedades del PDF ({info.get('/Title')}, {info.get('/Author')})")
    check(info.get("/Publisher") == "Imprenta Nacional" and info.get("/Fecha") == "1951",
          f"editorial y fecha ({info.get('/Publisher')}, {info.get('/Fecha')})")
    dims = info.get("/Dimensiones", "")
    check("cm" in dims and "promedio de 4 páginas" in dims, f"dimensiones medias de las páginas: {dims}")
    check(xmp["creator"] == [INFO["author"]] and xmp["publisher"] == ["Imprenta Nacional"] and xmp["date"] == ["1951"],
          f"XMP Dublin Core: {xmp}")

    # tamaño medio: descarta una página muy distinta
    import numpy as np
    a = np.zeros((2100, 1500), np.uint8)
    size = book_dialog.average_size_mm([(a, 254), (a, 254), (np.zeros((4200, 3000), np.uint8), 254)])
    check(abs(size[0] - 150) < 0.5 and abs(size[1] - 210) < 0.5 and size[2] == 2,
          f"promedio sin la página que se aparta ({size})")
    for x in w._pages():
        x.saved_path = "x"
        x.series_paused = False
    w.close()
    print("\nFALLOS:", tbs.FAILS)
    return tbs.FAILS


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
