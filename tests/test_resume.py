"""Reanudar un escaneo interrumpido (sin hardware): python -m tests.test_resume"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from scanstudio import scanner  # noqa: E402
from tests.test_restore import natural_photo  # noqa: E402

FAILS = 0


def check(c, msg):
    global FAILS
    print(("OK   " if c else "FAIL ") + msg)
    FAILS += 0 if c else 1


def main():
    full = natural_photo(1200, 900)  # (alto, ancho) de la «cama» real
    if full.shape[0] < full.shape[1]:
        full = np.ascontiguousarray(np.rot90(full))
    H, W = full.shape[:2]
    # --- unión: la continuación llega con un pequeño desfase del carro (dx, dy)
    for sx, sy in ((0, 0), (3, -2), (-5, 4)):
        rows1, r0 = 500, 470  # se detuvo en la fila 500; se reanuda 30 filas antes
        part1 = full[:rows1]
        y0 = r0 + sy
        part2 = np.roll(full[y0:], sx, axis=1)
        out, (dx, dy) = scanner.join_resumed(part1, part2, r0)
        h = min(out.shape[0], H)
        err = np.abs(out[:h, 10:-10].astype(int) - full[:h, 10:-10].astype(int))
        check((dx, dy) == (-sx, sy) or (dx, dy) == (-sx, -(-sy)), f"desfase ({sx},{sy}) detectado -> ({dx},{dy})")
        check(np.percentile(err, 99.5) <= 2 and abs(out.shape[0] - H) <= 1,
              f"unión sin costura visible (p99.5 dif={np.percentile(err, 99.5):.0f}, alto {out.shape[0]}/{H})")

    # --- flujo completo con el proceso auxiliar simulado: se corta al 40 %, se reanuda y se completa
    b = scanner.TwainScanner()
    b.bed_mm = (W / 300 * 25.4, H / 300 * 25.4)
    b.direct = True
    real_call = scanner._twain_call
    state = {"n": 0, "areas": []}

    def worker(args, progress=None, timeout=0, on_event=None, worker="twain"):
        state["n"] += 1
        out = args[args.index("--out") + 1]
        x, y, w, h = ((float(v) for v in args[args.index("--area") + 1].split(",")) if "--area" in args
                      else (0.0, 0.0) + tuple(b.bed_mm))
        y0 = int(round(y / 25.4 * 300))  # como el escáner: posición en píxeles
        state["areas"].append(y0)
        hh = int(round(h / 25.4 * 300))
        data = full[y0:y0 + hh]
        mm = np.lib.format.open_memmap(out, mode="w+", dtype=np.uint8, shape=data.shape)
        cut = int(0.4 * data.shape[0]) if state["n"] == 1 else data.shape[0]
        mm[:cut] = data[:cut]
        mm.flush()
        del mm
        on_event({"event": "begin", "raw": out, "h": data.shape[0], "w": W, "ch": 3, "dtype": "uint8",
                  "x0_px": 0, "y0_px": y0})
        on_event({"event": "rows", "rows": cut, "pct": int(100 * cut / data.shape[0])})
        if state["n"] == 1:
            raise scanner.ScanCancelled("Escaneo cancelado.")
        return {"event": "done", "raw": out, "rows": cut}
    scanner._twain_call = worker
    img = b.scan(scanner.ScanRequest(dpi=300, color="color"))
    check(b.can_resume() and img.shape[0] < H and "Reanudar" in b.last_warning,
          f"interrumpido: guarda {img.shape[0]} de {H} filas y ofrece reanudar")
    print("   ", b.resume_info())
    cut = img.shape[0]
    # --- se «cierra la app»: un backend nuevo recupera el escaneo pendiente desde el disco
    b.set_resume_meta({"mode": "bed", "dpi": 300, "color": "color", "adj": {}})
    del b
    b = scanner.TwainScanner()
    b.bed_mm = (W / 300 * 25.4, H / 300 * 25.4)
    b.direct = True
    check(b.can_resume() and b.resume_state["rows"] == cut and b.resume_meta()["mode"] == "bed",
          "tras cerrar y abrir la app el escaneo pendiente sigue disponible (guardado en disco)")
    img2 = b.resume()
    check(state["n"] == 2 and state["areas"][1] == cut,
          f"continúa EXACTAMENTE en la línea siguiente: empieza en {state['areas'][1]}, cortado en {cut} "
          f"(0 líneas repetidas)")
    err = np.abs(img2[:H].astype(int) - full[:img2.shape[0]].astype(int))
    check(abs(img2.shape[0] - H) <= 1 and np.percentile(err, 99.5) <= 2 and not b.can_resume(),
          f"reanudado: imagen completa {img2.shape[:2]} idéntica al original (p99.5 dif={np.percentile(err, 99.5):.0f})")
    # un escaneo nuevo descarta lo pendiente
    state["n"] = 0
    b.scan(scanner.ScanRequest(dpi=300, color="color"))
    b.scan(scanner.ScanRequest(dpi=300, color="color", area_mm=(0, 0, 20, 20)))
    check(not b.can_resume(), "un escaneo nuevo completo descarta el pendiente")
    check(not os.path.exists(os.path.join(b._resume_dir(), "estado.json")), "y borra su estado del disco")
    scanner._twain_call = real_call

    # --- caso real del usuario: área desde el recuadro de la vista previa (float32 de NumPy): el estado DEBE
    #     guardarse en disco (antes fallaba con «float32 is not JSON serializable»)
    state["n"] = 0
    scanner._twain_call = worker
    b2 = scanner.TwainScanner()
    b2.bed_mm = (W / 300 * 25.4, H / 300 * 25.4)
    b2.direct = True
    area32 = tuple(np.float32(v) for v in (0.0, 0.0, W / 300 * 25.4, H / 300 * 25.4))
    b2.scan(scanner.ScanRequest(dpi=300, color="color", area_mm=area32))
    b2.set_resume_meta({"mode": "multi", "dpi": 300, "color": "color", "adj": {},
                        "quads": [np.zeros((4, 2), np.float32).tolist()], "rot": np.int64(0)})
    st_file = os.path.join(b2._resume_dir(), "estado.json")
    check(os.path.exists(st_file) and os.path.getsize(st_file) > 50,
          "área en float32 (recuadro de la vista previa): estado guardado en disco")
    b3 = scanner.TwainScanner()
    check(b3.can_resume(), "y se recupera al abrir la app de nuevo")
    b3._clear_resume()
    scanner._twain_call = real_call

    # --- giro por bloques de imágenes enormes == np.rot90
    from scanstudio import processing
    a = np.random.default_rng(2).integers(0, 255, (2500, 1700, 3), dtype=np.uint8)
    ok = all(np.array_equal(processing.rotate90_big(a, d), np.rot90(a, -d // 90)) for d in (90, 180, 270))
    check(ok, "giro 90/180/270 por bloques idéntico a np.rot90")

    # --- vista previa girada: la selección se sigue expresando en coordenadas de la cama
    from scanstudio.gui.widgets import ImageView
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    v = ImageView()
    good = True
    for rot in (0, 90, 180, 270):
        v.rotation = rot
        for u, vv in ((0.1, 0.2), (0.7, 0.9)):
            good &= np.allclose(v._to_bed(*v._to_disp(u, vv)), (u, vv))
        r = (0.1, 0.2, 0.3, 0.4)
        good &= np.allclose(v._rect_map(v._rect_map(r, v._to_disp), v._to_bed), r)
    v.rotation = 90  # girada 90° horario: la esquina superior izquierda de la cama queda arriba a la derecha
    good &= np.allclose(v._to_disp(0, 0), (1, 0))
    check(good, "vista previa girada: conversión vista <-> cama exacta en las 4 orientaciones")
    print("\nFALLOS:", FAILS)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
