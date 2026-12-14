"""Editar después el recorte y el enderezado de una página: python -m tests.test_editcrop"""
import os
import sys
import time

sys.coinit_flags = 2
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

import tests  # noqa: E402,F401  (aislamiento de ajustes)
from scanstudio import processing, v39  # noqa: E402
from scanstudio.gui import main_window as mw  # noqa: E402
from tests.test_restore import natural_photo  # noqa: E402

QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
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


def bed_with_tilted_photo():
    bed = np.full((1400, 1100, 3), 246, np.uint8)
    ph = cv2.resize(natural_photo(), (520, 700))
    M = cv2.getRotationMatrix2D((260, 350), 6.0, 1.0)
    M[:, 2] += (300, 300)
    mask = cv2.warpAffine(np.full(ph.shape[:2], 255, np.uint8), M, (1100, 1400))
    warped = cv2.warpAffine(ph, M, (1100, 1400))
    bed[mask > 128] = warped[mask > 128]
    return bed


def main():
    app = QApplication(sys.argv)
    w = mw.MainWindow()
    w.show()
    w.autosave_chk.setChecked(False)
    wait(app, lambda: not w.tasks.busy, 120)

    bed = bed_with_tilted_photo()
    imgs, warn = mw.finish_scan(bed, "auto", orient=False)
    check(len(imgs) == 1 and getattr(imgs, "origins", None), f"recorte automático con origen · {warn}")
    o = imgs.origins[0]
    check(o["src"] is bed and len(o["quad"]) == 4, "el origen guarda el escaneo y el recuadro")

    pages = w._new_pages(imgs, 600, "color", v39.default_adjustments())
    p = pages[0]
    check(p.origin is o, "la página recuerda de dónde salió")
    w._select_page(p)
    wait(app, lambda: not w.tasks.busy)

    # --- modo «Editar recorte»
    w._edit_crop()
    app.processEvents()
    check(w._crop_edit is not None and w._crop_edit["page"] is p, "entra en el modo Editar recorte")
    check(w.banner.isVisible() and w.banner.accept_btn.text() == "Aplicar recorte", "aviso con Aplicar / Cancelar")
    check(not w.banner.off_btn.isVisible(), "sin «No sugerir más» en la edición")
    check(len(w.view.quads()) == 1, "recuadro editable mostrado sobre el escaneo original")
    # cancelar no cambia nada
    w._suggest_dismiss()
    check(w._crop_edit is None and w.current is p, "Cancelar sale de la edición sin tocar la página")

    # editar: recuadro recto que deja fuera parte de la foto, y otro que se sale del escaneo
    w._edit_crop()
    new_q = [[0.30, 0.25], [0.70, 0.25], [0.70, 0.70], [0.30, 0.70]]
    w._quads_edited([np.asarray(new_q, np.float32)])
    old_shape = p.raw.shape
    w._suggest_accept()
    wait(app, lambda: not w.tasks.busy)
    p2 = w.current
    check(p2 is not None and p2 is not p, "Aplicar crea la página recortada de nuevo")
    exp = (round(0.45 * bed.shape[0]), round(0.40 * bed.shape[1]))
    check(p2 is not None and abs(p2.raw.shape[0] - exp[0]) <= 3 and abs(p2.raw.shape[1] - exp[1]) <= 3,
          f"tamaño según el recuadro editado: {p2.raw.shape[:2]} (esperado ≈ {exp}, antes {old_shape[:2]})")
    check(p2.origin["src"] is bed and np.allclose(p2.origin["quad"], new_q, atol=1e-6),"se puede volver a editar (origen conservado)")
    check(p2.name == p.name and p2.adj == p.adj, "conserva nombre y ajustes")
    check(w.batch.count() == 1, "sigue habiendo una página en el lote")

    # deshacer devuelve la página anterior
    w._undo_action()
    app.processEvents()
    cur = w.batch.item(0).data(0x0100)
    check(cur is p, "Deshacer devuelve el recorte anterior")
    w._redo_action()
    app.processEvents()

    # recuadro que se sale del escaneo -> transparente sólo ahí
    w._select_page(w.batch.item(0).data(0x0100))
    w._edit_crop()
    w._quads_edited([np.asarray([[-0.1, 0.1], [0.5, 0.1], [0.5, 0.5], [-0.1, 0.5]], np.float32)])
    w._suggest_accept()
    wait(app, lambda: not w.tasks.busy)
    r = w.current.raw
    check(r.ndim == 3 and r.shape[2] == 4 and r[:, :5, 3].max() == 0 and r[:, -5:, 3].min() == 255,
          "fuera del escaneo queda transparente")

    # recorte de una página sin origen (abierta de un archivo): se edita sobre ella misma
    q = w._new_pages([natural_photo()], 300, "color", v39.default_adjustments())[0]
    w._select_page(q)
    wait(app, lambda: not w.tasks.busy)
    w._edit_crop()
    check(w._crop_edit and w._crop_edit["src"] is q.raw, "página sin origen: se edita sobre su propia imagen")
    w._suggest_dismiss()

    # --- enderezado fino manual
    a = w.adjust.get()
    check("angle" in a and a["angle"] == 0, "control «Enderezar (fino)» presente")
    a["angle"] = 3.5
    w.adjust.set(a)
    check(abs(w.adjust.get()["angle"] - 3.5) < 1e-6, "el control guarda décimas de grado")
    line = np.full((400, 600, 3), 255, np.uint8)
    cv2.line(line, (50, 200), (550, 200), (0, 0, 0), 3)
    rot = processing.process(line, a, "color", 300)
    ys, xs = np.where(rot[..., 0] < 128) if rot.ndim == 3 else np.where(rot < 128)
    slope = np.polyfit(xs, ys, 1)[0]
    check(abs(np.degrees(np.arctan(slope)) - 3.5) < 0.6, f"la línea queda girada ≈ 3.5° ({np.degrees(np.arctan(slope)):.2f}°)")

    # rotación de 90° en recrop
    tall = processing.recrop(bed, mw.FULL_QUAD, 90)
    check(tall.shape[:2] == (bed.shape[1], bed.shape[0]), "recrop aplica el giro de 90°")

    w.close()
    print("\nFALLOS:", FAILS)
    return FAILS


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
