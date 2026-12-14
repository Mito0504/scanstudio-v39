"""Importar escaneos ya hechos (cualquier formato, PDF, carpetas) por lotes de 100: python -m tests.test_import"""
import os
import sys
import tempfile
import time

sys.coinit_flags = 2
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2  # noqa: E402
import img2pdf  # noqa: E402
import numpy as np  # noqa: E402
import tifffile  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

import tests  # noqa: E402,F401  (aislamiento de ajustes)
from scanstudio import imgio, importer  # noqa: E402
from scanstudio.gui import main_window as mw  # noqa: E402
from tests.test_restore import natural_photo  # noqa: E402

QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
QMessageBox.information = staticmethod(lambda *a, **k: None)
WARN = []
QMessageBox.warning = staticmethod(lambda *a, **k: WARN.append(a[2] if len(a) > 2 else a))
FAILS = 0


def check(c, msg):
    global FAILS
    print(("OK   " if c else "FAIL ") + msg)
    FAILS += 0 if c else 1


def wait(app, cond, t=300):
    t0 = time.time()
    while not cond():
        app.processEvents()
        time.sleep(0.02)
        if time.time() - t0 > t:
            raise TimeoutError


def bed(n_photos, seed=0):
    """Cama (≈ A5 a 100 ppp) con n fotos ligeramente giradas."""
    rng = np.random.default_rng(seed)
    b = np.full((820, 600, 3), 244, np.uint8)
    for k in range(n_photos):
        ph = cv2.resize(natural_photo(), (200, 260))
        M = cv2.getRotationMatrix2D((100, 130), float(rng.uniform(-5, 5)), 1.0)
        M[:, 2] += (40 + 300 * (k % 2), 40 + 400 * (k // 2))
        m = cv2.warpAffine(np.full(ph.shape[:2], 255, np.uint8), M, (600, 820))
        w = cv2.warpAffine(ph, M, (600, 820))
        b[m > 128] = w[m > 128]
    return b


def make_folder():
    d = tempfile.mkdtemp(prefix="import_")
    sub = os.path.join(d, "Álbum 2")
    os.makedirs(os.path.join(d, "Originales"))
    os.makedirs(sub)
    # PDF de 3 páginas, cada una con 2 fotos
    pngs = []
    for k in range(3):
        p = os.path.join(d, f"_tmp{k}.png")
        cv2.imwrite(p, bed(2, k))
        pngs.append(p)
    with open(os.path.join(d, "album.pdf"), "wb") as f:
        f.write(img2pdf.convert(pngs, layout_fun=img2pdf.get_fixed_dpi_layout_fun((100, 100))))
    for p in pngs:
        os.remove(p)
    # TIFF de 2 páginas
    tifffile.imwrite(os.path.join(d, "multi.tif"), np.stack([bed(1, 5)[..., ::-1]] * 2), photometric="rgb")
    # PNG de 16 bits, BMP y 105 JPG pequeños en una subcarpeta
    cv2.imwrite(os.path.join(d, "foto16.png"), bed(1, 7).astype(np.uint16) * 257)
    cv2.imwrite(os.path.join(d, "foto.bmp"), bed(1, 8))
    small = cv2.resize(bed(1, 9), (300, 410))
    for k in range(105):
        imgio.imwrite(os.path.join(sub, f"foto {k + 1}.jpg"), small)
    # «Originales» (lo que guarda el propio programa) no se importa
    cv2.imwrite(os.path.join(d, "Originales", "no_importar.jpg"), small)
    with open(os.path.join(d, "roto.jpg"), "wb") as f:
        f.write(b"esto no es una imagen")
    return d


def main():
    app = QApplication(sys.argv)
    w = mw.MainWindow()
    w.show()
    w.autosave_chk.setChecked(False)
    w._import_orient_override = False  # (el giro automático ya tiene sus pruebas; aquí, velocidad)
    wait(app, lambda: not w.tasks.busy, 120)
    d = make_folder()

    units = importer.units_for([d])
    names = [importer.unit_label(*u) for u in units]
    check(len(units) == 3 + 2 + 1 + 1 + 105 + 1, f"unidades: {len(units)} (PDF 3 págs, TIFF 2, …, roto 1)")
    check(not any("no_importar" in n for n in names), "la carpeta «Originales» se omite")
    check(names.index("foto 2.jpg") < names.index("foto 10.jpg"), "orden natural (foto 2 antes que foto 10)")

    # --- los originales NUNCA se tocan: huella (tamaño, fecha, contenido) antes de importar
    import hashlib

    def snapshot():
        out = {}
        for root, _, files in os.walk(d):
            for n in files:
                p = os.path.join(root, n)
                with open(p, "rb") as fh:
                    out[p] = (os.path.getsize(p), os.path.getmtime(p), hashlib.md5(fh.read()).hexdigest())
        return out
    before = snapshot()

    # --- diálogo para elegir originales: de sólo lectura y sin arrastrar
    from PySide6.QtWidgets import QAbstractItemView, QFileDialog, QFileSystemModel
    seen = {}

    def fake_exec(dlg):
        seen["native"] = not dlg.testOption(QFileDialog.DontUseNativeDialog)
        seen["ro"] = dlg.testOption(QFileDialog.ReadOnly)
        m = dlg.findChild(QFileSystemModel)
        seen["model_ro"] = m.isReadOnly() if m is not None else None
        views = dlg.findChildren(QAbstractItemView)
        seen["drag"] = any(v.dragEnabled() or v.dragDropMode() != QAbstractItemView.NoDragDrop for v in views)
        return 0
    orig_exec = QFileDialog.exec
    QFileDialog.exec = fake_exec
    w._import_files()
    QFileDialog.exec = orig_exec
    check(seen.get("native") is False and seen.get("ro") and seen.get("model_ro") is not False,
          f"diálogo de sólo lectura (no se puede borrar/renombrar): {seen}")
    check(seen.get("drag") is False, "en el diálogo no se pueden arrastrar (mover) archivos")

    t0 = time.time()
    w._start_import([d])
    wait(app, lambda: not w._busy_flag and not w._import_running and w.batch.count() > 0)
    dt = time.time() - t0
    q = len(w._import_queue)
    check(q == len(units) - 100, f"primer lote de 100; {q} en cola ({dt:.0f} s)")
    check(w.queue_btn.isVisible() and "Siguiente lote" in w.queue_btn.text(), f"botón «{w.queue_btn.text()}»")
    check("en cola" in w.batch_count.text(), "el contador del lote muestra la cola")
    pages = w._pages()
    pdf_pages = [p for p in pages if p.source.endswith("album.pdf")]
    check(len(pdf_pages) == 6, f"PDF: 3 páginas × 2 fotos = {len(pdf_pages)} imágenes recortadas")
    ok_size = all(150 < p.raw.shape[0] < 360 and 120 < p.raw.shape[1] < 300 for p in pdf_pages)
    check(ok_size, "recortes del PDF del tamaño de cada foto: " + str([p.raw.shape[:2] for p in pdf_pages[:3]]))
    p16 = [p for p in pages if p.source.endswith("foto16.png")]
    check(p16 and p16[0].raw.dtype == np.uint16, "PNG de 16 bits conserva los 16 bits")
    check(len([p for p in pages if p.source.endswith("multi.tif")]) == 2, "TIFF de 2 páginas: 2 imágenes")
    check(any("roto.jpg" in str(x) for x in WARN), "archivo ilegible avisado sin detener la importación")
    o = pdf_pages[0].origin
    check(o and o.get("file", "").endswith("album.pdf") and "src" not in o,
          "el origen apunta al archivo (no retiene el escaneo en memoria)")

    # editar el recorte de una página importada: vuelve a leer el PDF
    w._select_page(pdf_pages[0])
    wait(app, lambda: not w.tasks.busy)
    w._edit_crop()
    check(w._crop_edit is not None and w._crop_edit["src"].shape[:2] == (820, 600),
          "Editar recorte abre la página original del PDF")
    w._quads_edited([np.asarray([[0.0, 0.0], [0.5, 0.0], [0.5, 0.5], [0.0, 0.5]], np.float32)])
    w._suggest_accept()
    wait(app, lambda: not w.tasks.busy and not w._busy_flag)
    check(w.current.raw.shape[:2] == (410, 300) and w.current.origin.get("file"), "recorte editado desde el PDF")

    # siguiente lote (manual)
    n_before = w.batch.count()
    w._next_import_batch()
    wait(app, lambda: not w._busy_flag and not w._import_running)
    check(not w._import_queue and w.batch.count() == n_before + len(units) - 100,  # (roto.jpg iba en el 1.er lote)
          f"segundo lote: {w.batch.count() - n_before} página(s) más, cola vacía")
    check(not w.queue_btn.isVisible(), "sin cola, el botón se oculta")

    # con guardado automático: guarda cada lote, lo libera y sigue solo con la cola
    out = tempfile.mkdtemp(prefix="import_out_")
    w.folder_edit.setText(out)
    for k, cb in w.format_checks.items():
        cb.setChecked(k == "jpg")
    w.batch.clear()
    w.autosave_chk.setChecked(True)
    w._start_import([os.path.join(d, "Álbum 2"), os.path.join(d, "album.pdf")])
    wait(app, lambda: not w._busy_flag and not w._import_running and not w._import_queue
         and len(os.listdir(out)) >= 111, 600)
    wait(app, lambda: not w._busy_flag)
    files = os.listdir(out)
    check(len(files) == 105 + 6, f"guardado automático: {len(files)} archivos (105 + 6) sin intervención")
    check(w.batch.count() <= 100, f"el lote no crece sin límite: {w.batch.count()} páginas en la lista")

    # --- registro de procesados: volver a cargar lo mismo se salta lo ya guardado
    import shutil
    from scanstudio import processed
    wait(app, lambda: not w.saves_pending)  # (los guardados van en segundo plano)
    check(processed.REGISTRY.count() == 105 + 3, f"registro: {processed.REGISTRY.count()} páginas procesadas (105 + 3)")
    check(os.path.exists(processed.csv_path()), "registro legible procesados.csv creado")
    INFO = []
    QMessageBox.information = staticmethod(lambda *a, **k: INFO.append(a[2] if len(a) > 2 else a))
    w.batch.clear()
    n_files = len(os.listdir(out))
    w._start_import([os.path.join(d, "Álbum 2"), os.path.join(d, "album.pdf")])
    wait(app, lambda: not w._busy_flag and not w._import_running)
    check(w.batch.count() == 0 and not w._import_queue and any("ya se habían procesado" in str(x) for x in INFO),
          "misma carpeta otra vez: todo omitido y avisado")
    # un archivo nuevo en la carpeta: sólo se importa ése
    imgio.imwrite(os.path.join(d, "Álbum 2", "nueva.jpg"), cv2.resize(bed(1, 11), (300, 410)))
    w._start_import([os.path.join(d, "Álbum 2")])
    wait(app, lambda: not w._busy_flag and not w._import_running and not w._import_queue)
    wait(app, lambda: not w._busy_flag)
    check([p.source for p in w._pages()] == [os.path.join(d, "Álbum 2", "nueva.jpg")] or
          all(p.source.endswith("nueva.jpg") for p in w._pages()), "sólo el archivo nuevo se importa")
    # la carpeta movida/renombrada se sigue reconociendo
    moved = os.path.join(tempfile.mkdtemp(prefix="movida_"), "Otra")
    shutil.copytree(os.path.join(d, "Álbum 2"), moved)  # copy2: conserva fechas
    w.batch.clear()
    INFO.clear()
    w._start_import([moved])
    wait(app, lambda: not w._busy_flag and not w._import_running)
    check(w.batch.count() == 0, "carpeta movida/renombrada: lo procesado se sigue reconociendo")
    # un archivo modificado se vuelve a procesar
    time.sleep(1.1)
    imgio.imwrite(os.path.join(moved, "foto 1.jpg"), cv2.resize(bed(1, 12), (300, 410)))
    w._start_import([moved])
    wait(app, lambda: not w._busy_flag and not w._import_running and not w._import_queue)
    wait(app, lambda: not w._busy_flag)
    check([os.path.basename(p.source) for p in w._pages()] == ["foto 1.jpg"], "un archivo modificado se reprocesa")
    # con la opción desactivada se importa todo
    w.autosave_chk.setChecked(False)
    w.batch.clear()
    w.a_skip_done.setChecked(False)
    w._start_import([os.path.join(d, "album.pdf")])
    wait(app, lambda: not w._busy_flag and not w._import_running and w.batch.count() > 0)
    check(w.batch.count() == 6, "«Saltar documentos ya procesados» desactivado: se importa todo")
    w.a_skip_done.setChecked(True)
    # botón Importar: clic = carpeta; la flecha = menú
    from PySide6.QtWidgets import QToolButton
    b = w._tb.widgetForAction(w.a_import)
    check(isinstance(b, QToolButton) and b.popupMode() == QToolButton.MenuButtonPopup and b.menu() is not None,
          "botón Importar: clic directo a carpeta y flecha con opciones")
    seen.clear()

    def fake_exec2(dlg):
        seen["dirs_only"] = dlg.testOption(QFileDialog.ShowDirsOnly)
        seen["accept"] = dlg.labelText(QFileDialog.Accept)
        seen["mode"] = dlg.fileMode()
        return 0
    QFileDialog.exec = fake_exec2
    w.a_import.trigger()
    QFileDialog.exec = orig_exec
    check(seen.get("mode") == QFileDialog.Directory and seen.get("dirs_only") is False
          and seen.get("accept") == "Importar esta carpeta",
          f"el clic abre la elección de CARPETA mostrando sus archivos: {seen}")

    # Abrir (sin recorte) también acepta PDF
    w.autosave_chk.setChecked(False)
    w.batch.clear()
    w._start_import([os.path.join(d, "album.pdf")], crop=False)
    wait(app, lambda: not w._busy_flag and not w._import_running and w.batch.count() > 0)
    check(w.batch.count() == 3 and w._pages()[0].raw.shape[:2] == (820, 600), "Abrir PDF sin recortar: 3 páginas")

    after = snapshot()
    check({k: after.get(k) for k in before} == before, f"los {len(before)} originales siguen intactos (mismo tamaño, fecha y contenido)")

    # si un original desaparece por otra causa, se avisa
    WARN.clear()
    w._import_done(([(os.path.join(d, "ya_no_esta.pdf"), 0, 1, "ya_no_esta.pdf", mw.Crops(), 300, "")], [], []),
                   True)
    check(any("ya no están" in str(x) for x in WARN), "aviso si un original desaparece de su carpeta")

    w.close()
    print("\nFALLOS:", FAILS)
    return FAILS


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
