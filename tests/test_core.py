"""Pruebas del núcleo sin hardware: python -m tests.test_core"""
import os
import sys
import tempfile
import time

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scanstudio import export, processing, stitching, v39  # noqa: E402
from scanstudio.scanner import SIM_MASTER_DPI, ScanRequest, SimulatedScanner  # noqa: E402


def check(cond, msg):
    print(("OK   " if cond else "FAIL ") + msg)
    if not cond:
        check.failed += 1


check.failed = 0


def test_stitch(rows, cols, dpi=150, depth=8):
    sim = SimulatedScanner()
    tiles = []
    for i in range(rows * cols):
        sim.set_tile_hint(rows, cols, i)
        tiles.append(sim.scan(ScanRequest(dpi=dpi, depth=depth)))
    t0 = time.time()
    res = stitching.stitch(tiles, crop="bbox")
    dt = time.time() - t0
    out = res.image
    # comparar con la verdad de terreno (foto virtual a la misma resolución)
    gt = cv2.resize(SimulatedScanner.virtual_photo(), None, fx=dpi / SIM_MASTER_DPI, fy=dpi / SIM_MASTER_DPI,
                    interpolation=cv2.INTER_AREA)
    exp_h, exp_w = gt.shape[:2]
    h, w = out.shape[:2]
    check(abs(w - exp_w) / exp_w < 0.04 and abs(h - exp_h) / exp_h < 0.04,
          f"{rows}x{cols} {depth}b tamaño {w}x{h} ≈ esperado {exp_w}x{exp_h} ({dt:.1f}s)")
    o8 = out if out.dtype == np.uint8 else (out >> 8).astype(np.uint8)
    # registrar el resultado con la verdad y medir el error
    a = stitching.Tile(gt, np.full((gt.shape[0] // 2, gt.shape[1] // 2), 255, np.uint8), 0.5)
    b = stitching.Tile(o8, np.full((o8.shape[0] // 2, o8.shape[1] // 2), 255, np.uint8), 0.5)
    fa, fb = stitching._Feat(a, 0.5), stitching._Feat(b, 0.5)
    M, inl = stitching._match(fa, fb)
    check(M is not None, f"  resultado registrable con la foto original ({inl} coincidencias)")
    if M is not None:
        warped = cv2.warpAffine(o8, M, (gt.shape[1], gt.shape[0]), borderValue=(0, 0, 0))
        valid = cv2.warpAffine(np.full(o8.shape[:2], 255, np.uint8), M, (gt.shape[1], gt.shape[0])) > 0
        valid &= (warped.sum(axis=2) < 700)  # excluir relleno blanco
        valid = cv2.erode(valid.astype(np.uint8), np.ones((9, 9), np.uint8)) > 0
        err = np.abs(warped.astype(np.float32) - gt.astype(np.float32))[valid].mean()
        check(err < 9, f"  error medio vs original: {err:.2f} niveles (sin fantasmas)")
    for line in res.report:
        print("     ", line)
    return out


def main():
    test_stitch(1, 2)
    test_stitch(2, 2)
    out16 = test_stitch(1, 2, depth=16)
    check(out16.dtype == np.uint16, "unión conserva 16 bits")

    sim = SimulatedScanner()
    bed = sim.scan(ScanRequest(dpi=150))
    quads = processing.find_photos(bed)
    check(len(quads) == 2, f"detección de varias fotos: {len(quads)} (esperado 2)")
    for q in quads:
        crop = processing.extract_quad(bed, q)
        print("      foto recortada", crop.shape)

    for depth in (8, 16):
        img = sim.scan(ScanRequest(dpi=150, depth=depth))
        adj = v39.default_adjustments()
        adj.update(dict(auto_levels=True, restore_color=True, white_balance=True, brightness=10, contrast=10,
                        gamma=110, saturation=10, sharpen=50, denoise=20, dust=2, descreen=True, deskew=True,
                        doc_clean=True, rotate=90))
        for color in ("color", "gray", "bw"):
            t0 = time.time()
            out = processing.process(img, adj, color, 150)
            check(out is not None and out.size > 0,
                  f"proceso {depth}b {color}: {out.shape} {out.dtype} ({time.time() - t0:.2f}s)")

    # enderezado de texto
    doc = np.full((1100, 850), 255, np.uint8)
    for i in range(30):
        cv2.putText(doc, "Lorem ipsum dolor sit amet consectetur " * 1, (60, 60 + i * 33),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.8, 0, 2)
    rot = processing.rotate_any(doc, 3.0, fill=255)
    ang = processing.deskew_angle(rot)
    check(abs(ang + 3.0) < 0.4, f"enderezado de texto detecta {ang:.2f}° (esperado -3)")

    d = tempfile.mkdtemp()
    for fmt in ("tiff", "png", "jpg", "pdf"):
        p = os.path.join(d, "t" + export.FORMATS[fmt])
        export.save_image(p, img if fmt != "jpg" else img, 300, fmt)
        check(os.path.getsize(p) > 1000, f"exportar {fmt}: {os.path.getsize(p)} bytes")
    bw = processing.process(bed, v39.default_adjustments(), "bw", 150)
    p = os.path.join(d, "bw.tif")
    export.save_image(p, bw, 300, "tiff")
    check(os.path.getsize(p) > 100, f"TIFF G4 1-bit: {os.path.getsize(p)} bytes")
    p = os.path.join(d, "lote.pdf")
    export.save_pdf(p, [(bed, 150), (bw, 150)])
    check(os.path.getsize(p) > 1000, "PDF de varias páginas")
    print("Nombre siguiente:", os.path.basename(export.next_filename(d, "Escaneo_{fecha}_{n:03d}", ".tif")))
    print("Tesseract:", export.find_tesseract())
    print("\nFALLOS:", check.failed)
    return check.failed


if __name__ == "__main__":
    sys.exit(main())
