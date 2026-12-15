"""Punto de entrada de ScanStudio V39."""
import os
import sys

sys.coinit_flags = 2  # COM en modo STA (requerido por WIA) antes de importar pythoncom

if len(sys.argv) > 1 and sys.argv[1] == "--twain-worker":
    # El .exe se relanza a sí mismo como proceso auxiliar TWAIN (ver scanner._twain_call)
    from scanstudio import twain_worker
    sys.argv = [sys.argv[0]] + sys.argv[2:]
    twain_worker.main()
    sys.exit(0)

if len(sys.argv) > 1 and sys.argv[1] == "--epson-worker":
    # Escaneo «Epson directo» (es2command.dll) en un proceso aparte (ver scanner._twain_call)
    from scanstudio import epson_worker
    sys.argv = [sys.argv[0]] + sys.argv[2:]
    epson_worker.main()
    sys.exit(0)

if len(sys.argv) > 1 and sys.argv[1] == "--self-test":
    # Diagnóstico sin interfaz: escáneres, capacidades TWAIN y motores OCR detectados
    import json
    from scanstudio import export, scanner
    rep = {"frozen": bool(getattr(sys, "frozen", False))}
    try:
        bs = scanner.discover()
        rep["devices"] = [b.name for b in bs]
        tw = [b for b in bs if isinstance(b, scanner.TwainScanner)]
        rep["twain_caps"] = tw[0].capabilities() if tw else None
    except Exception as e:  # noqa: BLE001
        rep["scanner_error"] = str(e)
    rep["ocr_engines"] = [n for _, n in export.ocr_engines()]
    rep["ocr_langs"] = export.ocr_languages()
    if "--ocr" in sys.argv:  # lectura de prueba con todos los modelos (OCR combinado)
        try:
            import cv2
            import numpy as np
            from scanstudio import ocr_combo
            img = np.full((160, 900, 3), 250, np.uint8)
            cv2.putText(img, "Prueba de lectura 2026", (20, 100), cv2.FONT_HERSHEY_DUPLEX, 2, (20, 20, 20), 3)
            r = ocr_combo.recognize(img, 300, "")
            rep["ocr_models"] = [m[0] for m in ocr_combo.models_for("")]
            rep["ocr_read_by"] = r.get("engines")
            rep["ocr_text"] = ocr_combo.text(r)
            if ocr_combo.rapid_available() and "PaddleOCR PP-OCRv5 latino" not in (r.get("engines") or []):
                import tempfile
                tmp = os.path.join(tempfile.mkdtemp(), "p.png")
                cv2.imwrite(tmp, img)
                try:
                    rep["paddle_words"] = [w["t"] for w in ocr_combo._rapid_words(tmp)]
                except Exception as e:  # noqa: BLE001
                    import traceback
                    rep["paddle_error"] = traceback.format_exc()[-1500:]
        except Exception as e:  # noqa: BLE001
            rep["ocr_error"] = repr(e)
    if "--figures" in sys.argv:  # detección de imágenes en una página de prueba y modelos de rostros
        try:
            import numpy as np
            import cv2
            from scanstudio import faces, figures
            page = np.full((1400, 1000, 3), 238, np.uint8)
            for y in range(100, 1300, 30):
                if not 380 < y < 820:
                    cv2.putText(page, "nnnn nnnnnnn nnn nnnnnnnnn nnnnn nnnnnn", (90, y), cv2.FONT_HERSHEY_SIMPLEX,
                                0.6, (30, 30, 30), 2)
            rng = np.random.default_rng(1)
            pic = cv2.GaussianBlur(rng.integers(0, 255, (400, 620, 3)).astype(np.uint8), (0, 0), 6)
            for _ in range(20):
                cv2.circle(pic, tuple(int(v) for v in rng.integers(0, 600, 2)), int(rng.integers(10, 60)),
                           tuple(int(v) for v in rng.integers(0, 255, 3)), -1)
            page[400:800, 190:810] = pic
            rep["figures_model"] = figures.available()
            rep["figures_found"] = [[round(v, 2) for v in f["box"]] for f in figures.detect(page)]
            rep["faces_models"] = faces.available()
            if faces.available():
                faces._nets()
                rep["faces_loaded"] = True
        except Exception as e:  # noqa: BLE001
            import traceback
            rep["figures_error"] = traceback.format_exc()[-1500:]
    out = json.dumps(rep, ensure_ascii=False, indent=1) + "\n"
    if sys.stdout is not None:
        sys.stdout.write(out)
    else:
        os.write(1, out.encode("utf-8"))
    sys.exit(0)

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from scanstudio import APP_NAME  # noqa: E402
from scanstudio.gui.main_window import MainWindow  # noqa: E402


def main():
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    try:  # icono propio en la barra de tareas de Windows
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ScanStudio.V39")
    except Exception:
        pass
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    ico = os.path.join(base, "assets", "scanstudio.ico")
    if os.path.exists(ico):
        from PySide6.QtGui import QIcon
        app.setWindowIcon(QIcon(ico))
    from scanstudio.gui import dialogs  # «No volver a mostrar» en todos los avisos
    from PySide6.QtCore import QSettings
    dialogs.install(QSettings("ScanStudio", os.environ.get("SCANSTUDIO_SETTINGS", "ScanStudioV39")))
    w = MainWindow()  # aplica el tema (claro/oscuro/automático) al construirse
    w.show()
    if os.environ.get("SCANSTUDIO_SMOKE"):
        from PySide6.QtCore import QTimer
        QTimer.singleShot(int(os.environ["SCANSTUDIO_SMOKE"]), app.quit)
    code = app.exec()
    # temporales de lo ya guardado: con la ventana cerrada ya no están abiertos y se pueden borrar
    del w
    try:
        import gc
        gc.collect()
        from scanstudio import tempclean
        tempclean.tick()
    except Exception:  # noqa: BLE001
        pass
    sys.exit(code)


if __name__ == "__main__":
    main()
