"""«No volver a mostrar» en los avisos: python -m tests.test_dialogs"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tests  # noqa: E402,F401
from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from scanstudio.gui import dialogs  # noqa: E402

FAILS = 0


def check(c, msg):
    global FAILS
    print(("OK   " if c else "FAIL ") + msg)
    FAILS += 0 if c else 1


def main():
    app = QApplication(sys.argv)  # noqa: F841
    s = QSettings("ScanStudio", "ScanStudioV39_pruebas_avisos")
    s.clear()
    dialogs.install(s)
    shown = []
    user = {"answer": QMessageBox.No, "hide": True, "custom": None}

    def fake_exec(box):  # «el usuario»: ve el aviso, marca la casilla (o no) y responde
        shown.append((box.windowTitle(), box.text(), box.checkBox() is not None))
        if box.checkBox() is not None:
            box.checkBox().setChecked(user["hide"])
        if user["custom"]:
            b = [b for b in box.buttons() if b.text() == user["custom"]][0]
            b.click()
            return 2
        b = box.button(user["answer"]) or box.button(QMessageBox.Ok)
        b.click()
        return int(box.standardButton(b))
    dialogs._orig_exec = fake_exec

    r = QMessageBox.question(None, "ScanStudio", "Hay 3 página(s) sin guardar. ¿Salir y descartarlas?")
    check(r == QMessageBox.No and shown and shown[-1][2], "la pregunta lleva la casilla «No volver a mostrar»")
    n = len(shown)
    r = QMessageBox.question(None, "ScanStudio", "Hay 7 página(s) sin guardar. ¿Salir y descartarlas?")
    check(len(shown) == n and r == QMessageBox.No, "oculta: ya no aparece y repite la respuesta elegida (No)")
    user["hide"] = False
    QMessageBox.information(None, "ScanStudio", "Guardado: C:\\x.pdf")
    QMessageBox.information(None, "ScanStudio", "Guardado: C:\\x.pdf")
    check(len(shown) == n + 2, "sin marcar la casilla, el aviso se sigue mostrando")
    # cuadro construido a mano con botones propios
    user["hide"], user["custom"] = True, "Mostrar en carpeta"

    def custom_box():
        box = QMessageBox()
        box.setWindowTitle("ScanStudio")
        box.setText("6 archivos guardados en C:\\Fotos")
        btn = box.addButton("Mostrar en carpeta", QMessageBox.ActionRole)
        box.addButton(QMessageBox.Ok)
        box.exec()
        return box.clickedButton() is btn
    check(custom_box() is True, "cuadro propio: responde normalmente")
    n = len(shown)
    check(custom_box() is True and len(shown) == n, "cuadro propio oculto: repite el botón elegido sin mostrarse")
    check(dialogs.hidden_count(s) == 2, f"{dialogs.hidden_count(s)} avisos ocultos")
    dialogs.reset_hidden(s)
    user["custom"] = None
    QMessageBox.question(None, "ScanStudio", "Hay 3 página(s) sin guardar. ¿Salir y descartarlas?")
    check(len(shown) == n + 1 and dialogs.hidden_count(s) == 1, "«Restablecer avisos ocultos» los vuelve a mostrar")
    s.clear()
    print("\nFALLOS:", FAILS)
    return FAILS


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
