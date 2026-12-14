"""Unión por partes: por defecto no se corta nada (envolvente) y el recorte se elige a mano.
python -m tests.test_stitch_crop"""
import os
import sys

sys.coinit_flags = 2
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import tests  # noqa: E402,F401
from scanstudio import stitching  # noqa: E402
from scanstudio.gui import stitch_wizard as sw  # noqa: E402
from scanstudio.gui.widgets import TaskManager  # noqa: E402
from tests.test_stitch_wizard import FakeScanner, photo16  # noqa: E402

FAILS = 0


def check(c, msg):
    global FAILS
    print(("OK   " if c else "FAIL ") + msg)
    FAILS += 0 if c else 1


def main():
    app = QApplication(sys.argv)
    sc = FakeScanner(photo16())
    tiles = [sc.tiles[k] for k in range(4)]
    full = stitching.stitch(tiles, crop="bbox", refine=False)
    inner = stitching.stitch(tiles, crop="inner", refine=False)
    q = full.inner_quad
    check(q is not None and all(0 <= v <= 1 for p in q for v in p), f"rectángulo interior sugerido {q}")
    hf, wf = full.image.shape[:2]
    hi, wi = inner.image.shape[:2]
    check(hf * wf > hi * wi, f"«todo lo escaneado» conserva más ({wf}×{hf}) que el interior ({wi}×{hi})")
    if q:
        w_q, h_q = (q[1][0] - q[0][0]) * wf, (q[2][1] - q[1][1]) * hf
        check(abs(w_q - wi) < 0.03 * wi and abs(h_q - hi) < 0.03 * hi,
              f"el recuadro interior coincide con el modo interior ({w_q:.0f}×{h_q:.0f})")

    d = sw.StitchWizard(None, sc, TaskManager(), dpi=1200, color="color", depth=16)
    check(d.crop_cb.currentData() == "bbox", "por defecto se une sin cortar nada")
    d.result = full
    d._detect_crop()
    check(d.crop_quad is not None and d.view._editable, "recuadro de recorte editable a mano")
    d.crop_inner_btn.click()
    check(np.allclose(d.crop_quad, q), "botón «Rectángulo interior»")
    d.crop_full_btn.click()
    check(np.allclose(d.crop_quad, sw.FULL_QUAD), "botón «Imagen completa»")
    edited = [[0.05, 0.02], [0.97, 0.0], [1.0, 0.99], [0.0, 1.0]]
    d._crop_edited([edited])
    out, _rot = sw.crop_result_job(full.image, d.crop_quad)
    check(out.shape[0] > 0.9 * hf and out.shape[1] > 0.85 * wf, f"se aplica el recorte editado ({out.shape[1]}×{out.shape[0]})")
    res = sw.quick_preview(tiles, crop="bbox")
    check(res.inner_quad is not None, "vista previa también sin cortar")
    del app
    print("\nFALLOS:", FAILS)
    return FAILS


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
