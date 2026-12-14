"""Escanear sólo las zonas de recorte: python -m tests.test_zones"""
import os
import sys
import time

sys.coinit_flags = 2
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from scanstudio import v39  # noqa: E402
from scanstudio.gui import main_window as mw  # noqa: E402
from scanstudio.scanner import ScanRequest  # noqa: E402

QMessageBox.warning = staticmethod(lambda *a, **k: print("   (aviso):", str(a[2])[:100]))
FAILS = 0


def check(c, msg):
    global FAILS
    print(("OK   " if c else "FAIL ") + msg)
    FAILS += 0 if c else 1


def main():
    app = QApplication(sys.argv)
    w = mw.MainWindow()
    w.show()

    def wait(cond, t=120):
        t0 = time.time()
        while not cond():
            app.processEvents()
            time.sleep(0.03)
            if time.time() - t0 > t:
                raise TimeoutError

    wait(lambda: not w.tasks.busy)
    sim = [i for i, b in enumerate(w.backends) if b.is_simulator][0]
    w.device_cb.setCurrentIndex(sim)
    wait(lambda: not w.tasks.busy)
    w.caps = {"max_dpi": 9600, "min_dpi": 50, "depth16": True, "optical_dpi": 4800}  # el plan, como en el V39
    w.autosave_chk.setChecked(False)
    w.orient_chk.setChecked(False)
    w.area_cb.setCurrentIndex(w.area_cb.findData("multi"))
    w.dpi_cb.setCurrentIndex(w.dpi_cb.findData(1200))
    w.color_cb.setCurrentIndex(w.color_cb.findData("color"))
    w.preview_img = None
    seen = {"jobs": []}
    real_run = w.tasks.run

    def spy(fn, *a, **k):
        seen["jobs"].append(getattr(fn, "__name__", "lambda"))
        if getattr(fn, "__name__", "") == "zones_scan_job":
            seen["areas"] = [r.area_mm for r in a[1]]
        return real_run(fn, *a, **k)
    w.tasks.run = spy
    # --- PREDETERMINADO: varias imágenes -> página general + recorte de cada una + original en «Originales»
    import tempfile
    out = tempfile.mkdtemp(prefix="zonas_")
    w.folder_edit.setText(out)
    w.zones_chk.setChecked(False)
    n0 = w.batch.count()
    w._scan()
    wait(lambda: w.batch.count() > n0 and not w._busy_flag)
    wait(lambda: not w.tasks.busy)
    orig_dir = os.path.join(out, "Originales")
    originals = os.listdir(orig_dir) if os.path.isdir(orig_dir) else []
    check("scan_job" in seen["jobs"] and "zones_scan_job" not in seen["jobs"] and w.batch.count() - n0 == 2,
          f"predeterminado: UNA pasada de la página general y 2 fotos recortadas ({seen['jobs']})")
    check(len(originals) >= 1, f"el original de la página se guarda aparte en «Originales» ({originals})")
    # --- opción «escanear sólo cada zona»
    w.zones_chk.setChecked(True)
    seen["jobs"] = []
    w.preview_img = None
    n0 = w.batch.count()
    w._scan()  # sin vista previa: debe hacer una vista previa rápida y luego escanear sólo las zonas
    wait(lambda: w.batch.count() > n0 and not w._busy_flag)
    check(seen["jobs"][0] == "preview_job" and "zones_scan_job" in seen["jobs"],
          f"vista previa automática y luego escaneo por zonas ({seen['jobs']})")
    areas = seen.get("areas", [])
    bed_area = v39.BED_W_MM * v39.BED_H_MM
    scanned = sum(a[2] * a[3] for a in areas)
    lines = sum(a[3] for a in areas)
    check(len(areas) == 2 and lines < v39.BED_H_MM * 0.7,
          f"sólo zonas: {len(areas)} pasadas, {lines:.0f} mm de recorrido de {v39.BED_H_MM:.0f} mm "
          f"({100 * scanned / bed_area:.0f} % de la superficie de la cama)")
    check(w.batch.count() - n0 == 2, f"2 fotos recortadas ({w.batch.count() - n0})")
    full = v39.estimate_seconds(v39.BED_H_MM, 1200)
    zones = sum(v39.estimate_seconds(a[3], 1200) for a in areas)
    print(f"     tiempo estimado a 1200 ppp: cama completa {v39.human_time(full)} → zonas {v39.human_time(zones)}")
    # selección manual: sólo el área marcada
    w.area_cb.setCurrentIndex(w.area_cb.findData("selection"))
    w.view._sel_norm = (0.2, 0.3, 0.3, 0.2)
    w._last_sel = (0.2, 0.3, 0.3, 0.2)
    req = ScanRequest(dpi=1200, area_mm=w._area_mm())
    check(req.area_mm is not None and abs(req.area_mm[2] - 0.3 * v39.BED_W_MM) < 1,
          f"selección manual: sólo {req.area_mm[2]:.0f} × {req.area_mm[3]:.0f} mm")
    for p in w._pages():
        p.saved_path = "x"
    w.close()
    print("\nFALLOS:", FAILS)
    return FAILS


if __name__ == "__main__":
    sys.exit(main())
