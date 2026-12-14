"""«No volver a mostrar» en TODOS los avisos de la aplicación.

Se instala una vez al arrancar (main.py): cualquier QMessageBox —los estáticos information/warning/question/
critical y los construidos a mano— lleva la casilla. Si se marca:
  · un aviso no vuelve a aparecer;
  · una pregunta recuerda la respuesta elegida y la usa sola las próximas veces.
Los avisos se identifican por título + texto con los números quitados (así «3 páginas» y «5 páginas» son el
mismo aviso). «Restablecer avisos ocultos» (menú Configuración) los vuelve a mostrar todos."""
from __future__ import annotations

import hashlib
import re

from PySide6.QtWidgets import QCheckBox, QMessageBox

PREFIX = "avisos_ocultos/"
_state = {"settings": None, "installed": False}
_orig_exec = QMessageBox.exec


def _key(title, text):
    norm = re.sub(r"\d+([.,]\d+)?", "#", f"{title}\n{text}")
    norm = re.sub(r"«[^»]*»", "«…»", norm)  # nombres de archivo/página variables
    return PREFIX + hashlib.md5(norm.encode("utf-8")).hexdigest()[:16]


def hidden_count(settings):
    settings.beginGroup(PREFIX.rstrip("/"))
    n = len(settings.childKeys())
    settings.endGroup()
    return n


def reset_hidden(settings):
    settings.beginGroup(PREFIX.rstrip("/"))
    settings.remove("")
    settings.endGroup()


def _exec(self):
    s = _state["settings"]
    if s is None:
        return _orig_exec(self)
    key = _key(self.windowTitle(), self.text())
    stored = s.value(key)
    if stored is not None:  # oculto: se responde solo, como la última vez
        try:
            code, label = str(stored).split("|", 1)
        except ValueError:
            code, label = str(stored), ""
        for b in self.buttons():
            if label and b.text() == label:
                b.click()  # para quien consulte clickedButton()
                break
        return int(code)
    if self.checkBox() is None:
        cb = QCheckBox("No volver a mostrar este aviso", self)  # (con padre: si no, Python la libera antes)
        self._no_more_cb = cb
        self.setCheckBox(cb)
    r = _orig_exec(self)
    cb = self.checkBox()
    if cb is not None and cb.isChecked():
        clicked = self.clickedButton()
        code = int(self.standardButton(clicked)) if clicked is not None and int(self.standardButton(clicked)) \
            else int(r)
        s.setValue(key, f"{code}|{clicked.text() if clicked is not None else ''}")
    return r


def _static(icon, default_buttons):
    def f(parent, title, text, buttons=None, defaultButton=None):
        box = QMessageBox(icon, title, text, buttons if buttons is not None else default_buttons, parent)
        if defaultButton is not None:
            box.setDefaultButton(defaultButton)
        r = box.exec()
        try:
            return QMessageBox.StandardButton(int(r))
        except ValueError:
            return r
    return staticmethod(f)


def install(settings):
    """Activa la casilla en todos los avisos (llamar una vez, con el QSettings de la app)."""
    _state["settings"] = settings
    if _state["installed"]:
        return
    _state["installed"] = True
    QMessageBox.exec = _exec
    QMessageBox.information = _static(QMessageBox.Information, QMessageBox.Ok)
    QMessageBox.warning = _static(QMessageBox.Warning, QMessageBox.Ok)
    QMessageBox.critical = _static(QMessageBox.Critical, QMessageBox.Ok)
    QMessageBox.question = _static(QMessageBox.Question, QMessageBox.Yes | QMessageBox.No)
