"""Serie, orden, parcial, vista en vivo y TIFF gigante: python -m tests.test_series"""
import os
import sys
import tempfile
import time

sys.coinit_flags = 2
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from scanstudio import export, scanner, v39  # noqa: E402
from scanstudio.gui import main_window as mw  # noqa: E402
from tests.test_restore import natural_photo  # noqa: E402

QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
QMessageBox.warning = staticmethod(lambda *a, **k: print("   (aviso mostrado):", str(a[2])[:110].replace("\n", " ")))
FAILS = 0


def check(c, msg):
    global FAILS
    print(("OK   " if c else "FAIL ") + msg)
    FAILS += 0 if c else 1


def wait(app, cond, t=60):
    t0 = time.time()
    while not cond():
        app.processEvents()
        time.sleep(0.03)
        if time.time() - t0 > t:
            raise TimeoutError


def main():
    # --- recuperación de un escaneo que falló a la mitad (archivo en disco + filas recibidas)
    p = scanner._scan_file(".npy")
    mm = np.lib.format.open_memmap(p, mode="w+", dtype=np.uint8, shape=(1000, 800, 3))
    mm[:420] = 77
    mm.flush()
    del mm
    part = scanner._recover_partial(p, {"rows": 420, "h": 1000})
    check(part is not None and part.shape == (420, 800, 3) and int(part.mean()) == 77,
          f"parcial: se recuperan las 420 de 1000 líneas ({None if part is None else part.shape})")
    check(scanner._recover_partial(p, {"rows": 3, "h": 1000}) is None, "parcial: casi nada recibido → no se finge")

    # --- vista en vivo a partir del archivo que se está escribiendo
    p2 = scanner._scan_file(".npy")
    mm = np.lib.format.open_memmap(p2, mode="w+", dtype=np.uint8, shape=(3000, 2000, 1))
    mm[:1500] = 30
    mm.flush()

    class Fake:
        live = {"raw": p2, "rows": 1500, "h": 3000, "pct": 50, "label": "Franja 1/2"}
    res = scanner.live_preview(Fake())
    check(res is not None and res[1] == 50 and res[0].ndim == 2 and res[0][:res[0].shape[0] // 2 - 2].max() == 30
          and res[0][-5:].min() == 235, "vista en vivo: muestra lo escaneado y deja en gris lo pendiente")
    del mm
    scanner._remove(p2)

    # --- TIFF gigante por bloques (umbral reducido para la prueba)
    old = export.HUGE_BYTES
    export.HUGE_BYTES = 1_000_000
    big = (np.random.rand(1500, 1300, 3) * 255).astype(np.uint8)
    out = os.path.join(tempfile.mkdtemp(), "grande.tif")
    export.save_image(out, big, 4800, "tiff", meta={"title": "Prueba"})
    export.HUGE_BYTES = old
    import tifffile
    back = tifffile.imread(out)
    check(np.array_equal(back[..., ::-1], big), "TIFF gigante (BigTIFF por mosaicos): idéntico al original")

    # --- límites del controlador: sólo el ancho obliga a dividir
    check(scanner.twain_tiles(215.9, 279.4, 4800) == (2, 1), "carta a 4800 ppp: 2 franjas (no 4)")
    check(scanner.twain_tiles(102, 152, 4800) == (1, 1), "foto 10×15 a 4800 ppp: 1 sola pasada")
    check(scanner.max_single_pass_dpi(215.9, 279.4, v39.RESOLUTIONS) == 3200, "carta en 1 pasada: hasta 3200 ppp")

    # --- interfaz: serie y orden
    app = QApplication(sys.argv)
    w = mw.MainWindow()
    w.show()
    w.autosave_chk.setChecked(False)
    sim = [i for i, b in enumerate(w.backends) if b.is_simulator][0]
    w.device_cb.setCurrentIndex(sim)
    w.area_cb.setCurrentIndex(w.area_cb.findData("bed"))
    w.dpi_cb.setCurrentIndex(w.dpi_cb.findData(100))
    w.color_cb.setCurrentIndex(w.color_cb.findData("gray"))
    w.orient_chk.setChecked(False)
    wait(app, lambda: not w.tasks.busy, 120)
    w._series_start()
    check(w.series_bar.isVisible() and "página 1" in w.series_bar.accept_btn.text(), "serie: barra visible")
    for i in range(3):
        w.series_bar.accept_btn.click()
        wait(app, lambda: not w._busy_flag, 60)
    check(len(w.series) == 3 and "página 4" in w.series_bar.accept_btn.text(),
          f"serie: 3 páginas escaneadas ({w.series_bar.accept_btn.text()})")
    names = [pg.name for pg in w._pages()]
    w.batch.clearSelection()
    w.batch.item(2).setSelected(True)
    w._move_selected(-1)
    moved = [pg.name for pg in w._pages()]
    check(moved == [names[0], names[2], names[1]], f"orden: ◀ mueve la página ({moved})")
    w._reverse_order()
    check([pg.name for pg in w._pages()] == list(reversed(moved)), "orden: invertir")
    w._undo_action()
    check([pg.name for pg in w._pages()] == moved, "orden: se puede deshacer")
    exported = {}
    w._export_pdf = lambda pages=None, after=None, **kw: exported.setdefault("pages", [pg.name for pg in pages])
    w.series_bar.ignore_btn.click()
    check(exported.get("pages") == moved and not w.series_bar.isVisible() and w.series is None,
          f"serie: «Terminar y crear PDF» usa el orden del lote ({exported.get('pages')})")
    for pg in w._pages():
        pg.saved_path = "x"
    w.close()
    print("\nFALLOS:", FAILS)
    return FAILS


if __name__ == "__main__":
    sys.exit(main())
