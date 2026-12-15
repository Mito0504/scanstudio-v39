"""Datos de un libro (título, autor, editorial, fecha): se piden al empezar a escanearlo y van a los metadatos
de todos sus archivos; el título y el autor, también al nombre del PDF."""
from __future__ import annotations

import re

from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QVBoxLayout)

FIELDS = [("title", "Título"), ("author", "Autor"), ("publisher", "Editorial / editor"),
          ("date", "Fecha (p. ej. 1951, 1951-07)")]


class BookInfoDialog(QDialog):
    def __init__(self, parent, info=None, first=True, cover=None, cover_dpi=1200):
        super().__init__(parent)
        self.setWindowTitle("Datos del libro")
        lay = QVBoxLayout(self)
        intro = QLabel("Estos datos se guardan en los metadatos del PDF (y de las imágenes que extraiga). "
                       "El título y el autor dan nombre al archivo. Puede dejarlos en blanco y completarlos "
                       "después con «Datos del libro…».")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        form = QFormLayout()
        self.edits = {}
        for key, label in FIELDS:
            e = QLineEdit((info or {}).get(key, ""))
            e.setMinimumWidth(320)
            form.addRow(label + ":", e)
            self.edits[key] = e
        lay.addLayout(form)
        self.cover_chk = None
        if first and cover is not None:
            self.cover_chk = QCheckBox(f"Empezar por la portada: escanearla a {cover_dpi} ppp y guardarla como "
                                       "imagen de archivo (al libro va una copia a la resolución de las páginas)")
            self.cover_chk.setChecked(bool(cover))
            lay.addWidget(self.cover_chk)
        bb = QDialogButtonBox()
        ok = bb.addButton("Empezar el libro" if first else "Guardar", QDialogButtonBox.AcceptRole)
        bb.addButton("Sin datos" if first else "Cancelar", QDialogButtonBox.RejectRole)
        ok.setDefault(True)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.edits["title"].setFocus()

    def cover(self):
        return bool(self.cover_chk is not None and self.cover_chk.isChecked())

    def info(self):
        return {k: e.text().strip() for k, e in self.edits.items() if e.text().strip()}


def page_meta(info):
    """Campos de metadatos de cada página a partir de los datos del libro."""
    info = info or {}
    out = {}
    if info.get("title"):
        out["title"] = info["title"]
    if info.get("author"):
        out["creator"] = info["author"]
    if info.get("publisher"):
        out["publisher"] = info["publisher"]
    if info.get("date"):
        out["date"] = info["date"]
    return out


def safe_name(s):
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", s or "")
    return re.sub(r"\s+", " ", s).strip(" .")[:150]


def file_name(info):
    """«Título - Autor» (o lo que haya); None sin título ni autor."""
    parts = [safe_name((info or {}).get(k, "")) for k in ("title", "author")]
    parts = [p for p in parts if p]
    return " - ".join(parts) or None


def average_size_mm(pages):
    """Tamaño medio (ancho, alto) en mm de las páginas (imagen y ppp), sin contar las que se apartan mucho de la
    mediana (una página mal recortada, una lámina desplegable…). Devuelve (ancho, alto, n) o None."""
    import numpy as np
    sizes = []
    for img, dpi in pages:
        if img is None or not dpi:
            continue
        h, w = img.shape[:2]
        sizes.append((w / dpi * 25.4, h / dpi * 25.4))
    if not sizes:
        return None
    a = np.array(sizes)
    med = np.median(a, axis=0)
    ok = np.all(np.abs(a - med) <= 0.08 * med, axis=1)
    sel = a[ok] if ok.any() else a
    w, h = sel.mean(axis=0)
    return float(w), float(h), int(len(sel))


def size_text(size):
    w, h, n = size
    return (f"{w / 10:.1f} × {h / 10:.1f} cm".replace(".", ",") +
            f" (ancho × alto; promedio de {n} página{'s' if n != 1 else ''} escaneada{'s' if n != 1 else ''})")
