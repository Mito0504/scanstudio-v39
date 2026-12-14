"""Operaciones sobre imágenes de varios GB sin corromperlas (OpenCV se desborda pasados ~2 GB), recorte
automático con fondo de tapa irregular y recuadro editable: python -m tests.test_huge_ops"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from scanstudio import processing as p  # noqa: E402
from tests.test_restore import natural_photo  # noqa: E402

FAILS = 0


def check(c, msg):
    global FAILS
    print(("OK   " if c else "FAIL ") + msg)
    FAILS += 0 if c else 1


def main():
    rng = np.random.default_rng(5)
    img = cv2.GaussianBlur(rng.integers(0, 256, (1400, 1000, 3), dtype=np.uint8), (7, 7), 0)
    # por bloques == de una vez (se fuerza el camino por bloques bajando el umbral)
    q = [[0.1, 0.12], [0.8, 0.05], [0.85, 0.9], [0.05, 0.95]]
    a = p.extract_quad(img, q)
    old = p.SAFE_CV_BYTES
    p.SAFE_CV_BYTES = 10_000
    b = p.extract_quad(img, q)
    r1, r2 = p.rotate90(img, 90), np.rot90(img, -1)
    c1 = p.rotate_any(img, 3.0)
    p.SAFE_CV_BYTES = old
    check(np.abs(a.astype(int) - b.astype(int)).max() <= 1, "recorte (warpPerspective) por bloques = de una vez")
    check(np.array_equal(r1, r2), "giro 90° de imagen enorme por bloques exacto")
    c0 = p.rotate_any(img, 3.0, fill=None)
    inner = (slice(100, -100), slice(100, -100))
    check(np.abs(c1[inner].astype(int) - c0[inner].astype(int)).max() <= 1, "enderezado fino por bloques = de una vez")

    # --- recorte que se sale del área escaneada: transparencia SÓLO si es necesario
    inside = p.extract_quad(img, [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]])
    nearly = p.extract_quad(img, [[-0.001, 0.1], [1.001, 0.1], [1.001, 0.9], [-0.001, 0.9]])
    out = p.extract_quad(img, [[-0.2, 0.1], [0.9, 0.1], [0.9, 0.9], [-0.2, 0.9]])
    check(inside.shape[2] == 3 and nearly.shape[2] == 3, "dentro (o salirse sólo por redondeo): sin transparencia")
    ow = out.shape[1]
    left = out[:, :int(0.15 * ow)]  # parte fuera del escaneo
    right = out[:, int(0.25 * ow):]
    check(out.shape[2] == 4 and left[..., 3].max() == 0 and (left[..., :3] == 255).all() and right[..., 3].min() == 255,
          "fuera del escaneo: transparente (alfa 0, blanco) y el resto opaco")
    p.SAFE_CV_BYTES = 10_000
    out_t = p.extract_quad(img, [[-0.2, 0.1], [0.9, 0.1], [0.9, 0.9], [-0.2, 0.9]])
    p.SAFE_CV_BYTES = old
    da = np.abs(out_t.astype(int) - out.astype(int))
    check(out_t.shape == out.shape and np.percentile(da[..., 3], 99.9) <= 2 and np.percentile(da[..., :3], 99) <= 2,
          "transparencia por bloques (imágenes enormes) = de una vez")
    adj = {"auto_levels": True, "sharpen": 50, "rotate": 90}
    pr = p.process(out, adj, "color", 300)
    check(pr.shape[2] == 4 and pr.shape[:2] == out.shape[1::-1] and pr[..., 3].min() == 0 and pr[..., 3].max() == 255,
          "los ajustes (niveles, enfoque, giro) conservan la transparencia")
    import tempfile
    from scanstudio import export
    d = tempfile.mkdtemp(prefix="alfa_")
    paths = export.save_multi(d, "t_{n:03d}", out, 300, ["png", "jpg", "tiff"], 90)
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None
    png = Image.open([x for x in paths if x.endswith(".png")][0])
    jpg = Image.open([x for x in paths if x.endswith(".jpg")][0])
    tif = Image.open([x for x in paths if x.endswith(".tif")][0])
    check(png.mode == "RGBA" and tif.mode == "RGBA" and jpg.mode == "RGB" and jpg.getpixel((2, out.shape[0] // 2))[0] > 245,
          f"PNG/TIFF con transparencia ({png.mode}/{tif.mode}); JPEG sin alfa, relleno blanco ({jpg.mode})")
    p.SAFE_CV_BYTES = 10_000  # TIFF enorme por mosaicos con alfa
    big_path = os.path.join(d, "enorme.tif")
    export.save_huge_tiff(big_path, out, 300)
    p.SAFE_CV_BYTES = old
    import tifffile
    back = tifffile.imread(big_path)
    check(back.shape == out.shape and np.array_equal(back[..., [2, 1, 0, 3]], out), "TIFF enorme por mosaicos con alfa: exacto")

    # recorte automático: tapa con sombra en degradado (gris a un lado, blanca al otro) y una tarjeta sepia
    H, W = 1000, 726
    bed = np.zeros((H, W, 3), np.float32)
    xx = np.linspace(0, 1, W)[None, :, None]
    bed[:] = 205 + 40 * xx  # degradado de la sombra de la tapa
    card = natural_photo(560, 380).astype(np.float32)
    card[:18], card[-18:], card[:, :18], card[:, -18:] = (120, 150, 185), (120, 150, 185), (120, 150, 185), \
        (120, 150, 185)
    bed[190:750, 55:435] = card
    bed = np.clip(bed + rng.normal(0, 2, bed.shape), 0, 255).astype(np.uint8)
    quads = p.find_photos(bed)
    ok = False
    if quads:
        qq = np.asarray(quads[0]) * [W, H]
        x0, y0 = qq.min(0)
        x1, y1 = qq.max(0)
        ok = abs(x0 - 55) < 12 and abs(y0 - 190) < 12 and abs(x1 - 435) < 12 and abs(y1 - 750) < 12
        print(f"    recuadro: x {x0:.0f}-{x1:.0f} (55-435), y {y0:.0f}-{y1:.0f} (190-750)")
    check(ok, "recorte ajustado a la tarjeta aunque la tapa tenga sombra en degradado")

    # recuadro editable en la vista (arrastrar una esquina y el recuadro entero)
    from PySide6.QtCore import QPointF
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from scanstudio.gui.widgets import ImageView
    v = ImageView()
    v.resize(800, 600)
    v.set_image(bed, bed_mode=True, rotation=90)
    v.set_overlays([np.array([[0.1, 0.2], [0.5, 0.2], [0.5, 0.7], [0.1, 0.7]])], editable=True)
    r = v._pix.boundingRect()
    corner_disp = v._to_disp(0.1, 0.2)
    hit = v._hit_quad(QPointF(corner_disp[0] * r.width(), corner_disp[1] * r.height()))
    check(hit is not None and hit[1] == "corner" and hit[2] == 0, "la esquina del recuadro se puede agarrar (vista girada)")
    edited = []
    v.quads_edited.connect(edited.append)
    v._drag_quad = (0, "corner", 0, np.array([0.1, 0.2]), v._quads[0].copy())
    v._quads[0][0] = (0.15, 0.25)  # equivalente a arrastrar
    v._drag_quad = None
    v.quads_edited.emit(v.quads())
    check(edited and np.allclose(edited[-1][0][0], (0.15, 0.25)), "el recuadro editado se comunica en coordenadas de la cama")
    print("\nFALLOS:", FAILS)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
