"""Ventana «Convertir archivos»: suite de conversión por lotes (formatos, tamaño, color, PDF, OCR)."""
from __future__ import annotations

import os

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QProgressBar,
                               QPushButton, QSlider, QSpinBox, QVBoxLayout)

from .. import convert, export, importer
from .widgets import TaskManager


class ConvertDialog(QDialog):
    def __init__(self, parent=None, tasks: TaskManager | None = None, settings: QSettings | None = None):
        super().__init__(parent)
        self.setWindowTitle("Convertir archivos")
        self.resize(900, 620)
        self.setAcceptDrops(True)
        self.tasks = tasks or TaskManager(self)
        self.settings = settings or QSettings("ScanStudio", os.environ.get("SCANSTUDIO_SETTINGS", "ScanStudioV39"))
        self._busy = False
        self.result = None
        lay = QHBoxLayout(self)

        # ---- archivos
        left = QVBoxLayout()
        left.addWidget(QLabel("<b>Archivos</b> · imágenes (TIFF, PNG, JPEG, WebP, JPEG 2000, JPEG XL, BMP, GIF…) y "
                              "PDF. Arrástrelos aquí."))
        self.files = QListWidget()
        self.files.setSelectionMode(QListWidget.ExtendedSelection)
        left.addWidget(self.files, 1)
        row = QHBoxLayout()
        self.add_btn = QPushButton("Añadir archivos…")
        self.add_dir_btn = QPushButton("Añadir carpeta…")
        self.remove_btn = QPushButton("Quitar")
        self.clear_btn = QPushButton("Vaciar")
        for b in (self.add_btn, self.add_dir_btn, self.remove_btn, self.clear_btn):
            row.addWidget(b)
        left.addLayout(row)
        self.count_lbl = QLabel()
        left.addWidget(self.count_lbl)
        lay.addLayout(left, 3)

        # ---- opciones
        right = QVBoxLayout()
        g = QGroupBox("Convertir a")
        f = QFormLayout(g)
        self.fmt_cb = QComboBox()
        for k, name, _e in convert.OUTPUTS:
            if k == "jxl" and not export.jxl_available():
                continue
            self.fmt_cb.addItem(name, k)
        f.addRow("Formato", self.fmt_cb)
        q = QHBoxLayout()
        self.quality = QSlider(Qt.Horizontal)
        self.quality.setRange(30, 100)
        self.quality.setValue(90)
        self.quality_lbl = QLabel("90")
        q.addWidget(self.quality, 1)
        q.addWidget(self.quality_lbl)
        f.addRow("Calidad", q)
        self.one_name = QLineEdit("Documento unido")
        f.addRow("Nombre del PDF", self.one_name)
        self.pages = QLineEdit()
        self.pages.setPlaceholderText("todas  (p. ej. 1-3, 5, 8-)")
        f.addRow("Páginas", self.pages)
        right.addWidget(g)

        g2 = QGroupBox("Imagen")
        f2 = QFormLayout(g2)
        self.size_cb = QComboBox()
        self.size_cb.addItem("Igual que el original", "keep")
        self.size_cb.addItem("Resolución (ppp)…", "dpi")
        self.size_cb.addItem("Lado mayor máximo (px)…", "max")
        self.size_cb.addItem("Porcentaje…", "pct")
        self.size_val = QSpinBox()
        self.size_val.setRange(1, 100000)
        f2.addRow("Tamaño", self.size_cb)
        f2.addRow("", self.size_val)
        self.color_cb = QComboBox()
        self.color_cb.addItem("Igual que el original", "keep")
        self.color_cb.addItem("Escala de grises", "gray")
        self.color_cb.addItem("Blanco y negro (documentos)", "bw")
        f2.addRow("Color", self.color_cb)
        self.to8 = QCheckBox("Reducir 16 bits a 8 bits (archivos más ligeros)")
        f2.addRow(self.to8)
        right.addWidget(g2)

        g3 = QGroupBox("Texto (OCR)")
        f3 = QFormLayout(g3)
        self.ocr_chk = QCheckBox("PDF con texto buscable")
        self.lang_cb = QComboBox()
        for lang in export.ocr_languages():
            self.lang_cb.addItem(lang, lang)
        has_ocr = bool(export.ocr_engines())
        self.ocr_chk.setEnabled(has_ocr)
        if not has_ocr:
            self.ocr_chk.setToolTip("No hay un motor OCR instalado (Tesseract / OCRmyPDF).")
        f3.addRow(self.ocr_chk)
        f3.addRow("Idioma", self.lang_cb)
        right.addWidget(g3)

        g4 = QGroupBox("Destino")
        f4 = QHBoxLayout(g4)
        self.out_dir = QLineEdit(self.settings.value("convertir/destino", "", str) or
                                 os.path.join(os.path.expanduser("~"), "Documents", "ScanStudio", "Convertidos"))
        self.out_btn = QPushButton("…")
        self.out_btn.setFixedWidth(32)
        f4.addWidget(self.out_dir, 1)
        f4.addWidget(self.out_btn)
        right.addWidget(g4)
        self.status = QLabel("Nunca se sobrescribe: si el nombre existe se guarda como «nombre (2)».")
        self.status.setWordWrap(True)
        right.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.hide()
        right.addWidget(self.progress)
        right.addStretch(1)
        b = QHBoxLayout()
        self.cancel_btn = QPushButton("Cerrar")
        self.go_btn = QPushButton("Convertir")
        self.go_btn.setObjectName("primary")
        self.go_btn.setMinimumHeight(34)
        b.addWidget(self.cancel_btn)
        b.addWidget(self.go_btn, 1)
        right.addLayout(b)
        lay.addLayout(right, 2)

        self.add_btn.clicked.connect(self._add_files)
        self.add_dir_btn.clicked.connect(self._add_dir)
        self.remove_btn.clicked.connect(self._remove)
        self.clear_btn.clicked.connect(lambda: (self.files.clear(), self._refresh()))
        self.out_btn.clicked.connect(self._pick_out)
        self.go_btn.clicked.connect(self.start)
        self.cancel_btn.clicked.connect(self._cancel_or_close)
        self.quality.valueChanged.connect(lambda v: self.quality_lbl.setText(str(v)))
        self.fmt_cb.currentIndexChanged.connect(lambda _i: self._refresh())
        self.size_cb.currentIndexChanged.connect(lambda _i: self._refresh())
        self.ocr_chk.toggled.connect(lambda _on: self._refresh())
        fmt = self.settings.value("convertir/formato", "jpg", str)
        k = self.fmt_cb.findData(fmt)
        if k >= 0:
            self.fmt_cb.setCurrentIndex(k)
        self._refresh()

    # ---- archivos
    def add_paths(self, paths):
        have = {self.files.item(i).data(Qt.UserRole) for i in range(self.files.count())}
        for p in paths:
            p = os.path.normpath(p)
            if p in have:
                continue
            if os.path.isdir(p) or importer.is_supported(p):
                it = QListWidgetItem(("📁 " if os.path.isdir(p) else "") + os.path.basename(p) or p)
                it.setToolTip(p)
                it.setData(Qt.UserRole, p)
                self.files.addItem(it)
                have.add(p)
        self._refresh()

    def paths(self):
        return [self.files.item(i).data(Qt.UserRole) for i in range(self.files.count())]

    def _add_files(self):
        pats = " ".join("*" + e for e in importer.IMPORT_EXTS)
        files, _ = QFileDialog.getOpenFileNames(self, "Archivos a convertir", "", f"Imágenes y PDF ({pats})")
        self.add_paths(files)

    def _add_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Carpeta a convertir (con subcarpetas)")
        if d:
            self.add_paths([d])

    def _remove(self):
        for it in self.files.selectedItems():
            self.files.takeItem(self.files.row(it))
        self._refresh()

    def _pick_out(self):
        d = QFileDialog.getExistingDirectory(self, "Carpeta de destino", self.out_dir.text())
        if d:
            self.out_dir.setText(d)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        self.add_paths([u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()])

    def _refresh(self):
        fmt = self.fmt_cb.currentData()
        n = self.files.count()
        self.count_lbl.setText(f"{n} elemento(s)" if n else "Sin archivos todavía.")
        self.quality.setEnabled(fmt in ("jpg", "webp", "jxl", "pdf", "pdf_one"))
        self.one_name.setEnabled(fmt == "pdf_one")
        ocr_fmt = fmt in ("pdf", "pdf_one")
        self.ocr_chk.setVisible(ocr_fmt)
        self.lang_cb.setEnabled((ocr_fmt and self.ocr_chk.isChecked()) or fmt == "txt")
        mode = self.size_cb.currentData()
        self.size_val.setEnabled(mode != "keep")
        if mode == "dpi":
            self.size_val.setSuffix(" ppp")
            self.size_val.setValue(self.size_val.value() if 50 <= self.size_val.value() <= 4800 else 300)
        elif mode == "max":
            self.size_val.setSuffix(" px")
            self.size_val.setValue(self.size_val.value() if self.size_val.value() >= 200 else 3000)
        elif mode == "pct":
            self.size_val.setSuffix(" %")
            self.size_val.setValue(self.size_val.value() if self.size_val.value() <= 400 else 50)
        self.go_btn.setEnabled(n > 0 and not self._busy)

    # ---- conversión
    def options(self):
        o = convert.Options(fmt=self.fmt_cb.currentData(), out_dir=self.out_dir.text().strip(),
                            quality=self.quality.value(), color=self.color_cb.currentData(),
                            to8=self.to8.isChecked(), one_name=self.one_name.text().strip() or "Documento unido",
                            pages=self.pages.text().strip())
        mode, v = self.size_cb.currentData(), self.size_val.value()
        if mode == "dpi":
            o.dpi = v
        elif mode == "max":
            o.max_side = v
        elif mode == "pct":
            o.scale = v / 100.0
        if (o.fmt in ("pdf", "pdf_one") and self.ocr_chk.isChecked()) or o.fmt == "txt":
            o.ocr = {"engine": "auto", "lang": self.lang_cb.currentData() or ""}
        return o

    def start(self):
        if self._busy or not self.files.count():
            return
        o = self.options()
        if not o.out_dir:
            QMessageBox.information(self, "Convertir", "Elija la carpeta de destino.")
            return
        try:
            convert.parse_pages(o.pages, 9999)
        except ValueError:
            QMessageBox.information(self, "Convertir", "Páginas no válidas: use por ejemplo «1-3, 5, 8-».")
            return
        self.settings.setValue("convertir/destino", o.out_dir)
        self.settings.setValue("convertir/formato", o.fmt)
        self._busy = True
        self.progress.setValue(0)
        self.progress.show()
        self.cancel_btn.setText("Cancelar")
        self._refresh()
        self._opts = o
        self.tasks.run(convert.convert, self.paths(), o, on_done=self._done, on_error=self._failed,
                       on_progress=self._progress)

    def _progress(self, msg, frac):
        self.status.setText(msg)
        if frac >= 0:
            self.progress.setValue(int(frac * 100))

    def _finish(self):
        self._busy = False
        self.progress.hide()
        self.cancel_btn.setText("Cerrar")
        self._refresh()

    def _done(self, res):
        self._finish()
        self.result = res
        n = len(res["out"])
        msg = f"Listo: {n} archivo(s) creado(s) a partir de {res['pages']} página(s) en «{self._opts.out_dir}»."
        notes = [f"• {a}: {b}" for a, b in res["failed"][:12]] + [f"• {x}" for x in self._opts.errors[:6]]
        if notes:
            msg += "\n\nAvisos:\n" + "\n".join(notes)
        self.status.setText(msg.split("\n")[0])
        box = QMessageBox(QMessageBox.Information, "Convertir archivos", msg, parent=self)
        open_btn = box.addButton("Abrir carpeta", QMessageBox.AcceptRole)
        box.addButton("Cerrar", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is open_btn:
            os.startfile(self._opts.out_dir)  # noqa: S606

    def _failed(self, msg):
        self._finish()
        self.status.setText(msg)
        if "cancelad" not in msg.lower():
            QMessageBox.warning(self, "Convertir archivos", msg)

    def _cancel_or_close(self):
        if self._busy:
            from ..proc import CANCEL
            CANCEL.set()
            self.status.setText("Cancelando…")
            return
        self.reject()

    def reject(self):
        if self._busy:
            return
        super().reject()
