"""Imágenes encontradas en las páginas recién escaneadas: cuáles extraer y con qué calidad (un solo escaneo)."""
from __future__ import annotations

import cv2
import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QGridLayout, QLabel,
                               QScrollArea, QVBoxLayout, QWidget)

DPI_CHOICES = [(300, "300 ppp (pantalla)"), (600, "600 ppp (recomendado para impresos)"),
               (1200, "1200 ppp (máximo detalle)"), (2400, "2400 ppp (ampliación)")]


def _pixmap(img, side=220):
    a = img
    if a.dtype != np.uint8:
        a = (a >> 8).astype(np.uint8) if a.dtype == np.uint16 else np.clip(a, 0, 255).astype(np.uint8)
    if a.ndim == 2:
        a = cv2.cvtColor(a, cv2.COLOR_GRAY2BGR)
    h, w = a.shape[:2]
    f = side / max(h, w)
    a = cv2.resize(a, (max(1, int(w * f)), max(1, int(h * f))), interpolation=cv2.INTER_AREA)
    a = np.ascontiguousarray(cv2.cvtColor(a[..., :3], cv2.COLOR_BGR2RGB))
    q = QImage(a.data, a.shape[1], a.shape[0], a.strides[0], QImage.Format_RGB888)
    return QPixmap.fromImage(q.copy())


class FiguresDialog(QDialog):
    """items: [(miniatura BGR, texto)]."""

    def __init__(self, parent, items, dpi=600, descreen=True, rescan=True):
        super().__init__(parent)
        self.setWindowTitle("Imágenes encontradas en las páginas")
        lay = QVBoxLayout(self)
        n = len(items)
        msg = QLabel((f"Se encontr{'aron' if n != 1 else 'ó'} <b>{n} imagen{'es' if n != 1 else ''}</b>. "
                      + ("Se vuelve a escanear <b>sólo la zona donde están</b> (un único escaneo para todas), "
                         "con la calidad que elija. <b>No mueva el libro.</b>" if rescan else
                         "Se recortan de la página escaneada.")
                      + "<br>Cada imagen se guarda como master (PDF + JPEG XL) y copia de producción (PNG), con los "
                        "datos del libro del que sale."))
        msg.setWordWrap(True)
        lay.addWidget(msg)
        grid = QGridLayout()
        self.checks = []
        for k, (thumb, text) in enumerate(items):
            box = QVBoxLayout()
            pic = QLabel()
            pic.setPixmap(_pixmap(thumb))
            pic.setAlignment(Qt.AlignCenter)
            cb = QCheckBox(text)
            cb.setChecked(True)
            self.checks.append(cb)
            w = QWidget()
            box.addWidget(pic)
            box.addWidget(cb)
            w.setLayout(box)
            grid.addWidget(w, k // 3, k % 3)
        inner = QWidget()
        inner.setLayout(grid)
        sc = QScrollArea()
        sc.setWidget(inner)
        sc.setWidgetResizable(True)
        sc.setMinimumSize(min(3, n) * 250 + 30, 300 if n <= 3 else 560)
        lay.addWidget(sc)
        form = QFormLayout()
        self.dpi_cb = QComboBox()
        for v, t in DPI_CHOICES:
            self.dpi_cb.addItem(t, v)
        self.dpi_cb.setCurrentIndex(max(0, self.dpi_cb.findData(dpi)))
        self.dpi_cb.setEnabled(rescan)
        form.addRow("Calidad:", self.dpi_cb)
        self.descreen_chk = QCheckBox("Quitar la trama de impresión (fotos de libros y revistas)")
        self.descreen_chk.setChecked(descreen)
        form.addRow(self.descreen_chk)
        self.always_chk = QCheckBox("En adelante, extraer siempre sin preguntar (con esta calidad)")
        form.addRow(self.always_chk)
        lay.addLayout(form)
        bb = QDialogButtonBox()
        ok = bb.addButton("Extraer las imágenes", QDialogButtonBox.AcceptRole)
        bb.addButton("Ahora no", QDialogButtonBox.RejectRole)
        ok.setDefault(True)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def selected(self):
        return [k for k, cb in enumerate(self.checks) if cb.isChecked()]
