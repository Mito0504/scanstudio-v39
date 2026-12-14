"""Compresor con peso máximo. python -m tests.test_compress"""
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tests  # noqa: E402,F401

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from scanstudio import compress, export  # noqa: E402

FAILS = 0


def check(c, msg):
    global FAILS
    print(("OK   " if c else "FAIL ") + msg)
    FAILS += 0 if c else 1


def photo(h=2400, w=1800, seed=0):
    """Imagen con detalle fino y ruido (difícil de comprimir, como un escaneo real)."""
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    img = np.stack([128 + 90 * np.sin(xx / 37 + k) * np.cos(yy / 53 - k) for k in range(3)], -1)
    img = np.clip(img + rng.normal(0, 14, img.shape), 0, 255).astype(np.uint8)
    for y in range(150, h - 150, 48):
        cv2.putText(img, "Texto de prueba 0123456789", (120, y), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (20, 20, 20), 2)
    return img


def text_pdf(path, img):
    """PDF con una imagen y texto real (vectorial) encima, como un PDF con OCR."""
    import pikepdf
    export.save_pdf(path, [(img, 300)], 95)
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        page = pdf.pages[0]
        font = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1,
                                                    BaseFont=pikepdf.Name.Helvetica))
        res = page.obj.Resources
        res.Font = pikepdf.Dictionary(F1=font)
        page.contents_add(pdf.make_stream(b"BT /F1 24 Tf 72 72 Td (Hola ScanStudio buscable) Tj ET"), prepend=False)
        pdf.save(path)


def pdf_text(path):
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(path)
    try:
        tp = doc[0].get_textpage()
        return tp.get_text_range()
    finally:
        doc.close()


def main():
    d = tempfile.mkdtemp(prefix="comprimir_")
    src, out = os.path.join(d, "entrada"), os.path.join(d, "salida")
    os.makedirs(src)
    img = photo()
    cv2.imwrite(os.path.join(src, "foto.png"), img)
    cv2.imwrite(os.path.join(src, "foto_alta.jpg"), img, [cv2.IMWRITE_JPEG_QUALITY, 98])
    text_pdf(os.path.join(src, "documento.pdf"), img)
    sizes = {f: os.path.getsize(os.path.join(src, f)) for f in os.listdir(src)}
    print("originales:", {k: compress.human(v) for k, v in sizes.items()})

    for limit in (1_500_000, 400_000, 120_000):
        o = compress.Options(max_bytes=limit, out_dir=out)
        t = time.time()
        r = compress.compress([src], o)
        dt = time.time() - t
        check(not r["failed"] and len(r["items"]) == 3, f"límite {compress.human(limit)}: 3 archivos ({dt:.1f} s)")
        for s, dst, a, b, info in r["items"]:
            real = os.path.getsize(dst)
            check(real <= limit and info["ok"] and real == b,
                  f"  {os.path.basename(s)}: {compress.human(a)} → {compress.human(real)} (q={info['q']}, "
                  f"escala {info['scale']:.2f})")
            # aprovecha el peso: no se queda muy por debajo si tuvo que comprimir
            if not info.get("copied"):
                check(real >= 0.6 * limit or info["q"] == compress.Q_MAX,
                      f"  {os.path.basename(s)}: usa el peso disponible ({real / limit:.0%})")
            if s.endswith(".pdf"):
                check("buscable" in pdf_text(dst), "  el PDF conserva su texto buscable")
            elif dst.endswith(".jpg"):
                check(cv2.imread(dst) is not None, "  la imagen se abre")

    # la resolución sólo baja cuando la calidad ya no basta
    o = compress.Options(max_bytes=1_500_000, out_dir=out)
    r = compress.compress([os.path.join(src, "foto.png")], o)
    check(r["items"][0][4]["scale"] == 1.0, "con un límite holgado se conserva la resolución completa")

    # ya pesa menos que el límite: copia idéntica, sin recomprimir
    o = compress.Options(max_bytes=50_000_000, out_dir=out)
    r = compress.compress([os.path.join(src, "foto_alta.jpg"), os.path.join(src, "documento.pdf")], o)
    check(all(i[4].get("copied") for i in r["items"]), "archivos que ya caben: se copian sin perder calidad")
    check(open(r["items"][0][1], "rb").read() == open(os.path.join(src, "foto_alta.jpg"), "rb").read(),
          "  la copia es idéntica al original")

    # todo en un solo PDF bajo el límite
    o = compress.Options(max_bytes=500_000, out_dir=out, one_pdf=True, one_name="Trámite")
    r = compress.compress([src], o)
    dst = r["items"][0][1]
    import pypdfium2 as pdfium
    n = len(pdfium.PdfDocument(dst))
    check(os.path.getsize(dst) <= 500_000 and n == 3 and os.path.basename(dst) == "Trámite.pdf",
          f"un solo PDF de {n} páginas en {compress.human(os.path.getsize(dst))} (≤ 500 KB)")

    # WebP y escala de grises
    o = compress.Options(max_bytes=200_000, out_dir=out, fmt="webp", gray=True)
    r = compress.compress([os.path.join(src, "foto.png")], o)
    dst = r["items"][0][1]
    w = cv2.imread(dst, cv2.IMREAD_UNCHANGED)
    check(dst.endswith(".webp") and os.path.getsize(dst) <= 200_000 and w is not None,
          f"WebP en grises: {compress.human(os.path.getsize(dst))}")

    # nunca sobrescribe ni toca el original
    check({f: os.path.getsize(os.path.join(src, f)) for f in os.listdir(src)} == sizes, "los originales no cambian")
    check(len([f for f in os.listdir(out) if f.startswith("foto (comprimido)")]) >= 3,
          "cada compresión crea un archivo nuevo («nombre (comprimido) (2)»…)")

    # límite imposible: se avisa (no se cuelga ni falla)
    o = compress.Options(max_bytes=10_000, out_dir=out)
    r = compress.compress([os.path.join(src, "foto.png")], o)
    info = r["items"][0][4]
    check(info["ok"] == (info["size"] <= 10_000), f"límite muy bajo: {compress.human(info['size'])}, "
          f"{'cabe' if info['ok'] else 'avisa que no cabe'}")
    try:
        compress.compress([src], compress.Options(max_bytes=5_000, out_dir=out))
        check(False, "rechaza límites menores de 10 KB")
    except ValueError:
        check(True, "rechaza límites menores de 10 KB")

    # ventana
    from PySide6.QtWidgets import QApplication, QMessageBox
    QMessageBox.exec = lambda self: 0
    app = QApplication.instance() or QApplication(sys.argv)
    from scanstudio.gui.compress_dialog import CompressDialog
    dlg = CompressDialog()
    dlg.out_dir.setText(os.path.join(d, "ventana"))
    dlg.add_paths([os.path.join(src, "foto.png"), os.path.join(src, "documento.pdf")])
    dlg._set_size(300, "KB")
    check(dlg.max_bytes() == 300_000 and dlg.files.count() == 2, "ventana: 2 archivos, máximo 300 KB")
    dlg.start()
    t = time.time()
    while dlg._busy and time.time() - t < 120:
        app.processEvents()
        time.sleep(0.02)
    res = dlg.result or {"items": []}
    check(len(res["items"]) == 2 and all(os.path.getsize(i[1]) <= 300_000 for i in res["items"]),
          "ventana: comprime en segundo plano y respeta el máximo")
    dlg.tasks.wait_all(10000)
    dlg.close()
    dlg.deleteLater()
    app.processEvents()
    print("\nFALLOS:", FAILS)
    return FAILS


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
