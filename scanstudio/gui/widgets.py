"""Widgets reutilizables: visor con selección, panel de ajustes, tareas en segundo plano."""
from __future__ import annotations

import traceback

import numpy as np
from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QGraphicsPixmapItem, QGraphicsRectItem,
                               QGraphicsScene, QGraphicsView, QGroupBox, QHBoxLayout, QLabel, QPushButton,
                               QSlider, QSpinBox, QVBoxLayout, QWidget)

from ..imgio import downscale, to_uint8


def to_qimage(img: np.ndarray, max_side: int = 0) -> QImage:
    if max_side:
        img, _ = downscale(img, max_side)
    img = np.ascontiguousarray(to_uint8(img))
    if img.ndim == 2:
        h, w = img.shape
        return QImage(img.data, w, h, w, QImage.Format_Grayscale8).copy()
    h, w, c = img.shape
    if c == 4:  # con zona transparente (BGRA en memoria = ARGB32 en Windows/little-endian)
        return QImage(img.data, w, h, 4 * w, QImage.Format_ARGB32).copy()
    return QImage(img.data, w, h, 3 * w, QImage.Format_BGR888).copy()


# ------------------------------------------------------------ tareas ----------
class _Runner(QThread):
    done = Signal(object)
    failed = Signal(str)
    progress = Signal(str, float)

    def __init__(self, fn, args, kwargs):
        super().__init__()
        self.fn, self.args, self.kwargs = fn, args, kwargs

    def run(self):
        try:
            res = self.fn(*self.args, progress=lambda m, f=-1.0: self.progress.emit(str(m), float(f)), **self.kwargs)
            self.done.emit(res)
        except BaseException as e:  # noqa: BLE001  (incluye MemoryError)
            from ..proc import log
            log(f"{getattr(self.fn, '__name__', 'tarea')}: {e.__class__.__name__}: {e}\n{traceback.format_exc()}")
            msg = str(e) or e.__class__.__name__
            if isinstance(e, MemoryError):
                msg = "Memoria insuficiente para esta operación (imagen demasiado grande)."
            if not getattr(e, "user_facing", False) and e.__class__.__name__ not in ("ScannerError", "StitchError"):
                traceback.print_exc()
            self.failed.emit(msg)
        finally:
            # suelta las imágenes ya: si no, un escaneo en disco seguiría abierto (y sin poder borrarse) hasta que
            # Qt destruya este hilo
            self.fn = self.args = self.kwargs = None


class TaskManager(QObject):
    """Ejecuta funciones `fn(*args, progress=cb)` en hilos y mantiene vivas las referencias."""
    busy_changed = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._running = set()

    def run(self, fn, *args, on_done=None, on_error=None, on_progress=None, **kwargs):
        r = _Runner(fn, args, kwargs)
        if on_done:
            r.done.connect(on_done)
        if on_error:
            r.failed.connect(on_error)
        if on_progress:
            r.progress.connect(on_progress)
        r.finished.connect(lambda: self._finish(r))
        self._running.add(r)
        self.busy_changed.emit(True)
        r.start()
        return r

    def _finish(self, r):
        self._running.discard(r)
        import warnings
        with warnings.catch_warnings():  # (una señal sin conexiones avisa al desconectarla: no importa)
            warnings.simplefilter("ignore", RuntimeWarning)
            for sig in (r.done, r.failed, r.progress):  # suelta las funciones de respuesta (y lo que retengan)
                try:
                    sig.disconnect()
                except (RuntimeError, TypeError):
                    pass
        r.deleteLater()
        self.busy_changed.emit(bool(self._running))

    @property
    def busy(self):
        return bool(self._running)

    def wait_all(self, ms=5000):
        """Espera a que terminen los hilos activos, con un límite TOTAL de `ms` (no por hilo)."""
        import time
        deadline = time.monotonic() + ms / 1000.0
        for r in list(self._running):
            left = int(max(0, deadline - time.monotonic()) * 1000)
            if left <= 0:
                break
            r.wait(left)


# ------------------------------------------------------------ visor -----------
class ImageView(QGraphicsView):
    """Visor con zoom (rueda), desplazamiento y selección rectangular en modo cama."""
    selection_changed = Signal(object)  # (x, y, w, h) normalizado o None
    zoom_changed = Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        self.setBackgroundBrush(QBrush(QColor(38, 40, 44)))
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self._pix = QGraphicsPixmapItem()
        self._pix.setTransformationMode(Qt.SmoothTransformation)
        self.scene().addItem(self._pix)
        self._sel_item = QGraphicsRectItem()
        pen = QPen(QColor(0, 170, 255), 0, Qt.DashLine)
        pen.setCosmetic(True)
        pen.setWidth(2)
        self._sel_item.setPen(pen)
        self._sel_item.setBrush(QBrush(QColor(0, 170, 255, 40)))
        self._sel_item.setZValue(10)
        self._sel_item.hide()
        self.scene().addItem(self._sel_item)
        self._overlays = []
        self._bed_mode = False
        self._drag_start = None
        self.setMouseTracking(True)  # cursor de ajuste al pasar sobre las asas del recuadro
        self._fit = True
        self._empty_text = "Pulse «Vista previa» (F5) para ver la cama del escáner"

    # API
    _text_color = QColor(150, 150, 155)

    def set_canvas(self, bg: str, text: str):
        self.setBackgroundBrush(QBrush(QColor(bg)))
        self._text_color = QColor(text)
        self.setFrameShape(QGraphicsView.NoFrame)
        self.viewport().update()

    # Giro de la VISTA (0/90/180/270, horario): la imagen se muestra derecha, pero la selección y los contornos
    # se siguen expresando en coordenadas de la cama (normalizadas), que es lo que usa el escaneo.
    rotation = 0

    def _to_disp(self, u, v):
        k = self.rotation
        return (u, v) if k == 0 else (1 - v, u) if k == 90 else (1 - u, 1 - v) if k == 180 else (v, 1 - u)

    def _to_bed(self, x, y):
        k = self.rotation
        return (x, y) if k == 0 else (y, 1 - x) if k == 90 else (1 - x, 1 - y) if k == 180 else (1 - y, x)

    def _rect_map(self, rect, fn):
        x, y, w, h = rect
        pts = [fn(x, y), fn(x + w, y), fn(x, y + h), fn(x + w, y + h)]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        return (min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))

    def set_image(self, img, bed_mode=False, keep_view=False, rotation=0):
        self.rotation = int(rotation or 0) % 360
        if img is None:
            self._pix.setPixmap(QPixmap())
        else:
            if self.rotation and not isinstance(img, QImage):
                import cv2 as _cv2
                big = max(img.shape[:2])
                if big > 2600:  # reducir ANTES de girar (fuentes enormes: no girar a tamaño completo)
                    step = int(np.ceil(big / 2600))
                    img = img[::step, ::step]
                code = {90: _cv2.ROTATE_90_CLOCKWISE, 180: _cv2.ROTATE_180,
                        270: _cv2.ROTATE_90_COUNTERCLOCKWISE}[self.rotation]
                img = _cv2.rotate(np.ascontiguousarray(img), code)
            qimg = img if isinstance(img, QImage) else to_qimage(img, 2600)
            self._pix.setPixmap(QPixmap.fromImage(qimg))
        self.scene().setSceneRect(self._pix.boundingRect())
        self._bed_mode = bed_mode
        self.setDragMode(QGraphicsView.NoDrag if bed_mode else QGraphicsView.ScrollHandDrag)
        self.setCursor(Qt.CrossCursor if bed_mode else Qt.ArrowCursor)
        if not bed_mode:
            self._sel_item.hide()
            self._split = None
            self.set_overlays([])
        else:
            self._update_sel_geometry()
        if not keep_view or self._fit:
            self.fit()
        self.viewport().update()

    def has_image(self):
        return not self._pix.pixmap().isNull()

    def fit(self):
        self._fit = True
        if self.has_image():
            self.fitInView(self._pix, Qt.KeepAspectRatio)
            self.zoom_changed.emit(self.transform().m11())

    def zoom_100(self, source_px_per_shown=1.0):
        self._fit = False
        self.resetTransform()
        self.scale(source_px_per_shown, source_px_per_shown)
        self.zoom_changed.emit(self.transform().m11())

    _sel_norm = None

    def selection(self):
        return self._sel_norm

    def set_selection(self, norm):
        self._sel_norm = norm
        self._update_sel_geometry()
        self.selection_changed.emit(norm)

    quads_edited = Signal(object)  # lista de cuadriláteros (4×2, normalizados a la imagen sin girar)
    _quads = None
    _editable = False
    _drag_quad = None  # (índice, "corner"/"edge"/"move", k, punto de inicio, copia original)

    def set_overlays(self, polys_norm, color=QColor(255, 170, 0), editable=False):
        """Recuadros de recorte. editable=True: se pueden ajustar arrastrando esquinas, lados o el recuadro."""
        self._quads = [np.array(p, np.float64) for p in (polys_norm or [])]
        self._editable = bool(editable) and bool(self._quads)
        self._overlay_color = color
        self._draw_overlays()

    def _draw_overlays(self):
        for it in self._overlays:
            self.scene().removeItem(it)
        self._overlays = []
        color = getattr(self, "_overlay_color", QColor(255, 170, 0))
        r = self._pix.boundingRect()
        for poly in self._quads or []:
            disp = [self._to_disp(x, y) for x, y in poly]
            qp = QPolygonF([QPointF(px * r.width(), py * r.height()) for px, py in disp])
            pen = QPen(color, 2)
            pen.setCosmetic(True)
            it = self.scene().addPolygon(qp, pen, QBrush(QColor(color.red(), color.green(), color.blue(), 35)))
            it.setZValue(5)
            self._overlays.append(it)
            if self._editable:  # asas: esquinas (cuadradas) y centro de cada lado (redondas)
                pts = [QPointF(px * r.width(), py * r.height()) for px, py in disp]
                mids = [(pts[i] + pts[(i + 1) % 4]) / 2 for i in range(4)]
                for k, p in enumerate(pts + mids):
                    s = 11 if k < 4 else 9
                    h = (self.scene().addRect(-s / 2, -s / 2, s, s, QPen(QColor(255, 255, 255), 1.5), QBrush(color))
                         if k < 4 else
                         self.scene().addEllipse(-s / 2, -s / 2, s, s, QPen(QColor(255, 255, 255), 1.5), QBrush(color)))
                    h.setPos(p)
                    h.setFlag(h.GraphicsItemFlag.ItemIgnoresTransformations, True)  # tamaño fijo con zoom
                    h.setZValue(6)
                    self._overlays.append(h)
        self._draw_split()

    def quads(self):
        return [q.copy() for q in (self._quads or [])]

    # ---- línea de división de un libro (lomo): se arrastran sus extremos o la línea entera
    split_edited = Signal(object)  # dict(axis, a, b, box)
    _split = None
    _drag_split = None  # ("a"/"b"/"line", inicio, copia)

    def set_split(self, g):
        """g: dict(axis 'v'|'h', a, b, box=(x0, y0, x1, y1)) normalizado a la imagen sin girar; None la quita."""
        self._split = dict(g) if g else None
        self._draw_overlays()

    def split(self):
        return dict(self._split) if self._split else None

    def _split_ends(self, g=None):
        g = g or self._split
        x0, y0, x1, y1 = g["box"]
        if g["axis"] == "v":
            return (x0 + g["a"] * (x1 - x0), y0), (x0 + g["b"] * (x1 - x0), y1)
        return (x0, y0 + g["a"] * (y1 - y0)), (x1, y0 + g["b"] * (y1 - y0))

    def _draw_split(self):
        r = self._pix.boundingRect()
        if not self._split or r.width() <= 0:
            return
        x0, y0, x1, y1 = self._split["box"]
        disp = [self._to_disp(x, y) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
        box_pen = QPen(QColor(255, 255, 255, 170), 1, Qt.DashLine)
        box_pen.setCosmetic(True)
        it = self.scene().addPolygon(QPolygonF([QPointF(px * r.width(), py * r.height()) for px, py in disp]),
                                     box_pen)
        it.setZValue(5)
        self._overlays.append(it)
        A, B = (QPointF(*(np.array(self._to_disp(*p)) * (r.width(), r.height()))) for p in self._split_ends())
        for color, width in ((QColor(0, 0, 0, 150), 5), (QColor(255, 60, 60), 2.5)):
            pen = QPen(color, width)
            pen.setCosmetic(True)
            ln = self.scene().addLine(A.x(), A.y(), B.x(), B.y(), pen)
            ln.setZValue(6)
            self._overlays.append(ln)
        for k, p in enumerate((A, B, (A + B) / 2)):
            s = 13 if k < 2 else 11
            h = (self.scene().addRect(-s / 2, -s / 2, s, s, QPen(QColor(255, 255, 255), 1.5), QBrush(QColor(255, 60, 60)))
                 if k < 2 else
                 self.scene().addEllipse(-s / 2, -s / 2, s, s, QPen(QColor(255, 255, 255), 1.5),
                                         QBrush(QColor(255, 60, 60))))
            h.setPos(p)
            h.setFlag(h.GraphicsItemFlag.ItemIgnoresTransformations, True)
            h.setZValue(7)
            self._overlays.append(h)

    def _hit_split(self, scene_pt):
        r = self._pix.boundingRect()
        if not self._split or r.width() <= 0:
            return None
        tol = 12.0 / max(1e-6, self.transform().m11())
        A, B = (QPointF(*(np.array(self._to_disp(*p)) * (r.width(), r.height()))) for p in self._split_ends())
        for name, p in (("a", A), ("b", B)):
            if (p - scene_pt).manhattanLength() <= tol * 1.4:
                return name
        # cerca de la línea: se mueve entera
        ax, ay, bx, by = A.x(), A.y(), B.x(), B.y()
        dx, dy = bx - ax, by - ay
        L2 = dx * dx + dy * dy
        if L2 <= 0:
            return None
        t = ((scene_pt.x() - ax) * dx + (scene_pt.y() - ay) * dy) / L2
        if -0.02 <= t <= 1.02:
            px, py = ax + t * dx, ay + t * dy
            if abs(px - scene_pt.x()) + abs(py - scene_pt.y()) <= tol * 1.4:
                return "line"
        return None

    def _split_param(self, bed_pt, g):
        """Posición (0..1 dentro de la caja) a lo largo del eje que corresponde a un punto de la imagen."""
        x0, y0, x1, y1 = g["box"]
        if g["axis"] == "v":
            return float((bed_pt[0] - x0) / max(1e-9, x1 - x0))
        return float((bed_pt[1] - y0) / max(1e-9, y1 - y0))

    def _hit_quad(self, scene_pt):
        """Qué se ha pulsado: asa de esquina, de lado o interior de un recuadro (en coordenadas de la vista)."""
        r = self._pix.boundingRect()
        if not self._editable or r.width() <= 0:
            return None
        tol = 10.0 / max(1e-6, self.transform().m11())  # 10 px de pantalla
        best = None
        for qi, poly in enumerate(self._quads):
            disp = [QPointF(px * r.width(), py * r.height()) for px, py in (self._to_disp(x, y) for x, y in poly)]
            for k, p in enumerate(disp):
                d = (p - scene_pt).manhattanLength()
                if d <= tol * 1.4 and (best is None or d < best[0]):
                    best = (d, qi, "corner", k)
            for k in range(4):
                m = (disp[k] + disp[(k + 1) % 4]) / 2
                d = (m - scene_pt).manhattanLength()
                if d <= tol * 1.4 and (best is None or d < best[0]):
                    best = (d, qi, "edge", k)
        if best:
            return best[1:]
        for qi, poly in enumerate(self._quads):
            disp = QPolygonF([QPointF(px * r.width(), py * r.height())
                              for px, py in (self._to_disp(x, y) for x, y in poly)])
            if disp.containsPoint(scene_pt, Qt.OddEvenFill):
                return qi, "move", 0
        return None

    def _scene_to_bed(self, p):
        r = self._pix.boundingRect()
        x = min(1.5, max(-0.5, p.x() / r.width()))
        y = min(1.5, max(-0.5, p.y() / r.height()))
        return np.array(self._to_bed(x, y))

    def _update_sel_geometry(self):
        r = self._pix.boundingRect()
        if self._sel_norm and self._bed_mode and r.width() > 0:
            x, y, w, h = self._rect_map(self._sel_norm, self._to_disp)
            self._sel_item.setRect(QRectF(x * r.width(), y * r.height(), w * r.width(), h * r.height()))
            self._sel_item.show()
        else:
            self._sel_item.hide()

    # eventos
    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self._fit:
            self.fit()

    def wheelEvent(self, e):
        if not self.has_image():
            return
        f = 1.25 if e.angleDelta().y() > 0 else 0.8
        self._fit = False
        self.scale(f, f)
        self.zoom_changed.emit(self.transform().m11())

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.has_image() and self._split:
            sp = self.mapToScene(e.position().toPoint())
            hit = self._hit_split(sp)
            if hit:
                self._drag_split = (hit, self._scene_to_bed(sp), dict(self._split))
                return
        if e.button() == Qt.LeftButton and self.has_image() and self._editable:
            sp = self.mapToScene(e.position().toPoint())
            hit = self._hit_quad(sp)
            if hit:
                qi, kind, k = hit
                self._drag_quad = (qi, kind, k, self._scene_to_bed(sp), self._quads[qi].copy())
                return
        if self._bed_mode and e.button() == Qt.LeftButton and self.has_image():
            self._drag_start = self.mapToScene(e.position().toPoint())
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._drag_split is not None:
            kind, start, orig = self._drag_split
            p = self._scene_to_bed(self.mapToScene(e.position().toPoint()))
            g = dict(orig)
            if kind == "line":
                d = self._split_param(p, orig) - self._split_param(start, orig)
                g["a"], g["b"] = orig["a"] + d, orig["b"] + d
            else:
                g[kind] = self._split_param(p, orig)
            g["a"], g["b"] = (min(0.98, max(0.02, g[k])) for k in ("a", "b"))
            self._split = g
            self._draw_overlays()
            return
        if self._split and self.has_image() and self._drag_quad is None and self._drag_start is None:
            hit = self._hit_split(self.mapToScene(e.position().toPoint()))
            if hit:
                horiz = self._split["axis"] == "v"
                if self.rotation in (90, 270):
                    horiz = not horiz
                self.viewport().setCursor(Qt.SplitHCursor if horiz else Qt.SplitVCursor)
                return
        if self._drag_quad is not None:
            qi, kind, k, start, orig = self._drag_quad
            p = self._scene_to_bed(self.mapToScene(e.position().toPoint()))
            q = orig.copy()
            if kind == "corner":
                q[k] = p
            elif kind == "edge":  # se desplaza el lado k (esquinas k y k+1) siguiendo al ratón
                q[k] = orig[k] + (p - start)
                q[(k + 1) % 4] = orig[(k + 1) % 4] + (p - start)
            else:
                q = orig + (p - start)
            # se permite salir del área escaneada (lo de fuera quedará transparente al recortar)
            self._quads[qi] = np.clip(q, -0.5, 1.5)
            self._draw_overlays()
            return
        if not self._drag_start and self._editable and self.has_image():
            hit = self._hit_quad(self.mapToScene(e.position().toPoint()))
            self.viewport().setCursor(Qt.SizeAllCursor if hit and hit[1] == "move" else
                                      Qt.CrossCursor if hit else
                                      (Qt.CrossCursor if self._bed_mode else Qt.ArrowCursor))
        if self._drag_start is not None:
            p = self.mapToScene(e.position().toPoint())
            r = QRectF(self._drag_start, p).normalized().intersected(self._pix.boundingRect())
            self._sel_item.setRect(r)
            self._sel_item.show()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self._drag_split is not None:
            self._drag_split = None
            self.split_edited.emit(self.split())
            return
        if self._drag_quad is not None:
            self._drag_quad = None
            self.quads_edited.emit(self.quads())
            return
        if self._drag_start is not None:
            r = self._sel_item.rect()
            b = self._pix.boundingRect()
            self._drag_start = None
            if r.width() < 6 or r.height() < 6:
                self.set_selection(None)
            else:
                disp = (r.x() / b.width(), r.y() / b.height(), r.width() / b.width(), r.height() / b.height())
                self.set_selection(self._rect_map(disp, self._to_bed))  # siempre en coordenadas de la cama
            return
        super().mouseReleaseEvent(e)

    def drawForeground(self, painter, rect):
        if not self.has_image():
            painter.resetTransform()
            painter.setPen(self._text_color)
            painter.drawText(self.viewport().rect(), Qt.AlignCenter, self._empty_text)


# ------------------------------------------------------------ aviso de propuesta
class SuggestionBanner(QWidget):
    """Aviso discreto sobre la vista (estilo macOS) con una propuesta y botones de acción."""
    accepted = Signal()
    dismissed = Signal()
    disable_requested = Signal()

    def __init__(self):
        super().__init__()
        outer = QHBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 4)
        from PySide6.QtWidgets import QFrame
        self.frame = QFrame()
        self.frame.setObjectName("Banner")
        outer.addWidget(self.frame)
        lay = QHBoxLayout(self.frame)
        lay.setContentsMargins(14, 8, 8, 8)
        lay.setSpacing(10)
        self.icon = QLabel()
        self.text = QLabel()
        self.text.setWordWrap(True)
        self.text.setTextFormat(Qt.RichText)
        self.accept_btn = QPushButton()
        self.accept_btn.setObjectName("primary")
        self.ignore_btn = QPushButton("Ignorar")
        self.off_btn = QPushButton("No sugerir más")
        self.off_btn.setObjectName("flat")
        lay.addWidget(self.icon)
        lay.addWidget(self.text, 1)
        self.extras = QHBoxLayout()  # botones adicionales de cada aviso (p. ej. «Girar línea»)
        self.extras.setSpacing(6)
        lay.addLayout(self.extras)
        self._extra_btns = []
        lay.addWidget(self.off_btn)
        lay.addWidget(self.ignore_btn)
        lay.addWidget(self.accept_btn)
        self.accept_btn.clicked.connect(self.accepted.emit)
        self.ignore_btn.clicked.connect(self.dismissed.emit)
        self.off_btn.clicked.connect(self.disable_requested.emit)
        self.hide()

    def show_message(self, html, accept_text, ignore_text="Ignorar", off=True, extras=()):
        for b in self._extra_btns:
            self.extras.removeWidget(b)
            b.deleteLater()
        self._extra_btns = []
        for text, slot in extras:
            b = QPushButton(text)
            b.clicked.connect(slot)
            self.extras.addWidget(b)
            self._extra_btns.append(b)
        self.off_btn.setVisible(off)
        self.text.setText(html)
        self.accept_btn.setText(accept_text)
        self.ignore_btn.setText(ignore_text)
        self.show()


# ------------------------------------------------------------ metadatos -------
class MetaPanel(QGroupBox):
    """Datos de archivo (título, fecha, lugar, personas…) que se incrustan en los archivos guardados."""
    changed = Signal()

    def __init__(self):
        super().__init__("Datos de archivo")
        from PySide6.QtWidgets import QLineEdit, QPlainTextEdit
        from ..metadata import FIELDS
        f = QFormLayout(self)
        self.edits = {}
        for key, label in FIELDS:
            short = label.split(" (")[0]
            if key == "description":
                w = QPlainTextEdit()
                w.setFixedHeight(64)
                w.textChanged.connect(self._timer_start)
            else:
                w = QLineEdit()
                hint = label[len(short):].strip(" ()")
                if hint:
                    w.setPlaceholderText(hint)
                w.textEdited.connect(self._timer_start)
            self.edits[key] = w
            f.addRow(short, w)
        self.apply_all_btn = QPushButton("Aplicar a todas las páginas")
        self.apply_all_btn.setToolTip("Copia a todas las páginas del lote los campos que no estén vacíos")
        f.addRow(self.apply_all_btn)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(400)
        self._timer.timeout.connect(self.changed.emit)
        self._loading = False

    def _timer_start(self):
        if not self._loading:
            self._timer.start()

    def get(self) -> dict:
        out = {}
        for k, w in self.edits.items():
            v = w.toPlainText() if hasattr(w, "toPlainText") else w.text()
            if v.strip():
                out[k] = v.strip()
        return out

    def set(self, meta: dict):
        self._loading = True
        for k, w in self.edits.items():
            v = (meta or {}).get(k, "")
            if hasattr(w, "setPlainText"):
                w.setPlainText(v)
            else:
                w.setText(v)
        self._loading = False


# ------------------------------------------------------------ ajustes ---------
class LabeledSlider(QWidget):
    valueChanged = Signal(int)

    def __init__(self, lo, hi, default=0, suffix="", scale=1.0):
        super().__init__()
        self.default, self.scale, self.suffix = default, scale, suffix
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(lo, hi)
        self.slider.setValue(default)
        self.label = QLabel()
        self.label.setMinimumWidth(42)
        self.label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        lay.addWidget(self.slider, 1)
        lay.addWidget(self.label)
        self.slider.valueChanged.connect(self._changed)
        self._changed(default, emit=False)

    def mouseDoubleClickEvent(self, e):
        self.slider.setValue(self.default)

    def _changed(self, v, emit=True):
        txt = f"{v * self.scale:.2f}" if self.scale != 1 else f"{v}"
        self.label.setText(txt + self.suffix)
        if emit:
            self.valueChanged.emit(v)

    def value(self):
        return self.slider.value()

    def setValue(self, v):
        self.slider.blockSignals(True)
        self.slider.setValue(int(v))
        self.slider.blockSignals(False)
        self._changed(int(v), emit=False)


class AdjustPanel(QWidget):
    changed = Signal()

    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)

        g1 = QGroupBox("Color y tono")
        f1 = QFormLayout(g1)
        self.auto_levels = QCheckBox("Niveles automáticos")
        self.restore_color = QCheckBox("Restaurar colores desvanecidos")
        self.white_balance = QCheckBox("Balance de blancos automático")
        self.brightness = LabeledSlider(-100, 100)
        self.contrast = LabeledSlider(-100, 100)
        self.gamma = LabeledSlider(30, 300, 100, scale=0.01)
        self.saturation = LabeledSlider(-100, 100)
        f1.addRow(self.auto_levels)
        f1.addRow(self.restore_color)
        f1.addRow(self.white_balance)
        f1.addRow("Brillo", self.brightness)
        f1.addRow("Contraste", self.contrast)
        f1.addRow("Gamma", self.gamma)
        f1.addRow("Saturación", self.saturation)

        g2 = QGroupBox("Limpieza y nitidez")
        f2 = QFormLayout(g2)
        self.dust = QComboBox()
        self.dust.addItems(["No", "Bajo (software)", "Medio (software)", "Alto (software)"])
        self.dust.setToolTip("Filtro por software: puede alterar detalles finos. Para quitar polvo SIN retocar la "
                             "imagen use «Doble pasada» (Escaneo → Original): compara dos escaneos reales. El V39 II "
                             "no tiene lámpara infrarroja/UV (Digital ICE).")
        self.denoise = LabeledSlider(0, 100)
        self.sharpen = LabeledSlider(0, 200, suffix=" %")
        self.descreen = QCheckBox("Destramado (revistas, impresos)")
        f2.addRow("Eliminar polvo", self.dust)
        self.scratches = QComboBox()
        self.scratches.addItems(["No", "Bajo (software)", "Medio (software)", "Alto (software)"])
        self.scratches.setToolTip("Rayas y grietas finas y largas, por software (rellena con el entorno: puede "
                                  "alterar la imagen). Sin retoque: «Doble pasada» en Escaneo → Original.")
        f2.addRow("Eliminar rayas", self.scratches)
        f2.addRow("Reducir ruido", self.denoise)
        f2.addRow("Enfoque", self.sharpen)
        f2.addRow(self.descreen)

        g3 = QGroupBox("Documento y geometría")
        f3 = QFormLayout(g3)
        self.doc_clean = QCheckBox("Blanquear fondo del papel")
        self.deskew = QCheckBox("Enderezar automáticamente")
        self.bw_threshold = LabeledSlider(-50, 50)
        self.rotate = QComboBox()
        self.rotate.addItems(["0°", "90° derecha", "180°", "90° izquierda"])
        f3.addRow(self.doc_clean)
        f3.addRow(self.deskew)
        self.gutter = QCheckBox("Quitar sombra del lomo / luz desigual")
        self.dewarp = QCheckBox("Enderezar renglones curvados (libros)")
        f3.addRow(self.gutter)
        f3.addRow(self.dewarp)
        f3.addRow("Rotación", self.rotate)
        self.angle = LabeledSlider(-150, 150, 0, suffix="°", scale=0.1)
        self.angle.setToolTip("Enderezado fino a mano (±15°). Positivo = gira en sentido horario. "
                              "Doble clic para volver a 0.")
        f3.addRow("Enderezar (fino)", self.angle)
        f3.addRow("Umbral B/N", self.bw_threshold)

        self.reset_btn = QPushButton("Restablecer ajustes")
        lay.addWidget(g1)
        lay.addWidget(g2)
        lay.addWidget(g3)
        lay.addWidget(self.reset_btn)
        lay.addStretch(1)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(180)
        self._timer.timeout.connect(self.changed.emit)
        for w in (self.auto_levels, self.restore_color, self.white_balance, self.descreen, self.doc_clean,
                  self.deskew, self.gutter, self.dewarp):
            w.toggled.connect(self._timer.start)
        for w in (self.brightness, self.contrast, self.gamma, self.saturation, self.denoise, self.sharpen,
                  self.bw_threshold, self.angle):
            w.valueChanged.connect(self._timer.start)
        for w in (self.dust, self.scratches, self.rotate):
            w.currentIndexChanged.connect(self._timer.start)

    def get(self) -> dict:
        return {
            "auto_levels": self.auto_levels.isChecked(),
            "restore_color": self.restore_color.isChecked(),
            "white_balance": self.white_balance.isChecked(),
            "brightness": self.brightness.value(),
            "contrast": self.contrast.value(),
            "gamma": self.gamma.value(),
            "saturation": self.saturation.value(),
            "sharpen": self.sharpen.value(),
            "denoise": self.denoise.value(),
            "dust": self.dust.currentIndex(),
            "scratches": self.scratches.currentIndex(),
            "gutter": self.gutter.isChecked(),
            "dewarp": self.dewarp.isChecked(),
            "descreen": self.descreen.isChecked(),
            "deskew": self.deskew.isChecked(),
            "doc_clean": self.doc_clean.isChecked(),
            "bw_threshold": self.bw_threshold.value(),
            "rotate": [0, 90, 180, 270][self.rotate.currentIndex()],
            "angle": self.angle.value() / 10.0,
        }

    def set(self, a: dict):
        widgets = [self.auto_levels, self.restore_color, self.white_balance, self.descreen, self.doc_clean,
                   self.deskew, self.dust, self.rotate, self.scratches, self.gutter, self.dewarp]
        for w in widgets:
            w.blockSignals(True)
        self.auto_levels.setChecked(bool(a.get("auto_levels")))
        self.restore_color.setChecked(bool(a.get("restore_color")))
        self.white_balance.setChecked(bool(a.get("white_balance")))
        self.descreen.setChecked(bool(a.get("descreen")))
        self.doc_clean.setChecked(bool(a.get("doc_clean")))
        self.deskew.setChecked(bool(a.get("deskew")))
        self.dust.setCurrentIndex(int(a.get("dust", 0)))
        self.scratches.setCurrentIndex(int(a.get("scratches", 0)))
        self.gutter.setChecked(bool(a.get("gutter")))
        self.dewarp.setChecked(bool(a.get("dewarp")))
        self.rotate.setCurrentIndex([0, 90, 180, 270].index(int(a.get("rotate", 0)) % 360))
        for w in widgets:
            w.blockSignals(False)
        self.angle.setValue(round(float(a.get("angle", 0) or 0) * 10))
        self.brightness.setValue(a.get("brightness", 0))
        self.contrast.setValue(a.get("contrast", 0))
        self.gamma.setValue(a.get("gamma", 100))
        self.saturation.setValue(a.get("saturation", 0))
        self.sharpen.setValue(a.get("sharpen", 0))
        self.denoise.setValue(a.get("denoise", 0))
        self.bw_threshold.setValue(a.get("bw_threshold", 0))


def spin(lo, hi, val, suffix=""):
    s = QSpinBox()
    s.setRange(lo, hi)
    s.setValue(val)
    if suffix:
        s.setSuffix(suffix)
    return s
