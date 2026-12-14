"""Asistente de escaneo por partes: captura guiada de una fotografía grande en varias tomas y unión."""
from __future__ import annotations

import os

import datetime as _dt
import shutil
import threading

import cv2
import numpy as np

from PySide6.QtCore import QObject, QRectF, QSize, Qt, QThread, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout,
                               QLabel, QListWidget, QListWidgetItem, QMessageBox, QProgressBar, QPushButton,
                               QSplitter, QStackedWidget, QVBoxLayout, QWidget)

from .. import stitching, v39
from ..imgio import imread, to_bgr
from ..scanner import ScanRequest
from .widgets import ImageView, to_qimage

LAYOUTS = [
    ("2 tomas — izquierda | derecha", 1, 2),
    ("2 tomas — arriba / abajo", 2, 1),
    ("3 tomas horizontales", 1, 3),
    ("3 tomas verticales", 3, 1),
    ("4 tomas — cuadrícula 2 × 2", 2, 2),
    ("6 tomas — 2 filas × 3 columnas", 2, 3),
    ("6 tomas — 3 filas × 2 columnas", 3, 2),
    ("9 tomas — cuadrícula 3 × 3", 3, 3),
    ("Libre (las tomas que necesite)", 0, 0),
]

_ROWN = {1: [""], 2: ["superior", "inferior"], 3: ["superior", "central", "inferior"]}
_COLN = {1: [""], 2: ["izquierda", "derecha"], 3: ["izquierda", "central", "derecha"]}


def tile_description(rows, cols, idx):
    r, c = divmod(idx, cols)
    a, b = _ROWN[rows][r], _COLN[cols][c]
    if a == "central" and b == "central":
        return "el centro"
    parts = " ".join(p for p in (a, b) if p)
    if parts == "central":
        return "la franja central"
    return f"la parte {parts}"


class GridDiagram(QWidget):
    """Esquema de la fotografía dividida en tomas solapadas."""

    def __init__(self):
        super().__init__()
        self.rows, self.cols, self.current, self.done = 1, 2, 0, 0
        self.setMinimumSize(260, 190)

    def set_state(self, rows, cols, current, done):
        self.rows, self.cols, self.current, self.done = rows, cols, current, done
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        W, H = self.width() - 20, self.height() - 20
        rows, cols = (self.rows, self.cols) if self.rows else (1, max(2, self.done + 1))
        aspect = 1.4
        pw = min(W, H * aspect)
        ph = pw / aspect
        ox, oy = 10 + (W - pw) / 2, 10 + (H - ph) / 2
        p.setPen(QPen(QColor(120, 120, 120), 1))
        p.setBrush(QColor(225, 215, 195))
        p.drawRect(QRectF(ox, oy, pw, ph))
        ov = 0.3
        tw = pw / (cols - (cols - 1) * ov) if cols > 1 else pw
        th = ph / (rows - (rows - 1) * ov) if rows > 1 else ph
        for i in range(rows * cols):
            r, c = divmod(i, cols)
            x = ox + c * tw * (1 - ov)
            y = oy + r * th * (1 - ov)
            if i < self.done:
                col = QColor(60, 170, 90, 90)
            elif i == self.current:
                col = QColor(0, 150, 255, 120)
            else:
                col = QColor(0, 0, 0, 0)
            pen = QPen(QColor(0, 120, 220) if i == self.current else QColor(90, 90, 90), 2 if i == self.current else 1,
                       Qt.SolidLine if i == self.current else Qt.DashLine)
            p.setPen(pen)
            p.setBrush(col)
            p.drawRect(QRectF(x + 2, y + 2, tw - 4, th - 4))
            p.setPen(QColor(30, 30, 30))
            f = QFont()
            f.setBold(True)
            f.setPointSize(11)
            p.setFont(f)
            p.drawText(QRectF(x, y, tw, th), Qt.AlignCenter, "✓" if i < self.done else str(i + 1))
        p.end()


def _scan_tile(backend, req, previous, detect_bg, progress=None, resume=False):
    img = backend.resume(progress) if resume else backend.acquire(req, progress)
    ov = -1
    if previous:
        if progress:
            progress("Comprobando solapamiento con las tomas anteriores…")
        try:
            ov = stitching.quick_overlap(img, previous, detect_bg)
        except stitching.StitchError:
            ov = 0
    return img, ov


def tiles_root() -> str:
    d = os.environ.get("SCANSTUDIO_TILES_DIR") or os.path.join(
        os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "ScanStudio", "Tomas por partes")
    os.makedirs(d, exist_ok=True)
    return d


def new_session_dir() -> str:
    """Carpeta para las tomas de esta unión (caduca a las 24 h de ordenador encendido: ver tempclean)."""
    root = tiles_root()
    d = os.path.join(root, _dt.datetime.now().strftime("%Y-%m-%d %H%M%S"))
    os.makedirs(d, exist_ok=True)
    return d


SESSION_FILE = "sesion.json"  # sesión guardada con «Continuar más tarde» (no caduca hasta terminarla o descartarla)


def _tile_files(d):
    """toma_1.tif, toma_2.tif… consecutivas que existen en la carpeta."""
    out, k = [], 1
    while os.path.exists(os.path.join(d, f"toma_{k}.tif")):
        out.append(os.path.join(d, f"toma_{k}.tif"))
        k += 1
    return out


def read_session(d):
    import json
    try:
        with open(os.path.join(d, SESSION_FILE), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def list_sessions():
    """[(carpeta, texto)] de escaneos por partes que se pueden continuar, el más reciente primero."""
    root = tiles_root()
    out = []
    for n in sorted(os.listdir(root), reverse=True):
        d = os.path.join(root, n)
        if not os.path.isdir(d):
            continue
        tiles = _tile_files(d)
        s = read_session(d)
        if not tiles and not (s and s.get("pending")):
            continue
        if s:
            total = s["rows"] * s["cols"]
            of = f"{len(tiles)} de {total} tomas" if total else f"{len(tiles)} tomas"
            pend = f" + toma {len(tiles) + 1} a medias" if s.get("pending") else ""
            out.append((d, f"{n} · {of}{pend} · {s.get('dpi')} ppp · guardado para continuar"))
        else:
            out.append((d, f"{n} · {len(tiles)} tomas (sin guardar la distribución: se usa la elegida)"))
    return out


def load_tiles_job(paths, progress=None):
    """Lee las tomas guardadas (las enormes se decodifican a disco, no a la RAM)."""
    from .. import importer
    imgs = []
    for k, p in enumerate(paths, 1):
        if progress:
            progress(f"Leyendo la toma {k} de {len(paths)}…", (k - 1) / len(paths))
        imgs.append(importer.read_page(p, 0)[0])
    return imgs


def save_tile(path, img, dpi):
    """Toma en TIFF sin pérdida (16 bits si lo es), para poder volver a unir sin escanear otra vez."""
    import tifffile
    tmp = path + ".part"
    data = img[..., ::-1] if img.ndim == 3 else img
    tifffile.imwrite(tmp, data, photometric="rgb" if img.ndim == 3 else "minisblack", compression="zlib",
                     resolution=(int(dpi), int(dpi)), resolutionunit="INCH", bigtiff=img.nbytes > 2e9,
                     tile=(512, 512) if img.nbytes > 2e8 else None)
    os.replace(tmp, path)


def quick_preview(images, crop="inner", detect_background=True, max_side=1400):
    """Unión aproximada a baja resolución (segundos): para ver cómo quedará el resultado final."""
    from ..imgio import downscale
    small = [downscale(i, max_side)[0] for i in images]
    return stitching.stitch(small, exposure=True, refine=False, crop=crop, detect_background=detect_background)


class _PreviewThread(QThread):
    ready = Signal(object, int)
    failed = Signal(str, int)

    def __init__(self, images, opts, gen):
        super().__init__()
        self.images, self.opts, self.gen = images, opts, gen

    def run(self):
        try:
            res = quick_preview(self.images, **self.opts)
            res.suggest = suggest_crop(res) if self.opts.get("crop") == "bbox" else None
            self.ready.emit(res, self.gen)
        except Exception as e:  # noqa: BLE001
            self.failed.emit(str(e), self.gen)


FULL_QUAD = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]


def suggest_crop(res):
    """Recuadro de recorte sugerido para el resultado de una unión: la fotografía detectada (la mayor) o, si no
    se detecta, la imagen completa (nunca corta lo escaneado sin que el usuario lo decida)."""
    from .. import processing
    try:
        quads = processing.find_photos(res.image)
    except Exception:  # noqa: BLE001
        quads = []
    big = max(quads, key=lambda q: cv2.contourArea(np.asarray(q, np.float32)), default=None)
    return [[float(x), float(y)] for x, y in big] if big is not None else [list(p) for p in FULL_QUAD]


def crop_result_job(img, quad, progress=None):
    """Recorta (y endereza/gira) el resultado de la unión con el recuadro elegido; vale para resultados
    enormes (por bloques, desde disco). Devuelve (imagen, giro aplicado)."""
    from .. import processing
    if progress:
        progress("Recortando el resultado…")
    out = processing.extract_quad(img, quad, inset_px=0)
    info = {"rot": 0}
    if progress:
        progress("Orientando…")
    if out.shape[0] * out.shape[1] > processing.HUGE_PIXELS:
        r = processing.orient_any(out, 0, info=info)
        if r:
            out = r[0]
    else:
        out, _ = processing.straighten_and_orient(out, deskew=False, orient=True, info=info)
    return out, int(info.get("rot", 0))


def _do_stitch(images, opts, progress=None):
    return stitching.stitch(images, progress=progress, **opts)


class StitchWizard(QDialog):
    def __init__(self, parent, backend, tasks, dpi=600, color="color", depth=8):
        super().__init__(parent)
        self.setWindowTitle("Escaneo por partes — fotografía grande")
        self.resize(1050, 720)
        self.backend, self.tasks = backend, tasks
        self.images = []
        self.result = None
        self.result_image = None
        self.result_dpi = dpi
        self.rows, self.cols = 1, 2
        self._is_busy = False
        self.session_dir = None
        self._savers = []
        from PySide6.QtCore import QTimer
        self.live_timer = QTimer(self)
        self.live_timer.setInterval(400)
        self.live_timer.timeout.connect(self._live_tick)
        self._live_seen = False
        self._pv_gen = 0
        self._pv_threads = []

        self.stack = QStackedWidget()
        lay = QVBoxLayout(self)
        lay.addWidget(self.stack)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.hide()
        self.status = QLabel()
        sl = QHBoxLayout()
        sl.addWidget(self.status, 1)
        sl.addWidget(self.progress)
        lay.addLayout(sl)
        self._build_setup(dpi, color, depth)
        self._build_capture()
        self._build_result()

    # ---------------------------------------------------------------- páginas
    def _build_setup(self, dpi, color, depth):
        w = QWidget()
        lay = QHBoxLayout(w)
        left = QVBoxLayout()
        intro = QLabel(
            "<h2>Fotografía más grande que la cama del escáner</h2>"
            "<p>La cama del V39 II mide 216 × 297 mm. Para originales más grandes, la foto se escanea "
            "en varias tomas que se alinean y funden automáticamente, sin costuras visibles.</p>"
            "<ul>"
            "<li><b>Retire la tapa</b> del V39 II (se desmonta tirando hacia arriba) y cubra la foto con una "
            "cartulina o un libro para mantenerla plana.</li>"
            "<li>Deje un <b>solapamiento de 30 % o más</b> entre tomas vecinas.</li>"
            "<li>No importa si la foto queda un poco girada: el programa lo corrige.</li>"
            "<li>Use la <b>misma resolución</b> y modo de color en todas las tomas (se fijan aquí).</li>"
            "</ul>")
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.RichText)
        left.addWidget(intro)
        g = QGroupBox("Configuración")
        f = QFormLayout(g)
        self.layout_cb = QComboBox()
        for name, r, c in LAYOUTS:
            self.layout_cb.addItem(name, (r, c))
        self.dpi_cb = QComboBox()
        for d in [150, 200, 300, 400, 600, 800, 1200, 2400, 4800]:
            self.dpi_cb.addItem(v39.dpi_label(d) if d >= 2400 else f"{d} ppp", d)
        self.dpi_cb.setCurrentIndex(max(0, self.dpi_cb.findData(min(dpi, 4800))))
        if self.dpi_cb.findData(dpi) < 0:
            self.dpi_cb.setCurrentIndex(self.dpi_cb.findData(600))
        self.color_cb = QComboBox()
        self.color_cb.addItem("Color", "color")
        self.color_cb.addItem("Escala de grises", "gray")
        self.color_cb.setCurrentIndex(0 if color == "color" else 1)
        self.depth_cb = QComboBox()
        self.depth_cb.addItem("8 bits por canal", 8)
        self.depth_cb.addItem("16 bits por canal (archivo)", 16)
        self.depth_cb.setCurrentIndex(1 if depth == 16 else 0)
        caps = getattr(self.backend, "caps", None)
        if caps:
            for i in range(self.dpi_cb.count()):
                self.dpi_cb.model().item(i).setEnabled(self.dpi_cb.itemData(i) <= caps["max_dpi"])
            if not caps["depth16"]:
                self.depth_cb.model().item(1).setEnabled(False)
                self.depth_cb.setCurrentIndex(0)
        self.bg_chk = QCheckBox("Ignorar el fondo de la cama (recomendado)")
        self.bg_chk.setChecked(True)
        f.addRow("Distribución", self.layout_cb)
        f.addRow("Resolución", self.dpi_cb)
        f.addRow("Color", self.color_cb)
        f.addRow("Profundidad", self.depth_cb)
        f.addRow(self.bg_chk)
        self.estimate_lbl = QLabel()
        self.estimate_lbl.setWordWrap(True)
        self.estimate_lbl.setTextFormat(Qt.RichText)
        f.addRow(self.estimate_lbl)
        for cb in (self.dpi_cb, self.color_cb, self.depth_cb, self.layout_cb):
            cb.currentIndexChanged.connect(self._update_estimate)
        left.addWidget(g)
        left.addStretch(1)
        btns = QHBoxLayout()
        self.files_btn = QPushButton("Unir archivos ya escaneados…")
        self.continue_btn = QPushButton("Continuar un escaneo guardado…")
        self.continue_btn.setToolTip("Retoma un escaneo por partes guardado con «Continuar más tarde» (o las tomas "
                                     "de uno que se interrumpió) y sigue con la toma que falta")
        self.continue_btn.clicked.connect(self._continue_session)
        self.start_btn = QPushButton("Comenzar ▶")
        self.start_btn.setObjectName("primary")
        cancel = QPushButton("Cancelar")
        cancel.clicked.connect(self.reject)
        btns.addWidget(self.files_btn)
        btns.addWidget(self.continue_btn)
        btns.addStretch(1)
        btns.addWidget(cancel)
        btns.addWidget(self.start_btn)
        left.addLayout(btns)
        lay.addLayout(left, 3)
        self.setup_diagram = GridDiagram()
        lay.addWidget(self.setup_diagram, 2)
        self.layout_cb.currentIndexChanged.connect(self._layout_changed)
        self.start_btn.clicked.connect(self._start)
        self.files_btn.clicked.connect(self._from_files)
        self._layout_changed()
        self._update_estimate()
        self.stack.addWidget(w)

    def _build_capture(self):
        w = QWidget()
        lay = QHBoxLayout(w)
        left = QVBoxLayout()
        self.diagram = GridDiagram()
        left.addWidget(self.diagram, 2)
        self.instr = QLabel()
        self.instr.setWordWrap(True)
        self.instr.setTextFormat(Qt.RichText)
        self.instr.setMinimumHeight(110)
        left.addWidget(self.instr)
        self.overlap_lbl = QLabel()
        self.overlap_lbl.setWordWrap(True)
        left.addWidget(self.overlap_lbl)
        b = QHBoxLayout()
        self.back_btn = QPushButton("◀ Configuración")
        self.redo_btn = QPushButton("Repetir última toma")
        self.scan_btn = QPushButton("Escanear toma")
        self.scan_btn.setObjectName("primary")
        self.scan_btn.setMinimumHeight(36)
        self.join_btn = QPushButton("Unir ahora")
        self.cancel_scan_btn = QPushButton("Cancelar escaneo")
        self.cancel_scan_btn.setToolTip("Detiene la toma en curso. Lo ya escaneado se conserva y se puede reanudar "
                                        "donde quedó (sin mover la foto).")
        self.cancel_scan_btn.hide()
        self.later_btn = QPushButton("Continuar más tarde")
        self.later_btn.setToolTip("Guarda las tomas y la configuración y cierra el asistente. Para seguir: "
                                  "«Escaneo por partes» → «Continuar un escaneo guardado…».")
        b.addWidget(self.back_btn)
        b.addWidget(self.redo_btn)
        b.addWidget(self.later_btn)
        b.addStretch(1)
        b.addWidget(self.cancel_scan_btn)
        b.addWidget(self.join_btn)
        b.addWidget(self.scan_btn)
        left.addLayout(b)
        lay.addLayout(left, 3)
        right = QVBoxLayout()
        self.pv_title = QLabel("<b>Vista previa de la unión</b>")
        right.addWidget(self.pv_title)
        split = QSplitter(Qt.Vertical)
        self.pv_view = ImageView()
        self.pv_view._empty_text = "Aparecerá al tener 2 tomas"
        self.pv_view.setMinimumHeight(160)
        split.addWidget(self.pv_view)
        tw = QWidget()
        tl = QVBoxLayout(tw)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.addWidget(QLabel("Tomas capturadas:"))
        self.thumbs = QListWidget()
        self.thumbs.setIconSize(QSize(120, 120))
        self.thumbs.setViewMode(QListWidget.IconMode)
        self.thumbs.setResizeMode(QListWidget.Adjust)
        self.thumbs.setMovement(QListWidget.Static)
        tl.addWidget(self.thumbs)
        self.tiles_lbl = QLabel()
        self.tiles_lbl.setWordWrap(True)
        self.tiles_lbl.setStyleSheet("color: gray")
        tl.addWidget(self.tiles_lbl)
        self.open_tiles_btn = QPushButton("Abrir carpeta de las tomas")
        self.open_tiles_btn.clicked.connect(lambda: self.session_dir and os.startfile(self.session_dir))
        self.open_tiles_btn.setEnabled(False)
        tl.addWidget(self.open_tiles_btn)
        split.addWidget(tw)
        split.setSizes([360, 260])
        right.addWidget(split, 1)
        lay.addLayout(right, 2)
        self.back_btn.clicked.connect(lambda: self.stack.setCurrentIndex(0))
        self.redo_btn.clicked.connect(self._redo)
        self.scan_btn.clicked.connect(self._scan)
        self.join_btn.clicked.connect(self._stitch)
        self.cancel_scan_btn.clicked.connect(self._cancel_scan)
        self.later_btn.clicked.connect(lambda: self._save_for_later())
        self.stack.addWidget(w)

    def _build_result(self):
        w = QWidget()
        lay = QHBoxLayout(w)
        self.view = ImageView()
        self.view._empty_text = "Uniendo…"
        lay.addWidget(self.view, 3)
        right = QVBoxLayout()
        g = QGroupBox("Opciones de unión")
        f = QFormLayout(g)
        self.crop_cb = QComboBox()
        self.crop_cb.addItem("Todo lo escaneado (recorte a mano)", "bbox")
        self.crop_cb.addItem("Rectángulo interior (corta las esquinas)", "inner")
        self.crop_cb.setToolTip("«Todo lo escaneado» no pierde nada: el recorte se elige después con el recuadro "
                                "naranja. «Rectángulo interior» recorta solo, pero puede cortar esquinas.")
        self.expo_chk = QCheckBox("Igualar exposición entre tomas")
        self.expo_chk.setChecked(True)
        self.refine_chk = QCheckBox("Alineación subpíxel (ECC)")
        self.refine_chk.setChecked(True)
        f.addRow("Recorte", self.crop_cb)
        f.addRow(self.expo_chk)
        f.addRow(self.refine_chk)
        right.addWidget(g)
        gc = QGroupBox("Recorte de la fotografía")
        fc = QVBoxLayout(gc)
        self.crop_auto_chk = QCheckBox("Recortar y enderezar al agregar")
        self.crop_auto_chk.setChecked(True)
        self.crop_auto_chk.setToolTip("El recuadro naranja se detecta solo; ajústelo arrastrando esquinas, lados o el "
                                      "recuadro entero. Se aplica al pulsar «Agregar al lote».")
        fc.addWidget(self.crop_auto_chk)
        hint = QLabel("Arrastre las esquinas, los lados o el recuadro naranja para elegir qué se conserva. "
                      "Use la rueda del ratón para acercar.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray")
        fc.addWidget(hint)
        cl = QHBoxLayout()
        self.crop_detect_btn = QPushButton("Detectar de nuevo")
        self.crop_inner_btn = QPushButton("Rectángulo interior")
        self.crop_inner_btn.setToolTip("Recuadro máximo sin bordes vacíos (puede cortar esquinas)")
        self.crop_full_btn = QPushButton("Imagen completa")
        cl.addWidget(self.crop_detect_btn)
        cl.addWidget(self.crop_inner_btn)
        cl.addWidget(self.crop_full_btn)
        fc.addLayout(cl)
        right.addWidget(gc)
        self.crop_quad = None
        self.result_origin = None
        self.crop_auto_chk.toggled.connect(lambda on: self._show_crop())
        self.crop_detect_btn.clicked.connect(self._detect_crop)
        self.crop_full_btn.clicked.connect(lambda: self._set_crop(FULL_QUAD))
        self.crop_inner_btn.clicked.connect(
            lambda: self._set_crop((self.result.inner_quad if self.result is not None else None) or FULL_QUAD))
        self.view.quads_edited.connect(self._crop_edited)
        self.report = QLabel()
        self.report.setWordWrap(True)
        self.report.setAlignment(Qt.AlignTop)
        right.addWidget(self.report, 1)
        self.restitch_btn = QPushButton("Volver a unir con estas opciones")
        self.to_tiles_btn = QPushButton("◀ Volver a las tomas")
        self.accept_btn = QPushButton("Agregar al lote ✔")
        self.accept_btn.setMinimumHeight(36)
        self.accept_btn.setObjectName("primary")
        right.addWidget(self.restitch_btn)
        right.addWidget(self.to_tiles_btn)
        right.addWidget(self.accept_btn)
        lay.addLayout(right, 1)
        self.restitch_btn.clicked.connect(self._stitch)
        self.crop_cb.currentIndexChanged.connect(lambda _i: self._update_preview())
        self.to_tiles_btn.clicked.connect(lambda: self.stack.setCurrentIndex(1))
        self.accept_btn.clicked.connect(self._accept)
        self.stack.addWidget(w)

    # ---------------------------------------------------------------- lógica
    @property
    def total(self):
        return self.rows * self.cols

    def _update_estimate(self):
        """Tiempo y tamaño de cada toma (cama completa) y del resultado, según resolución/modo/profundidad."""
        import shutil
        import tempfile
        dpi, color, depth = self.dpi_cb.currentData(), self.color_cb.currentData(), self.depth_cb.currentData()
        if not dpi:
            return
        secs = v39.estimate_seconds(v39.BED_H_MM, dpi, color)
        tile = v39.estimate_bytes(v39.BED_W_MM, v39.BED_H_MM, dpi, color, depth)
        rows, cols = self.layout_cb.currentData() or (0, 0)
        n = rows * cols or 2
        result = tile * (1 + 0.7 * (n - 1))  # con ~30 % de solapamiento
        free = shutil.disk_usage(tempfile.gettempdir()).free
        need = tile * n * 2 + result  # tomas + copia guardada + resultado
        txt = (f"Cada toma (cama completa): <b>~{v39.human_time(secs)}</b> y <b>{v39.human_size(tile)}</b>; "
               f"resultado de {n} tomas: ~{v39.human_size(result)}.")
        if dpi >= 2400:
            txt += ("<br><span style='color:#c88a00'>Resolución muy alta: las tomas y la unión se procesan en "
                    "disco, por bloques (más lento). 8 bits por canal reduce el tamaño a la mitad.</span>")
        if need > 0.9 * free:
            txt += (f"<br><span style='color:#d03030'>Espacio en disco insuficiente: hacen falta unos "
                    f"{v39.human_size(need)} y hay {v39.human_size(free)} libres.</span>")
        self.estimate_lbl.setText(txt)

    def _layout_changed(self):
        self.rows, self.cols = self.layout_cb.currentData()
        self.setup_diagram.set_state(self.rows, self.cols, -1, 0)

    def _busy(self, on, msg=""):
        self._is_busy = on
        self.progress.setVisible(on)
        for b in (self.scan_btn, self.redo_btn, self.join_btn, self.back_btn, self.restitch_btn, self.accept_btn,
                  self.start_btn, self.files_btn, self.continue_btn, self.later_btn):
            b.setEnabled(not on)
        self.status.setText(msg)
        if not on:
            self.cancel_scan_btn.hide()
            self._refresh()

    def _scanning(self, msg):
        from ..proc import CANCEL
        CANCEL.clear()  # aquí (no en la tarea): una cancelación pulsada al instante no debe perderse
        self._busy(True, msg)
        self.cancel_scan_btn.setEnabled(True)
        self.cancel_scan_btn.setText("Cancelar escaneo")
        self.cancel_scan_btn.show()
        self._live_seen = False
        self.live_timer.start()

    def _cancel_scan(self):
        from ..proc import CANCEL
        CANCEL.set()
        self.cancel_scan_btn.setEnabled(False)
        self.cancel_scan_btn.setText("Cancelando…")
        self.status.setText("Cancelando: el escáner termina la línea y vuelve al inicio (lo escaneado se conserva)…")

    def _start(self):
        self.images = []
        self.thumbs.clear()
        self.overlap_lbl.setText("")
        self.session_dir = None
        self._pv_gen += 1
        self.pv_view.set_image(None)
        self.tiles_lbl.setText("")
        self.stack.setCurrentIndex(1)
        self._refresh()

    def _refresh(self):
        n = len(self.images)
        free = self.total == 0
        self.diagram.set_state(self.rows, self.cols, n if (free or n < self.total) else -1, n)
        if not free and n >= self.total:
            self.instr.setText("<h3>Todas las tomas están listas</h3><p>Pulse <b>Unir ahora</b>.</p>")
            self.scan_btn.setEnabled(False)
        else:
            k = n + 1
            if free:
                where = "la siguiente zona de la fotografía" if n else "una esquina de la fotografía"
                head = f"Toma {k}"
            else:
                where = tile_description(self.rows, self.cols, n)
                head = f"Toma {k} de {self.total}"
            extra = "" if n == 0 else " Debe incluir al menos un 30 % de lo ya escaneado."
            self.instr.setText(
                f"<h3>{head}</h3><p>Coloque la fotografía <b>boca abajo</b> de modo que <b>{where}</b> "
                f"quede sobre el cristal.{extra}</p><p style='color:gray'>Consejo: para la mitad opuesta puede girar "
                "la foto 180° y apoyarla en la misma esquina de la cama; el programa corrige el giro.</p>")
            self.scan_btn.setText(f"Escanear toma {k}")
            self.scan_btn.setEnabled(not self._is_busy)
        self.redo_btn.setEnabled(n > 0 and not self._is_busy)
        self.join_btn.setEnabled(n >= 2 and not self._is_busy)
        self.later_btn.setEnabled((n > 0 or self._pending_tile()) and not self._is_busy)
        try:
            self.continue_btn.setEnabled(not self._is_busy and bool(list_sessions()))
        except OSError:
            self.continue_btn.setEnabled(False)

    def _request(self):
        return ScanRequest(dpi=self.dpi_cb.currentData(), color=self.color_cb.currentData(),
                           depth=self.depth_cb.currentData())

    def _scan(self):
        if hasattr(self.backend, "set_tile_hint"):
            if self.total:
                self.backend.set_tile_hint(self.rows, self.cols, len(self.images))
            else:
                self.backend.set_tile_hint(1, max(2, len(self.images) + 1), len(self.images))
        self._scanning("Escaneando…")
        self.tasks.run(_scan_tile, self.backend, self._request(), list(self.images), self.bg_chk.isChecked(),
                       on_done=self._scanned, on_error=self._error,
                       on_progress=lambda m, f: self.status.setText(m))

    # ---- toma interrumpida: reanudar donde quedó
    def _pending_tile(self):
        """True si la toma siguiente quedó a medias en el escáner (se puede continuar en la línea siguiente)."""
        b = self.backend
        if not getattr(b, "can_resume", lambda: False)():
            return False
        meta = b.resume_meta() or {}
        return meta.get("mode") == "stitch" and meta.get("session") == self.session_dir

    def _resume_tile(self):
        self._scanning(f"Reanudando la toma {len(self.images) + 1} donde quedó…")
        self.tasks.run(_scan_tile, self.backend, self._request(), list(self.images), self.bg_chk.isChecked(),
                       resume=True, on_done=self._scanned, on_error=self._error,
                       on_progress=lambda m, f: self.status.setText(m))

    def _ask_pending(self):
        """La toma se detuvo (cancelada o fallo): reanudar ahora, más tarde o repetirla entera."""
        k = len(self.images) + 1
        b = self.backend
        try:
            if self.session_dir is None:
                self.session_dir = new_session_dir()
        except OSError:
            pass
        b.set_resume_meta({"mode": "stitch", "session": self.session_dir, "tile": k})
        self._refresh()
        box = QMessageBox(self)
        box.setWindowTitle("Toma incompleta")
        box.setIcon(QMessageBox.Warning)
        box.setText(f"La toma {k} se detuvo antes de terminar. Lo escaneado se conservó.\n\n{b.resume_info()}\n\n"
                    "Puede continuarla justo donde quedó (sólo se escanea lo que falta). No mueva la fotografía.")
        now = box.addButton("Reanudar ahora", QMessageBox.AcceptRole)
        later = box.addButton("Continuar más tarde", QMessageBox.ActionRole)
        redo = box.addButton("Repetir la toma entera", QMessageBox.DestructiveRole)
        box.setDefaultButton(now)
        box.exec()
        if box.clickedButton() is now:
            self._resume_tile()
        elif box.clickedButton() is later:
            self._save_for_later()
        elif box.clickedButton() is redo:
            b._clear_resume()
            self._refresh()
            self.status.setText(f"Toma {k} descartada: pulse «Escanear toma {k}» para repetirla.")

    # ---- continuar más tarde
    def _save_for_later(self, close=True):
        import json
        import time
        try:
            if self.session_dir is None:
                self.session_dir = new_session_dir()
        except OSError as e:
            QMessageBox.warning(self, "Continuar más tarde", f"No se pudo crear la carpeta de las tomas: {e}")
            return False
        self.status.setText("Guardando las tomas…")
        self.wait_saved()
        tiles = _tile_files(self.session_dir)[:len(self.images)]
        if len(tiles) < len(self.images):
            QMessageBox.warning(self, "Continuar más tarde",
                                "Algunas tomas no se pudieron guardar en disco (falta espacio): no se puede continuar "
                                "más tarde. Libere espacio o una ahora las tomas.")
            return False
        data = {"rows": self.rows, "cols": self.cols, "dpi": self.dpi_cb.currentData(),
                "color": self.color_cb.currentData(), "depth": self.depth_cb.currentData(),
                "bg": self.bg_chk.isChecked(), "tiles": len(tiles), "pending": self._pending_tile(),
                "saved": time.strftime("%Y-%m-%d %H:%M:%S")}
        tmp = os.path.join(self.session_dir, SESSION_FILE + ".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, os.path.join(self.session_dir, SESSION_FILE))
        from ..proc import log
        log(f"Por partes: sesión guardada para continuar más tarde: {self.session_dir} {data}")
        if close:
            QMessageBox.information(
                self, "Continuar más tarde",
                f"Se guardaron {len(tiles)} tomas" + (" y la toma a medias" if data["pending"] else "") +
                ".\n\nPara seguir: «Escaneo por partes» → «Continuar un escaneo guardado…»." +
                ("\nNo mueva la fotografía si va a reanudar la toma a medias." if data["pending"] else "") +
                "\n\nLa sesión guardada no caduca hasta que la termine o la descarte.")
            self._closing_saved = True
            if hasattr(self.backend, "set_tile_hint"):
                self.backend.set_tile_hint(0, 0, 0)
            super().reject()
        return True

    _closing_saved = False

    def _continue_session(self):
        from PySide6.QtWidgets import QInputDialog
        sessions = list_sessions()
        if not sessions:
            QMessageBox.information(self, "Continuar", "No hay escaneos por partes guardados.")
            return
        labels = [t for _, t in sessions]
        lab, ok = QInputDialog.getItem(self, "Continuar un escaneo guardado", "Escaneo por partes:", labels, 0, False)
        if not ok:
            return
        self.open_session(sessions[labels.index(lab)][0])

    def open_session(self, d):
        """Carga las tomas guardadas de la carpeta `d` y sigue desde la siguiente (o reanuda la que quedó a medias)."""
        s = read_session(d) or {}
        if s:
            r, c = s.get("rows", 0), s.get("cols", 0)
            i = next((i for i in range(self.layout_cb.count()) if self.layout_cb.itemData(i) == (r, c)), -1)
            if i >= 0:
                self.layout_cb.setCurrentIndex(i)
            for cb, key in ((self.dpi_cb, "dpi"), (self.color_cb, "color"), (self.depth_cb, "depth")):
                j = cb.findData(s.get(key))
                if j >= 0:
                    cb.setCurrentIndex(j)
            self.bg_chk.setChecked(bool(s.get("bg", True)))
        tiles = _tile_files(d)
        if tiles and not s:
            dpi = _read_dpi(tiles[0])
            j = self.dpi_cb.findData(dpi) if dpi else -1
            if j >= 0:
                self.dpi_cb.setCurrentIndex(j)
        self._start()
        self.session_dir = d
        self.open_tiles_btn.setEnabled(True)
        self.tiles_lbl.setText(f"Tomas en «{d}».")
        if not tiles:
            self._after_load([])
            return
        self._busy(True, "Leyendo las tomas guardadas…")
        self.progress.setRange(0, 100)
        self.tasks.run(load_tiles_job, tiles, on_done=self._after_load,
                       on_error=lambda m: (self._busy(False, ""), QMessageBox.warning(self, "Continuar", m)),
                       on_progress=lambda m, f: (self.status.setText(m), f >= 0 and self.progress.setValue(int(f * 100))))

    def _after_load(self, imgs):
        self.progress.setRange(0, 0)
        self.images = list(imgs)
        self.thumbs.clear()
        for k, img in enumerate(self.images, 1):
            self.thumbs.addItem(QListWidgetItem(QIcon(QPixmap.fromImage(to_qimage(img, 360))), f"Toma {k}"))
        self._update_preview()
        self._busy(False, f"{len(self.images)} tomas cargadas.")
        if self._pending_tile():
            self._ask_pending()

    def _live_tick(self):
        """Lo que el escáner ya ha leído de la toma en curso (franja a franja), mientras avanza."""
        from ..scanner import live_preview
        try:
            res = live_preview(self.backend)
        except Exception:  # noqa: BLE001
            res = None
        if res is None:
            return
        img, pct, label = res
        self.pv_view.set_image(img, keep_view=self._live_seen)
        self._live_seen = True
        self.pv_title.setText(f"<b>Escaneando la toma {len(self.images) + 1}</b> <span style='color:gray'>· "
                              f"{pct} %</span>")
        self.progress.setRange(0, 100)
        self.progress.setValue(int(pct))

    def _scanned(self, res):
        self.live_timer.stop()
        self.progress.setRange(0, 0)
        img, ov = res
        warn = getattr(self.backend, "last_warning", "") or ""
        if getattr(self.backend, "can_resume", lambda: False)():  # la toma quedó a medias: no es una toma válida
            self._busy(False, warn)
            self._ask_pending()
            return
        if warn.startswith("Escaneo INCOMPLETO"):  # incompleta sin posibilidad de reanudar
            self._busy(False, warn)
            if QMessageBox.question(self, "Toma incompleta", warn + "\n\n¿Usarla así de todos modos? (Lo normal es "
                                    "repetirla entera.)", QMessageBox.Yes | QMessageBox.No,
                                    QMessageBox.No) != QMessageBox.Yes:
                return
        self.images.append(img)
        it = QListWidgetItem(QIcon(QPixmap.fromImage(to_qimage(img, 360))), f"Toma {len(self.images)}")
        self.thumbs.addItem(it)
        if ov < 0:
            self.overlap_lbl.setText("")
        elif ov >= 40:
            self.overlap_lbl.setText(f"<span style='color:#2e9d4e'>✔ Solapamiento correcto ({ov} puntos en común).</span>")
        elif ov >= 15:
            self.overlap_lbl.setText(f"<span style='color:#c88a00'>⚠ Solapamiento justo ({ov} puntos). "
                                     "Si la unión falla, repita la toma con más área en común.</span>")
        else:
            self.overlap_lbl.setText("<span style='color:#d03030'>✖ No se encontró área en común con las tomas "
                                     "anteriores. Repita la toma con ≥ 30 % de solapamiento.</span>")
        self._save_tile_async(img, len(self.images))
        self._update_preview()
        warn = getattr(self.backend, "last_warning", "")
        self._busy(False, warn or f"Toma {len(self.images)} capturada.")
        if self.total and len(self.images) >= self.total:
            self._stitch()

    def _redo(self):
        if self.images:
            self.images.pop()
            self.thumbs.takeItem(self.thumbs.count() - 1)
            self.overlap_lbl.setText("")
            self._refresh()
            self._update_preview()

    # ---- tomas en disco (no perder un escaneo largo si la unión falla) y vista previa
    def _save_tile_async(self, img, k):
        try:
            if self.session_dir is None:
                self.session_dir = new_session_dir()
        except OSError:
            return
        path = os.path.join(self.session_dir, f"toma_{k}.tif")
        dpi = self.dpi_cb.currentData()
        free = shutil.disk_usage(self.session_dir).free
        if img.nbytes * 1.2 + 5e9 > free:  # sin espacio de sobra: no se duplica la toma en disco
            from ..proc import log
            log(f"Por partes: toma {k} NO guardada (espacio libre {free / 1e9:.1f} GB)")
            self.tiles_lbl.setText("No hay espacio en disco para guardar una copia de las tomas (la unión "
                                   "funciona igual).")
            return

        def work():
            from ..proc import log
            try:
                save_tile(path, img, dpi)
                log(f"Por partes: toma {k} guardada en {path}")
            except Exception as e:  # noqa: BLE001
                log(f"Por partes: no se pudo guardar la toma {k}: {e!r}")
        th = threading.Thread(target=work, daemon=False)
        th.start()
        self._savers.append(th)
        self.open_tiles_btn.setEnabled(True)
        self.tiles_lbl.setText(f"Las tomas se guardan en «{self.session_dir}» (TIFF sin pérdida): si la unión "
                               "falla, se pueden volver a unir con «Unir archivos ya escaneados».")

    def wait_saved(self, timeout=None):
        for th in list(self._savers):
            th.join(timeout)
        self._savers = [th for th in self._savers if th.is_alive()]

    def _update_preview(self):
        self._pv_gen += 1
        gen = self._pv_gen
        if len(self.images) < 2:
            self.pv_view.set_image(None)
            self.pv_title.setText("<b>Vista previa de la unión</b>")
            return
        self.pv_title.setText("<b>Vista previa de la unión</b> <span style='color:gray'>· calculando…</span>")
        opts = dict(crop=self.crop_cb.currentData(), detect_background=self.bg_chk.isChecked())
        th = _PreviewThread(list(self.images), opts, gen)
        th.ready.connect(self._preview_ready)
        th.failed.connect(self._preview_failed)
        th.finished.connect(lambda th=th: th in self._pv_threads and self._pv_threads.remove(th))
        self._pv_threads.append(th)
        th.start()

    def _preview_ready(self, res, gen):
        if gen != self._pv_gen:
            return
        self.pv_view.set_image(res.image)
        q = getattr(res, "suggest", None)
        self.pv_view.set_overlays([q] if q else [], editable=False)
        self.pv_title.setText(f"<b>Vista previa de la unión</b> <span style='color:gray'>· {len(self.images)} "
                              "tomas (aproximada; la final es a resolución completa"
                              + ("; recuadro naranja = recorte sugerido, se ajusta a mano al unir" if q else "")
                              + ")</span>")

    def _preview_failed(self, msg, gen):
        if gen != self._pv_gen:
            return
        self.pv_view.set_image(None)
        self.pv_title.setText(f"<b>Vista previa de la unión</b> <span style='color:#c88a00'>· aún no se puede "
                              f"unir: {msg[:120]}</span>")

    def _from_files(self):
        from .. import importer
        start = self.session_dir or (tiles_root() if os.path.isdir(tiles_root()) else "")
        pats = " ".join("*" + e for e in importer.IMAGE_EXTS)
        files, _ = QFileDialog.getOpenFileNames(self, "Seleccione las tomas a unir", start,
                                                f"Imágenes ({pats})")
        if len(files) < 2:
            if files:
                QMessageBox.information(self, "Unir", "Seleccione al menos dos imágenes.")
            return
        imgs = []
        try:
            from .. import importer
            for p in files:
                imgs.append(importer.read_page(p, 0)[0])
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Unir", str(e))
            return
        # homogeneizar canales y profundidad
        if len({i.ndim for i in imgs}) > 1:
            imgs = [to_bgr(i) for i in imgs]
        if len({i.dtype for i in imgs}) > 1:
            imgs = [(i >> 8).astype("uint8") if i.dtype.name == "uint16" else i for i in imgs]
        self.images = imgs
        self.result_dpi = _read_dpi(files[0]) or self.dpi_cb.currentData()
        self.thumbs.clear()
        for k, img in enumerate(imgs):
            self.thumbs.addItem(QListWidgetItem(QIcon(QPixmap.fromImage(to_qimage(img, 360))),
                                                os.path.basename(files[k])))
        self.rows, self.cols = 0, 0
        self.stack.setCurrentIndex(1)
        self._update_preview()  # también con tomas desde archivos
        self._stitch()

    def _stitch(self):
        if len(self.images) < 2:
            return
        self.stack.setCurrentIndex(2)
        self.view.set_image(None)
        self.report.setText("")
        self.progress.setRange(0, 100)
        self._busy(True, "Uniendo tomas…")
        opts = dict(exposure=self.expo_chk.isChecked(), refine=self.refine_chk.isChecked(),
                    crop=self.crop_cb.currentData(), detect_background=self.bg_chk.isChecked())
        self.tasks.run(_do_stitch, list(self.images), opts, on_done=self._stitched, on_error=self._stitch_error,
                       on_progress=self._stitch_progress)

    def _stitch_progress(self, msg, frac):
        self.status.setText(msg)
        if frac >= 0:
            self.progress.setValue(int(frac * 100))

    def _stitched(self, res):
        self.progress.setRange(0, 0)
        self.result = res
        self.view.set_image(res.image)
        self.result_preview_ok = True
        self._detect_crop()
        h, w = res.image.shape[:2]
        dpi = self.result_dpi if self.rows == 0 else self.dpi_cb.currentData()
        self.result_dpi = dpi
        size = f"{v39.px_to_mm(w, dpi) / 10:.1f} × {v39.px_to_mm(h, dpi) / 10:.1f} cm a {dpi} ppp"
        self.report.setText("<b>Unión completada</b><br>" + size + "<br><br>" + "<br>".join(res.report))
        self._busy(False, "Unión completada. Revise el resultado y pulse «Agregar al lote».")

    def _stitch_error(self, msg):
        self.progress.setRange(0, 0)
        self._busy(False, "")
        self.stack.setCurrentIndex(1)
        extra = (f"\n\nLas tomas están guardadas en:\n{self.session_dir}\n(puede volver a unirlas con «Unir archivos "
                 "ya escaneados» sin escanear otra vez)") if self.session_dir else ""
        QMessageBox.warning(self, "No se pudo unir", msg + extra)

    def _error(self, msg):
        self.live_timer.stop()
        self.progress.setRange(0, 0)
        self._busy(False, "")
        self._live_seen = False
        self._update_preview()
        if "cancelad" in msg.lower():  # cancelado antes de recibir datos: no hay nada que conservar
            self.status.setText(f"Toma {len(self.images) + 1} cancelada.")
            return
        extra = ""
        if self.images:
            extra = ("\n\nLas tomas anteriores se conservan. Puede repetir esta toma o pulsar «Continuar más tarde» "
                     "para seguir otro día.")
        QMessageBox.warning(self, "Error de escaneo", msg + extra)

    # ---- recorte del resultado (en este panel, antes de agregarlo al lote)
    def _detect_crop(self):
        if self.result is None:
            return
        self._set_crop(suggest_crop(self.result))

    def _set_crop(self, q):
        self.crop_quad = [[float(x), float(y)] for x, y in q]
        self._show_crop()

    def _show_crop(self):
        on = self.crop_auto_chk.isChecked() and self.crop_quad is not None
        self.view.set_overlays([self.crop_quad] if on else [], editable=on)
        self.crop_detect_btn.setEnabled(self.crop_auto_chk.isChecked())
        self.crop_full_btn.setEnabled(self.crop_auto_chk.isChecked())
        self.crop_inner_btn.setEnabled(self.crop_auto_chk.isChecked() and self.result is not None
                                       and self.result.inner_quad is not None)

    def _crop_edited(self, quads):
        if quads:
            self.crop_quad = [[float(x), float(y)] for x, y in quads[0]]
            self.status.setText("Recuadro ajustado: se aplicará al pulsar «Agregar al lote» (si se sale de la "
                                "imagen, esa parte quedará transparente).")

    def _accept(self):
        if self.result is None:
            return
        q = self.crop_quad if self.crop_auto_chk.isChecked() else None
        full = q is None or np.allclose(np.asarray(q, np.float64), FULL_QUAD, atol=1e-6)
        if full:
            self.result_image = self.result.image
            self.result_origin = {"src": self.result.image, "quad": [list(p) for p in FULL_QUAD], "rot": 0,
                                  "skew": 0.0}
            self.accept()
            return
        self._busy(True, "Recortando y enderezando el resultado…")
        self.progress.setRange(0, 0)
        self.tasks.run(crop_result_job, self.result.image, q, on_done=self._cropped,
                       on_error=lambda m: (self._busy(False, ""), QMessageBox.warning(self, "Recorte", m)),
                       on_progress=lambda m, f: self.status.setText(m))

    def _cropped(self, res):
        img, rot = res
        self._busy(False, "")
        self.result_image = img
        self.result_origin = {"src": self.result.image, "quad": self.crop_quad, "rot": rot, "skew": 0.0}
        self.accept()

    def done(self, r):
        self._pv_gen += 1
        for th in list(self._pv_threads):
            th.wait(30000)
        self.wait_saved(120)
        super().done(r)

    def reject(self):
        if self._is_busy:
            return
        if (self.images or self._pending_tile()) and self.result_image is None:
            box = QMessageBox(self)
            box.setWindowTitle("Cerrar")
            box.setText("¿Qué hacer con las tomas capturadas?")
            later = box.addButton("Guardar para continuar más tarde", QMessageBox.AcceptRole)
            drop = box.addButton("Descartarlas", QMessageBox.DestructiveRole)
            box.addButton("Seguir aquí", QMessageBox.RejectRole)
            box.setDefaultButton(later)
            box.exec()
            if box.clickedButton() is later:
                self._save_for_later()
                return
            if box.clickedButton() is not drop:
                return
            self._end_session()
        if hasattr(self.backend, "set_tile_hint"):
            self.backend.set_tile_hint(0, 0, 0)
        super().reject()

    def _end_session(self):
        """La sesión terminó (unida o descartada): deja de guardarse para continuar; sus tomas caducan como
        cualquier temporal (24 h de ordenador encendido)."""
        if self._pending_tile():
            self.backend._clear_resume()
        if self.session_dir:
            try:
                os.remove(os.path.join(self.session_dir, SESSION_FILE))
            except OSError:
                pass

    def accept(self):
        self._end_session()
        if hasattr(self.backend, "set_tile_hint"):
            self.backend.set_tile_hint(0, 0, 0)
        super().accept()


def _read_dpi(path):
    if path.lower().endswith((".tif", ".tiff")):  # tifffile lee la cabecera sin límite de tamaño de imagen
        try:
            import tifffile
            with tifffile.TiffFile(path) as tf:
                tags = tf.pages[0].tags
                xr = tags.get("XResolution")
                unit = tags.get("ResolutionUnit")
                if xr is not None:
                    num, den = xr.value if isinstance(xr.value, tuple) else (xr.value, 1)
                    v = float(num) / float(den or 1)
                    if unit is not None and int(unit.value) == 3:  # centímetros
                        v *= 2.54
                    if v > 1:
                        return int(round(v))
        except Exception:  # noqa: BLE001
            pass
    try:
        from PIL import Image
        Image.MAX_IMAGE_PIXELS = None  # sólo se lee la cabecera; los escaneos grandes son legítimos
        with Image.open(path) as im:
            d = im.info.get("dpi")
            if d and d[0] > 1:
                return int(round(float(d[0])))
    except Exception:
        pass
    return None

