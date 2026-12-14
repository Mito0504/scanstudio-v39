"""Importar un TIFF enorme de cama completa (como el de VueScan) y recortar sobre él:
python -m tests.test_bigimport"""
import ctypes
import os
import sys
import tempfile
import time

sys.coinit_flags = 2
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2  # noqa: E402
import numpy as np  # noqa: E402
import tifffile  # noqa: E402

from scanstudio.gui import main_window as mw  # noqa: E402
from scanstudio.scanner import SimulatedScanner  # noqa: E402


def peak_mb():
    class PMC(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]
    c = PMC()
    c.cb = ctypes.sizeof(PMC)
    ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(c), c.cb)
    return c.PeakPagefileUsage / 2**20


def main():
    d = tempfile.mkdtemp(prefix="big_")
    path = os.path.join(d, "vuescan_cama.tif")
    H, W = 14000, 18000  # 756 MB en RGB 8 bits
    photo = cv2.resize(SimulatedScanner.virtual_photo()[100:1300, 200:1900], (5100, 3600))
    # escribir el TIFF por franjas (como haría VueScan) sin crear la imagen entera en memoria
    def strips():
        for y0 in range(0, H, 1000):
            blk = np.full((min(1000, H - y0), W, 3), 244, np.uint8)
            for (px, py) in ((1500, 1200), (9000, 8000)):  # dos fotos sobre la cama
                a, b = max(y0, py), min(y0 + blk.shape[0], py + photo.shape[0])
                if a < b:
                    blk[a - y0:b - y0, px:px + photo.shape[1]] = photo[a - py:b - py, :, ::-1]
            yield blk
    tifffile.imwrite(path, strips(), shape=(H, W, 3), dtype=np.uint8, photometric="rgb",
                     resolution=(4800, 4800), resolutionunit="INCH", rowsperstrip=1000)
    print(f"TIFF de prueba: {os.path.getsize(path) / 2**20:.0f} MB, {W} × {H} px")
    base = peak_mb()
    t0 = time.time()
    ok, failed = mw.hot_open_job([path], mode="multi", orient=False)
    dt = time.time() - t0
    shapes = [im.shape for _, im, _ in ok]
    used = peak_mb() - base
    print(f"importado y recortado en {dt:.1f} s → {len(ok)} fotos {shapes} | ppp {ok[0][2] if ok else None}")
    print(f"memoria extra máxima: {used:.0f} MB (el archivo ocupa {os.path.getsize(path) / 2**20:.0f} MB)")
    good = (len(ok) == 2 and all(abs(s[1] - 5100) < 150 and abs(s[0] - 3600) < 150 for s in shapes)
            and used < 0.8 * os.path.getsize(path) / 2**20)
    print("BIG OK" if good else "BIG FAIL")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
