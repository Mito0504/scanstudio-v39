"""Caducidad de temporales por horas de ordenador encendido: python -m tests.test_tempclean"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tests  # noqa: E402,F401
from scanstudio import tempclean  # noqa: E402

FAILS = 0


def check(c, msg):
    global FAILS
    print(("OK   " if c else "FAIL ") + msg)
    FAILS += 0 if c else 1


def main():
    d = tempfile.mkdtemp(prefix="tc_")
    a, b, locked = (os.path.join(d, n) for n in ("a.npy", "b.npy", "en_uso.npy"))
    sess = os.path.join(d, "sesion")
    os.makedirs(sess)
    for p in (a, locked, os.path.join(sess, "toma_1.tif")):
        open(p, "wb").write(b"x" * 10)
    clock = {"now": 100.0, "boot": "B1"}
    tempclean.powered_on_seconds = lambda: clock["now"]
    tempclean.boot_id = lambda: clock["boot"]
    items = [a, locked, sess]
    tempclean.managed_items = lambda: [p for p in items if os.path.exists(p)]
    H = 3600.0
    tempclean.tick()
    clock["now"] += 10 * H                      # 10 h encendido (aunque ScanStudio estuviera cerrado)
    tempclean.tick()
    check(abs(tempclean.age_hours(a) - 10) < 0.01, f"10 h encendido contadas: {tempclean.age_hours(a):.2f} h")
    open(b, "wb").write(b"y")                   # un temporal nuevo empieza en 0
    items.append(b)
    clock["boot"], clock["now"] = "B2", 5 * H   # reinicio: el apagado NO cuenta; sí lo encendido desde el arranque
    tempclean.tick()
    check(abs(tempclean.age_hours(a) - 15) < 0.01 and tempclean.age_hours(b) < 0.01,
          f"tras reiniciar: {tempclean.age_hours(a):.2f} h (el tiempo apagado no cuenta); nuevo: {tempclean.age_hours(b):.2f} h")
    fh = open(locked, "rb")                     # en uso: no se puede borrar
    try:
        clock["now"] += 9 * H                   # 24 h encendido en total
        removed = tempclean.tick()
        check(not os.path.exists(a) and not os.path.exists(sess), "a las 24 h encendido se borran (archivo y carpeta)")
        check(os.path.exists(b), "el temporal más nuevo se conserva")
        check(os.path.exists(locked) or locked in removed, "un temporal en uso no da error")
    finally:
        fh.close()
    clock["now"] += 60
    tempclean.tick()
    check(not os.path.exists(locked), "al dejar de usarse se borra en la siguiente revisión")
    print("\nFALLOS:", FAILS)
    return FAILS


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
