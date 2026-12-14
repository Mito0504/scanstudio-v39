"""Ventana «Comprimir archivos»: elegir el peso máximo del archivo final y obtener la mejor calidad que cabe."""
from __future__ import annotations

import os

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
                               QProgressBar, QPushButton, QVBoxLayout)

from .. import compress, export, importer
from .widgets import TaskManager

# atajos habituales (portales de trámites, correo, mensajería)
PRESETS = [("500 KB", 500, "KB"), ("1 MB", 1, "MB"), ("2 MB", 2, "MB"), ("5 MB", 5, "MB"), ("10 MB", 10, "MB"),
           ("20 MB (correo)", 20, "MB")]


class CompressDialog(QDialog):
    def __init__(self, parent=None, tasks: TaskManager | None = None, settings: QSettings | None = None):
        super().__init__(parent)
        self.setWindowTitle("Comprimir archivos")
        self.resize(880, 560)
        self.setAcceptDrops(True)
        self.tasks = tasks or TaskManager(self)
        self.settings = settings or QSettings("ScanStudio", os.environ.get("SCANSTUDIO_SETTINGS", "ScanStudioV39"))
        self._busy = False
        self.result = None
        lay = QHBoxLayout(self)

        left = QVBoxLayout()
        left.addWidget(QLabel("<b>Archivos</b> · imágenes y PDF. Arrástrelos aquí."))
        self.files = QListWidget()
        self.files.setSelectionMode(QListWidget.ExtendedSelection)
        left.addWidget(self.files, 1)
        row = QHBoxLayout()
        self.add_btn = QPushButton("Añadir archivos…")
        self.add_dir_btn = QPushButton("Añadir carpeta…")
        self.remove_btn = QPushButton("Quitar")
        for b in (self.add_btn, self.add_dir_btn, self.remove_btn):
            row.addWidget(b)
        left.addLayout(row)
        self.count_lbl = QLabel()
        left.addWidget(self.count_lbl)
        lay.addLayout(left, 3)

        right = QVBoxLayout()
        g = QGroupBox("Peso máximo del archivo final")
        f = QFormLayout(g)
        sz = QHBoxLayout()
        self.size_sp = QDoubleSpinBox()
        self.size_sp.setDecimals(1)
        self.size_sp.setRange(0.1, 100000)
        self.unit_cb = QComboBox()
        self.unit_cb.addItems(list(compress.UNITS))
        sz.addWidget(self.size_sp, 1)
        sz.addWidget(self.unit_cb)
        f.addRow("Máximo", sz)
        pr = QHBoxLayout()
        pr.setSpacing(4)
        for label, v, u in PRESETS[:4]:
            b = QPushButton(label)
            b.setObjectName("flat")
            b.clicked.connect(lambda _=False, v=v, u=u: self._set_size(v, u))
            pr.addWidget(b)
        f.addRow("", pr)
        self.one_chk = QCheckBox("Unir todo en un solo PDF\n(el PDF completo no supera el peso máximo)")
        f.addRow(self.one_chk)
        self.one_name = QLineEdit("Documento comprimido")
        f.addRow("Nombre del PDF", self.one_name)
        self.fmt_cb = QComboBox()
        self.fmt_cb.addItem("JPEG (compatible con todo)", "jpg")
        self.fmt_cb.addItem("WebP (más ligero)", "webp")
        if export.jxl_available():
            self.fmt_cb.addItem("JPEG XL (el más ligero)", "jxl")
        f.addRow("Imágenes como", self.fmt_cb)
        self.gray_chk = QCheckBox("Pasar a escala de grises\n(documentos sin color: mucho más ligeros)")
        f.addRow(self.gray_chk)
        right.addWidget(g)
        hint = QLabel("Se busca la mejor calidad que cabe: primero se baja la compresión y sólo si no basta se reduce "
                      "la resolución. En los PDF se conservan el texto buscable y los vectores. El original no se "
                      "modifica: se guarda «nombre (comprimido)».")
        hint.setWordWrap(True)
        hint.setObjectName("secondary")
        right.addWidget(hint)

        g4 = QGroupBox("Destino")
        f4 = QHBoxLayout(g4)
        self.out_dir = QLineEdit(self.settings.value("comprimir/destino", "", str) or
                                 os.path.join(os.path.expanduser("~"), "Documents", "ScanStudio", "Comprimidos"))
        self.out_btn = QPushButton("…")
        self.out_btn.setFixedWidth(32)
        f4.addWidget(self.out_dir, 1)
        f4.addWidget(self.out_btn)
        right.addWidget(g4)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        right.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.hide()
        right.addWidget(self.progress)
        right.addStretch(1)
        b = QHBoxLayout()
        self.cancel_btn = QPushButton("Cerrar")
        self.go_btn = QPushButton("Comprimir")
        self.go_btn.setObjectName("primary")
        self.go_btn.setMinimumHeight(34)
        b.addWidget(self.cancel_btn)
        b.addWidget(self.go_btn, 1)
        right.addLayout(b)
        lay.addLayout(right, 2)

        self.add_btn.clicked.connect(self._add_files)
        self.add_dir_btn.clicked.connect(self._add_dir)
        self.remove_btn.clicked.connect(self._remove)
        self.out_btn.clicked.connect(self._pick_out)
        self.go_btn.clicked.connect(self.start)
        self.cancel_btn.clicked.connect(self._cancel_or_close)
        self.one_chk.toggled.connect(lambda _on: self._refresh())
        self._set_size(self.settings.value("comprimir/valor", 2.0, float),
                       self.settings.value("comprimir/unidad", "MB", str))
        k = self.fmt_cb.findData(self.settings.value("comprimir/formato", "jpg", str))
        if k >= 0:
            self.fmt_cb.setCurrentIndex(k)
        self._refresh()

    # ---- archivos
    def add_paths(self, paths):
        have = set(self.paths())
        for p in paths:
            p = os.path.normpath(p)
            if p in have or not (os.path.isdir(p) or importer.is_supported(p)):
                continue
            label = os.path.basename(p) or p
            if os.path.isfile(p):
                label += f"  ·  {compress.human(os.path.getsize(p))}"
            it = QListWidgetItem(("📁 " if os.path.isdir(p) else "") + label)
            it.setToolTip(p)
            it.setData(Qt.UserRole, p)
            self.files.addItem(it)
            have.add(p)
        self._refresh()

    def paths(self):
        return [self.files.item(i).data(Qt.UserRole) for i in range(self.files.count())]

    def _add_files(self):
        pats = " ".join("*" + e for e in importer.IMPORT_EXTS)
        files, _ = QFileDialog.getOpenFileNames(self, "Archivos a comprimir", "", f"Imágenes y PDF ({pats})")
        self.add_paths(files)

    def _add_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Carpeta a comprimir (con subcarpetas)")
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

    def _set_size(self, v, unit):
        self.unit_cb.setCurrentText(unit if unit in compress.UNITS else "MB")
        self.size_sp.setValue(float(v))

    def max_bytes(self):
        return int(self.size_sp.value() * compress.UNITS[self.unit_cb.currentText()])

    def _refresh(self):
        n = self.files.count()
        self.count_lbl.setText(f"{n} elemento(s)" if n else "Sin archivos todavía.")
        self.one_name.setEnabled(self.one_chk.isChecked())
        self.fmt_cb.setEnabled(not self.one_chk.isChecked())
        self.go_btn.setEnabled(n > 0 and not self._busy)

    # ---- compresión
    def options(self):
        return compress.Options(max_bytes=self.max_bytes(), out_dir=self.out_dir.text().strip(),
                                fmt=self.fmt_cb.currentData(), one_pdf=self.one_chk.isChecked(),
                                one_name=self.one_name.text().strip() or "Documento comprimido",
                                gray=self.gray_chk.isChecked())

    def start(self):
        if self._busy or not self.files.count():
            return
        o = self.options()
        if not o.out_dir:
            QMessageBox.information(self, "Comprimir", "Elija la carpeta de destino.")
            return
        if o.max_bytes < 10 * 1000:
            QMessageBox.information(self, "Comprimir", "El peso máximo debe ser de al menos 10 KB.")
            return
        self.settings.setValue("comprimir/destino", o.out_dir)
        self.settings.setValue("comprimir/valor", self.size_sp.value())
        self.settings.setValue("comprimir/unidad", self.unit_cb.currentText())
        self.settings.setValue("comprimir/formato", o.fmt)
        self._busy = True
        self.progress.setValue(0)
        self.progress.show()
        self.cancel_btn.setText("Cancelar")
        self._refresh()
        self._opts = o
        self.tasks.run(compress.compress, self.paths(), o, on_done=self._done, on_error=self._failed,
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
        lines, over = [], 0
        for src, out, a, b, info in res["items"][:15]:
            name = os.path.basename(src) if os.path.exists(src) else src
            how = "copiado (ya cabía)" if info.get("copied") else (
                "sin imágenes que comprimir" if info.get("no_images") else
                f"calidad {info['q']}" + (f", resolución {round(info['scale'] * 100)} %" if info["scale"] < 0.999
                                          else ""))
            mark = "" if info["ok"] else "  ⚠ no cabe"
            over += 0 if info["ok"] else 1
            lines.append(f"• {name}: {compress.human(a)} → {compress.human(b)} ({how}){mark}")
        limit = compress.human(self._opts.max_bytes)
        msg = f"Listo: {len(res['items'])} archivo(s) con un máximo de {limit} en «{self._opts.out_dir}».\n\n"
        msg += "\n".join(lines)
        if over:
            msg += f"\n\n{over} archivo(s) no caben en {limit} ni con la calidad y resolución mínimas."
        notes = [f"• {a}: {b}" for a, b in res["failed"][:10]] + [f"• {x}" for x in self._opts.errors[:6]]
        if notes:
            msg += "\n\nAvisos:\n" + "\n".join(notes)
        self.status.setText(msg.split("\n")[0])
        box = QMessageBox(QMessageBox.Information, "Comprimir archivos", msg, parent=self)
        open_btn = box.addButton("Abrir carpeta", QMessageBox.AcceptRole)
        box.addButton("Cerrar", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is open_btn:
            os.startfile(self._opts.out_dir)  # noqa: S606

    def _failed(self, msg):
        self._finish()
        self.status.setText(msg)
        if "cancelad" not in msg.lower():
            QMessageBox.warning(self, "Comprimir archivos", msg)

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
