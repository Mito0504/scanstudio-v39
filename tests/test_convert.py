"""Suite de conversión de archivos: python -m tests.test_convert"""
import os
import shutil
import sys
import tempfile
import time

sys.coinit_flags = 2
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2  # noqa: E402
import numpy as np  # noqa: E402
import tifffile  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

import tests  # noqa: E402,F401
from scanstudio import convert, export, importer  # noqa: E402
from tests.test_restore import natural_photo, text_page  # noqa: E402

FAILS = 0


def check(c, msg):
    global FAILS
    print(("OK   " if c else "FAIL ") + msg)
    FAILS += 0 if c else 1


def make_inputs(d):
    photo = natural_photo()  # BGR uint8
    export.save_image(os.path.join(d, "foto.jpg"), photo, 300, "jpg", 92)
    p16 = (photo.astype(np.uint16) * 257)
    export.save_image(os.path.join(d, "foto16.png"), p16, 600, "png")
    with tifffile.TiffWriter(os.path.join(d, "multi.tif")) as tw:
        for k in range(3):
            tw.write(cv2.cvtColor(np.roll(photo, k * 40, 1), cv2.COLOR_BGR2RGB), photometric="rgb",
                     resolution=(300, 300), resolutionunit="INCH")
    doc = text_page(1100, 850)
    export.save_pdf(os.path.join(d, "doc.pdf"), [(doc, 300), (doc, 300)], 85)
    os.makedirs(os.path.join(d, "sub"))
    export.save_image(os.path.join(d, "sub", "otra.png"), photo, 300, "png")
    return photo


def main():
    app = QApplication(sys.argv)
    src = tempfile.mkdtemp(prefix="conv_in_")
    out = tempfile.mkdtemp(prefix="conv_out_")
    try:
        photo = make_inputs(src)
        check(convert.parse_pages("1-3,5,8-", 9) == [0, 1, 2, 4, 7, 8] and convert.parse_pages("", 2) == [0, 1],
              "rangos de páginas")

        # imágenes sueltas: una por página (los documentos de varias páginas se separan)
        r = convert.convert([src], convert.Options(fmt="png", out_dir=os.path.join(out, "png")))
        names = sorted(os.path.basename(p) for p in r["out"])
        check(r["pages"] == 8 and len(r["out"]) == 8 and "multi_p002.png" in names and "doc_p001.png" in names
              and "otra.png" in names, f"8 páginas → 8 PNG (carpeta con subcarpetas): {names}")
        r2 = convert.convert([os.path.join(src, "foto.jpg")], convert.Options(fmt="png", out_dir=os.path.join(out, "png")))
        check(os.path.basename(r2["out"][0]) == "foto (2).png", "nunca sobrescribe: «foto (2).png»")

        # tamaño / resolución / color / profundidad
        r = convert.convert([os.path.join(src, "foto16.png")],
                            convert.Options(fmt="tiff", out_dir=os.path.join(out, "t"), to8=True))
        img, _ = importer.read_page(r["out"][0])
        check(img.dtype == np.uint8 and img.shape == photo.shape, f"16 → 8 bits: {img.shape} {img.dtype}")
        r = convert.convert([os.path.join(src, "multi.tif")],
                            convert.Options(fmt="tiff", out_dir=os.path.join(out, "t2"), dpi=150, pages="1"))
        img, dpi = importer.read_page(r["out"][0])
        check(abs(img.shape[1] - photo.shape[1] / 2) <= 1 and dpi == 150,
              f"300 → 150 ppp: {img.shape} {dpi} ppp")
        r = convert.convert([os.path.join(src, "foto.jpg")],
                            convert.Options(fmt="jpg", out_dir=os.path.join(out, "j"), max_side=200, color="gray"))
        img, _ = importer.read_page(r["out"][0])
        check(max(img.shape[:2]) == 200 and (img.ndim == 2 or np.allclose(img[..., 0], img[..., 2], atol=3)),
              f"lado mayor 200 px, escala de grises: {img.shape}")
        r = convert.convert([os.path.join(src, "doc.pdf")],
                            convert.Options(fmt="tiff", out_dir=os.path.join(out, "bw"), color="bw", pages="2"))
        img, _ = importer.read_page(r["out"][0])
        check(len(r["out"]) == 1 and r["out"][0].endswith("doc_p002.tif") and set(np.unique(img)) <= {0, 255},
              "PDF página 2 → TIFF blanco y negro")

        # unir en un PDF / TIFF multipágina / un PDF por archivo
        r = convert.convert([os.path.join(src, "foto.jpg"), os.path.join(src, "multi.tif")],
                            convert.Options(fmt="pdf_one", out_dir=os.path.join(out, "u"), one_name="Álbum"))
        check(len(r["out"]) == 1 and importer.page_count(r["out"][0]) == 4 and r["out"][0].endswith("Álbum.pdf"),
              "4 páginas unidas en «Álbum.pdf»")
        r = convert.convert([os.path.join(src, "doc.pdf"), os.path.join(src, "foto.jpg")],
                            convert.Options(fmt="tiff_multi", out_dir=os.path.join(out, "m")))
        counts = sorted(importer.page_count(p) for p in r["out"])
        check(counts == [1, 2], f"TIFF multipágina por archivo: {counts}")
        r = convert.convert([os.path.join(src, "multi.tif")], convert.Options(fmt="pdf", out_dir=os.path.join(out, "p"),
                                                                            quality=60))
        check(len(r["out"]) == 1 and importer.page_count(r["out"][0]) == 3, "TIFF de 3 páginas → 1 PDF de 3 páginas")

        # ventana
        from scanstudio.gui.convert_dialog import ConvertDialog
        QMessageBox.exec = lambda self: 0
        dlg = ConvertDialog()
        dlg.add_paths([src, src])
        check(dlg.files.count() == 1, "la ventana no repite elementos")
        dlg.fmt_cb.setCurrentIndex(dlg.fmt_cb.findData("webp"))
        dlg.size_cb.setCurrentIndex(dlg.size_cb.findData("pct"))
        dlg.size_val.setValue(25)
        dlg.out_dir.setText(os.path.join(out, "dlg"))
        o = dlg.options()
        check(o.fmt == "webp" and abs(o.scale - 0.25) < 1e-9, "opciones de la ventana")
        dlg.start()
        t0 = time.time()
        while dlg._busy and time.time() - t0 < 120:
            app.processEvents()
            time.sleep(0.02)
        check(dlg.result and len(dlg.result["out"]) == 8, f"conversión desde la ventana: {dlg.result and len(dlg.result['out'])}")
    finally:
        shutil.rmtree(src, ignore_errors=True)
        shutil.rmtree(out, ignore_errors=True)
    print("\nFALLOS:", FAILS)
    return FAILS


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
