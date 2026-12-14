"""Escaneo por partes: vista previa de la unión, tomas guardadas y resguardo contra resultados negros.
python -m tests.test_stitch_wizard"""
import os
import sys
import time

sys.coinit_flags = 2
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

import tests  # noqa: E402,F401
from scanstudio import importer, stitching  # noqa: E402
from scanstudio.gui import stitch_wizard as sw  # noqa: E402
from scanstudio.gui.widgets import TaskManager  # noqa: E402

WARN = []
QMessageBox.warning = staticmethod(lambda *a, **k: WARN.append(a[2] if len(a) > 2 else a))
QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
FAILS = 0


def check(c, msg):
    global FAILS
    print(("OK   " if c else "FAIL ") + msg)
    FAILS += 0 if c else 1


def wait(app, cond, t=180):
    t0 = time.time()
    while not cond():
        app.processEvents()
        time.sleep(0.02)
        if time.time() - t0 > t:
            raise TimeoutError


def photo16():
    rng = np.random.default_rng(5)
    H, W = 2600, 2100
    base = cv2.resize(cv2.GaussianBlur((rng.random((130, 105, 3)) * 160 + 60).astype(np.uint8), (0, 0), 1.2),
                      (W, H), interpolation=cv2.INTER_CUBIC)
    for _ in range(160):
        cv2.circle(base, (int(rng.integers(0, W)), int(rng.integers(0, H))), int(rng.integers(8, 40)),
                   tuple(int(c) for c in rng.integers(30, 230, 3)), -1)
    return base.astype(np.uint16) * 257


class FakeScanner:
    """Devuelve las 4 tomas de una cuadrícula 2×2 (las de abajo, giradas 180° como al voltear la foto), con
    fondo OSCURO (tapa quitada) y 16 bits."""
    caps = {"max_dpi": 4800, "depth16": True}
    last_warning = ""

    def __init__(self, img):
        H, W = img.shape[:2]
        th, tw = 1700, 1400
        self.tiles = []
        for (y, x, rot) in [(0, 0, 0), (0, W - tw, 0), (H - th, 0, 180), (H - th, W - tw, 180)]:
            t = img[y:y + th, x:x + tw].copy()
            if rot:
                t = cv2.rotate(t, cv2.ROTATE_180)
            bed = np.full((1850, 1550, 3), 1200, np.uint16)
            bed[60:60 + th, 60:60 + tw] = t
            self.tiles.append(bed)
        self.k = 0

    def acquire(self, req, progress=None):
        t = self.tiles[self.k % 4]
        self.k += 1
        return t


def main():
    app = QApplication(sys.argv)
    tasks = TaskManager()
    img = photo16()
    scanner = FakeScanner(img)
    dlg = sw.StitchWizard(None, scanner, tasks, dpi=1200, color="color", depth=16)
    dlg.layout_cb.setCurrentIndex([k for k in range(dlg.layout_cb.count())
                                   if tuple(dlg.layout_cb.itemData(k)) == (2, 2)][0])
    dlg.show()
    dlg._start()
    check(dlg.pv_view.has_image() is False, "sin vista previa con 0 tomas")
    for k in range(4):
        dlg._scan()
        wait(app, lambda: not dlg._is_busy and len(dlg.images) == k + 1)
        if k == 1:
            wait(app, lambda: dlg.pv_view.has_image())
            check(dlg.pv_view.has_image(), "vista previa de la unión al tener 2 tomas")
    wait(app, lambda: dlg.result is not None and not dlg._is_busy, 300)
    wait(app, lambda: not dlg._pv_threads)
    check("4 tomas" in dlg.pv_title.text() or dlg.pv_view.has_image(), "vista previa actualizada con las 4 tomas")
    o = dlg.result.image
    check(o.dtype == np.uint16 and o.mean() > 0.35 * img.mean(), f"unión final no negra (media {o.mean():.0f})")
    # tomas guardadas en disco, idénticas
    dlg.wait_saved()
    files = sorted(os.listdir(dlg.session_dir))
    check(files == ["toma_1.tif", "toma_2.tif", "toma_3.tif", "toma_4.tif"], f"tomas guardadas: {files}")
    back, _ = importer.read_page(os.path.join(dlg.session_dir, "toma_3.tif"))
    check(back.dtype == np.uint16 and np.array_equal(back, scanner.tiles[2]), "la toma guardada es idéntica (16 bits)")
    # volver a unir desde los archivos guardados
    from PySide6.QtWidgets import QFileDialog
    paths = [os.path.join(dlg.session_dir, f) for f in files]
    orig = QFileDialog.getOpenFileNames
    QFileDialog.getOpenFileNames = staticmethod(lambda *a, **k: (paths, ""))
    dlg.result = None
    dlg._from_files()
    QFileDialog.getOpenFileNames = orig
    wait(app, lambda: dlg.result is not None and not dlg._is_busy, 300)
    wait(app, lambda: not dlg._pv_threads)
    check(dlg.pv_view.has_image(), "vista previa también con tomas desde archivos")
    o2 = dlg.result.image
    check(abs(o2.shape[0] - o.shape[0]) <= 4 and o2.mean() > 0.35 * img.mean(),
          f"unión desde los archivos guardados: {o2.shape[:2]} vs {o.shape[:2]}")
    # resguardo: si la fusión sale negra, se repite (y si no se puede, error claro, nunca una imagen negra)
    orig_gain = stitching._overlap_gain
    stitching._overlap_gain = lambda *a: np.zeros(3, np.float32)
    try:
        r = stitching.stitch(scanner.tiles)
        check(r.image.mean() > 0.35 * img.mean() and any("sin igualar" in x for x in r.report),
              "resultado oscurecido detectado y repetido sin igualar exposición")
    finally:
        stitching._overlap_gain = orig_gain
    # recorte en el panel de unión (antes de agregar al lote)
    dlg.result = None
    dlg._stitch()
    wait(app, lambda: dlg.result is not None and not dlg._is_busy, 300)
    check(dlg.crop_quad is not None and len(dlg.view.quads()) == 1, "recuadro de recorte editable en el resultado")
    q = [[0.1, 0.1], [0.9, 0.1], [0.9, 0.8], [0.1, 0.8]]
    dlg._crop_edited([np.asarray(q, np.float32)])
    H0, W0 = dlg.result.image.shape[:2]
    dlg.done = lambda r: None  # (no cerrar el diálogo en la prueba)
    dlg._accept()
    wait(app, lambda: dlg.result_image is not None and not dlg._is_busy, 120)
    ri = dlg.result_image
    exp = sorted([round(0.8 * W0), round(0.7 * H0)])
    check(sorted(ri.shape[:2]) == exp or abs(sorted(ri.shape[:2])[0] - exp[0]) <= 2,
          f"al agregar se aplica el recorte ajustado: {ri.shape[:2]} (≈ {exp})")
    check(dlg.result_origin and dlg.result_origin["src"] is dlg.result.image, "la página conserva el origen para editar")
    del dlg.done
    # vista en vivo: lo ya escaneado de la toma en curso
    import tempfile as _tf
    live_npy = os.path.join(_tf.mkdtemp(), "live.npy")
    mm = np.lib.format.open_memmap(live_npy, mode="w+", dtype=np.uint8, shape=(400, 300, 3))
    mm[:200] = 90
    mm.flush()
    scanner.live = {"raw": live_npy, "rows": 200, "pct": 50, "label": ""}
    dlg._live_seen = False
    dlg._live_tick()
    check(dlg.pv_view.has_image() and "50 %" in dlg.pv_title.text(), "avance visible de la toma mientras se escanea")
    scanner.live = None
    # EL CASO REAL que salía negro: foto más grande que la cama -> cada toma cubierta de borde a borde (sin fondo)
    full = [t[60:60 + 1700, 60:60 + 1400].copy() for t in scanner.tiles]  # sin nada de cama alrededor
    r = stitching.stitch(full, exposure=True, refine=True, crop="inner", detect_background=True)
    check(r.image.mean() > 0.6 * img.mean() and float((r.image.max(2) < 1000).mean()) < 0.01,
          f"tomas cubiertas de borde a borde (foto mayor que la cama): NO sale negro (media {r.image.mean():.0f})")
    dlg.accept()
    print("\nFALLOS:", FAILS)
    return FAILS


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
