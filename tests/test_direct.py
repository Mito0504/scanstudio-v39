"""Modo «Epson directo» sin hardware (bloques, una pasada, respaldo TWAIN): python -m tests.test_direct"""
import ctypes as ct
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from scanstudio import epson_worker, scanner, v39  # noqa: E402

FAILS = 0


def check(c, msg):
    global FAILS
    print(("OK   " if c else "FAIL ") + msg)
    FAILS += 0 if c else 1


def fake_worker(script):
    """Sustituye al proceso auxiliar: script(worker, args, on_event) -> evento final o excepción."""
    calls = []

    def call(args, progress=None, timeout=3600, on_event=None, worker="twain"):
        calls.append(worker)
        return script(worker, args, on_event)
    scanner._twain_call = call
    return calls


def write_scan(args, on_event, h=60, w=80):
    out = args[args.index("--out") + 1]
    mm = np.lib.format.open_memmap(out, mode="w+", dtype=np.uint8, shape=(h, w, 3))
    mm[:] = 120
    mm.flush()
    del mm
    if on_event:
        on_event({"event": "begin", "raw": out, "h": h, "w": w, "ch": 3, "dtype": "uint8"})
        on_event({"event": "rows", "rows": h, "pct": 100})
    return {"event": "done", "raw": out, "rows": h}


def main():
    real_call = scanner._twain_call
    # --- bloques que no coinciden con filas: RGB -> BGR y orden correcto
    rng = np.random.default_rng(3)
    h, w = 37, 51
    rgb = rng.integers(0, 256, (h, w, 3), dtype=np.uint8)
    raw = rgb.tobytes()
    out = scanner._scan_file(".npy")
    sink = epson_worker._Sink(out, True)
    epson_worker.emit = lambda **k: None
    sink.begin(w, h, w * 3)
    pos = 0
    for n in (1, 500, 7, 4096, 13, 10 ** 6):
        chunk = raw[pos:pos + n]
        if chunk:
            buf = ct.create_string_buffer(chunk, len(chunk))
            sink.data(ct.addressof(buf), len(chunk))
        pos += n
    sink.close()
    got = np.load(out)
    check(sink.rows == h and np.array_equal(got, rgb[:, :, ::-1]), "bloques arbitrarios -> imagen BGR exacta")
    os.remove(out)

    # --- una pasada a 4800 ppp en modo directo; TWAIN necesitaría 2 franjas
    b = scanner.TwainScanner()
    b.bed_mm = (v39.BED_W_MM, v39.BED_H_MM)
    b.direct, b.direct_max_w = True, scanner.DIRECT_MAX_W_PX
    req = scanner.ScanRequest(dpi=4800, color="color")
    check(b.tiles(215.9, 297.0, req) == (1, 1), "carta/A4 a 4800 ppp en modo directo: 1 sola pasada")
    check(scanner.twain_tiles(215.9, 279.4, 4800) == (2, 1), "por TWAIN siguen siendo 2 franjas")
    check(b.uses_direct(scanner.ScanRequest(dpi=9600)) and b.native_dpi(scanner.ScanRequest(dpi=9600)) == 4800,
          "9600 ppp: directo a 4800 ópticos + interpolado propio (sin límite de Epson)")
    check(b.native_dpi(scanner.ScanRequest(dpi=3200)) == 4800 and b.native_dpi(scanner.ScanRequest(dpi=75)) == 300,
          "resoluciones no nativas -> la nativa superior")
    check(b.tiles(215.9, 297.0, scanner.ScanRequest(dpi=9600)) == (1, 1), "cama completa a 9600: 1 pasada")

    # --- reescalado por bloques == reescalado de una vez (sin costuras)
    src = rng.integers(0, 256, (696, 300, 3), dtype=np.uint8)  # 1392 × 600: divisibles por 3 y 4
    src = np.ascontiguousarray(np.repeat(np.repeat(src, 2, 0), 2, 1))
    for s in (2.0, 4 / 3, 0.25):
        old = scanner.RAM_LIMIT
        got = scanner.resample_scan(src, s)
        ref = __import__("cv2").resize(src, (got.shape[1], got.shape[0]),
                                       interpolation=1 if False else (2 if s > 1 else 3))
        diff = np.abs(got.astype(int) - ref.astype(int))
        check(got.shape[:2] == (round(src.shape[0] * s), round(src.shape[1] * s)) and np.percentile(diff, 99.9) <= 3,
              f"reescalado por bloques ×{s:.2f}: tamaño exacto y sin costuras (dif. máx p99.9={np.percentile(diff, 99.9):.0f})")
        scanner.RAM_LIMIT = old
    wide = scanner.resample_scan(np.zeros((20, 50000, 3), np.uint8), 2.0)
    check(wide.shape == (40, 100000, 3), "reescalado de 50 000 px de ancho")

    calls = fake_worker(lambda wk, args, ev: write_scan(args, ev))
    img = b.scan(scanner.ScanRequest(dpi=4800, area_mm=(10, 10, 5, 5)))
    check(calls == ["epson"] and img.shape == (60, 80, 3), "el escaneo usa el proceso Epson directo")

    # --- si el modo directo falla ANTES de recibir datos, se repite por TWAIN
    def fail_direct(wk, args, ev):
        if wk == "epson":
            raise scanner.ScannerError("Epson directo: el escáner está ocupado")
        return write_scan(args, ev)
    real_sleep = scanner.time.sleep
    scanner.time.sleep = lambda s: None
    calls = fake_worker(fail_direct)
    b.direct = True
    img = b.scan(scanner.ScanRequest(dpi=1200, area_mm=(10, 10, 50, 50)))
    check(calls == ["epson", "epson", "epson", "twain"] and img is not None,
          "fallo al abrir: 3 intentos directos y sólo entonces TWAIN")
    check(b.direct is True and "TWAIN" in b.last_warning, "avisa y el modo directo sigue activo para el siguiente")

    state = {"n": 0}

    def flaky(wk, args, ev):  # el primer intento muere al abrir (escáner aún ocupado), el segundo funciona
        state["n"] += 1
        if state["n"] == 1:
            raise scanner.ScannerError("Epson directo se cerró inesperadamente sin entregar la imagen.")
        return write_scan(args, ev)
    calls = fake_worker(flaky)
    img = b.scan(scanner.ScanRequest(dpi=4800, area_mm=(10, 10, 50, 50)))
    check(calls == ["epson", "epson"] and img is not None and "TWAIN" not in b.last_warning,
          "fallo pasajero al abrir: se reintenta en directo (nunca TWAIN)")
    scanner.time.sleep = real_sleep

    # --- cancelar NO cambia de modo ni reintenta
    calls = fake_worker(lambda wk, args, ev: (_ for _ in ()).throw(scanner.ScanCancelled("Escaneo cancelado.")))
    b.direct = True
    try:
        b.scan(scanner.ScanRequest(dpi=4800, area_mm=(10, 10, 50, 50)))
        cancelled = False
    except scanner.ScanCancelled:
        cancelled = True
    check(cancelled and calls == ["epson"] and b.direct is True, "cancelar no reintenta por TWAIN")

    # --- escáner colgado (sin datos): no se reintenta 3 veces ni por TWAIN; se pide apagarlo y encenderlo
    calls = fake_worker(lambda wk, args, ev: (_ for _ in ()).throw(scanner.ScannerError(
        "Epson directo: el escaneo falló: el escáner dejó de responder (sin datos durante 180 s)")))
    try:
        b.scan(scanner.ScanRequest(dpi=4800, area_mm=(10, 10, 50, 50)))
        msg = ""
    except scanner.ScannerError as e:
        msg = str(e)
    check(calls == ["epson"] and "Apáguelo" in msg and b.direct is True,
          f"escáner colgado: un solo intento y aviso de reiniciarlo ({calls})")

    # --- fallo a la mitad: se conserva lo recibido (no se repite por TWAIN)
    def half(wk, args, ev):
        out = args[args.index("--out") + 1]
        mm = np.lib.format.open_memmap(out, mode="w+", dtype=np.uint8, shape=(400, 50, 3))
        mm[:150] = 90
        mm.flush()
        del mm
        ev({"event": "begin", "raw": out, "h": 400, "w": 50, "ch": 3, "dtype": "uint8"})
        ev({"event": "rows", "rows": 150, "pct": 37})
        raise scanner.ScannerError("Epson directo: error recibiendo datos del escáner")
    calls = fake_worker(half)
    img = b.scan(scanner.ScanRequest(dpi=4800, area_mm=(10, 10, 50, 50)))
    check(calls == ["epson"] and img.shape[0] == 150 and "INCOMPLETO" in b.last_warning,
          "fallo a la mitad: se recupera lo escaneado")

    check(v39.estimate_seconds(297, 4800, "color") / 60 < 28, "estimación cama completa a 4800 (≈26 min)")
    scanner._twain_call = real_call
    print("\nFALLOS:", FAILS)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
