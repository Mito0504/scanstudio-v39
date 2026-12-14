"""Proceso en bloque de una carpeta con subcarpetas (guardar junto a cada original): python -m tests.test_block"""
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

import tests  # noqa: E402,F401  (aislamiento de ajustes y registro)
from scanstudio import imgio, importer, processed  # noqa: E402
from scanstudio.gui import main_window as mw  # noqa: E402
from tests.test_import import bed  # noqa: E402

ASKED = []
QMessageBox.question = staticmethod(lambda *a, **k: (ASKED.append(a[2] if len(a) > 2 else a), QMessageBox.Yes)[1])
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


def tree():
    root = tempfile.mkdtemp(prefix="bloque_")
    a = os.path.join(root, "Familia Pérez")
    c = os.path.join(root, "Viajes", "Playa")
    os.makedirs(a)
    os.makedirs(c)
    imgio.imwrite(os.path.join(a, "album 1.jpg"), bed(2, 1))   # 2 fotos
    imgio.imwrite(os.path.join(a, "album 2.jpg"), bed(1, 2))   # 1 foto
    pngs = []
    for k in range(3):
        p = os.path.join(root, f"_p{k}.png")
        cv2.imwrite(p, bed(1, 3 + k))
        pngs.append(p)
    with open(os.path.join(a, "cartas.pdf"), "wb") as f:     # 3 páginas
        f.write(img2pdf.convert(pngs, layout_fun=img2pdf.get_fixed_dpi_layout_fun((100, 100))))
    for p in pngs:
        os.remove(p)
    tifffile.imwrite(os.path.join(c, "postal.tif"), bed(2, 9)[..., ::-1], photometric="rgb")  # 2 fotos
    return root, a, c


def main():
    app = QApplication(sys.argv)
    w = mw.MainWindow()
    w.show()
    w.autosave_chk.setChecked(False)
    w.a_join_pdf.setChecked(False)
    w._import_orient_override = False
    w.ocr_chk.setChecked(False)
    for k, cb in w.format_checks.items():
        cb.setChecked(k in ("jpg", "pdf", "jxl"))
    w.folder_edit.setText(tempfile.mkdtemp(prefix="salida_normal_"))  # la salida normal NO debe usarse
    wait(app, lambda: not w.tasks.busy, 120)
    importer.BATCH_LIMIT = 3  # lotes pequeños: el PDF queda repartido en dos lotes
    root, a, c = tree()

    w._start_import([root], crop="block")
    wait(app, lambda: not w._busy_flag and not w._import_running and not w._import_queue, 600)
    wait(app, lambda: not w._busy_flag and not w.tasks.busy)
    check(any("Procesar en bloque 6 página(s) de 4 archivo(s) en 2 carpeta(s)" in str(x) for x in ASKED),
          "confirmación con el resumen del bloque")
    ls = lambda d: sorted(n for n in os.listdir(d) if not n.startswith(".")) if os.path.isdir(d) else []  # noqa: E731
    print("   Familia Pérez:", ls(a))
    print("   JPG:", ls(os.path.join(a, "JPG")))
    print("   Originales:", ls(os.path.join(a, "Originales")))
    check(ls(a) == ["JPG", "JXL", "Originales", "PDF"], "subcarpeta: sólo carpetas por tipo + «Originales»")
    check(ls(os.path.join(a, "Originales")) == ["album 1.jpg", "album 2.jpg", "cartas.pdf"],
          "los 3 originales pasaron a «Originales»")
    check(ls(os.path.join(a, "JPG")) == ["album 1_1.jpg", "album 1_2.jpg", "album 2.jpg", "cartas_p01.jpg",
                                         "cartas_p02.jpg", "cartas_p03.jpg"],
          "recortes con el nombre del original (foto _1/_2, página _p01…)")
    check(ls(os.path.join(a, "PDF")) == [n.replace(".jpg", ".pdf") for n in ls(os.path.join(a, "JPG"))],
          "PDF en su carpeta, mismos nombres")
    jxl = ls(os.path.join(a, "JXL"))
    check(len(jxl) == 6 and all(n.endswith(".jxl") for n in jxl), "JPEG XL en su carpeta")
    im, _ = importer.read_page(os.path.join(a, "JXL", jxl[0]))
    check(im.ndim == 3 and im.shape[0] > 150, f"el .jxl se lee bien {im.shape}")
    check(ls(c) == ["JPG", "JXL", "Originales", "PDF"] and ls(os.path.join(c, "Originales")) == ["postal.tif"]
          and ls(os.path.join(c, "JPG")) == ["postal_1.jpg", "postal_2.jpg"], "subcarpeta anidada (Viajes\\Playa)")
    check(not os.listdir(w.folder_edit.text()), "no se usó la carpeta de salida normal")
    check(processed.REGISTRY.count() == 6, f"registro: {processed.REGISTRY.count()} páginas procesadas")
    check(not WARN, f"sin avisos que detengan el proceso: {WARN[:2]}")

    # editar el recorte de una página del bloque: su original ya está en «Originales»
    pages = w._pages()
    if pages:
        p = pages[-1]
        check("Originales" in p.source, f"la página apunta al original movido: {os.path.basename(p.source)}")
        w._select_page(p)
        wait(app, lambda: not w.tasks.busy)
        w._edit_crop()
        check(w._crop_edit is not None and w._crop_edit["src"].shape[:2] == (820, 600),
              "Editar recorte encuentra el original en «Originales»")
        w._suggest_dismiss()

    # volver a procesar la carpeta: no hay nada nuevo (ni se reimportan las carpetas PDF/JPG/JXL)
    ASKED.clear()
    w.batch.clear()
    units = importer.units_for([root])
    check(units == [], f"la carpeta ya procesada no ofrece nada que importar: {units[:2]}")
    # un original nuevo en la subcarpeta: sólo se procesa ése
    imgio.imwrite(os.path.join(a, "album 3.jpg"), bed(1, 20))
    w._start_import([root], crop="block")
    wait(app, lambda: not w._busy_flag and not w._import_running and not w._import_queue, 300)
    wait(app, lambda: not w._busy_flag and not w.tasks.busy)
    check("album 3.jpg" in ls(os.path.join(a, "Originales")) and "album 3.jpg" in ls(os.path.join(a, "JPG"))
          and not os.path.exists(os.path.join(a, "album 3.jpg")), "un archivo nuevo se procesa y se archiva")
    check(ls(os.path.join(a, "JPG")).count("album 1_1.jpg") == 1 and len(ls(os.path.join(a, "JPG"))) == 7,
          "nada se duplica ni se sobrescribe")

    # si un formato falla (p. ej. JXL), los originales NO se mueven ni se marcan como procesados
    from scanstudio import export
    orig_jxl = export.save_jxl

    def broken(*a, **k):
        raise RuntimeError("códec JXL no disponible (simulado)")
    export.save_jxl = broken
    root2, a2, c2 = tree()
    WARN.clear()
    w.batch.clear()
    n_before = processed.REGISTRY.count()
    w._start_import([root2], crop="block")
    wait(app, lambda: not w._busy_flag and not w._import_running and not w._import_queue, 600)
    wait(app, lambda: not w._busy_flag and not w.tasks.busy)
    for _ in range(20):
        app.processEvents()
        time.sleep(0.02)
    export.save_jxl = orig_jxl
    check(sorted(n for n in ls(a2) if "." in n) == ["album 1.jpg", "album 2.jpg", "cartas.pdf"]
          and not ls(os.path.join(a2, "Originales")), "formato fallido: los originales se quedan donde estaban")
    check(processed.REGISTRY.count() == n_before, "formato fallido: no se marcan como procesados")
    check(any("NO se movieron" in str(x) for x in WARN), "resumen final avisa lo que no se movió")
    # al reintentar con el formato ya funcionando, se completa
    w.batch.clear()
    WARN.clear()
    w._start_import([root2], crop="block")
    wait(app, lambda: not w._busy_flag and not w._import_running and not w._import_queue, 600)
    wait(app, lambda: not w._busy_flag and not w.tasks.busy)
    check(ls(os.path.join(a2, "Originales")) == ["album 1.jpg", "album 2.jpg", "cartas.pdf"]
          and len(ls(os.path.join(a2, "JXL"))) == 6, "al repetir el bloque se completa y se archivan")
    check(ls(os.path.join(a2, "PDF")) == ls(os.path.join(a, "PDF"))[:0] + [n.replace(".jxl", ".pdf") for n in
                                                                          ls(os.path.join(a2, "JXL"))],
          f"reintento sin duplicados: PDF={ls(os.path.join(a2, 'PDF'))} JXL={ls(os.path.join(a2, 'JXL'))}")
    # dos originales con el mismo nombre (album.jpg y album.png): no se pisan
    root3 = tempfile.mkdtemp(prefix="gemelos_")
    imgio.imwrite(os.path.join(root3, "album.jpg"), bed(1, 30))
    cv2.imwrite(os.path.join(root3, "album.png"), bed(1, 31))
    w.batch.clear()
    w._start_import([root3], crop="block")
    wait(app, lambda: not w._busy_flag and not w._import_running and not w._import_queue, 300)
    wait(app, lambda: not w._busy_flag and not w.tasks.busy)
    check(ls(os.path.join(root3, "PDF")) == ["album_jpg.pdf", "album_png.pdf"],
          f"originales con el mismo nombre no se pisan: {ls(os.path.join(root3, 'PDF'))}")

    # --- PDF único con todo lo importado
    import pypdfium2 as pdfium

    def n_pages(p):
        d = pdfium.PdfDocument(p)
        try:
            return len(d)
        finally:
            d.close()
    w.a_join_pdf.setChecked(True)
    out = tempfile.mkdtemp(prefix="salida_unico_")
    w.folder_edit.setText(out)
    src = os.path.join(tempfile.mkdtemp(prefix="unir_"), "Recuerdos 1960")
    os.makedirs(src)
    imgio.imwrite(os.path.join(src, "a.jpg"), bed(2, 40))
    imgio.imwrite(os.path.join(src, "b.jpg"), bed(1, 41))
    imgio.imwrite(os.path.join(src, "c.jpg"), bed(1, 42))
    importer.BATCH_LIMIT = 2  # repartido en 2 lotes
    w.batch.clear()
    w.last_join_pdf = None
    w._start_import([src])
    wait(app, lambda: not w._busy_flag and not w._import_running and w.batch.count() > 0)
    check(w.last_join_pdf is None, "con lotes pendientes aún no se crea el PDF único")
    while w._import_queue:  # sin guardado automático, el siguiente lote se pide con «Siguiente lote»
        w._next_import_batch()
        wait(app, lambda: not w._busy_flag and not w._import_running)
    wait(app, lambda: getattr(w, "last_join_pdf", None) and os.path.exists(w.last_join_pdf)
         and not w._busy_flag, 300)
    pdf = w.last_join_pdf
    check(os.path.dirname(pdf) == out and os.path.basename(pdf) == "Recuerdos 1960.pdf",
          f"PDF único en la carpeta de salida con el nombre de la carpeta: {os.path.basename(pdf)}")
    check(n_pages(pdf) == 4, f"PDF único con las 4 imágenes de 3 archivos en 2 lotes: {n_pages(pdf)} páginas")
    # en bloque: en <carpeta principal>\PDF y nunca se reimporta
    importer.BATCH_LIMIT = 3
    root4, a4, c4 = tree()
    w.batch.clear()
    w.last_join_pdf = None
    w._start_import([root4], crop="block")
    wait(app, lambda: getattr(w, "last_join_pdf", None) and os.path.exists(w.last_join_pdf)
         and not w._busy_flag, 600)
    pdf = w.last_join_pdf
    check(os.path.dirname(pdf) == os.path.join(root4, "PDF") and n_pages(pdf) == 8,
          f"bloque: PDF único en la carpeta principal\\PDF con las 8 imágenes ({n_pages(pdf)})")
    check(importer.units_for([root4]) == [], "el PDF único no se vuelve a importar como original")
    w.a_join_pdf.setChecked(False)

    w.close()
    print("\nFALLOS:", FAILS)
    return FAILS


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
