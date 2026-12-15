"""Imágenes dentro de las páginas de un libro: se detectan (PP-DocLayout), se extraen con UN escaneo sólo de su
zona (con la calidad elegida) y se guardan como master (PDF + JPEG XL) y producción (PNG), en la Galería, con los
datos del libro; si se corrigen los datos del libro, se actualizan en sus imágenes.
python -m tests.test_figures"""
import glob
import os
import sys
import tempfile

sys.coinit_flags = 2
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["SCANSTUDIO_SETTINGS"] = "ScanStudioV39_pruebas_figuras"

import tests  # noqa: E402,F401
import cv2  # noqa: E402
import numpy as np  # noqa: E402
from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog  # noqa: E402

from scanstudio import catalog as C  # noqa: E402
from scanstudio import figures as F  # noqa: E402
from scanstudio import v39  # noqa: E402
from scanstudio.gui import figures_dialog  # noqa: E402
from scanstudio.gui import main_window as mw  # noqa: E402
from tests.test_book_series import check, wait, window  # noqa: E402
import tests.test_book_series as tbs  # noqa: E402


def photo(h, w, seed=0, color=True):
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    img = np.zeros((h, w, 3), np.float32)
    for c in range(3):
        img[..., c] = 120 + 80 * np.sin(xx / (40 + 15 * c) + seed) * np.cos(yy / (55 + 9 * c))
    for _ in range(25):
        cx, cy, r = rng.integers(0, w), rng.integers(0, h), rng.integers(10, 60)
        cv2.circle(img, (int(cx), int(cy)), int(r), tuple(float(v) for v in rng.integers(20, 235, 3)), -1)
    img = np.clip(cv2.GaussianBlur(img, (0, 0), 3) + rng.normal(0, 8, img.shape), 0, 255).astype(np.uint8)
    if not color:
        g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        dots = np.indices((h, w)).sum(0) % 6 < 3  # trama de impresión
        g = np.where(dots, np.clip(g.astype(int) - 25, 0, 255), np.clip(g.astype(int) + 25, 0, 255)).astype(np.uint8)
        img = cv2.cvtColor(g, cv2.COLOR_GRAY2BGR)
    return img


def book_page(seed=0, figs=(("gray", 0.3),), h=1400, w=1000):
    """Página: renglones de texto, imágenes centradas con su pie («Fig. n. …») y más texto."""
    rng = np.random.default_rng(seed)
    page = np.full((h, w, 3), 238, np.uint8)
    boxes = []

    def lines(y, n):
        for _ in range(n):
            x = int(w * 0.09)
            while x < w - int(w * 0.14):
                ww = int(rng.integers(25, 95) * w / 1000)
                cv2.putText(page, "n" * max(1, ww // 14), (x, y), cv2.FONT_HERSHEY_SIMPLEX, 0.6 * w / 1000,
                            (30, 30, 30), max(1, round(2 * w / 1000)))
                x += ww + int(16 * w / 1000)
            y += int(30 * h / 1400)
        return y
    y = lines(int(h * 0.07), 6)
    for kind, frac in figs:
        fh, fw = int(h * frac), int(w * 0.62)
        x0 = (w - fw) // 2
        y += int(h * 0.018)
        page[y:y + fh, x0:x0 + fw] = photo(fh, fw, seed + y, color=(kind == "color"))
        boxes.append((x0 / w, y / h, (x0 + fw) / w, (y + fh) / h))
        y += fh + int(h * 0.025)
        cv2.putText(page, f"Fig. {len(boxes)}. Vista de la plaza", (x0 + int(w * 0.04), y),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6 * w / 1000, (30, 30, 30), max(1, round(2 * w / 1000)))
        y += int(h * 0.032)
    lines(y, max(0, (h - int(h * 0.07) - y) // int(30 * h / 1400)))
    return page, boxes


def iou(a, b):
    return F._iou(a, b)


class FakeBackend:
    """Escáner falso: la cama es una imagen a 600 ppp; acquire devuelve la zona pedida a la resolución pedida."""
    name = "falso"
    is_simulator = True
    last_warning = ""

    def __init__(self, bed, bed_dpi):
        self.bed, self.bed_dpi, self.calls = bed, bed_dpi, []

    def acquire(self, req, progress=None):
        self.calls.append(req)
        x, y, w, h = req.area_mm
        k = self.bed_dpi / 25.4
        crop = self.bed[int(y * k):int((y + h) * k), int(x * k):int((x + w) * k)]
        f = req.dpi / self.bed_dpi
        return cv2.resize(crop, None, fx=f, fy=f, interpolation=cv2.INTER_AREA if f < 1 else cv2.INTER_CUBIC)


def main():
    QSettings("ScanStudio", os.environ["SCANSTUDIO_SETTINGS"]).clear()
    app = QApplication(sys.argv)

    # ---------------------------------------------------------------- geometría (sin modelo)
    quad = [[0.1, 0.2], [0.7, 0.2], [0.7, 0.9], [0.1, 0.9]]
    ok = True
    from scanstudio import processing
    src = np.zeros((400, 600), np.uint8)
    crop = processing.extract_quad(src, quad, inset_px=0)
    for rot in (0, 90, 180, 270):
        c = np.zeros(crop.shape, np.uint8)
        c[30, 50] = 255
        r = processing.rotate90(c, rot)
        yy, xx = np.argwhere(r == 255)[0]
        sx, sy = F.page_point_to_src({"rot": rot, "quad": quad}, (xx + .5) / r.shape[1], (yy + .5) / r.shape[0])
        want = (0.1 + 50.5 / crop.shape[1] * 0.6, 0.2 + 30.5 / crop.shape[0] * 0.7)
        ok &= abs(sx - want[0]) < 1e-3 and abs(sy - want[1]) < 1e-3
    check(ok, "de la página (girada 0/90/180/270°) al escaneo original: punto exacto")
    rect = F.page_box_to_bed({"rot": 0, "quad": quad, "area_mm": (10, 20, 200, 100)}, (0, 0, 1, 1), margin_mm=0)
    check(np.allclose(rect, (30, 40, 120, 70)), f"caja de la página → milímetros de la cama ({rect})")

    if not F.available():
        print("AVISO: sin el modelo de maquetación (PP-DocLayoutV3) no se prueba la detección")
        print("\nFALLOS:", tbs.FAILS)
        return tbs.FAILS

    # ---------------------------------------------------------------- detección
    for name, figs in (("gris con trama", (("gray", 0.3),)), ("color", (("color", 0.25),)),
                       ("dos imágenes", (("gray", 0.2), ("color", 0.2)))):
        page, truth = book_page(len(name), figs)
        found = F.detect(page)
        good = len(found) == len(truth) and all(iou(f["box"], t) > 0.9 for f, t in zip(found, truth))
        check(good, f"página con {name}: {len(found)} imagen(es) encontradas en su sitio")
        check(all(f["caption_box"] for f in found), f"  …y el pie de cada imagen ({name})")
    page, truth = book_page(7, (("gray", 0.3),))
    cap = F.caption_text(page, F.detect(page)[0]["caption_box"])
    check("Fig" in cap and "plaza" in cap.lower(), f"se lee el pie de la imagen: «{cap}»")
    text_only = np.full((1400, 1000, 3), 238, np.uint8)
    for y in range(100, 1300, 30):
        cv2.putText(text_only, "nnnn nnnnnnn nnn nnnnnnnnn nnnnn nnnnnn nnn nnnnnnn", (90, y),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (30, 30, 30), 2)
    check(F.detect(text_only) == [], "página sólo con texto: ninguna imagen")

    # ---------------------------------------------------------------- extracción: UN escaneo de la zona
    # cama a 600 ppp con una página de libro (2 imágenes) puesta de lado, como en el escáner
    bed_dpi = 600
    pg, truth = book_page(11, (("gray", 0.22), ("color", 0.22)), h=4800, w=3400)  # ~ 144 × 203 mm a 600 ppp
    bed_w, bed_h = v39.mm_to_px(216, bed_dpi), v39.mm_to_px(297, bed_dpi)
    bed = np.full((bed_h, bed_w, 3), 244, np.uint8)
    ox, oy = 300, 600
    bed[oy:oy + pg.shape[0], ox:ox + pg.shape[1]] = pg
    # el escaneo normal (a 150 ppp) de toda la cama; la página es un recorte con su origen
    low = 150
    scan_img = cv2.resize(bed, None, fx=low / bed_dpi, fy=low / bed_dpi, interpolation=cv2.INTER_AREA)
    H, W = scan_img.shape[:2]
    q = [[ox / bed_w, oy / bed_h], [(ox + pg.shape[1]) / bed_w, oy / bed_h],
         [(ox + pg.shape[1]) / bed_w, (oy + pg.shape[0]) / bed_h], [ox / bed_w, (oy + pg.shape[0]) / bed_h]]
    page_low = processing.extract_quad(scan_img, q, inset_px=0)
    origin = {"src": None, "quad": q, "rot": 0, "skew": 0.0, "area_mm": (0.0, 0.0, 216.0, 297.0)}
    found = F.detect(page_low)
    check(len(found) == 2, f"en la página escaneada a {low} ppp se encuentran las 2 imágenes")
    be = FakeBackend(bed, bed_dpi)
    items = [{"rect": F.page_box_to_bed(origin, f["box"], bed_mm=(216, 297)), "rot": 0, "skew": 0.0, "n": k}
             for k, f in enumerate(found, 1)]
    out = F.extract_job(be, items, 600, "color")
    check(len(be.calls) == 1, f"un solo escaneo para las dos imágenes ({len(be.calls)})")
    area = be.calls[0].area_mm
    check(area[2] * area[3] < 216 * 297 * 0.5, f"…y sólo de su zona ({area[2]:.0f} × {area[3]:.0f} mm, no toda "
                                                 "la cama)")
    check(be.calls[0].dpi == 600, "…con la calidad elegida (600 ppp)")
    for (img, it), t in zip(out, truth):
        want_w = (t[2] - t[0]) * pg.shape[1]
        want_h = (t[3] - t[1]) * pg.shape[0]
        check(abs(img.shape[1] - want_w) < want_w * 0.03 and abs(img.shape[0] - want_h) < want_h * 0.03,
              f"imagen {it['n']}: recortada justo al borde ({img.shape[1]} × {img.shape[0]} px; esperado "
              f"{want_w:.0f} × {want_h:.0f})")

    # ---------------------------------------------------------------- en la ventana: guardado y galería
    out_dir = tempfile.mkdtemp(prefix="figuras_")
    w = window(app, out_dir)
    w.book_info = {"title": "Álbum de Costa Rica", "author": "Paul Biolley", "publisher": "Tip. Nacional",
                   "date": "1889"}
    p = mw.Page(page_low, low, "color", v39.default_adjustments(), meta={"title": "Álbum de Costa Rica"})
    p.origin = origin
    w._add_page(p)
    scan = {"area": (0.0, 0.0, 216.0, 297.0), "backend": FakeBackend(bed, bed_dpi), "mode": "book",
            "color": "color", "bed": (216.0, 297.0)}
    w._last_scan = scan
    seen = {}

    def fake_exec(self):
        seen["n"] = len(self.checks)
        seen["rescan"] = self.dpi_cb.isEnabled()
        self.dpi_cb.setCurrentIndex(self.dpi_cb.findData(600))
        return QDialog.Accepted
    figures_dialog.FiguresDialog.exec = fake_exec
    res = mw.detect_figures_job([p.raw])
    w._figures_found([p], res, scan)
    wait(app, lambda: not w._busy_flag and not w.tasks.busy and not w.saves_pending, 300)
    check(seen.get("n") == 2 and seen.get("rescan"), "se ofrecen las 2 imágenes, volviendo a escanear su zona")
    check(len(scan["backend"].calls) == 1 and scan["backend"].calls[0].dpi == 600,
          "un único escaneo, a la calidad elegida")
    folder = os.path.join(C.root(), "Libros", "Álbum de Costa Rica - Paul Biolley")
    files = sorted(os.path.basename(f) for f in glob.glob(os.path.join(folder, "**", "*.*"), recursive=True))
    print("   ", files)
    check(sum(f.endswith("_master.pdf") for f in files) == 2 and
          sum(f.endswith(("_master.jxl", "_master.tif")) for f in files) == 2 and
          sum(f.endswith("_produccion.png") for f in files) == 2,
          "cada imagen: master PDF + JPEG XL y PNG de producción, en Galería\\Libros\\<Título - Autor>")
    rows = C.search_images("Biolley")
    check(len(rows) == 2, f"las 2 imágenes están en la galería y se encuentran por el autor del libro ({len(rows)})")
    if rows:
        m = rows[0]["meta"]
        check("Álbum de Costa Rica" in m.get("source", "") and "pág. 1" in m.get("source", ""),
              f"«Imagen sacada de»: {m.get('source')}")
        check("Fig" in m.get("title", "") or "Fig" in m.get("description", ""), f"título del pie: {m.get('title')}")
        from PIL import Image
        png = [f for f in rows[0]["files"] if f.endswith("_produccion.png")][0]
        xmp = Image.open(png).info.get("XML:com.adobe.xmp") or ""
        check("Álbum de Costa Rica" in xmp, "los datos del libro van dentro del archivo")
        check(C.folder_chain(rows[0]["folder"]) == ["Libros", "Álbum de Costa Rica - Paul Biolley"],
              "carpeta de la galería = carpeta del disco")
    # el libro, al terminarlo, queda unido a sus imágenes; si se corrigen sus datos, se actualizan en ellas
    pdf = os.path.join(out_dir, "libro.pdf")
    from scanstudio import export
    export.save_pdf(pdf, [export.page_bytes(page_low, low, 85)], 85)
    bid = C.add_book(pdf, w.book_info, "14,4 × 20,3 cm", 1)
    check(C.book(bid)["images"] == 2, "el libro de la Biblioteca tiene sus 2 imágenes («Ver imágenes»)")
    errs = C.update_book(bid, dict(w.book_info, title="Álbum de Costa Rica (1889)"))
    r = C.search_images("Biolley")[0]
    check(not errs and "Álbum de Costa Rica (1889)" in r["meta"]["source"],
          f"datos del libro corregidos → actualizados en sus imágenes ({r['meta']['source']})")
    from PIL import Image
    png = [f for f in r["files"] if f.endswith("_produccion.png")][0]
    check("(1889)" in (Image.open(png).info.get("XML:com.adobe.xmp") or ""), "…y dentro de sus archivos")
    w.close()
    C.close()
    print("\nFALLOS:", tbs.FAILS)
    return tbs.FAILS


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
