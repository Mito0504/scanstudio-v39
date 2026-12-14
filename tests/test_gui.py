"""Prueba de humo de la interfaz con el simulador (sin intervención): python -m tests.test_gui"""
import os
import sys
import tempfile

sys.coinit_flags = 2
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from scanstudio.gui import main_window as mw  # noqa: E402
from scanstudio.gui.stitch_wizard import StitchWizard  # noqa: E402

QMessageBox.warning = staticmethod(lambda *a, **k: print("WARNING:", a[2] if len(a) > 2 else a))
QMessageBox.information = staticmethod(lambda *a, **k: print("INFO:", a[2] if len(a) > 2 else a))
QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)  # p. ej. «¿salir y descartar?» al cerrar


def wait(app, cond, timeout=60):
    import time
    t0 = time.time()
    while not cond():
        app.processEvents()
        time.sleep(0.02)
        if time.time() - t0 > timeout:
            raise TimeoutError("tiempo agotado")


def main():
    app = QApplication(sys.argv)
    w = mw.MainWindow()
    w.show()
    sim = [i for i, b in enumerate(w.backends) if b.is_simulator][0]
    print("Dispositivos:", [b.name for b in w.backends])
    w.device_cb.setCurrentIndex(sim)
    out = tempfile.mkdtemp()
    w.folder_edit.setText(out)
    w.autosave_chk.setChecked(False)

    # 1) vista previa + varias fotos
    w.preset_cb.setCurrentIndex([p.name for p in mw.v39.PRESETS].index("Varias fotos a la vez (separar)"))
    w.dpi_cb.setCurrentIndex(w.dpi_cb.findData(150))
    w._preview()
    wait(app, lambda: not w._busy_flag and w.preview_img is not None)
    print("Vista previa:", w.preview_img.shape, "fotos detectadas:", len(w.preview_quads))
    w._scan()
    wait(app, lambda: not w._busy_flag)
    print("Páginas tras escanear varias fotos:", w.batch.count())
    assert w.batch.count() == 2

    # 1b) bloqueo de color: dos fotos distintas reciben exactamente la misma corrección
    import numpy as np
    from scanstudio import processing
    w._lock_clear()
    w.lock_chk.setChecked(True)
    adj = w.adjust.get()
    adj.update(auto_levels=True, white_balance=True)
    w.adjust.set(adj)
    w._scan()
    wait(app, lambda: not w._busy_flag)
    pages = w._pages()[-2:]
    print("Referencia:", w.lock_state.text(), "| params:", sorted(w.color_ref.keys()))
    assert all(p.color_ref is w.color_ref for p in pages) and w.color_ref
    r1, r2 = {}, {}
    processing.process(pages[0].small, pages[0].adj, "color", 100, color_ref=pages[0].color_ref, ref_out=r1)
    processing.process(pages[1].small, pages[1].adj, "color", 100, color_ref=pages[1].color_ref, ref_out=r2)
    free = {}
    processing.process(pages[1].small, pages[1].adj, "color", 100, ref_out=free)
    print("Con bloqueo, parámetros idénticos:", r1 == r2, "| sin bloqueo serían distintos:", free != r2)
    assert r1 == r2 and free != r2
    w.lock_chk.setChecked(False)

    # 2) documento B/N + PDF con OCR (OCRmyPDF)
    wait(app, lambda: w.ocr_engine_cb.count() > 0, 60)
    print("Motores OCR:", [w.ocr_engine_cb.itemText(i) for i in range(w.ocr_engine_cb.count())],
          "| idiomas:", [w.ocr_lang_cb.itemData(i) for i in range(w.ocr_lang_cb.count())])
    w.ocr_chk.setChecked(True)
    w.ocr_txt_chk.setChecked(True)
    w.preset_cb.setCurrentIndex(0)
    w.color_cb.setCurrentIndex(w.color_cb.findData("bw"))
    w.dpi_cb.setCurrentIndex(w.dpi_cb.findData(150))
    w._scan()
    wait(app, lambda: not w._busy_flag)
    wait(app, lambda: not w.tasks.busy)
    w._saved = lambda paths, pages, silent, single=False, after=None: (setattr(w, "_last_paths", paths),
                                                                         w._set_busy(False))
    w._last_paths = None
    w._export_pdf()
    wait(app, lambda: w._last_paths is not None, 180)
    pdf = (w._last_paths["paths"] if isinstance(w._last_paths, dict) else w._last_paths)[0][0]
    print("PDF:", pdf, os.path.getsize(pdf), "| .txt OCR:", os.path.exists(os.path.splitext(pdf)[0] + ".txt"))

    # 2b) guardar la página actual en TODOS los formatos a la vez
    for cb in w.format_checks.values():
        cb.setChecked(True)
    w._last_paths = None
    w._save_pages([w.current])
    wait(app, lambda: w._last_paths is not None, 180)
    files = (w._last_paths["paths"] if isinstance(w._last_paths, dict) else w._last_paths)[0]
    exts = sorted(os.path.splitext(p)[1] for p in files)
    sizes = {os.path.splitext(p)[1]: os.path.getsize(p) for p in files}
    print("Multiformato:", exts, "| mismo nombre base:", len({os.path.splitext(p)[0] for p in files}) == 1)
    print("   tamaños:", sizes)
    assert exts == sorted([".tif", ".png", ".jpg", ".webp", ".jp2", ".jxl", ".pdf"]) and all(v > 0 for v in sizes.values())
    for k, cb in w.format_checks.items():
        cb.setChecked(k == "pdf")
    w.grab().save(os.path.join(out, "main_light.png")) if w.t["is_dark"] is False else None

    # 3) asistente de escaneo por partes 2×2 sobre el simulador
    dlg = StitchWizard(w, w.backends[sim], w.tasks, dpi=150)
    dlg.layout_cb.setCurrentIndex(4)  # 2×2
    dlg.dpi_cb.setCurrentIndex(dlg.dpi_cb.findData(150))
    dlg.show()
    dlg._start()
    for i in range(4):
        dlg._scan()
        wait(app, lambda: not dlg._is_busy)
        print(f"  toma {i + 1}:", dlg.overlap_lbl.text()[:90])
    wait(app, lambda: dlg.result is not None and not dlg._is_busy, 120)
    print("Unión:", dlg.result.image.shape, dlg.result.report[-1])
    dlg.grab().save(os.path.join(out, "wizard.png"))
    dlg._accept()
    wait(app, lambda: dlg.result_image is not None, 120)  # (el recorte se aplica en segundo plano)
    page = w._add_page(mw.Page(dlg.result_image, dlg.result_dpi, "color", w.adjust.get()))
    w._select_page(page)
    wait(app, lambda: not w.tasks.busy)
    w.appearance_cb.setCurrentIndex(w.appearance_cb.findData("light"))
    wait(app, lambda: not w.tasks.busy)
    w.grab().save(os.path.join(out, "main_light.png"))
    w.appearance_cb.setCurrentIndex(w.appearance_cb.findData("dark"))
    wait(app, lambda: not w.tasks.busy)
    w.grab().save(os.path.join(out, "main_dark.png"))
    w.appearance_cb.setCurrentIndex(0)
    print("Capturas en", out)
    print("GUI OK")
    QTimer.singleShot(0, app.quit)
    app.exec()


if __name__ == "__main__":
    main()
