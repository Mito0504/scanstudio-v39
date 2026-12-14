"""Diálogo al guardar: datos de archivo (se incrustan en el mismo archivo, sin copias) y, si alguna página ya se
guardó y se modificó después, si se sobrescribe el archivo anterior o se guarda como nuevo."""
import os

from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QGroupBox, QLabel,
                               QLineEdit, QPlainTextEdit, QRadioButton, QVBoxLayout)

from ..metadata import FIELDS


class SaveDialog(QDialog):
    def __init__(self, parent, n_pages, folder, formats, meta, changed_saved=(), ask_meta=True):
        """changed_saved: rutas ya guardadas de páginas modificadas después (vacío si no hay)."""
        super().__init__(parent)
        self.setWindowTitle("Guardar")
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        what = f"{n_pages} página{'s' if n_pages != 1 else ''}"
        info = QLabel(f"<b>Guardar {what}</b> en {', '.join(f.upper() for f in formats)}<br>"
                      f"<span style='color:gray'>{folder}</span>")
        info.setWordWrap(True)
        lay.addWidget(info)
        self.overwrite = None
        if changed_saved:
            box = QGroupBox("Ya se había guardado y la ha modificado")
            v = QVBoxLayout(box)
            names = ", ".join(os.path.basename(p) for p in list(changed_saved)[:3])
            more = f" y {len(changed_saved) - 3} más" if len(changed_saved) > 3 else ""
            lbl = QLabel(f"{names}{more}")
            lbl.setWordWrap(True)
            v.addWidget(lbl)
            self.overwrite = QRadioButton("Sobrescribir el archivo anterior (con los cambios)")
            self.as_new = QRadioButton("Guardar como archivo nuevo (se conserva el anterior)")
            self.overwrite.setChecked(True)
            grp = QButtonGroup(self)
            grp.addButton(self.overwrite)
            grp.addButton(self.as_new)
            v.addWidget(self.overwrite)
            v.addWidget(self.as_new)
            lay.addWidget(box)
        self.edits = {}
        self.meta_box = None
        if ask_meta:
            self.meta_box = QGroupBox("Datos de archivo (opcional; se guardan dentro del mismo archivo)")
            f = QFormLayout(self.meta_box)
            for key, label in FIELDS:
                short = label.split(" (")[0]
                if key == "description":
                    w = QPlainTextEdit(meta.get(key, ""))
                    w.setFixedHeight(56)
                else:
                    w = QLineEdit(meta.get(key, ""))
                    hint = label[len(short):].strip(" ()")
                    if hint:
                        w.setPlaceholderText(hint)
                self.edits[key] = w
                f.addRow(short, w)
            if n_pages > 1:
                note = QLabel("Se aplican a todas las páginas que se guardan.")
                note.setStyleSheet("color: gray")
                f.addRow(note)
            lay.addWidget(self.meta_box)
        self.ask_chk = QCheckBox("Preguntar por los datos de archivo cada vez que guardo")
        self.ask_chk.setChecked(ask_meta)
        lay.addWidget(self.ask_chk)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Save).setText("Guardar")
        bb.button(QDialogButtonBox.Cancel).setText("Cancelar")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        first = next(iter(self.edits.values()), None)
        if first is not None:
            first.setFocus()

    def meta(self) -> dict:
        out = {}
        for k, w in self.edits.items():
            v = w.toPlainText() if isinstance(w, QPlainTextEdit) else w.text()
            out[k] = v.strip()
        return out

    def overwrite_chosen(self) -> bool:
        return bool(self.overwrite is not None and self.overwrite.isChecked())
