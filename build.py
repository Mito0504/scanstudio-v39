"""Genera el icono y compila ScanStudio V39 como aplicación de Windows (.exe).

    python build.py

Resultado: dist\\ScanStudio V39\\ScanStudio V39.exe  (+ un .zip listo para copiar a otro equipo)
"""
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(ROOT, "assets")
ICO = os.path.join(ASSETS, "scanstudio.ico")
NAME = "ScanStudio V39"

ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256">
  <defs><linearGradient id="g" x1="0" y1="0" x2="0" y2="1">
    <stop offset="0" stop-color="#3AA0FF"/><stop offset="1" stop-color="#0063D9"/></linearGradient></defs>
  <rect x="12" y="12" width="232" height="232" rx="54" fill="url(#g)"/>
  <g fill="none" stroke="#FFFFFF" stroke-width="12" stroke-linecap="round" stroke-linejoin="round">
    <rect x="52" y="126" width="152" height="70" rx="16"/>
    <path d="M70 126l18-56h80l18 56"/>
    <path d="M78 162h60"/>
  </g>
  <circle cx="180" cy="162" r="8" fill="#7CFFB2"/>
</svg>"""


def make_icon():
    from PIL import Image
    from PySide6.QtCore import QByteArray, Qt
    from PySide6.QtGui import QGuiApplication, QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer
    _app = QGuiApplication.instance() or QGuiApplication(sys.argv)  # noqa: F841
    os.makedirs(ASSETS, exist_ok=True)
    r = QSvgRenderer(QByteArray(ICON_SVG.encode()))
    img = QImage(256, 256, QImage.Format_RGBA8888)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    r.render(p)
    p.end()
    png = os.path.join(ASSETS, "scanstudio.png")
    img.save(png)
    Image.open(png).save(ICO, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print("Icono:", ICO)


def build():
    sep = ";"
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed", "--onedir",
           "--name", NAME, "--icon", ICO,
           "--add-data", f"{ASSETS}{sep}assets",
           "--add-data", f"{os.path.join(ROOT, 'scanstudio', 'models')}{sep}scanstudio/models",
           "--hidden-import", "twain", "--hidden-import", "win32timezone",
           "--hidden-import", "scanstudio.epson_worker", "--hidden-import", "scanstudio.epson_color",
           "--hidden-import", "win32com.client", "--hidden-import", "win32com.shell",
           "--hidden-import", "scanstudio.gui.home", "--hidden-import", "scanstudio.gui.save_dialog", "--hidden-import", "scanstudio.importer", "--hidden-import", "scanstudio.processed",
           "--hidden-import", "scanstudio.tempclean", "--hidden-import", "scanstudio.gui.dialogs",
           # JPEG XL (imagecodecs carga sus códecs de forma diferida)
           "--collect-all", "imagecodecs",
           "--collect-all", "pypdfium2", "--collect-all", "pypdfium2_raw",  # importar PDF (incluye pdfium.dll)
           "--collect-submodules", "twain",
           # comprimir PDF conservando el texto buscable (recomprime sólo las imágenes incrustadas)
           "--collect-all", "pikepdf",
           "--hidden-import", "scanstudio.compress", "--hidden-import", "scanstudio.gui.compress_dialog",
           "--hidden-import", "scanstudio.series_store", "--hidden-import", "scanstudio.ocr_combo",
           "--hidden-import", "scanstudio.spell", "--hidden-import", "scanstudio.gui.ocr_dialog",
           # PaddleOCR PP-OCRv5 (RapidOCR + ONNX Runtime), con sus modelos
           "--collect-all", "rapidocr", "--collect-all", "onnxruntime", "--collect-submodules", "omegaconf",
           "--hidden-import", "pyclipper", "--hidden-import", "shapely", "--hidden-import", "colorlog",
           # imágenes dentro de las páginas (PP-DocLayoutV3 con RapidLayout), biblioteca, galería y rostros
           "--collect-all", "rapid_layout",
           "--collect-all", "py7zr",  # exportar en 7z
           "--hidden-import", "scanstudio.figures", "--hidden-import", "scanstudio.catalog",
           "--hidden-import", "scanstudio.faces", "--hidden-import", "scanstudio.gui.library_window",
           "--hidden-import", "scanstudio.gui.figures_dialog", "--hidden-import", "scanstudio.gui.book_dialog",
           # módulos grandes que la app no usa
           "--exclude-module", "tkinter", "--exclude-module", "matplotlib",
           "--exclude-module", "ocrmypdf",
           "--exclude-module", "PySide6.QtWebEngineCore", "--exclude-module", "PySide6.QtWebEngineWidgets",
           "--exclude-module", "PySide6.Qt3DCore", "--exclude-module", "PySide6.QtQuick",
           "--exclude-module", "PySide6.QtQml", "--exclude-module", "PySide6.QtMultimedia",
           "--exclude-module", "PySide6.QtCharts", "--exclude-module", "PySide6.QtDataVisualization",
           "--exclude-module", "PySide6.QtPdf", "--exclude-module", "PySide6.QtNetwork",
           os.path.join(ROOT, "main.py")]
    subprocess.check_call(cmd, cwd=ROOT)
    out = os.path.join(ROOT, "dist", NAME)
    # (de RapidOCR sólo se usan los modelos PP-OCRv5: detección, orientación y reconocimiento latino)
    models = os.path.join(out, "_internal", "rapidocr", "models")
    keep = {"ch_PP-OCRv5_det_mobile.onnx", "ch_ppocr_mobile_v2.0_cls_mobile.onnx", "latin_PP-OCRv5_rec_mobile.onnx"}
    if os.path.isdir(models):
        for f in os.listdir(models):
            if f.endswith(".onnx") and f not in keep:
                os.remove(os.path.join(models, f))
    # (de RapidLayout sólo se usa PP-DocLayoutV3)
    layout = os.path.join(out, "_internal", "rapid_layout", "models")
    if os.path.isdir(layout):
        for f in os.listdir(layout):
            if f.endswith(".onnx") and f != "pp_doc_layoutv3.onnx":
                os.remove(os.path.join(layout, f))
    for f in ("README.md",):
        shutil.copy(os.path.join(ROOT, f), out)
    z = shutil.make_archive(os.path.join(ROOT, "dist", NAME.replace(" ", "_") + "_Windows"), "zip",
                            os.path.join(ROOT, "dist"), NAME)
    print("Aplicación:", os.path.join(out, NAME + ".exe"))
    print("Paquete:", z)


if __name__ == "__main__":
    make_icon()
    build()
