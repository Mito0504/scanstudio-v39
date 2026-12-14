"""Unión de tomas enormes (como a 4800 ppp): tomas de >2 GB en disco y resultado de >32767 px de ancho.
python -m tests.test_stitch_huge   (lenta: varios minutos y ~12 GB de disco temporal)"""
import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

import tests  # noqa: E402,F401
from scanstudio import stitching  # noqa: E402

FAILS = 0
F = 10  # factor de ampliación: la foto «real» es una base pequeña ampliada F veces


def check(c, msg):
    global FAILS
    print(("OK   " if c else "FAIL ") + msg, flush=True)
    FAILS += 0 if c else 1


def base_photo(h, w):
    rng = np.random.default_rng(7)
    b = cv2.resize(cv2.GaussianBlur((rng.random((h // 12, w // 12, 3)) * 170 + 50).astype(np.uint8), (0, 0), 1.0),
                   (w, h), interpolation=cv2.INTER_CUBIC)
    for _ in range(1500):
        cv2.circle(b, (int(rng.integers(0, w)), int(rng.integers(0, h))), int(rng.integers(3, 25)),
                   tuple(int(c) for c in rng.integers(20, 240, 3)), -1)
    return b


def write_tile(path, base, x0, w, H):
    """Toma en disco (memmap): columnas [x0, x0+w) de la foto ampliada F veces, sobre cama clara."""
    mm = np.lib.format.open_memmap(path, mode="w+", dtype=np.uint8, shape=(H * F + 600, w * F + 600, 3))
    mm[:] = 245
    for r in range(0, H * F, 2000):  # por franjas: nunca toda la toma en RAM
        r1 = min(H * F, r + 2000)
        src = base[r // F:(r1 + F - 1) // F + 1, x0:x0 + w + 1]
        big = cv2.resize(src, (src.shape[1] * F, src.shape[0] * F), interpolation=cv2.INTER_LINEAR)
        mm[300 + r:300 + r1, 300:300 + w * F] = big[r - (r // F) * F:r - (r // F) * F + (r1 - r), :w * F]
    mm.flush()
    return mm


def main():
    d = tempfile.mkdtemp(prefix="union_enorme_")
    try:
        H, W, tw = 3000, 3900, 2400  # foto 30000 × 39000 px; dos tomas de 24000 px de ancho (solape 9000)
        base = base_photo(H, W)
        t0 = time.time()
        a = write_tile(os.path.join(d, "a.npy"), base, 0, tw, H)
        b = write_tile(os.path.join(d, "b.npy"), base, W - tw, tw, H)
        print(f"tomas: {a.shape} ({a.nbytes / 1e9:.1f} GB c/u, en disco) en {time.time() - t0:.0f}s", flush=True)
        t0 = time.time()
        res = stitching.stitch([a, b], exposure=True, refine=True, crop="inner", detect_background=True,
                               progress=lambda m, f: None)
        o = res.image
        print(f"unión: {o.shape} en {time.time() - t0:.0f}s · {res.report}", flush=True)
        check(o.shape[1] > 32767, f"resultado de más de 32767 px de ancho: {o.shape[1]}")
        check(o.nbytes > 2.2e9 and isinstance(o, np.memmap), f"resultado de {o.nbytes / 1e9:.1f} GB, en disco")
        # comparar con la foto original (reducida): misma imagen, sin franjas negras ni corrupción
        step = 60
        sm = np.asarray(o[::step, ::step]).astype(np.float32)
        ref = cv2.resize(base, (base.shape[1] * F // step, base.shape[0] * F // step), interpolation=cv2.INTER_AREA)
        hh, ww = min(sm.shape[0], ref.shape[0]) - 4, min(sm.shape[1], ref.shape[1]) - 4
        # el recorte interior desplaza un poco el origen: buscar el mejor ajuste
        best = 1e9
        for dy in range(0, 4):
            for dx in range(0, 4):
                diff = np.abs(sm[:hh, :ww] - ref[dy:dy + hh, dx:dx + ww].astype(np.float32)).mean()
                best = min(best, diff)
        black = float((sm.max(2) < 15).mean() * 100)
        check(black < 0.5, f"sin zonas negras ({black:.2f} %)")
        check(best < 25, f"el resultado coincide con la foto original (diferencia media {best:.1f})")
        # sin franjas: cada bloque de columnas con contenido parecido
        cols = [float(sm[:, c:c + 20].mean()) for c in range(0, sm.shape[1] - 20, 20)]
        check(min(cols) > 0.5 * np.mean(cols), "sin franjas vacías entre bloques")
        del o, res, a, b
    finally:
        shutil.rmtree(d, ignore_errors=True)
    print("\nFALLOS:", FAILS)
    return FAILS


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
