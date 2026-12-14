"""Ver y editar el texto reconocido (OCR combinado) de cada página del lote.

A la izquierda la página con las palabras dudosas resaltadas (en las que los modelos no coincidieron); a la derecha
el texto, editable. Al moverse por el texto se marca la palabra en la página, y un clic en la página lleva a su
palabra en el texto. Los cambios se guardan en la página y, si ya se guardó un PDF con ese texto, también en él."""
from __future__ import annotations

import os

import html

from PySide6.QtCore import QEvent, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen, QPixmap, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QMenu, QMessageBox, QPlainTextEdit, QPushButton,
                               QSplitter, QTextEdit, QToolTip, QVBoxLayout, QWidget)

from .. import APP_NAME, ocr_combo, processing, spell
from .widgets import to_qimage

DOUBT = QColor(255, 170, 60, 110)
CURRENT = QColor(30, 120, 255)


class _PageCanvas(QWidget):
    """La página (con sus ajustes) con las cajas de las palabras dudosas y la palabra actual."""
    clicked = Signal(float, float)  # coordenadas en píxeles del resultado OCR

    def __init__(self):
        super().__init__()
        self.setMinimumSize(260, 300)
        self.pm = None
        self.size_ocr = (1, 1)
        self.doubt = []
        self.current = None
        self.setCursor(Qt.PointingHandCursor)

    def set_page(self, img, size_ocr, doubt):
        self.pm = QPixmap.fromImage(to_qimage(img, 1600)) if img is not None else None
        self.size_ocr = tuple(size_ocr or (1, 1))
        self.doubt = doubt
        self.current = None
        self.update()

    def _frame(self):
        if self.pm is None:
            return QRectF(), 1.0
        s = min(self.width() / self.pm.width(), self.height() / self.pm.height())
        w, h = self.pm.width() * s, self.pm.height() * s
        return QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h), s

    def _box(self, frame, b):
        kx = frame.width() / max(1, self.size_ocr[0])
        ky = frame.height() / max(1, self.size_ocr[1])
        return QRectF(frame.x() + b[0] * kx, frame.y() + b[1] * ky, (b[2] - b[0]) * kx, (b[3] - b[1]) * ky)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.fillRect(self.rect(), self.palette().window())
        if self.pm is None:
            p.drawText(self.rect(), Qt.AlignCenter, "Sin imagen")
            return
        frame, _s = self._frame()
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.drawPixmap(frame, self.pm, QRectF(self.pm.rect()))
        p.setPen(Qt.NoPen)
        p.setBrush(DOUBT)
        for b in self.doubt:
            p.drawRect(self._box(frame, b))
        if self.current:
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(CURRENT, 2))
            p.drawRect(self._box(frame, self.current).adjusted(-2, -2, 2, 2))

    def mouseReleaseEvent(self, e):
        frame, _s = self._frame()
        pos = e.position()
        if frame.contains(pos):
            self.clicked.emit((pos.x() - frame.x()) / frame.width() * self.size_ocr[0],
                              (pos.y() - frame.y()) / frame.height() * self.size_ocr[1])


class _TextEdit(QPlainTextEdit):
    """Al copiar (Ctrl+C, menú), las palabras partidas con guion a final de línea salen completas."""

    def createMimeDataFromSelection(self):
        from PySide6.QtCore import QMimeData
        md = QMimeData()
        md.setText(ocr_combo.dehyphenate(self.textCursor().selectedText().replace("\u2029", "\n")))
        return md


class OcrDialog(QDialog):
    def __init__(self, main, pages, index=0):
        super().__init__(main)
        self.main = main
        self.pages = pages
        self.i = max(0, min(index, len(pages) - 1))
        self.words = []       # [(QTextCursor, caja, dudosa)]
        self._loading = False
        self._dirty = False
        self._busy = False
        self.setWindowTitle("Texto reconocido (OCR)")
        self.resize(1180, 760)
        lay = QVBoxLayout(self)

        top = QHBoxLayout()
        self.prev_btn = QPushButton("◀")
        self.next_btn = QPushButton("▶")
        for b in (self.prev_btn, self.next_btn):
            b.setFixedWidth(40)
        self.prev_btn.clicked.connect(lambda: self._go(self.i - 1))
        self.next_btn.clicked.connect(lambda: self._go(self.i + 1))
        self.page_lbl = QLabel()
        self.page_lbl.setObjectName("Headline")
        top.addWidget(self.prev_btn)
        top.addWidget(self.page_lbl)
        top.addWidget(self.next_btn)
        top.addStretch(1)
        lay.addLayout(top)
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setObjectName("Secondary")
        lay.addWidget(self.info)

        split = QSplitter(Qt.Horizontal)
        self.canvas = _PageCanvas()
        self.canvas.clicked.connect(self._canvas_clicked)
        split.addWidget(self.canvas)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        self.edit = _TextEdit()
        f = self.edit.font()
        f.setPointSizeF(max(f.pointSizeF(), 10.5))
        self.edit.setFont(f)
        self.edit.textChanged.connect(self._changed)
        self.edit.cursorPositionChanged.connect(self._cursor_moved)
        self.edit.setContextMenuPolicy(Qt.CustomContextMenu)
        self.edit.customContextMenuRequested.connect(self._context_menu)
        self.edit.viewport().installEventFilter(self)  # sugerencias al pasar el ratón
        rl.addWidget(self.edit, 1)
        self.sugg_bar = QWidget()
        self.sugg_lay = QHBoxLayout(self.sugg_bar)
        self.sugg_lay.setContentsMargins(0, 2, 0, 2)
        self.sugg_lay.setSpacing(4)
        self.sugg_bar.hide()
        rl.addWidget(self.sugg_bar)
        self._spell_timer = QTimer(self)
        self._spell_timer.setSingleShot(True)
        self._spell_timer.setInterval(350)
        self._spell_timer.timeout.connect(self._paint_marks)
        self.empty = QWidget()
        el = QVBoxLayout(self.empty)
        self.empty_lbl = QLabel("Todavía no se ha reconocido el texto de esta página.")
        self.empty_lbl.setWordWrap(True)
        self.empty_lbl.setAlignment(Qt.AlignCenter)
        self.run_btn = QPushButton("Reconocer el texto ahora")
        self.run_btn.setObjectName("Primary")
        self.run_btn.clicked.connect(self._recognize)
        el.addStretch(1)
        el.addWidget(self.empty_lbl)
        el.addWidget(self.run_btn, 0, Qt.AlignCenter)
        el.addStretch(1)
        rl.addWidget(self.empty, 1)
        split.addWidget(right)
        split.setSizes([520, 640])
        lay.addWidget(split, 1)

        bot = QHBoxLayout()
        self.fix_btn = QPushButton("Corregir automáticamente")
        self.fix_btn.setToolTip("Aplica sólo las correcciones claras: otra lectura del OCR que sí es una palabra del "
                                "diccionario,\no una tilde / confusión típica del OCR (rn→m, cl→d, 1→l…) sin otra "
                                "opción. Se puede deshacer (Ctrl+Z).")
        self.fix_btn.clicked.connect(self._auto_fix)
        self.doubt_btn = QPushButton("Siguiente dudosa (F3)")
        self.doubt_btn.setShortcut("F3")
        self.doubt_btn.clicked.connect(self._next_doubt)
        self.again_btn = QPushButton("Reconocer de nuevo")
        self.again_btn.setToolTip("Vuelve a reconocer la página con todos los modelos (se pierde lo editado)")
        self.again_btn.clicked.connect(self._recognize)
        self.copy_btn = QPushButton("Copiar texto")
        self.copy_btn.setToolTip("Copia todo el texto de la página (las palabras partidas con guion a final de "
                                 "línea, unidas)")
        self.copy_btn.clicked.connect(lambda: QGuiApplication.clipboard().setText(
            ocr_combo.dehyphenate(self.edit.toPlainText())))
        self.save_btn = QPushButton("Guardar cambios")
        self.save_btn.setObjectName("Primary")
        self.save_btn.clicked.connect(self._save)
        close = QPushButton("Cerrar")
        close.clicked.connect(self.close)
        for b in (self.doubt_btn, self.fix_btn, self.again_btn, self.copy_btn):
            bot.addWidget(b)
        bot.addStretch(1)
        bot.addWidget(self.save_btn)
        bot.addWidget(close)
        lay.addLayout(bot)
        self._load()

    # ---------------------------------------------------------------- página
    @property
    def page(self):
        return self.pages[self.i]

    def _go(self, i):
        if not (0 <= i < len(self.pages)) or self._busy:
            return
        if self._dirty:
            self._save()  # al cambiar de página se conserva lo editado
        self.i = i
        self._load()

    def _load(self):
        p = self.page
        res = getattr(p, "ocr", None)
        self.prev_btn.setEnabled(self.i > 0)
        self.next_btn.setEnabled(self.i < len(self.pages) - 1)
        self.page_lbl.setText(f"{p.name}  ·  página {self.i + 1} de {len(self.pages)}")
        try:
            QGuiApplication.setOverrideCursor(Qt.WaitCursor)
            img = processing.process_any(p.small, p.adj, p.color, p.small_dpi, color_ref=p.color_ref)
        except Exception:  # noqa: BLE001
            img = p.small
        finally:
            QGuiApplication.restoreOverrideCursor()
        self._loading = True
        self.edit.setVisible(bool(res))
        self.empty.setVisible(not res)
        for b in (self.doubt_btn, self.fix_btn, self.again_btn, self.copy_btn, self.save_btn):
            b.setEnabled(bool(res))
        self.words = []
        doubt_boxes = []
        if res:
            text, spans = self._compose(res)
            self.edit.setPlainText(text)
            doc = self.edit.document()
            for a, b, box, doubt, alts in spans:
                c = QTextCursor(doc)
                c.setPosition(a)
                c.setPosition(b, QTextCursor.KeepAnchor)
                self.words.append((c, box, doubt, c.selectedText(), alts))
                if doubt:
                    doubt_boxes.append(box)
            self._paint_marks()
            st = ocr_combo.stats(res)
            eng = res.get("engines") or []
            self.info.setText(
                (f"Combinación de {len(eng)} lecturas: " + ", ".join(eng) + ". " if eng else "") +
                f"{st['words']} palabras" + (f"; <b>{st['doubt']} dudosas</b> (resaltadas: los modelos no "
                                             "coincidieron)." if st["doubt"] and not res.get("edited") else ".") +
                (" <i>Texto revisado a mano.</i>" if res.get("edited") else "") +
                (f"<br>Guardado en el PDF {os.path.basename(p.ocr_pdf[0])}." if getattr(p, "ocr_pdf", None) else ""))
        else:
            self.edit.clear()
            self.info.setText("Se reconocerá con todos los modelos instalados: " +
                              ocr_combo.description(self._lang()) + ".")
        self.canvas.set_page(img, (res or {}).get("size") or (img.shape[1], img.shape[0]),
                             doubt_boxes if res and not res.get("edited") else [])
        self._loading = False
        self._dirty = False
        self._update_title()

    @staticmethod
    def _compose(res):
        """Texto + posición de cada palabra en él (igual que ocr_combo.text)."""
        out, spans, pos = [], [], 0
        for k, ln in enumerate(res.get("lines", [])):
            if k and ln.get("par"):
                out.append("\n")
                pos += 1
            if k:
                out.append("\n")
                pos += 1
            if ln.get("text") is not None:
                out.append(ln["text"])
                spans.append((pos, pos + len(ln["text"]), ln["b"], False, []))
                pos += len(ln["text"])
                continue
            for j, w in enumerate(ln["words"]):
                if j:
                    out.append(" ")
                    pos += 1
                out.append(w["t"])
                spans.append((pos, pos + len(w["t"]), w["b"], bool(w.get("doubt")) and not res.get("edited"),
                              [(a["t"], a.get("by", [])) for a in w.get("alt", [])]))
                pos += len(w["t"])
        return "".join(out), spans

    def _paint_marks(self):
        """Fondo naranja: palabras dudosas (los modelos no coincidieron) aún sin tocar. Subrayado rojo ondulado:
        palabras que no están en el diccionario (como en Word)."""
        sels = []
        fmt = QTextCharFormat()
        fmt.setBackground(DOUBT)
        for c, _b, doubt, orig, _a in self.words:
            if doubt and c.hasSelection() and c.selectedText() == orig:
                s = QTextEdit.ExtraSelection()
                s.cursor = QTextCursor(c)
                s.format = fmt
                sels.append(s)
        if spell.available():
            bad = QTextCharFormat()
            bad.setUnderlineStyle(QTextCharFormat.SpellCheckUnderline)
            bad.setUnderlineColor(QColor(220, 30, 30))
            doc = self.edit.document()
            for m in spell.TOKEN.finditer(self.edit.toPlainText()):
                if not spell.known(m.group(0)):
                    c = QTextCursor(doc)
                    c.setPosition(m.start())
                    c.setPosition(m.end(), QTextCursor.KeepAnchor)
                    s = QTextEdit.ExtraSelection()
                    s.cursor = c
                    s.format = bad
                    sels.append(s)
        self.edit.setExtraSelections(sels)

    def _word_at(self, pos):
        for k, (c, _box, _d, _o, _a) in enumerate(self.words):
            if c.hasSelection() and c.selectionStart() <= pos <= c.selectionEnd():
                return k
        return None

    def _cursor_moved(self):
        pos = self.edit.textCursor().position()
        k = self._word_at(pos)
        self.canvas.current = self.words[k][1] if k is not None else None
        self.canvas.update()
        self._show_bar(self._suggestions_at(pos) if self.words or self.edit.toPlainText() else None)

    def _canvas_clicked(self, x, y):
        best = None
        for k, (_c, b, _d, _o, _a) in enumerate(self.words):
            if b[0] - 3 <= x <= b[2] + 3 and b[1] - 3 <= y <= b[3] + 3:
                best = k
                break
        if best is None:
            return
        self.edit.setTextCursor(QTextCursor(self.words[best][0]))
        self.edit.setFocus()

    def _next_doubt(self):
        pos = self.edit.textCursor().selectionEnd()
        cands = [c for c, _b, d, o, _a in self.words if d and c.hasSelection() and c.selectedText() == o]
        if not cands:
            return
        nxt = next((c for c in cands if c.selectionStart() >= pos), cands[0])
        self.edit.setTextCursor(QTextCursor(nxt))
        self.edit.setFocus()

    # ---------------------------------------------------------------- sugerencias (como el corrector de Word)
    def _suggestions_at(self, pos):
        """Lo que se propone para la palabra en `pos`: otras lecturas del OCR y correcciones del diccionario."""
        k = self._word_at(pos)
        ocr = []
        if k is not None:
            c, _b, _d, orig, alts = self.words[k]
            cur = QTextCursor(c)
            token = c.selectedText()
            if orig != token:
                ocr.append((orig, ["lectura elegida"]))
            ocr += [(t, by) for t, by in alts if t != token]
        else:
            cur = QTextCursor(self.edit.document())
            cur.setPosition(pos)
            cur.select(QTextCursor.WordUnderCursor)
            token = cur.selectedText()
        if not token.strip():
            return None
        ok = spell.known(token) if spell.available() else True
        seen = {t for t, _ in ocr}
        dic = [] if ok else [d for d in spell.suggest(token, extra=list(seen)) if d not in seen]
        if not ocr and ok:
            return None
        return {"cursor": cur, "token": token, "ocr": ocr, "dic": dic, "known": ok, "k": k}

    def _replace(self, info, new):
        cur = QTextCursor(info["cursor"])
        a = cur.selectionStart()
        cur.insertText(new)
        if info.get("k") is not None:  # la palabra sigue ligada a su lugar en la página
            c = self.words[info["k"]][0]
            c.setPosition(a)
            c.setPosition(a + len(new), QTextCursor.KeepAnchor)
        self._paint_marks()
        self._cursor_moved()

    @staticmethod
    def _tooltip_html(info):
        rows = []
        if info["ocr"]:
            rows.append("<b>Otras lecturas del OCR</b><br>" + "<br>".join(
                f"• {html.escape(t)} <span style='color:gray'>({html.escape(', '.join(by))})</span>"
                for t, by in info["ocr"][:6]))
        if not info["known"]:
            rows.append("<b>No está en el diccionario.</b>" + (
                " Correcciones: " + ", ".join(html.escape(d) for d in info["dic"][:6]) if info["dic"] else
                " Sin propuestas."))
        rows.append("<span style='color:gray'>Clic derecho para elegir.</span>")
        return "<br>".join(rows)

    def eventFilter(self, obj, ev):
        if obj is self.edit.viewport() and ev.type() == QEvent.ToolTip:
            info = self._suggestions_at(self.edit.cursorForPosition(ev.pos()).position())
            if info:
                QToolTip.showText(ev.globalPos(), self._tooltip_html(info), self.edit.viewport())
            else:
                QToolTip.hideText()
            return True
        return super().eventFilter(obj, ev)

    def _menu_for(self, info):
        """Menú de sugerencias (lo que va arriba del menú del clic derecho)."""
        menu = QMenu(self)
        if not info:
            return menu
        if info["ocr"]:
            menu.addSection("Otras lecturas del OCR")
            for t, by in info["ocr"][:6]:
                a = menu.addAction(f"{t}    ({', '.join(by)})")
                f = a.font()
                f.setBold(True)
                a.setFont(f)
                a.setData(t)
                a.triggered.connect(lambda _=False, t=t, i=info: self._replace(i, t))
        if not info["known"]:
            menu.addSection("Diccionario")
            for d in info["dic"][:6]:
                a = menu.addAction(d)
                a.setData(d)
                a.triggered.connect(lambda _=False, d=d, i=info: self._replace(i, d))
            if not info["dic"]:
                menu.addAction("(sin propuestas)").setEnabled(False)
            w = spell.core(info["token"])
            menu.addAction(f"Agregar «{w}» al diccionario").triggered.connect(
                lambda _=False, w=w: (spell.add_user_word(w), self._paint_marks(), self._cursor_moved()))
        menu.addSeparator()
        return menu

    def _context_menu(self, pos):
        c = self.edit.cursorForPosition(pos)
        if not self.edit.textCursor().hasSelection():
            self.edit.setTextCursor(c)
        menu = self._menu_for(self._suggestions_at(c.position()))
        std = self.edit.createStandardContextMenu()
        for a in std.actions():
            menu.addAction(a)
        menu.exec(self.edit.viewport().mapToGlobal(pos))
        std.deleteLater()

    def _show_bar(self, info):
        while self.sugg_lay.count():
            it = self.sugg_lay.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        if not info:
            self.sugg_bar.hide()
            return
        opts = [(t, ", ".join(by)) for t, by in info["ocr"][:4]] + [(d, "diccionario") for d in info["dic"][:4]]
        self.sugg_lay.addWidget(QLabel("<b>Sugerencias:</b>" if info["known"] else
                                       "<b>No está en el diccionario.</b> Sugerencias:"))
        for t, why in opts:
            b = QPushButton(t)
            b.setToolTip(why)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, t=t, i=info: self._replace(i, t))
            self.sugg_lay.addWidget(b)
        if not opts:
            self.sugg_lay.addWidget(QLabel("<span style='color:gray'>sin propuestas</span>"))
        self.sugg_lay.addStretch(1)
        self.sugg_bar.show()

    def _auto_fix(self):
        """«Corregir automáticamente»: sólo lo claro, en un solo paso que se puede deshacer (Ctrl+Z)."""
        if not spell.available():
            QMessageBox.information(self, APP_NAME, "No hay diccionario disponible (se obtiene de los modelos de "
                                                    "Tesseract instalados).")
            return 0
        changes, covered = [], []
        for k, (c, _b, _d, _orig, alts) in enumerate(self.words):
            if not c.hasSelection():
                continue
            covered.append((c.selectionStart(), c.selectionEnd()))
            fix = spell.auto_fix(c.selectedText(), extra=[t for t, _ in alts])
            if fix and fix != c.selectedText():
                changes.append((c.selectionStart(), c.selectionEnd(), fix, k))
        for m in spell.TOKEN.finditer(self.edit.toPlainText()):  # (también lo escrito a mano)
            if any(a <= m.start() < b for a, b in covered):
                continue
            fix = spell.auto_fix(m.group(0))
            if fix and fix != m.group(0):
                changes.append((m.start(), m.end(), fix, None))
        if not changes:
            QMessageBox.information(self, APP_NAME, "No hay correcciones claras que aplicar. Revise las palabras "
                                                    "subrayadas con el clic derecho.")
            return 0
        cur = QTextCursor(self.edit.document())
        cur.beginEditBlock()
        for a, b, fix, k in sorted(changes, key=lambda x: -x[0]):
            cur.setPosition(a)
            cur.setPosition(b, QTextCursor.KeepAnchor)
            cur.insertText(fix)
            if k is not None:
                c = self.words[k][0]
                c.setPosition(a)
                c.setPosition(a + len(fix), QTextCursor.KeepAnchor)
        cur.endEditBlock()
        self._paint_marks()
        self.info.setText(self.info.text() + f"<br><b>{len(changes)} corrección(es) automática(s)</b> aplicada(s) "
                                             "(Ctrl+Z para deshacer).")
        return len(changes)

    def _changed(self):
        if not self._loading:
            self._dirty = True
            self._update_title()
            self._spell_timer.start()

    def _update_title(self):
        self.setWindowTitle("Texto reconocido (OCR)" + (" — cambios sin guardar" if self._dirty else ""))

    def _lang(self):
        cb = getattr(self.main, "ocr_lang_cb", None)
        return (cb.currentData() if cb is not None else "") or ""

    # ---------------------------------------------------------------- acciones
    def _save(self):
        p = self.page
        res = getattr(p, "ocr", None)
        if not res or not self._dirty:
            self._dirty = False
            self._update_title()
            return True
        new = ocr_combo.apply_edit(res, self.edit.toPlainText())
        self.main._set_ocr(p, new)
        msg = "Texto guardado en la página."
        pdf = getattr(p, "ocr_pdf", None)
        if pdf and os.path.isfile(pdf[0]):
            try:
                ocr_combo.update_pdf_page(pdf[0], pdf[1], new)
                msg = f"Texto actualizado en {os.path.basename(pdf[0])}."
            except Exception as e:  # noqa: BLE001  (p. ej. el PDF está abierto en otro programa)
                QMessageBox.warning(self, APP_NAME, f"El texto quedó guardado en la página, pero no se pudo "
                                                    f"actualizar el PDF:\n{pdf[0]}\n\n{e}\n\nCiérrelo si está "
                                                    "abierto y vuelva a pulsar «Guardar cambios».")
                self._dirty = True
                return False
        self._dirty = False
        self.main._status(msg)
        keep = self.edit.textCursor().position()
        self._load()
        c = self.edit.textCursor()
        c.setPosition(min(keep, len(self.edit.toPlainText())))
        self.edit.setTextCursor(c)
        return True

    def _recognize(self):
        from .main_window import ocr_page_job
        p = self.page
        if getattr(p, "ocr", None) and p.ocr.get("edited") and QMessageBox.question(
                self, APP_NAME, "Esta página tiene texto revisado a mano. ¿Reconocerla de nuevo y perder esos "
                                "cambios?") != QMessageBox.Yes:
            return
        self._busy = True
        for b in (self.run_btn, self.again_btn, self.save_btn, self.prev_btn, self.next_btn):
            b.setEnabled(False)
        self.info.setText("Reconociendo el texto con " + ocr_combo.description(self._lang()) + "…")

        def done(res, page=p):
            self._busy = False
            self.main._set_ocr(page, res)
            if page is self.page:
                self._dirty = False
                self._load()

        def fail(msg):
            self._busy = False
            self._load()
            QMessageBox.warning(self, APP_NAME, "No se pudo reconocer el texto:\n" + msg)

        self.main.tasks.run(ocr_page_job, p.raw, dict(p.adj), p.color, p.dpi, p.color_ref, self._lang(),
                            on_done=done, on_error=fail,
                            on_progress=lambda m, *_a: self.info.setText(str(m)))

    def _can_close(self):
        if self._busy:
            return False
        if self._dirty:
            r = QMessageBox.question(self, APP_NAME, "¿Guardar los cambios del texto?",
                                     QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
            if r == QMessageBox.Cancel or (r == QMessageBox.Save and not self._save()):
                return False
            self._dirty = False
        return True

    def closeEvent(self, e):
        if not self._can_close():
            e.ignore()
            return
        super().closeEvent(e)

    def reject(self):
        if self._can_close():
            super().reject()
