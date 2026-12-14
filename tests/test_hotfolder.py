"""Carpeta vigilada (48 bits): python -m tests.test_hotfolder"""
import os
import sys
import tempfile
import time

sys.coinit_flags = 2
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from scanstudio.gui import main_window as mw  # noqa: E402
from scanstudio.imgio import imread  # noqa: E402


from PySide6.QtWidgets import QMessageBox  # noqa: E402
QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)  # «¿salir y descartar?» al cerrar

def wait(app, cond, timeout=60):
    t0 = time.time()
    while not cond():
        app.processEvents()
        time.sleep(0.05)
        if time.time() - t0 > timeout:
            raise TimeoutError


def main():
    app = QApplication(sys.argv)
    w = mw.MainWindow()
    w.show()
    hot = tempfile.mkdtemp(prefix="hot48_")
    out = tempfile.mkdtemp(prefix="out48_")
    # archivo previo: NO debe importarse
    ok, buf = cv2.imencode(".tif", np.zeros((10, 10, 3), np.uint16))
    buf.tofile(os.path.join(hot, "viejo.tif"))
    w.folder_edit.setText(out)
    w.autosave_chk.setChecked(False)
    w.hot_chk.setChecked(False)
    w.hot_edit.setText(hot)
    w.hot_chk.setChecked(True)
    n0 = w.batch.count()
    print("Estado:", w.hot_state.text())

    # escritura progresiva de un TIFF de 48 bits, con el archivo abierto (como hace Epson Scan 2)
    yy, xx = np.mgrid[0:600, 0:800]
    img = np.dstack([xx * 81, yy * 109, (xx + yy) * 46]).astype(np.uint16)
    ok, data = cv2.imencode(".tif", img, [cv2.IMWRITE_TIFF_RESUNIT, 2, cv2.IMWRITE_TIFF_XDPI, 1200,
                                          cv2.IMWRITE_TIFF_YDPI, 1200, cv2.IMWRITE_TIFF_COMPRESSION, 1])
    data = data.tobytes()
    path = os.path.join(hot, "foto48.tif")
    with open(path, "wb") as fh:
        fh.write(data[: len(data) // 2])
        fh.flush()
        t0 = time.time()
        while time.time() - t0 < 4:  # mientras está abierto/incompleto no debe importarse
            app.processEvents()
            time.sleep(0.05)
        imported_early = w.batch.count() != n0
        fh.write(data[len(data) // 2:])
    print("¿Importó el archivo a medio escribir?", imported_early)
    wait(app, lambda: w.batch.count() > n0, 30)
    wait(app, lambda: not w.tasks.busy, 30)
    pages = w._pages()[n0:]
    print("Importados:", [(p.name, p.raw.dtype.name, p.raw.shape, p.dpi) for p in pages])
    print("Estado:", w.hot_state.text())
    assert not imported_early and len(pages) == 1
    p = pages[0]
    assert p.raw.dtype == np.uint16 and p.dpi == 1200 and np.array_equal(p.raw, img)

    # exportar conservando 16 bits
    for k, cb in w.format_checks.items():
        cb.setChecked(k in ("tiff", "png", "jp2", "jpg"))
    w._saved = lambda paths, pages, silent, single=False: (setattr(w, "_last", paths), w._set_busy(False))
    w._last = None
    w._save_pages([p])
    wait(app, lambda: w._last is not None, 60)
    for f in w._last["paths"][0]:
        r = imread(f)
        print(f"  {os.path.splitext(f)[1]:5s} {r.dtype.name:6s} {r.shape}")
    print("HOT OK")
    w.hot_chk.setChecked(False)
    w.close()
    app.quit()


if __name__ == "__main__":
    main()
