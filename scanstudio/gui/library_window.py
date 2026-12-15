"""Biblioteca y Galería, al estilo de Fotos de iOS: barra lateral (Fotos, Colecciones, Libros, Carpetas), cuadrícula
de fotos cuadradas sin rótulos, vista de detalle a pantalla completa con «ⓘ» para los datos, Personas en círculos,
y Medios, Categorías, Lugares y Fechas como álbumes con portada."""
from __future__ import annotations

import json
import os
import shutil
import urllib.parse

from PySide6.QtCore import QByteArray, QPoint, QRect, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (QBrush, QColor, QDesktopServices, QFont, QIcon, QKeySequence, QPainter, QPainterPath,
                           QPen, QPixmap, QShortcut)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QFileDialog, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QInputDialog, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox,
                               QPlainTextEdit, QPushButton, QScrollArea, QSlider, QSplitter, QStackedWidget,
                               QTextBrowser, QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import catalog as C
from .widgets import ImageView, TaskManager, to_qimage

APP = "ScanStudio"
ROLE = Qt.UserRole
ACCENT = "#0A84FF"

# ------------------------------------------------------------------ símbolos (trazos al estilo SF Symbols)
_SYM = {
    "photos": '<rect x="3" y="3" width="7.5" height="7.5" rx="1.6"/><rect x="13.5" y="3" width="7.5" height="7.5" '
              'rx="1.6"/><rect x="3" y="13.5" width="7.5" height="7.5" rx="1.6"/><rect x="13.5" y="13.5" '
              'width="7.5" height="7.5" rx="1.6"/>',
    "heart": '<path d="M12 20s-7.5-4.6-7.5-10.2A4.3 4.3 0 0 1 12 7.3a4.3 4.3 0 0 1 7.5 2.5C19.5 15.4 12 20 12 20z"/>',
    "clock": '<circle cx="12" cy="12" r="8.5"/><path d="M12 7v5l3.5 2"/>',
    "people": '<circle cx="9" cy="8.5" r="3.3"/><path d="M3 19.5c.6-3.4 3-5.3 6-5.3s5.4 1.9 6 5.3"/>'
              '<circle cx="16.8" cy="9.3" r="2.6"/><path d="M16 14.3c2.6 0 4.5 1.6 5 4.4"/>',
    "map": '<path d="M12 21s-6.5-6.2-6.5-11.2a6.5 6.5 0 0 1 13 0C18.5 14.8 12 21 12 21z"/><circle cx="12" cy="9.8" '
           'r="2.3"/>',
    "calendar": '<rect x="3.5" y="5" width="17" height="15.5" rx="2.5"/><path d="M3.5 10h17M8 3v4M16 3v4"/>',
    "medium": '<rect x="3" y="4" width="18" height="16" rx="2.5"/><path d="M3 16l5-5 4 4 3-3 6 6"/><circle cx="15.5" '
              'cy="8.5" r="1.6"/>',
    "tag": '<path d="M3.5 12.3V4.5a1 1 0 0 1 1-1h7.8l8.2 8.2a1.4 1.4 0 0 1 0 2l-6.8 6.8a1.4 1.4 0 0 1-2 0z"/>'
           '<circle cx="8" cy="8" r="1.5"/>',
    "book": '<path d="M4 5.5A2.5 2.5 0 0 1 6.5 3H20v15H6.5A2.5 2.5 0 0 0 4 20.5z"/><path d="M4 20.5A2.5 2.5 0 0 1 6.5 '
            '18H20v3H6.5"/>',
    "folder": '<path d="M3 7.5A2 2 0 0 1 5 5.5h4.2l2 2.2H19a2 2 0 0 1 2 2v8.3a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
    "dup": '<rect x="7.5" y="7.5" width="13" height="13" rx="2.2"/><path d="M16.5 4.5A1.5 1.5 0 0 0 15 3H5a2 2 0 0 '
           '0-2 2v10a1.5 1.5 0 0 0 1.5 1.5"/>',
    "import": '<path d="M12 3.5v11M7.5 10l4.5 4.5 4.5-4.5"/><path d="M4 15.5V19a1.5 1.5 0 0 0 1.5 1.5h13A1.5 1.5 0 '
              '0 0 20 19v-3.5"/>',
    "info": '<circle cx="12" cy="12" r="8.5"/><path d="M12 11v5.5"/><circle cx="12" cy="7.8" r=".6" fill="{c}"/>',
    "back": '<path d="M14.5 5l-7 7 7 7"/>',
    "search": '<circle cx="10.5" cy="10.5" r="6"/><path d="M15 15l5 5"/>',
    "more": '<circle cx="6" cy="12" r="1.2" fill="{c}"/><circle cx="12" cy="12" r="1.2" fill="{c}"/>'
            '<circle cx="18" cy="12" r="1.2" fill="{c}"/>',
    "shield": '<path d="M12 3l7.5 3v5.5c0 4.6-3.2 8.2-7.5 9.5-4.3-1.3-7.5-4.9-7.5-9.5V6z"/><path d="M9 12l2.2 2.2L15.5 '
              '10"/>',
    "archive": '<rect x="3" y="4" width="18" height="4.5" rx="1.2"/><path d="M4.5 8.5V19a1.5 1.5 0 0 0 1.5 1.5h12A1.5 '
               '1.5 0 0 0 19.5 19V8.5M10 12.5h4"/>',
    "export": '<path d="M12 15V3.5M7.5 8L12 3.5 16.5 8"/><path d="M5 11.5V19a1.5 1.5 0 0 0 1.5 1.5h11A1.5 1.5 0 0 0 '
              '19 19v-7.5"/>',
}


def sym(name, color=ACCENT, size=20, fill=False):
    body = _SYM[name].replace("{c}", color)
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="{color if fill else "none"}" '
           f'stroke="{color}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">{body}</svg>')
    r = QSvgRenderer(QByteArray(svg.encode()))
    ic = QIcon()
    for scale in (1, 2):
        pm = QPixmap(size * scale, size * scale)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        r.render(p)
        p.end()
        pm.setDevicePixelRatio(scale)
        ic.addPixmap(pm)
    return ic


def _dark():
    return QApplication.palette().window().color().lightness() < 128


def _colors():
    if _dark():
        return {"bg": "#1C1C1E", "side": "#2C2C2E", "card": "#2C2C2E", "text": "#FFFFFF", "sub": "#98989D",
                "line": "#3A3A3C", "field": "#3A3A3C", "sel": "#0A84FF", "hover": "#3A3A3C", "ph": "#3A3A3C"}
    return {"bg": "#FFFFFF", "side": "#F2F2F7", "card": "#FFFFFF", "text": "#1C1C1E", "sub": "#8E8E93",
            "line": "#E5E5EA", "field": "#E9E9EE", "sel": "#0A84FF", "hover": "#E5E5EA", "ph": "#E5E5EA"}


def _style():
    c = _colors()
    return f"""
    QMainWindow, #content, #page {{ background: {c['bg']}; }}
    #sidebar {{ background: {c['side']}; border: none; border-right: 1px solid {c['line']}; padding: 6px 4px;
               font-size: 13px; color: {c['text']}; outline: 0; }}
    #sidebar::item {{ padding: 5px 6px; border-radius: 8px; margin: 1px 4px; }}
    #sidebar::item:selected {{ background: {c['hover']}; color: {c['text']}; }}
    #sidebar::item:hover:!selected {{ background: {c['hover']}; }}
    #sidebar {{ show-decoration-selected: 0; }}
    #sidebar::branch, #sidebar::branch:selected, #sidebar::branch:hover {{ background: {c['side']}; border: none;
              image: none; }}
    #sidebar::item:selected:active, #sidebar::item:selected:!active {{ border: none; }}
    #topbar {{ background: {c['bg']}; border-bottom: 1px solid {c['line']}; }}
    #title {{ font-size: 28px; font-weight: 700; color: {c['text']}; }}
    #subtitle, #muted {{ font-size: 13px; color: {c['sub']}; }}
    #section {{ font-size: 20px; font-weight: 700; color: {c['text']}; padding-top: 8px; }}
    #search {{ background: {c['field']}; border: none; border-radius: 9px; padding: 6px 10px 6px 8px;
              font-size: 13px; color: {c['text']}; min-width: 260px; }}
    #pill, QPushButton#pill, QToolButton#pill {{ background: {c['field']}; color: {ACCENT}; border: none;
              border-radius: 14px; padding: 5px 14px; font-size: 13px; font-weight: 600; }}
    QPushButton#pill:hover, QToolButton#pill:hover {{ background: {c['hover']}; }}
    QPushButton#pill:disabled {{ color: {c['sub']}; }}
    QPushButton#primary {{ background: {ACCENT}; color: white; border: none; border-radius: 14px;
              padding: 6px 16px; font-weight: 600; }}
    QToolButton#flat {{ border: none; background: transparent; color: {ACCENT}; font-size: 14px; padding: 4px 6px; }}
    QToolButton#flat:hover {{ color: #409CFF; }}
    #grid, #albums, #people, #unnamed, #books {{ background: {c['bg']}; border: none; outline: 0;
              color: {c['text']}; font-size: 13px; }}
    #grid::item {{ border: none; padding: 0; margin: 0; }}
    #grid::item:selected {{ background: transparent; border: 3px solid {ACCENT}; }}
    #albums::item, #people::item, #unnamed::item, #books::item {{ border: none; padding: 2px; }}
    #albums::item:selected, #people::item:selected, #unnamed::item:selected, #books::item:selected {{
              background: transparent; color: {ACCENT}; }}
    #detail {{ background: #000000; }}
    #detailbar {{ background: rgba(20,20,22,0.92); }}
    #detailbar QLabel {{ color: white; }}
    #dtitle {{ font-size: 15px; font-weight: 600; color: white; }}
    #dsub {{ font-size: 12px; color: #A1A1A6; }}
    QToolButton#dark, QPushButton#dark {{ background: rgba(255,255,255,0.12); color: white; border: none;
              border-radius: 14px; padding: 5px 13px; font-size: 13px; }}
    QToolButton#dark:hover, QPushButton#dark:hover {{ background: rgba(255,255,255,0.22); }}
    QPushButton#dark:disabled {{ color: #636366; }}
    QPushButton#chip {{ background: rgba(255,255,255,0.12); color: white; border: none; border-radius: 12px;
              padding: 3px 10px; font-size: 12px; }}
    QPushButton#lchip {{ background: {c['field']}; color: {c['text']}; border: none; border-radius: 12px;
              padding: 4px 12px; font-size: 12px; }}
    QPushButton#lchip:hover {{ background: {c['hover']}; }}
    #info {{ background: {c['card']}; border-left: 1px solid {c['line']}; }}
    #info QLabel {{ color: {c['text']}; }}
    #info QLineEdit, #info QPlainTextEdit, #info QComboBox {{ background: {c['field']}; border: none;
              border-radius: 7px; padding: 4px 7px; color: {c['text']}; }}
    #banner {{ background: {c['side']}; border-radius: 12px; }}
    QSlider#zoom::groove:horizontal {{ height: 4px; background: {c['line']}; border-radius: 2px; }}
    QSlider#zoom::handle:horizontal {{ width: 16px; height: 16px; margin: -6px 0; border-radius: 8px;
              background: white; border: 1px solid {c['line']}; }}
    """


# ------------------------------------------------------------------ miniaturas
_PM_CACHE = {}


def _load(code):
    p = C.thumb(code) if code else None
    pm = QPixmap(p) if p else QPixmap()
    return pm


def square_pm(code, size, fav=False, nver=0):
    """Miniatura cuadrada recortada al centro (como la cuadrícula de Fotos), con ♥ y n.º de versiones."""
    key = ("sq", code, size, fav, nver)
    if key in _PM_CACHE:
        return _PM_CACHE[key]
    src = _load(code)
    dpr = 2
    out = QPixmap(size * dpr, size * dpr)
    out.setDevicePixelRatio(dpr)
    out.fill(QColor(_colors()["ph"]))
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    if not src.isNull():
        s = min(src.width(), src.height())
        crop = src.copy((src.width() - s) // 2, (src.height() - s) // 2, s, s)
        p.drawPixmap(QRect(0, 0, size, size), crop)
    if fav:
        sym("heart", "#FFFFFF", 16, fill=True).paint(p, QRect(6, size - 22, 16, 16))
    if nver > 1:
        f = QFont()
        f.setPointSize(8)
        f.setBold(True)
        p.setFont(f)
        r = QRectF(size - 34, 6, 28, 17)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 130))
        p.drawRoundedRect(r, 8, 8)
        p.setPen(QColor("white"))
        p.drawText(r, Qt.AlignCenter, f"⧉{nver}")
    p.end()
    _PM_CACHE[key] = out
    if len(_PM_CACHE) > 4000:
        _PM_CACHE.clear()
    return out


def card_pm(code, w, h, radius=12, img=None):
    """Portada de álbum (esquinas redondeadas)."""
    key = ("card", code, w, h, radius) if img is None else None
    if key and key in _PM_CACHE:
        return _PM_CACHE[key]
    src = QPixmap.fromImage(to_qimage(img)) if img is not None else _load(code)
    dpr = 2
    out = QPixmap(w * dpr, h * dpr)
    out.setDevicePixelRatio(dpr)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, w, h), radius, radius)
    p.setClipPath(path)
    p.fillRect(QRect(0, 0, w, h), QColor(_colors()["ph"]))
    if not src.isNull():
        sc = max(w / src.width(), h / src.height())
        sw, sh = w / sc, h / sc
        p.drawPixmap(QRectF(0, 0, w, h), src, QRectF((src.width() - sw) / 2, (src.height() - sh) / 2, sw, sh))
    else:
        sym("photos", _colors()["sub"], 36).paint(p, QRect(w // 2 - 18, h // 2 - 18, 36, 36))
    p.end()
    if key:
        _PM_CACHE[key] = out
    return out


def circle_pm(img, size):
    """Rostro en círculo (como Personas en Fotos)."""
    dpr = 2
    out = QPixmap(size * dpr, size * dpr)
    out.setDevicePixelRatio(dpr)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    path = QPainterPath()
    path.addEllipse(QRectF(0, 0, size, size))
    p.setClipPath(path)
    p.fillRect(QRect(0, 0, size, size), QColor(_colors()["ph"]))
    if img is not None:
        p.drawPixmap(QRect(0, 0, size, size), QPixmap.fromImage(to_qimage(img)))
    else:
        sym("people", _colors()["sub"], size // 2).paint(p, QRect(size // 4, size // 4, size // 2, size // 2))
    p.end()
    return out


def _open(path):
    if path and os.path.exists(path):
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))


def _small(img, side=800):
    from ..imgio import downscale, to_uint8
    return to_uint8(downscale(img, side)[0])


def _describe_file(path):
    ext = os.path.splitext(path)[1].upper().lstrip(".")
    try:
        mb = os.path.getsize(path) / 1e6
    except OSError:
        return f"{ext} (no encontrado)"
    base = os.path.basename(path)
    kind = "producción" if "_produccion" in base else ("master" if "_master" in base or ext in
                                                        ("TIF", "TIFF", "JXL", "JP2", "PDF") else "")
    dims = ""
    if ext in ("PNG", "JPG", "JPEG", "TIF", "TIFF", "WEBP", "BMP"):
        try:
            from PIL import Image
            with Image.open(path) as im:
                dims = f"{im.width} × {im.height} px · "
        except Exception:  # noqa: BLE001
            pass
    return f"{ext}{' ' + kind if kind else ''} — {dims}{mb:.1f} MB"


def _label(text, name=None, wrap=False):
    lb = QLabel(text)
    if name:
        lb.setObjectName(name)
    lb.setWordWrap(wrap)
    return lb


def _btn(text, name="pill", slot=None, icon=None, tip=""):
    b = QPushButton(text)
    b.setObjectName(name)
    b.setCursor(Qt.PointingHandCursor)
    if icon:
        b.setIcon(icon)
    if slot:
        b.clicked.connect(slot)
    if tip:
        b.setToolTip(tip)
    return b


def _icon_list(name, icon_w, icon_h, grid_w, grid_h):
    lw = QListWidget()
    lw.setObjectName(name)
    lw.setViewMode(QListWidget.IconMode)
    lw.setIconSize(QSize(icon_w, icon_h))
    lw.setGridSize(QSize(grid_w, grid_h))
    lw.setResizeMode(QListWidget.Adjust)
    lw.setMovement(QListWidget.Static)
    lw.setWordWrap(True)
    lw.setUniformItemSizes(True)
    lw.setFrameShape(QFrame.NoFrame)
    lw.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
    lw.setCursor(Qt.PointingHandCursor)
    return lw


# ====================================================================== ventana
class LibraryWindow(QMainWindow):
    """Una vista = un dict: {"kind": "grid"|"albums"|"people"|"books"|"book"|"detail", "title", filtros…}."""

    def __init__(self, parent=None, tab="gallery"):
        super().__init__(parent)
        self.setWindowTitle("ScanStudio — Fotos y biblioteca")
        self.resize(1360, 860)
        self.setStyleSheet(_style())
        self.tasks = TaskManager(self)
        self.history = []
        self.current = None

        split = QSplitter()
        split.setHandleWidth(1)
        self.sidebar = QTreeWidget()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setHeaderHidden(True)
        self.sidebar.setIndentation(12)
        from PySide6.QtWidgets import QStyleFactory
        self._fusion = QStyleFactory.create("Fusion")  # (sin la barra azul del estilo de Windows 11)
        if self._fusion:
            self.sidebar.setStyle(self._fusion)
        self.sidebar.setIconSize(QSize(18, 18))
        self.sidebar.itemClicked.connect(self._side_clicked)
        self.sidebar.setContextMenuPolicy(Qt.CustomContextMenu)
        self.sidebar.customContextMenuRequested.connect(self._side_menu)
        split.addWidget(self.sidebar)

        right = QWidget()
        right.setObjectName("content")
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)
        top = QWidget()
        top.setObjectName("topbar")
        tl = QHBoxLayout(top)
        tl.setContentsMargins(14, 8, 14, 8)
        self.back_btn = QToolButton()
        self.back_btn.setObjectName("flat")
        self.back_btn.setIcon(sym("back"))
        self.back_btn.setText("Atrás")
        self.back_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.back_btn.clicked.connect(self.go_back)
        tl.addWidget(self.back_btn)
        tl.addStretch(1)
        self.status_lbl = _label("", "muted")
        tl.addWidget(self.status_lbl)
        imp = QToolButton()
        imp.setObjectName("pill")
        imp.setText("Importar")
        imp.setIcon(sym("import"))
        imp.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        imp.setPopupMode(QToolButton.InstantPopup)
        m = QMenu(imp)
        m.addAction("Imágenes sueltas…", self.import_files)
        m.addAction("Una carpeta (con sus subcarpetas)…", self.import_folder)
        imp.setMenu(m)
        tl.addWidget(imp)
        self.search = QLineEdit()
        self.search.setObjectName("search")
        self.search.setPlaceholderText("Buscar personas, lugares, libros, medios… o un código")
        self.search.addAction(sym("search", _colors()["sub"], 16), QLineEdit.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        self._stimer = QTimer(self, singleShot=True, interval=300, timeout=self._do_search)
        self.search.textChanged.connect(lambda *_: self._stimer.start())
        tl.addWidget(self.search)
        rl.addWidget(top)
        self.stack = QStackedWidget()
        rl.addWidget(self.stack, 1)
        split.addWidget(right)
        split.setSizes([240, 1120])
        split.setStretchFactor(1, 1)
        self.setCentralWidget(split)

        self.grid_page = GridPage(self)
        self.albums_page = AlbumsPage(self)
        self.people_page = PeoplePage(self)
        self.books_page = BooksPage(self)
        self.book_page = BookPage(self)
        self.detail_page = DetailPage(self)
        for w in (self.grid_page, self.albums_page, self.people_page, self.books_page, self.book_page,
                  self.detail_page):
            self.stack.addWidget(w)
        QShortcut(QKeySequence("Ctrl+F"), self, self.search.setFocus)
        QShortcut(QKeySequence(Qt.Key_Backspace), self, self.go_back)
        self.build_sidebar()
        self.show_tab(tab)
        QTimer.singleShot(500, self.scan_faces)

    # -------------------------------------------------------------- barra lateral
    def build_sidebar(self):
        sel = self.sidebar.currentItem().data(0, ROLE) if self.sidebar.currentItem() else None
        sb = self.sidebar
        sb.clear()
        c = _colors()

        def section(title):
            it = QTreeWidgetItem([title])
            f = it.font(0)
            f.setBold(True)
            f.setPointSize(9)
            it.setFont(0, f)
            it.setForeground(0, QBrush(QColor(c["sub"])))
            it.setFlags(Qt.ItemIsEnabled)
            sb.addTopLevelItem(it)
            it.setExpanded(True)
            return it

        def entry(parent, text, icon, view):
            it = QTreeWidgetItem([text])
            it.setIcon(0, sym(icon))
            it.setData(0, ROLE, view)
            parent.addChild(it)
            return it
        s = section("Fotos")
        entry(s, "Todas las imágenes", "photos", {"kind": "grid", "title": "Fotos"})
        entry(s, "Favoritas", "heart", {"kind": "grid", "title": "Favoritas", "favorites": True})
        entry(s, "Recientes", "clock", {"kind": "grid", "title": "Recientes", "recent": True})
        s = section("Colecciones")
        entry(s, "Personas", "people", {"kind": "people", "title": "Personas"})
        entry(s, "Lugares", "map", {"kind": "albums", "title": "Lugares", "what": "places"})
        entry(s, "Fechas", "calendar", {"kind": "albums", "title": "Fechas", "what": "years"})
        entry(s, "Medios", "medium", {"kind": "albums", "title": "Medios", "what": "mediums"})
        entry(s, "Categorías", "tag", {"kind": "albums", "title": "Categorías", "what": "categories"})
        entry(s, "Estado y custodia", "shield", {"kind": "albums", "title": "Estado y custodia", "what": "statuses"})
        s = section("Biblioteca")
        entry(s, "Libros", "book", {"kind": "books", "title": "Libros"})
        s = section("Carpetas")

        def add(parent, pid):
            for f in C.folders(pid):
                it = entry(parent, f["name"], "folder", {"kind": "grid", "title": f["name"], "folder": f["id"]})
                add(it, f["id"])
        add(s, None)
        nf = QTreeWidgetItem(["Nueva carpeta…"])
        nf.setForeground(0, QBrush(QColor(ACCENT)))
        nf.setData(0, ROLE, {"kind": "action", "do": "new_folder"})
        s.addChild(nf)
        s = section("Utilidades")
        entry(s, "Posibles repetidas", "dup", {"kind": "action", "do": "duplicates"})
        entry(s, "Exportar todo (7z)…", "archive", {"kind": "action", "do": "export_all"})
        sb.expandAll()
        if sel:
            self._select_side(sel)

    def _select_side(self, view):
        it_iter = [self.sidebar.topLevelItem(i) for i in range(self.sidebar.topLevelItemCount())]
        while it_iter:
            it = it_iter.pop(0)
            d = it.data(0, ROLE)
            if d and d.get("kind") != "action" and all(
                    d.get(k) == view.get(k) for k in ("kind", "what", "folder", "favorites", "recent", "person",
                                                      "medium", "category", "place", "year", "book", "search",
                                                      "status",
                                                      "view", "prefix")):
                self.sidebar.blockSignals(True)
                self.sidebar.setCurrentItem(it)
                self.sidebar.blockSignals(False)
                return
            it_iter += [it.child(i) for i in range(it.childCount())]
        self.sidebar.clearSelection()

    def _side_clicked(self, it, _col=0):
        v = it.data(0, ROLE)
        if not v:
            return
        if v["kind"] == "action":
            {"new_folder": lambda: self.new_folder(None), "duplicates": self.review_links,
             "export_all": lambda: self.export_7z(None)}[v["do"]]()
            return
        self.history.clear()
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self.navigate(dict(v), push=False)

    def _side_menu(self, pos):
        it = self.sidebar.itemAt(pos)
        v = it.data(0, ROLE) if it else None
        if not v or "folder" not in v:
            return
        fid = v["folder"]
        m = QMenu(self)
        m.addAction("Nueva subcarpeta…", lambda: self.new_folder(fid))
        m.addAction("Renombrar…", lambda: self.rename_folder(fid))
        m.addAction("Abrir en el explorador", lambda: _open(C.folder_dir(fid)))
        m.addAction("Quitar (si está vacía)", lambda: self.delete_folder(fid))
        m.exec(self.sidebar.viewport().mapToGlobal(pos))

    # -------------------------------------------------------------- navegación
    def show_tab(self, tab):
        view = {"library": {"kind": "books", "title": "Libros"}, "people": {"kind": "people", "title": "Personas"},
                "places": {"kind": "albums", "title": "Lugares", "what": "places"}}.get(
            tab, {"kind": "grid", "title": "Fotos"})
        self.history.clear()
        self.navigate(view, push=False)

    def navigate(self, view, push=True):
        if push and self.current:
            self.history.append(self.current)
        self.current = view
        page = {"grid": self.grid_page, "albums": self.albums_page, "people": self.people_page,
                "books": self.books_page, "book": self.book_page, "detail": self.detail_page}[view["kind"]]
        page.show_view(view)
        self.stack.setCurrentWidget(page)
        self.back_btn.setVisible(bool(self.history))
        if self.history:
            self.back_btn.setText(self.history[-1].get("title", "Atrás"))
        self._select_side(view)

    def go_back(self):
        if self.search.hasFocus():
            return
        if self.history:
            self.current = None
            self.navigate(self.history.pop(), push=False)

    def refresh(self):
        if self.current:
            self.navigate(self.current, push=False)

    def gallery_filter(self, **kw):
        title = kw.pop("title", None) or "Fotos"
        self.navigate(dict({"kind": "grid", "title": title}, **kw))

    def open_image(self, iid, ids=None):
        r = C.image(iid)
        self.navigate({"kind": "detail", "title": (r["meta"].get("title") or r["code"]) if r else "Foto", "id": iid,
                       "ids": ids or [iid]})

    def open_person(self, pid):
        p = [x for x in C.persons() if x["id"] == pid]
        self.navigate({"kind": "grid", "title": p[0]["name"] if p else "Persona", "person": pid})

    def open_book(self, bid):
        b = C.book(bid)
        self.navigate({"kind": "book", "title": b["title"] if b else "Libro", "book": bid})

    def _do_search(self):
        t = self.search.text().strip()
        if not t:
            if self.current and self.current.get("search"):
                self.go_back() if self.history else self.show_tab("gallery")
            return
        view = {"kind": "grid", "title": f"Resultados: «{t}»", "search": t}
        if self.current and self.current.get("search"):
            self.current = None
            self.navigate(view, push=False)
        else:
            self.navigate(view)

    def status(self, msg):
        self.status_lbl.setText(msg)
        QTimer.singleShot(9000, lambda m=msg: self.status_lbl.text() == m and self.status_lbl.setText(""))

    # -------------------------------------------------------------- carpetas
    def new_folder(self, parent):
        name, ok = QInputDialog.getText(self, APP, "Nombre de la carpeta nueva (también se crea en el disco):")
        if ok and name.strip():
            fid = C.make_folder(name, parent)
            self.build_sidebar()
            self.navigate({"kind": "grid", "title": name.strip(), "folder": fid})

    def rename_folder(self, fid):
        old = C.folder_chain(fid)[-1]
        name, ok = QInputDialog.getText(self, APP, "Nuevo nombre (también en el disco):", text=old)
        if ok and name.strip() and name != old:
            try:
                C.rename_folder(fid, name)
            except OSError as e:
                QMessageBox.warning(self, APP, f"No se pudo renombrar la carpeta en el disco:\n{e}")
            self.build_sidebar()

    def delete_folder(self, fid):
        if not C.delete_folder(fid):
            QMessageBox.information(self, APP, "La carpeta tiene imágenes o subcarpetas: muévalas antes.")
        self.build_sidebar()

    # -------------------------------------------------------------- importar, repetidas, rostros
    def import_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Importar imágenes", "",
                                                "Imágenes (*.png *.jpg *.jpeg *.tif *.tiff *.webp *.jxl *.jp2 "
                                                "*.bmp *.heic)")
        if files:
            self._import(files)

    def import_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Importar una carpeta (con sus subcarpetas)")
        if d:
            self._import([d])

    def _import(self, paths):
        cur = self.current or {}
        dlg = ImportDialog(self, cur.get("folder"))
        if dlg.exec() != QDialog.Accepted:
            return
        o = dlg.options()

        def done(res):
            self.build_sidebar()
            self.refresh()
            msg = [f"Importadas: {len(res['added'])} imagen(es)."]
            if res["skipped"]:
                msg.append(f"{res['skipped']} ya estaban en la galería (no se duplicaron).")
            if res["same"]:
                msg.append(f"{len(res['same'])} eran otra versión de una imagen que ya estaba: se enlazaron (la "
                           "principal es la de mejor calidad).")
            if res["similar"]:
                msg.append(f"{len(res['similar'])} se parecen a otras: revíselas en «Posibles repetidas».")
            if res["errors"]:
                msg.append("Con problemas:\n" + "\n".join(res["errors"][:8]))
            QMessageBox.information(self, APP, "\n\n".join(msg))
            self.scan_faces()
        self.status("Importando…")
        self.tasks.run(C.import_files, paths, o["folder"], o["copy"], o["categories"], o["meta"], on_done=done,
                       on_error=lambda m: QMessageBox.warning(self, APP, m), on_progress=lambda m, f: self.status(m))

    def export_7z(self, ids=None):
        """Todo (o las imágenes elegidas) en un .7z, con el catálogo, los libros y la línea de custodia."""
        import datetime
        name = f"ScanStudio {'galería completa' if ids is None else f'{len(ids)} imágenes'} " \
               f"{datetime.date.today().isoformat()}.7z"
        path, _ = QFileDialog.getSaveFileName(self, "Exportar en 7z", os.path.join(os.path.expanduser("~"),
                                                                                   "Documents", name), "7-Zip (*.7z)")
        if not path:
            return
        if not path.lower().endswith(".7z"):
            path += ".7z"

        def done(res):
            self.status("")
            box = QMessageBox(self)
            box.setWindowTitle(APP)
            box.setText(f"Exportado: {res['images']} imagen(es) y {res['books']} libro(s), con el catálogo "
                        f"(CSV y JSON), los datos y la línea de custodia.\n\n{res['path']}")
            show = box.addButton("Mostrar en carpeta", QMessageBox.ActionRole)
            box.addButton(QMessageBox.Ok)
            box.exec()
            if box.clickedButton() is show:
                _open(os.path.dirname(res["path"]))
        self.status("Preparando la exportación…")
        self.tasks.run(C.export_7z, path, ids, on_done=done, on_error=lambda m: QMessageBox.warning(self, APP, m),
                       on_progress=lambda m, f: self.status(f"{m} {int(f * 100)} %" if f >= 0 else m))

    def review_links(self):
        self.status("Buscando imágenes repetidas…")

        def done(pairs):
            self.status("")
            if not pairs:
                QMessageBox.information(self, APP, "No hay imágenes repetidas sin enlazar.")
                return
            LinkDialog(self, pairs).exec()
            self.refresh()
        self.tasks.run(lambda progress=None: C.link_suggestions(), on_done=done)

    def scan_faces(self):
        from .. import faces
        if not faces.available() or not faces.pending_images(1) or getattr(self, "_faces_running", False):
            return
        self._faces_running = True

        def done(n):
            self._faces_running = False
            self.status(f"Rostros: {n} encontrado(s).")
            if self.current and self.current["kind"] == "people":
                self.refresh()

        def fail(m):
            self._faces_running = False
            self.status("Rostros: " + m)
        self.tasks.run(faces.scan_pending, on_done=done, on_error=fail, on_progress=lambda m, f: self.status(m))

    def closeEvent(self, e):
        self.tasks.wait_all(3000)
        super().closeEvent(e)


# ====================================================================== páginas
class Header(QWidget):
    """Título grande (como en Fotos) con subtítulo y botones a la derecha."""

    def __init__(self):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(22, 14, 22, 6)
        self.avatar = QLabel()
        self.avatar.hide()
        lay.addWidget(self.avatar)
        col = QVBoxLayout()
        col.setSpacing(0)
        self.title = _label("", "title")
        self.sub = _label("", "subtitle")
        col.addWidget(self.title)
        col.addWidget(self.sub)
        lay.addLayout(col, 1)
        self.right = QHBoxLayout()
        self.right.setSpacing(8)
        lay.addLayout(self.right)

    def set(self, title, sub="", avatar=None):
        self.title.setText(title)
        self.sub.setText(sub)
        self.sub.setVisible(bool(sub))
        self.avatar.setVisible(avatar is not None)
        if avatar is not None:
            self.avatar.setPixmap(avatar)
        while self.right.count():
            w = self.right.takeAt(0).widget()
            if w:
                w.deleteLater()

    def add(self, w):
        self.right.addWidget(w)
        return w


class GridPage(QWidget):
    """Cuadrícula de fotos (todas, favoritas, una persona, un medio, un lugar, una carpeta, un libro…)."""

    def __init__(self, win):
        super().__init__()
        self.setObjectName("page")
        self.win = win
        self.view = {}
        self.ids = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.header = Header()
        lay.addWidget(self.header)
        self.banner = QWidget()
        self.banner.setObjectName("banner")
        bl = QHBoxLayout(self.banner)
        self.banner_lbl = _label("", wrap=True)
        bl.addWidget(self.banner_lbl, 1)
        self.banner_btn = _btn("Revisar", "primary")
        bl.addWidget(self.banner_btn)
        wrap = QHBoxLayout()
        wrap.setContentsMargins(22, 0, 22, 8)
        wrap.addWidget(self.banner)
        lay.addLayout(wrap)
        self.chips = QHBoxLayout()
        self.chips.setContentsMargins(22, 0, 22, 8)
        self.chips.setSpacing(6)
        lay.addLayout(self.chips)
        self.grid = QListWidget()
        self.grid.setObjectName("grid")
        self.grid.setViewMode(QListWidget.IconMode)
        self.grid.setResizeMode(QListWidget.Adjust)
        self.grid.setMovement(QListWidget.Static)
        self.grid.setUniformItemSizes(True)
        self.grid.setSpacing(0)
        self.grid.setFrameShape(QFrame.NoFrame)
        self.grid.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.grid.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.grid.itemActivated.connect(lambda it: self.win.open_image(it.data(ROLE), self.ids))
        self.grid.setContextMenuPolicy(Qt.CustomContextMenu)
        self.grid.customContextMenuRequested.connect(self._menu)
        gw = QHBoxLayout()
        gw.setContentsMargins(20, 0, 8, 0)
        gw.addWidget(self.grid)
        lay.addLayout(gw, 1)
        self.empty = _label("", "muted", wrap=True)
        self.empty.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.empty, 1)
        foot = QHBoxLayout()
        foot.setContentsMargins(22, 6, 22, 10)
        self.count = _label("", "muted")
        foot.addWidget(self.count)
        foot.addStretch(1)
        foot.addWidget(_label("Tamaño", "muted"))
        self.zoom = QSlider(Qt.Horizontal)
        self.zoom.setObjectName("zoom")
        self.zoom.setRange(80, 320)
        self.zoom.setValue(160)
        self.zoom.setFixedWidth(150)
        self.zoom.sliderReleased.connect(self._fill)
        self.zoom.valueChanged.connect(lambda *_: self.zoom.isSliderDown() or self._fill())
        foot.addWidget(self.zoom)
        lay.addLayout(foot)
        self._pending = []
        self._timer = QTimer(self, interval=0, timeout=self._load_some)

    # -------------------------------------------------------------- contenido
    def show_view(self, v):
        self.view = v
        rows = C.search_images(v.get("search", ""), folder_id=v.get("folder"), category=v.get("category"),
                               person=v.get("person"), book=v.get("book"), place=v.get("place"), year=v.get("year"),
                               favorites=v.get("favorites", False), medium=v.get("medium"), view=v.get("view"),
                               recent=v.get("recent", False), status=v.get("status"),
                               only_primary=not v.get("versions", False))
        if v.get("year"):
            rows.sort(key=lambda r: r["meta"].get("date", ""))
        self.rows = rows
        self.ids = [r["id"] for r in rows]
        sub = f"{len(rows)} {'imagen' if len(rows) == 1 else 'imágenes'}"
        avatar = None
        if v.get("person"):
            from .. import faces
            fs = faces.faces_of_person(v["person"])
            avatar = circle_pm(faces.face_crop(fs[0]["id"], 160) if fs else None, 64)
            p = [x for x in C.persons() if x["id"] == v["person"]]
            if p and p[0].get("categories"):
                sub += " · " + p[0]["categories"]
        if v.get("folder") is not None and v.get("folder"):
            sub += " · " + C.folder_dir(v["folder"])
        self.header.set(v.get("title", "Fotos"), sub, avatar)
        self._buttons(v)
        self._banner(v)
        self._chips(v)
        self._fill()

    def _buttons(self, v):
        h = self.header
        if v.get("person"):
            pid = v["person"]
            h.add(_btn("Categorías…", slot=lambda: self.win.people_page.edit_categories(pid)))
            h.add(_btn("Cambiar nombre…", slot=lambda: self.win.people_page.rename(pid)))
            h.add(_btn("Revisar rostros…", slot=lambda: self.win.people_page.review(pid, own=True)))
        if v.get("folder"):
            fid = v["folder"]
            h.add(_btn("Nueva subcarpeta", slot=lambda: self.win.new_folder(fid)))
            h.add(_btn("Abrir en el explorador", slot=lambda: _open(C.folder_dir(fid))))
        if v.get("book"):
            bid = v["book"]
            h.add(_btn("Ver el libro", slot=lambda: self.win.open_book(bid)))
        exp = QToolButton()
        exp.setObjectName("pill")
        exp.setText("Exportar")
        exp.setIcon(sym("export"))
        exp.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        exp.setPopupMode(QToolButton.InstantPopup)
        exp.setToolTip("Las seleccionadas (o, si no hay selección, todas las de esta vista)")
        em = QMenu(exp)
        em.addAction("Copiar a una carpeta…", self.export_selection)
        em.addAction("Comprimir en 7z (con datos y custodia)…", lambda: self.win.export_7z(self._selected()
                                                                                          or self.ids))
        exp.setMenu(em)
        h.add(exp)

    def _banner(self, v):
        self.banner.hide()
        if v.get("person"):
            from .. import faces
            sug = faces.suggestions_for(v["person"])
            if sug:
                self.banner_lbl.setText(f"<b>{len(sug)} foto(s) más</b> podrían ser de esta persona.")
                try:
                    self.banner_btn.clicked.disconnect()
                except (RuntimeError, TypeError):
                    pass
                self.banner_btn.clicked.connect(lambda: self.win.people_page.review(v["person"]))
                self.banner.show()

    def _chips(self, v):
        while self.chips.count():
            w = self.chips.takeAt(0).widget()
            if w:
                w.deleteLater()
        if not v.get("search"):
            return
        t = v["search"].lower()
        hits = []
        for p in C.persons():
            if t in p["name"].lower():
                hits.append((sym("people"), p["name"], lambda _=False, pid=p["id"]: self.win.open_person(pid)))
        for b in C.books(v["search"])[:5]:
            hits.append((sym("book"), b["title"] or b["code"], lambda _=False, bid=b["id"]: self.win.open_book(bid)))
        for m in C.MEDIUMS:
            if t in m.lower():
                hits.append((sym("medium"), m, lambda _=False, m=m: self.win.gallery_filter(title=m, medium=m)))
        for c in C.categories():
            if t in c.lower():
                hits.append((sym("tag"), c, lambda _=False, c=c: self.win.gallery_filter(title=c, category=c)))
        for ic, text, fn in hits[:10]:
            b = _btn(text, "lchip", fn, ic)
            self.chips.addWidget(b)
        if hits:
            self.chips.addStretch(1)

    def _fill(self):
        size = self.zoom.value()
        self.grid.clear()
        self.grid.setIconSize(QSize(size, size))
        self.grid.setGridSize(QSize(size + 3, size + 3))
        ph = QIcon(square_pm(None, size))
        self._pending = []
        for r in self.rows:
            it = QListWidgetItem(ph, "")
            it.setData(ROLE, r["id"])
            it.setSizeHint(QSize(size + 3, size + 3))
            m = r["meta"]
            tip = [f"<b>{m.get('title') or r['code']}</b>", r["code"]]
            for k in ("medium", "date", "place", "people"):
                if m.get(k):
                    tip.append(m[k])
            it.setToolTip("<br>".join(tip))
            self.grid.addItem(it)
            self._pending.append((it, r))
        has = bool(self.rows)
        self.grid.setVisible(has)
        self.empty.setVisible(not has)
        if not has:
            v = self.view
            self.empty.setText("<span style='font-size:20px;font-weight:600'>Sin imágenes</span><br><br>" + (
                "Pruebe con otras palabras." if v.get("search") else
                "Importe imágenes (arriba a la derecha) o escanee: lo que guarde aparece aquí."))
        self.count.setText(f"{len(self.rows)} {'imagen' if len(self.rows) == 1 else 'imágenes'}")
        self._timer.start()

    def _load_some(self):
        size = self.zoom.value()
        for _ in range(40):
            if not self._pending:
                self._timer.stop()
                return
            it, r = self._pending.pop(0)
            n = len(C.group_of(r["id"])) if not r["primary_id"] else 0
            try:
                it.setIcon(QIcon(square_pm(r["code"], size, bool(r["favorite"]), n)))
            except RuntimeError:  # (la cuadrícula se rehízo)
                self._pending = []
                self._timer.stop()
                return

    def _selected(self):
        return [it.data(ROLE) for it in self.grid.selectedItems()]

    # -------------------------------------------------------------- acciones
    def _menu(self, pos):
        ids = self._selected()
        if not ids:
            return
        m = QMenu(self)
        m.addAction("Abrir", lambda: self.win.open_image(ids[0], self.ids))
        m.addAction("Favorita ♥ / quitar", lambda: self._fav(ids))
        md = m.addMenu("Medio")
        for x in C.MEDIUMS:
            md.addAction(x, lambda x=x: self._set_field(ids, "medium", x))
        cm = m.addMenu("Añadir categoría")
        for c in C.categories():
            cm.addAction(c, lambda c=c: self._add_cat(ids, c))
        cm.addSeparator()
        cm.addAction("Nueva categoría…", lambda: self._add_cat(ids, None))
        mv = m.addMenu("Mover a carpeta")
        mv.addAction("(raíz de la galería)", lambda: self._move(ids, None))
        for f in C.all_folders():
            mv.addAction(" / ".join(C.folder_chain(f["id"])), lambda fid=f["id"]: self._move(ids, fid))
        if len(ids) >= 2:
            m.addAction(f"Son la misma imagen: enlazar {len(ids)} versiones", lambda: self._link(ids))
        m.addAction("Editar datos de las seleccionadas…", lambda: self._bulk(ids))
        st = m.addMenu("Estado")
        for x in C.STATUSES:
            st.addAction(x, lambda x=x: self._set_field(ids, "status", x))
        m.addAction("Anotar un movimiento de custodia…", lambda: self._custody(ids))
        m.addAction("Exportar a una carpeta…", self.export_selection)
        m.addAction("Comprimir en 7z…", lambda: self.win.export_7z(ids))
        m.addSeparator()
        m.addAction("Quitar de la galería (no borra archivos)", lambda: self._remove(ids))
        m.exec(self.grid.viewport().mapToGlobal(pos))

    def _fav(self, ids):
        for i in ids:
            C.update_image(i, favorite=not C.image(i)["favorite"], write_files=False)
        self.show_view(self.view)

    def _set_field(self, ids, key, val):
        for i in ids:
            r = C.image(i)
            C.update_image(i, meta=dict(r["meta"], **{key: val}, lat=r.get("lat") or "", lon=r.get("lon") or ""))
        self.win.status(f"{'Estado' if key == 'status' else 'Medio'}: {val} ({len(ids)} imagen(es)).")
        self.show_view(self.view)

    def _custody(self, ids):
        dlg = CustodyEventDialog(self, len(ids))
        if dlg.exec() != QDialog.Accepted:
            return
        e = dlg.values()
        for i in ids:
            C.add_custody("img", i, **e)
        self.win.status(f"Movimiento anotado en {len(ids)} imagen(es).")
        self.show_view(self.view)

    def _add_cat(self, ids, cat):
        if cat is None:
            cat, ok = QInputDialog.getText(self, APP, "Nueva categoría:")
            if not ok or not cat.strip():
                return
            cat = cat.strip()
        for i in ids:
            C.update_image(i, categories=sorted(set(C.image(i)["categories"]) | {cat}), write_files=False)
        self.win.status(f"Categoría «{cat}» añadida.")

    def _move(self, ids, fid):
        errs = []
        for i in ids:
            try:
                C.move_image(i, fid)
            except OSError as e:
                errs.append(str(e))
        if errs:
            QMessageBox.warning(self, APP, "No se pudieron mover algunos archivos:\n" + "\n".join(errs[:5]))
        self.show_view(self.view)

    def _link(self, ids):
        main = ids[0]
        for i in ids[1:]:
            main = C.link(main, i)
        self.win.status(f"Enlazadas; principal: {C.image(main)['code']} (la de mejor calidad).")
        self.show_view(self.view)

    def _bulk(self, ids):
        dlg = BulkEditDialog(self, len(ids))
        if dlg.exec() != QDialog.Accepted:
            return
        vals = dlg.values()

        def job(progress=None):
            for k, i in enumerate(ids):
                if progress:
                    progress(f"Escribiendo datos: {k + 1} de {len(ids)}…", k / len(ids))
                r = C.image(i)
                C.update_image(i, meta=dict(r["meta"], **vals, lat=r.get("lat") or "", lon=r.get("lon") or ""))
        self.win.tasks.run(job, on_done=lambda *_: (self.show_view(self.view), self.win.status("Datos guardados.")),
                           on_progress=lambda m, f: self.win.status(m))

    def _remove(self, ids):
        if QMessageBox.question(self, APP, f"¿Quitar {len(ids)} imagen(es) de la galería?\n\nLos archivos NO se "
                                           "borran del disco.") != QMessageBox.Yes:
            return
        for i in ids:
            C.remove_image(i)
        self.show_view(self.view)

    def export_selection(self):
        ids = self._selected() or self.ids
        if not ids:
            return
        d = QFileDialog.getExistingDirectory(self, f"Exportar {len(ids)} imagen(es) a…")
        if not d:
            return
        best = QMessageBox.question(self, APP, "¿Exportar el master (máxima calidad)?\n\nSí: master.   No: copia "
                                               "de producción.") == QMessageBox.Yes
        n = 0
        for i in ids:
            r = C.image(i)
            src = C._best_readable(r["files"]) if best else (r["production"] or C._best_readable(r["files"]))
            if src and os.path.isfile(src):
                base, ext = os.path.splitext(os.path.basename(src))
                shutil.copy2(src, C._free(os.path.join(d, f"{r['code']} {base}{ext}")))
                n += 1
        self.win.status(f"{n} archivo(s) exportado(s).")


class AlbumsPage(QWidget):
    """Álbumes con portada: Medios, Categorías, Lugares (país → ciudad…), Fechas (años)."""

    def __init__(self, win):
        super().__init__()
        self.setObjectName("page")
        self.win = win
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.header = Header()
        lay.addWidget(self.header)
        self.list = _icon_list("albums", 190, 190, 214, 250)
        self.list.itemActivated.connect(self._open)
        self.list.itemClicked.connect(self._open)
        w = QHBoxLayout()
        w.setContentsMargins(18, 0, 18, 0)
        w.addWidget(self.list)
        lay.addLayout(w, 1)
        self.empty = _label("", "muted", wrap=True)
        self.empty.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.empty)

    def show_view(self, v):
        self.view = v
        what = v["what"]
        items = []  # (título, subtítulo, código de portada, vista al abrir)
        hint = ""
        if what == "mediums":
            for m, (n, code) in sorted(C.mediums().items(), key=lambda x: C.MEDIUMS.index(x[0])
                                       if x[0] in C.MEDIUMS else 99):
                items.append((m, f"{n}", code, {"kind": "grid", "title": m, "medium": m}))
            hint = ("Indique el medio de cada imagen (Fotografía, Documento, Pintura, Grabado…) en sus datos (ⓘ) o "
                    "con clic derecho en la cuadrícula.")
        elif what == "categories":
            for c, (n, code) in sorted(C.category_counts().items()):
                items.append((c, f"{n}", code, {"kind": "grid", "title": c, "category": c}))
            hint = "Añada categorías a las imágenes o a las personas (Políticos, Diplomáticos, Presidentes…)."
        elif what == "places":
            prefix = v.get("prefix", "")
            groups = {}
            for place, n in C.places().items():
                parts = [p.strip() for p in place.split(",") if p.strip()]
                pre = [p.strip() for p in prefix.split(",") if p.strip()]
                if parts[:len(pre)] != pre or len(parts) <= len(pre):
                    continue
                key = ", ".join(parts[:len(pre) + 1])
                groups[key] = groups.get(key, 0) + n
            for key, n in sorted(groups.items()):
                deeper = any(p.startswith(key + ",") for p in C.places())
                view = ({"kind": "albums", "title": key.split(",")[-1].strip(), "what": "places", "prefix": key}
                        if deeper else {"kind": "grid", "title": key.split(",")[-1].strip(), "place": key})
                items.append((key.split(",")[-1].strip(), f"{n}", C.cover_for(place=key), view))
            if prefix:
                items.insert(0, (f"Todo {prefix.split(',')[-1].strip()}", "", C.cover_for(place=prefix),
                                 {"kind": "grid", "title": prefix, "place": prefix}))
            for vname, n in sorted(C.views().items()) if not prefix else []:
                items.append((f"Vista: {vname}", f"{n}", C.cover_for(view=vname),
                              {"kind": "grid", "title": vname, "view": vname}))
            hint = "Escriba el lugar de cada imagen de lo general a lo particular: «País, Provincia, Ciudad»."
        elif what == "statuses":
            order = {x: k for k, x in enumerate(C.STATUSES)}
            for st, (n, code) in sorted(C.statuses().items(), key=lambda x: order.get(x[0], 99)):
                items.append((st, f"{n}", code, {"kind": "grid", "title": st, "status": st}))
            hint = ("Indique dónde está el original y en qué estado (en custodia, en préstamo, perdido…) en los datos "
                    "de cada imagen (ⓘ), o anote sus movimientos en la «Línea de custodia».")
        elif what == "years":
            for y, n in sorted(C.years().items()):
                items.append((y, f"{n}", C.cover_for(year=y), {"kind": "grid", "title": y, "year": y}))
            hint = "Las imágenes con fecha (año) aparecen aquí, en orden."
        self.header.set(v["title"], f"{len(items)} álbum(es)" if items else "")
        self.list.clear()
        for title, sub, code, view in items:
            it = QListWidgetItem(QIcon(card_pm(code, 190, 190)), f"{title}\n{sub}")
            it.setData(ROLE, view)
            self.list.addItem(it)
        self.list.setVisible(bool(items))
        self.empty.setVisible(not items)
        self.empty.setText(f"<span style='font-size:20px;font-weight:600'>Nada todavía</span><br><br>{hint}")

    def _open(self, it):
        self.win.navigate(dict(it.data(ROLE)))


class PeoplePage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.setObjectName("page")
        self.win = win
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.header = Header()
        lay.addWidget(self.header)
        body = QVBoxLayout()
        body.setContentsMargins(22, 0, 22, 10)
        self.people = _icon_list("people", 120, 120, 150, 172)
        self.people.itemClicked.connect(lambda it: self.win.open_person(it.data(ROLE)))
        self.people.setContextMenuPolicy(Qt.CustomContextMenu)
        self.people.customContextMenuRequested.connect(self._menu)
        body.addWidget(self.people, 2)
        self.unnamed_lbl = _label("Sin nombre", "section")
        body.addWidget(self.unnamed_lbl)
        body.addWidget(_label("Rostros parecidos agrupados. Haga clic para decir quién es.", "muted"))
        self.unnamed = _icon_list("unnamed", 84, 84, 108, 124)
        self.unnamed.itemClicked.connect(self._name_group)
        body.addWidget(self.unnamed, 2)
        lay.addLayout(body, 1)

    def show_view(self, v):
        from .. import faces
        st = C.stats()
        pend = len(faces.pending_images()) if faces.available() else 0
        sub = (f"{st['persons']} personas · {st['faces']} rostros" +
               (f" · analizando {pend} imagen(es)…" if pend else "") + " · todo se calcula en este equipo")
        if not faces.available():
            sub = "Falta el modelo de reconocimiento de rostros."
        self.header.set("Personas", sub)
        self.header.add(_btn("Buscar rostros nuevos", slot=self.win.scan_faces))
        self.people.clear()
        for p in sorted(C.persons(), key=lambda p: -p["n"]):
            fs = faces.faces_of_person(p["id"])
            sug = faces.suggestions_for(p["id"])
            it = QListWidgetItem(QIcon(circle_pm(faces.face_crop(fs[0]["id"], 200) if fs else None, 120)),
                                 f"{p['name']}\n{p['n']}" + (f" · +{len(sug)}" if sug else ""))
            it.setData(ROLE, p["id"])
            it.setTextAlignment(Qt.AlignHCenter | Qt.AlignTop)
            it.setToolTip((p.get("categories") or "") + (f"\n{len(sug)} foto(s) por confirmar" if sug else ""))
            self.people.addItem(it)
        if not C.persons():
            it = QListWidgetItem(QIcon(circle_pm(None, 120)), "Ponga nombre a\nun rostro de abajo")
            it.setFlags(Qt.NoItemFlags)
            self.people.addItem(it)
        self.unnamed.clear()
        groups = faces.unnamed_groups() if faces.available() else []
        for g in groups[:300]:
            it = QListWidgetItem(QIcon(circle_pm(faces.face_crop(g[0], 160), 84)), f"{len(g)}")
            it.setData(ROLE, g)
            it.setTextAlignment(Qt.AlignHCenter | Qt.AlignTop)
            self.unnamed.addItem(it)
        self.unnamed_lbl.setText(f"Sin nombre ({len(groups)})")

    def _name_group(self, it):
        names = [p["name"] for p in C.persons()]
        name, ok = QInputDialog.getItem(self, APP, "¿Quién es? Escriba el nombre o elija uno:", [""] + names, 0,
                                        True)
        if ok and name.strip():
            from .. import faces
            faces.name_faces(it.data(ROLE), name.strip())
            self.show_view({})

    def _menu(self, pos):
        it = self.people.itemAt(pos)
        if not it or it.data(ROLE) is None:
            return
        from .. import faces
        pid = it.data(ROLE)
        m = QMenu(self)
        m.addAction("Ver sus fotos", lambda: self.win.open_person(pid))
        sug = faces.suggestions_for(pid)
        if sug:
            m.addAction(f"Revisar {len(sug)} sugerencia(s)…", lambda: self.review(pid))
            m.addAction(f"Confirmar las {len(sug)}", lambda: (faces.confirm_suggestions(pid), self.show_view({})))
        m.addAction("Categorías (político, diplomático…)…", lambda: self.edit_categories(pid))
        m.addAction("Cambiar el nombre…", lambda: self.rename(pid))
        m.exec(self.people.viewport().mapToGlobal(pos))

    def rename(self, pid):
        from .. import faces
        old = [p["name"] for p in C.persons() if p["id"] == pid][0]
        name, ok = QInputDialog.getText(self, APP, "Nombre:", text=old)
        if not ok or not name.strip() or name == old:
            return
        other = C.person_id(name.strip(), create=False)
        if other and other != pid:  # el nombre de otra persona: se juntan
            faces.name_faces([f["id"] for f in faces.faces_of_person(pid)], name.strip())
            C.db().execute("DELETE FROM persons WHERE id=?", (pid,))
            pid = other
        else:
            C.db().execute("UPDATE persons SET name=? WHERE id=?", (name.strip(), pid))
            for img in {f["image"] for f in faces.faces_of_person(pid)}:
                faces._sync_people(img)
        if self.win.current and self.win.current.get("person"):
            self.win.current = None
            self.win.open_person(pid)
        else:
            self.win.refresh()

    def edit_categories(self, pid):
        p = [x for x in C.persons() if x["id"] == pid][0]
        have = {c.strip() for c in (p.get("categories") or "").split(",") if c.strip()}
        dlg = CheckListDialog(self, f"Categorías de {p['name']}", C.categories(), have,
                              "Las fotos de esta persona aparecerán al filtrar por estas categorías.")
        if dlg.exec() == QDialog.Accepted:
            C.set_person_categories(pid, dlg.checked())
            self.win.refresh()

    def review(self, pid, own=False):
        from .. import faces
        rows = faces.faces_of_person(pid) if own else faces.suggestions_for(pid)
        name = [p["name"] for p in C.persons() if p["id"] == pid][0]
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Rostros de {name}" if own else f"¿Es {name}?")
        dlg.resize(780, 560)
        lay = QVBoxLayout(dlg)
        lay.addWidget(_label(f"Quite los que no sean de {name}." if own else
                             f"Confirme cuáles son de {name}.", wrap=True))
        inner = QWidget()
        grid = QGridLayout(inner)
        for k, f in enumerate(rows):
            cell = QVBoxLayout()
            lbl = QLabel()
            lbl.setPixmap(circle_pm(faces.face_crop(f["id"], 200), 100))
            lbl.setAlignment(Qt.AlignCenter)
            cell.addWidget(lbl)
            row = QHBoxLayout()
            if own:
                b = _btn("No es")
                b.clicked.connect(lambda _=False, fid=f["id"], b=b: (faces.unname_face(fid), b.setEnabled(False),
                                                                     b.setText("Quitado")))
                row.addWidget(b)
            else:
                y, n = _btn("Sí", "primary"), _btn("No")
                y.clicked.connect(lambda _=False, fid=f["id"], y=y, n=n: (faces.name_faces([fid], name),
                                                                          y.setEnabled(False), n.setEnabled(False)))
                n.clicked.connect(lambda _=False, fid=f["id"], y=y, n=n: (faces.reject_suggestion(fid),
                                                                          y.setEnabled(False), n.setEnabled(False)))
                row.addWidget(y)
                row.addWidget(n)
            cell.addLayout(row)
            w = QWidget()
            w.setLayout(cell)
            grid.addWidget(w, k // 5, k % 5)
        sc = QScrollArea()
        sc.setWidget(inner)
        sc.setWidgetResizable(True)
        lay.addWidget(sc, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        dlg.exec()
        self.win.refresh()


class BooksPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.setObjectName("page")
        self.win = win
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.header = Header()
        lay.addWidget(self.header)
        self.list = _icon_list("books", 150, 205, 182, 280)
        self.list.itemClicked.connect(lambda it: self.win.open_book(it.data(ROLE)))
        w = QHBoxLayout()
        w.setContentsMargins(18, 0, 18, 0)
        w.addWidget(self.list)
        lay.addLayout(w, 1)
        self.empty = _label("<span style='font-size:20px;font-weight:600'>Aún no hay libros</span><br><br>Al terminar "
                            "un libro escaneado «En serie» aparece aquí, con su PDF, su transcripción y sus imágenes.",
                            "muted", wrap=True)
        self.empty.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.empty, 1)

    def show_view(self, v):
        books = C.books()
        self.header.set("Libros", f"{len(books)} libro(s)" if books else "")
        self.header.add(_btn("Añadir el PDF de un libro…", slot=self.add_pdf))
        self.list.clear()
        for b in books:
            it = QListWidgetItem(QIcon(card_pm(b["code"], 150, 205, 6)),
                                 f"{b['title'] or '(sin título)'}\n{b['author'] or ''}")
            it.setData(ROLE, b["id"])
            it.setToolTip(f"{b['code']} · {b['pages']} páginas · {b['images']} imágenes")
            self.list.addItem(it)
        self.list.setVisible(bool(books))
        self.empty.setVisible(not books)

    def add_pdf(self):
        f, _ = QFileDialog.getOpenFileName(self, "PDF de un libro", "", "PDF (*.pdf)")
        if not f:
            return
        from .book_dialog import BookInfoDialog
        dlg = BookInfoDialog(self, {"title": os.path.splitext(os.path.basename(f))[0]}, first=False)
        if dlg.exec() != QDialog.Accepted:
            return
        base = os.path.splitext(f)[0]
        cover, pages = None, 0
        try:
            from ..importer import page_count, read_page
            cover, pages = read_page(f, 0)[0], page_count(f)
        except Exception:  # noqa: BLE001
            pass
        bid = C.add_book(f, dlg.info(), "", pages, base + ".md" if os.path.isfile(base + ".md") else None,
                         base + ".txt" if os.path.isfile(base + ".txt") else None,
                         cover=_small(cover) if cover is not None else None)
        self.win.open_book(bid)


class BookPage(QWidget):
    """Un libro: portada, datos y botones (PDF, transcripción, imágenes, editar)."""

    def __init__(self, win):
        super().__init__()
        self.setObjectName("page")
        self.win = win
        lay = QHBoxLayout(self)
        lay.setContentsMargins(28, 22, 28, 22)
        lay.setSpacing(28)
        self.cover = QLabel()
        self.cover.setAlignment(Qt.AlignTop)
        lay.addWidget(self.cover)
        col = QVBoxLayout()
        self.title = _label("", "title", wrap=True)
        self.author = _label("", "section", wrap=True)
        self.info = _label("", "muted", wrap=True)
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        col.addWidget(self.title)
        col.addWidget(self.author)
        col.addSpacing(6)
        col.addWidget(self.info)
        col.addSpacing(14)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.b_img = _btn("Ver imágenes", "primary", self._images)
        self.b_md = _btn("Ver transcripción", slot=self._md)
        self.b_pdf = _btn("Abrir el PDF", slot=lambda: _open(self.b["pdf"]))
        self.b_edit = _btn("Editar datos…", slot=self._edit)
        self.b_cust = _btn("Propiedad y custodia…", slot=self._custody)
        self.b_dir = _btn("Mostrar en carpeta", slot=lambda: _open(os.path.dirname(self.b["pdf"])))
        for b in (self.b_img, self.b_md, self.b_pdf, self.b_edit, self.b_cust, self.b_dir):
            row.addWidget(b)
        row.addStretch(1)
        col.addLayout(row)
        col.addSpacing(18)
        self.strip_lbl = _label("Imágenes del libro", "section")
        col.addWidget(self.strip_lbl)
        self.strip = _icon_list("grid", 120, 120, 124, 124)
        self.strip.setWordWrap(False)
        self.strip.itemClicked.connect(lambda it: self.win.open_image(it.data(ROLE), self._ids))
        self.strip.setMinimumHeight(140)
        col.addWidget(self.strip, 1)
        self.filler = QWidget()
        col.addWidget(self.filler, 1)
        lay.addLayout(col, 1)

    def show_view(self, v):
        self.b = b = C.book(v["book"])
        if b is None:
            return
        self.cover.setPixmap(card_pm(b["code"], 240, 330, 8))
        self.title.setText(b["title"] or "(sin título)")
        self.author.setText(b["author"] or "")
        rows = [("Editorial", b["publisher"]), ("Fecha", b["date"]), ("Dimensiones", b["dimensions"]),
                ("Páginas", b["pages"]), ("Código", b["code"])]
        rows += [(lbl, b["meta"].get(k)) for k, lbl in C.CUSTODY_FIELDS]
        rows.append(("Archivo", b["pdf"]))
        self.info.setText("<br>".join(f"<b>{k}:</b> {val}" for k, val in rows if val not in (None, "", 0)))
        self.b_md.setEnabled(bool(b.get("md") and os.path.isfile(b["md"])))
        self.b_md.setToolTip("" if self.b_md.isEnabled() else "Este libro se guardó sin transcripción (.md)")
        self.b_img.setText(f"Ver imágenes ({b['images']})")
        self.b_img.setEnabled(b["images"] > 0)
        imgs = C.book_images(b["id"])
        self._ids = [r["id"] for r in imgs]
        self.strip.clear()
        for r in imgs:
            it = QListWidgetItem(QIcon(square_pm(r["code"], 120)), "")
            it.setData(ROLE, r["id"])
            it.setToolTip(f"{r['meta'].get('title', '')} (pág. {r.get('book_page') or '?'})")
            self.strip.addItem(it)
        self.strip_lbl.setVisible(bool(imgs))
        self.strip.setVisible(bool(imgs))
        self.filler.setVisible(not imgs)

    def _custody(self):
        CustodyDialog(self, "book", self.b["id"], self.b["meta"], f"Propiedad y custodia — {self.b['title']}").exec()
        self.win.refresh()

    def _images(self):
        self.win.navigate({"kind": "grid", "title": f"Imágenes de «{self.b['title']}»", "book": self.b["id"]})

    def _md(self):
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Transcripción — {self.b['title']}")
        dlg.resize(900, 820)
        lay = QVBoxLayout(dlg)
        tb = QTextBrowser()
        tb.setOpenExternalLinks(True)
        with open(self.b["md"], encoding="utf-8", errors="replace") as fh:
            tb.setMarkdown(fh.read())
        tb.setStyleSheet("QTextBrowser { font-size: 14px; padding: 18px; border: none; }")
        lay.addWidget(tb)
        row = QHBoxLayout()
        row.addWidget(_btn("Abrir el archivo .md", slot=lambda: _open(self.b["md"])))
        row.addStretch(1)
        lay.addLayout(row)
        dlg.exec()

    def _edit(self):
        from .book_dialog import BookInfoDialog
        b = self.b
        dlg = BookInfoDialog(self, {k: b.get(k) or "" for k in ("title", "author", "publisher", "date")}, first=False)
        if dlg.exec() != QDialog.Accepted:
            return

        def done(errs):
            self.win.refresh()
            self.win.status("Datos del libro actualizados en el PDF, la transcripción y sus imágenes.")
            if errs:
                QMessageBox.warning(self, APP, "Algunos archivos no se pudieron actualizar:\n" + "\n".join(errs[:8]))
        self.win.tasks.run(C.update_book, b["id"], dlg.info(), on_done=done,
                           on_error=lambda m: QMessageBox.warning(self, APP, m),
                           on_progress=lambda m, f: self.win.status(m))


# ====================================================================== detalle
class DetailPage(QWidget):
    """Una imagen a pantalla completa sobre negro. ← → para pasar; ⓘ muestra/oculta los datos."""

    def __init__(self, win):
        super().__init__()
        self.setObjectName("detail")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.win = win
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        left = QVBoxLayout()
        left.setSpacing(0)
        top = QWidget()
        top.setObjectName("detailbar")
        top.setAttribute(Qt.WA_StyledBackground, True)
        tl = QHBoxLayout(top)
        tl.setContentsMargins(12, 6, 12, 6)
        self.prev_btn = self._dbtn("‹", self.prev, "Anterior (←)")
        self.next_btn = self._dbtn("›", self.next, "Siguiente (→)")
        tl.addWidget(self.prev_btn)
        tl.addWidget(self.next_btn)
        tl.addStretch(1)
        mid = QVBoxLayout()
        mid.setSpacing(0)
        self.d_title = _label("", "dtitle")
        self.d_title.setAlignment(Qt.AlignCenter)
        self.d_sub = _label("", "dsub")
        self.d_sub.setAlignment(Qt.AlignCenter)
        mid.addWidget(self.d_title)
        mid.addWidget(self.d_sub)
        tl.addLayout(mid)
        tl.addStretch(1)
        self.fav_btn = QToolButton()
        self.fav_btn.setObjectName("dark")
        self.fav_btn.setToolTip("Favorita")
        self.fav_btn.clicked.connect(self._fav)
        tl.addWidget(self.fav_btn)
        self.info_btn = QToolButton()
        self.info_btn.setObjectName("dark")
        self.info_btn.setIcon(sym("info", "#FFFFFF"))
        self.info_btn.setCheckable(True)
        self.info_btn.setChecked(True)
        self.info_btn.setToolTip("Datos de la imagen (I)")
        self.info_btn.toggled.connect(lambda on: self.info.setVisible(on))
        tl.addWidget(self.info_btn)
        more = QToolButton()
        more.setObjectName("dark")
        more.setIcon(sym("more", "#FFFFFF"))
        more.setPopupMode(QToolButton.InstantPopup)
        self.more_menu = QMenu(more)
        more.setMenu(self.more_menu)
        tl.addWidget(more)
        left.addWidget(top)
        self.viewer = ImageView()
        self.viewer.setStyleSheet("background: #000; border: none;")
        self.viewer.setBackgroundBrush(QBrush(QColor(0, 0, 0)))
        left.addWidget(self.viewer, 1)
        bottom = QWidget()
        bottom.setObjectName("detailbar")
        bottom.setAttribute(Qt.WA_StyledBackground, True)
        bl = QHBoxLayout(bottom)
        bl.setContentsMargins(12, 8, 12, 8)
        self.q_btn = QToolButton()
        self.q_btn.setObjectName("dark")
        self.q_btn.setPopupMode(QToolButton.InstantPopup)
        self.q_btn.setToolTip("Todos los archivos de esta imagen (producción, master…)")
        bl.addWidget(self.q_btn)
        self.master_btn = _btn("Ver master file", "dark", self._open_master)
        bl.addWidget(self.master_btn)
        self.versions_btn = _btn("Demás versiones", "dark", self._versions)
        bl.addWidget(self.versions_btn)
        bl.addSpacing(16)
        self.faces_row = QHBoxLayout()
        self.faces_row.setSpacing(6)
        bl.addLayout(self.faces_row)
        bl.addStretch(1)
        self.counter = _label("", "dsub")
        bl.addWidget(self.counter)
        left.addWidget(bottom)
        lw = QWidget()
        lw.setLayout(left)
        lay.addWidget(lw, 1)
        self.info = MetaEditor(self)
        self.info.setObjectName("info")
        self.info.setAttribute(Qt.WA_StyledBackground, True)
        sc = QScrollArea()
        sc.setWidget(self.info)
        sc.setWidgetResizable(True)
        sc.setFixedWidth(380)
        sc.setFrameShape(QFrame.NoFrame)
        self.info_scroll = sc
        self.info = sc
        self.meta = sc.widget()
        lay.addWidget(sc)
        for key, fn in ((Qt.Key_Left, self.prev), (Qt.Key_Right, self.next), (Qt.Key_Escape, self.win.go_back)):
            QShortcut(QKeySequence(key), self, fn, context=Qt.WidgetWithChildrenShortcut)
        QShortcut(QKeySequence("I"), self, self.info_btn.toggle, context=Qt.WidgetWithChildrenShortcut)

    def _dbtn(self, text, fn, tip):
        b = QToolButton()
        b.setObjectName("dark")
        b.setText(text)
        b.setToolTip(tip)
        f = b.font()
        f.setPointSize(14)
        b.setFont(f)
        b.clicked.connect(fn)
        return b

    def show_view(self, v):
        self.v = v
        self.ids = v.get("ids") or [v["id"]]
        self.load(v["id"])

    def load(self, iid):
        self.iid = iid
        self.v["id"] = iid
        self.r = r = C.image(iid)
        if r is None:
            return
        m = r["meta"]
        self.d_title.setText(m.get("title") or r["code"])
        self.d_sub.setText(" · ".join(x for x in (m.get("medium"), m.get("date"), m.get("place"), m.get("status"),
                                                  r["code"]) if x))
        img = C._read(r["production"] or C._best_readable(r["files"]), 2600)
        self.viewer.set_image(img)
        QTimer.singleShot(0, self.viewer.fit)
        self.fav_btn.setIcon(sym("heart", "#FF375F" if r["favorite"] else "#FFFFFF", 18, fill=bool(r["favorite"])))
        qm = QMenu(self.q_btn)
        for f in sorted(r["files"], key=lambda f: os.path.splitext(f)[1]):
            qm.addAction(_describe_file(f), lambda f=f: _open(f))
        self.q_btn.setMenu(qm)
        self.q_btn.setText(f"Calidades ({len(r['files'])})  ▾")
        group = C.group_of(iid)
        self.versions_btn.setText(f"Demás versiones ({len(group) - 1})")
        self.versions_btn.setEnabled(len(group) > 1)
        self.master_btn.setEnabled(bool(self._master()))
        self.more_menu.clear()
        self.more_menu.addAction("Mostrar en carpeta", lambda: _open(os.path.dirname(r["production"] or
                                                                                     r["files"][0])))
        self.more_menu.addAction("Imágenes parecidas…", self._similar)
        self.more_menu.addAction("Enlazar con otra versión (código)…", self._link_with)
        if r.get("book"):
            self.more_menu.addAction("Ver el libro del que sale", lambda: self.win.open_book(r["book"]))
        k = self.ids.index(iid) if iid in self.ids else 0
        self.counter.setText(f"{k + 1} de {len(self.ids)}" if len(self.ids) > 1 else "")
        self.prev_btn.setEnabled(k > 0)
        self.next_btn.setEnabled(k < len(self.ids) - 1)
        self._faces()
        self.meta.load(r)

    def _faces(self):
        from .. import faces
        while self.faces_row.count():
            w = self.faces_row.takeAt(0).widget()
            if w:
                w.deleteLater()
        rows = C.db().execute("SELECT f.id, f.box, f.person, p.name FROM faces f LEFT JOIN persons p ON "
                              "p.id=f.person WHERE f.image=?", (self.iid,)).fetchall()
        boxes = []
        for f in rows:
            b = json.loads(f["box"])
            boxes.append([(b[0], b[1]), (b[2], b[1]), (b[2], b[3]), (b[0], b[3])])
            if f["name"]:
                chip = _btn(f["name"], "chip", lambda _=False, pid=f["person"]: self.win.open_person(pid))
            else:
                chip = _btn("¿Quién es?", "chip", lambda _=False, fid=f["id"]: self._name_face(fid))
            chip.setIcon(QIcon(circle_pm(faces.face_crop(f["id"], 64), 20)))
            self.faces_row.addWidget(chip)
        self.viewer.set_overlays(boxes, QColor(255, 255, 255, 170))

    def _name_face(self, fid):
        from .. import faces
        names = [p["name"] for p in C.persons()]
        name, ok = QInputDialog.getItem(self, APP, "¿Quién es?", [""] + names, 0, True)
        if ok and name.strip():
            faces.name_faces([fid], name.strip())
            self.load(self.iid)

    def prev(self):
        k = self.ids.index(self.iid) if self.iid in self.ids else 0
        if k > 0:
            self.load(self.ids[k - 1])

    def next(self):
        k = self.ids.index(self.iid) if self.iid in self.ids else 0
        if k < len(self.ids) - 1:
            self.load(self.ids[k + 1])

    def _fav(self):
        C.update_image(self.iid, favorite=not self.r["favorite"], write_files=False)
        self.load(self.iid)

    def _master(self):
        for ext in (".jxl", ".tif", ".tiff", ".jp2", ".pdf"):
            for f in self.r["files"]:
                if f.lower().endswith(ext):
                    return f
        best = C._best_readable(self.r["files"])
        return best if best != self.r["production"] else None

    def _open_master(self):
        _open(self._master())

    def _versions(self):
        VersionsDialog(self, self.iid).exec()
        self.load(self.iid)

    def _link_with(self):
        code, ok = QInputDialog.getText(self, APP, "Código de la otra versión (p. ej. IMG-000123):")
        if not ok or not code.strip():
            return
        o = C.image_by_code(code)
        if o is None or o["id"] == self.iid:
            QMessageBox.information(self, APP, "No hay ninguna otra imagen con ese código.")
            return
        main = C.link(self.iid, o["id"])
        self.win.status(f"Enlazadas. La principal es {C.image(main)['code']} (la de mejor calidad).")
        self.load(self.iid)

    def _similar(self):
        ms = C.matches(self.iid)
        if not ms:
            QMessageBox.information(self, APP, "No se encontraron imágenes iguales o parecidas.")
            return
        LinkDialog(self, [(self.iid, oid, d, kind) for oid, d, kind in ms]).exec()
        self.load(self.iid)


class MetaEditor(QWidget):
    """Panel «ⓘ» con los datos de la imagen (se guardan también dentro de sus archivos)."""

    def __init__(self, page):
        super().__init__()
        self.page = page
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        self.head = _label("", wrap=True)
        self.head.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.head)
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignLeft)
        form.setRowWrapPolicy(QFormLayout.WrapAllRows)
        form.setVerticalSpacing(4)
        self.edits = {}
        for k, lbl in C.FIELDS:
            if k in ("description", "notes"):
                e = QPlainTextEdit()
                e.setFixedHeight(58)
            elif k in ("medium", "status"):
                e = QComboBox()
                e.setEditable(True)
                e.addItems([""] + (C.MEDIUMS if k == "medium" else C.STATUSES))
            else:
                e = QLineEdit()
            if k == "url":
                e.setPlaceholderText("https://… (de dónde se descargó)")
                e.addAction(sym("export", ACCENT, 16), QLineEdit.TrailingPosition).triggered.connect(
                    lambda _=False, e=e: e.text().strip() and QDesktopServices.openUrl(QUrl(e.text().strip())))
            if k == "people":
                e.setPlaceholderText("Separadas por comas (los rostros reconocidos se añaden solos)")
            if k == "place":
                e.setPlaceholderText("País, Provincia, Ciudad, Calle")
            self.edits[k] = e
            form.addRow(_label(lbl, "muted"), e)
        lay.addLayout(form)
        geo = QHBoxLayout()
        geo.addWidget(_btn("Ver en el mapa", slot=self._map, icon=sym("map")))
        geo.addWidget(_btn("Buscar el lugar", slot=self._find_place,
                           tip="Abre el mapa en el lugar escrito; copie de allí la latitud y longitud exactas"))
        lay.addLayout(geo)
        lay.addSpacing(6)
        lay.addWidget(_label("Categorías", "muted"))
        self.cat_row = QGridLayout()
        self.cat_row.setSpacing(4)
        lay.addLayout(self.cat_row)
        lay.addWidget(_btn("Elegir categorías…", slot=self._pick_cats))
        self.book_lbl = _label("", "muted", wrap=True)
        lay.addWidget(self.book_lbl)
        lay.addSpacing(6)
        lay.addWidget(_label("Línea de custodia", "section"))
        self.custody = CustodyList(self, "img")
        lay.addWidget(self.custody)
        lay.addSpacing(8)
        lay.addWidget(_btn("Guardar", "primary", self.save))
        lay.addStretch(1)
        self.cats = []

    def load(self, r):
        self.r = r
        m = r["meta"]
        self.head.setText(f"<span style='font-size:15px;font-weight:600'>{r['code']}</span><br>"
                          f"{r['width']} × {r['height']} px" + (f" · {r['dpi']} ppp" if r["dpi"] else ""))
        for k, e in self.edits.items():
            v = r.get(k) if k in ("lat", "lon") else m.get(k, "")
            v = "" if v is None else str(v)
            if isinstance(e, QPlainTextEdit):
                e.setPlainText(v)
            elif isinstance(e, QComboBox):
                e.setCurrentText(v)
            else:
                e.setText(v)
        self.cats = list(r["categories"])
        self._show_cats()
        self.custody.set_ref(r["id"])
        b = C.book(r["book"]) if r.get("book") else None
        self.book_lbl.setText(f"Sacada de <b>{b['title']}</b> ({b['code']}), pág. {r.get('book_page') or '?'}. Si "
                              "cambia los datos del libro, se actualizan aquí." if b else "")

    def _show_cats(self):
        while self.cat_row.count():
            w = self.cat_row.takeAt(0).widget()
            if w:
                w.deleteLater()
        for k, c in enumerate(self.cats or []):
            self.cat_row.addWidget(_btn(c, "lchip", lambda _=False, c=c: self.page.win.gallery_filter(
                title=c, category=c)), k // 3, k % 3)
        if not self.cats:
            self.cat_row.addWidget(_label("Ninguna", "muted"), 0, 0)

    def _pick_cats(self):
        dlg = CheckListDialog(self, "Categorías", C.categories(), set(self.cats), allow_new=True)
        if dlg.exec() == QDialog.Accepted:
            self.cats = dlg.checked()
            self._show_cats()

    def _vals(self):
        out = {}
        for k, e in self.edits.items():
            if isinstance(e, QPlainTextEdit):
                out[k] = e.toPlainText().strip()
            elif isinstance(e, QComboBox):
                out[k] = e.currentText().strip()
            else:
                out[k] = e.text().strip()
        return out

    def custody_changed(self):
        """(Un movimiento nuevo cambia el estado, el propietario o la ubicación: se vuelven a leer.)"""
        r = C.image(self.r["id"])
        for k in ("status", "owner", "holder_location", "contact"):
            e = self.edits[k]
            v = r["meta"].get(k, "")
            e.setCurrentText(v) if isinstance(e, QComboBox) else e.setText(v)
        self.r = r

    def save(self):
        C.update_image(self.r["id"], meta=self._vals(), categories=self.cats)
        self.page.win.status("Datos guardados (también dentro de los archivos).")
        self.page.load(self.r["id"])

    def _map(self):
        v = self._vals()
        if v["lat"] and v["lon"]:
            lat, lon = v["lat"].replace(",", "."), v["lon"].replace(",", ".")
            QDesktopServices.openUrl(QUrl(f"https://www.openstreetmap.org/?mlat={lat}&mlon={lon}#map=17/{lat}/{lon}"))
        elif v["place"]:
            self._find_place()

    def _find_place(self):
        v = self._vals()
        if v["place"]:
            QDesktopServices.openUrl(QUrl("https://www.openstreetmap.org/search?query=" +
                                          urllib.parse.quote(v["place"])))


# ====================================================================== diálogos
class CheckListDialog(QDialog):
    def __init__(self, parent, title, items, checked, hint="", allow_new=False):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(360, 520)
        lay = QVBoxLayout(self)
        if hint:
            lay.addWidget(_label(hint, "muted", wrap=True))
        self.list = QListWidget()
        for c in items:
            it = QListWidgetItem(c)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if c in checked else Qt.Unchecked)
            self.list.addItem(it)
        lay.addWidget(self.list, 1)
        if allow_new:
            lay.addWidget(_btn("Nueva categoría…", slot=self._new))
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _new(self):
        c, ok = QInputDialog.getText(self, APP, "Nueva categoría:")
        if ok and c.strip():
            C.add_category(c.strip())
            it = QListWidgetItem(c.strip())
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked)
            self.list.addItem(it)

    def checked(self):
        return [self.list.item(i).text() for i in range(self.list.count())
                if self.list.item(i).checkState() == Qt.Checked]


class BulkEditDialog(QDialog):
    def __init__(self, parent, n):
        super().__init__(parent)
        self.setWindowTitle(f"Datos para {n} imágenes")
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Sólo se cambian los campos que escriba (los vacíos se dejan como están)."))
        form = QFormLayout()
        self.edits = {}
        for k, lbl in C.FIELDS:
            if k in ("title", "description", "notes", "lat", "lon"):
                continue
            if k in ("medium", "status"):
                e = QComboBox()
                e.setEditable(True)
                e.addItems([""] + (C.MEDIUMS if k == "medium" else C.STATUSES))
            else:
                e = QLineEdit()
            self.edits[k] = e
            form.addRow(lbl + ":", e)
        lay.addLayout(form)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def values(self):
        out = {}
        for k, e in self.edits.items():
            v = (e.currentText() if isinstance(e, QComboBox) else e.text()).strip()
            if v:
                out[k] = v
        return out


class ImportDialog(QDialog):
    def __init__(self, parent, folder_id):
        super().__init__(parent)
        self.setWindowTitle("Importar a la galería")
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.folder_cb = QComboBox()
        self.folder_cb.addItem("(raíz de la galería)", None)
        for f in C.all_folders():
            self.folder_cb.addItem(" / ".join(C.folder_chain(f["id"])), f["id"])
        self.folder_cb.setCurrentIndex(max(0, self.folder_cb.findData(folder_id)))
        form.addRow("Dentro de:", self.folder_cb)
        self.copy_chk = QCheckBox("Copiar los archivos a la galería (los originales no se tocan)")
        self.copy_chk.setChecked(True)
        form.addRow(self.copy_chk)
        self.medium_cb = QComboBox()
        self.medium_cb.setEditable(True)
        self.medium_cb.addItems([""] + C.MEDIUMS)
        form.addRow("Medio:", self.medium_cb)
        self.cat_cb = QComboBox()
        self.cat_cb.addItem("(ninguna)", None)
        for c in C.categories():
            self.cat_cb.addItem(c, c)
        form.addRow("Categoría:", self.cat_cb)
        self.source = QLineEdit()
        self.source.setPlaceholderText("p. ej. Álbum de la familia Pérez, Archivo municipal…")
        form.addRow("Procedencia:", self.source)
        lay.addLayout(form)
        lay.addWidget(_label("Las subcarpetas se conservan como carpetas de la galería. Las imágenes que ya estaban "
                             "(otra copia u otra versión) se detectan y se enlazan.", "muted", wrap=True))
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def options(self):
        cat = self.cat_cb.currentData()
        meta = {}
        if self.source.text().strip():
            meta["source"] = self.source.text().strip()
        if self.medium_cb.currentText().strip():
            meta["medium"] = self.medium_cb.currentText().strip()
        return {"folder": self.folder_cb.currentData(), "copy": self.copy_chk.isChecked(),
                "categories": [cat] if cat else None, "meta": meta or None}


class VersionsDialog(QDialog):
    def __init__(self, parent, iid):
        super().__init__(parent)
        self.setWindowTitle("Versiones de la imagen")
        self.resize(780, 480)
        self.iid = iid
        lay = QVBoxLayout(self)
        lay.addWidget(_label("La primera es la principal (la que se ve en la galería). Por defecto, la de mejor "
                             "calidad.", "muted", wrap=True))
        self.list = QListWidget()
        self.list.setIconSize(QSize(96, 96))
        lay.addWidget(self.list, 1)
        bar = QHBoxLayout()
        for text, fn in (("Hacer principal", self._primary), ("Abrir", self._open),
                         ("Separar (no es la misma)", self._unlink)):
            bar.addWidget(_btn(text, slot=fn))
        lay.addLayout(bar)
        self.load()

    def load(self):
        self.list.clear()
        for k, r in enumerate(C.group_of(self.iid)):
            t = (f"{'★ PRINCIPAL   ' if k == 0 else ''}{r['code']} — {r['width']} × {r['height']} px — "
                 f"{r['meta'].get('title', '')}\n" +
                 ", ".join(os.path.splitext(f)[1].upper().lstrip(".") for f in r["files"]))
            it = QListWidgetItem(QIcon(square_pm(r["code"], 96)), t)
            it.setData(ROLE, r["id"])
            self.list.addItem(it)

    def _cur(self):
        it = self.list.currentItem()
        return it.data(ROLE) if it else None

    def _primary(self):
        if self._cur():
            C.set_primary(self._cur())
            self.load()

    def _open(self):
        r = C.image(self._cur()) if self._cur() else None
        if r:
            _open(r["production"] or r["files"][0])

    def _unlink(self):
        if self._cur():
            C.unlink(self._cur())
            self.load()


class LinkDialog(QDialog):
    """Imágenes iguales o parecidas: enlazarlas como versiones o descartar la sugerencia."""

    def __init__(self, parent, pairs):
        super().__init__(parent)
        self.setWindowTitle("¿Son la misma imagen?")
        self.resize(860, 620)
        lay = QVBoxLayout(self)
        lay.addWidget(_label("Al enlazarlas, la de mejor calidad queda como principal y las demás como «demás "
                             "versiones».", "muted", wrap=True))
        inner = QWidget()
        grid = QGridLayout(inner)
        for k, (a, b, d, kind) in enumerate(pairs):
            ra, rb = C.image(a), C.image(b)
            if not ra or not rb:
                continue
            for j, r in enumerate((ra, rb)):
                lbl = QLabel()
                lbl.setPixmap(card_pm(r["code"], 150, 150, 10))
                lbl.setToolTip(f"{r['code']} — {r['width']} × {r['height']} px")
                grid.addWidget(lbl, k, j)
            grid.addWidget(_label(f"<b>{kind.capitalize()}</b><br>{ra['code']} · {ra['width']}×{ra['height']}<br>"
                                  f"{rb['code']} · {rb['width']}×{rb['height']}", wrap=True), k, 2)
            yes, no = _btn("Enlazar", "primary"), _btn("No son la misma")
            yes.clicked.connect(lambda _=False, a=a, b=b, y=yes, n=no: (C.link(a, b), y.setEnabled(False),
                                                                         n.setEnabled(False), y.setText("Enlazadas")))
            no.clicked.connect(lambda _=False, a=a, b=b, y=yes, n=no: (C.ignore_suggestion(a, b), y.setEnabled(False),
                                                                        n.setEnabled(False)))
            grid.addWidget(yes, k, 3)
            grid.addWidget(no, k, 4)
        sc = QScrollArea()
        sc.setWidget(inner)
        sc.setWidgetResizable(True)
        lay.addWidget(sc, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)


# ====================================================================== custodia
class CustodyList(QWidget):
    """Movimientos del original (ingreso, préstamo, devolución, traslado, venta, pérdida…), del más antiguo al
    más reciente, con botones para anotar uno nuevo o quitarlo."""
    changed = Signal()

    def __init__(self, owner, kind):
        super().__init__()
        self.owner, self.kind, self.ref = owner, kind, None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.list = QListWidget()
        self.list.setObjectName("custody")
        self.list.setWordWrap(True)
        self.list.setMinimumHeight(90)
        self.list.setMaximumHeight(220)
        lay.addWidget(self.list)
        row = QHBoxLayout()
        row.addWidget(_btn("Anotar movimiento…", slot=self._add))
        row.addWidget(_btn("Quitar", slot=self._remove))
        row.addStretch(1)
        lay.addLayout(row)

    def set_ref(self, ref):
        self.ref = ref
        self.list.clear()
        rows = C.custody_of(self.kind, ref)
        for c in reversed(rows):
            who = ""
            if c["from_party"] or c["to_party"]:
                who = "\n" + " → ".join(x for x in (c["from_party"], c["to_party"]) if x)
            extra = "".join(f"\n{x}" for x in (c["location"], c["contact"], c["notes"]) if x)
            it = QListWidgetItem(f"{c['date']} · {c['event']}{who}{extra}")
            it.setData(ROLE, c["id"])
            self.list.addItem(it)
        if not rows:
            it = QListWidgetItem("Sin movimientos anotados.")
            it.setFlags(Qt.NoItemFlags)
            self.list.addItem(it)

    def _add(self):
        if self.ref is None:
            return
        dlg = CustodyEventDialog(self)
        if dlg.exec() != QDialog.Accepted:
            return
        C.add_custody(self.kind, self.ref, **dlg.values())
        self.set_ref(self.ref)
        if hasattr(self.owner, "custody_changed"):
            self.owner.custody_changed()
        self.changed.emit()

    def _remove(self):
        it = self.list.currentItem()
        if not it or it.data(ROLE) is None:
            return
        if QMessageBox.question(self, APP, "¿Quitar este movimiento de la línea de custodia?") == QMessageBox.Yes:
            C.remove_custody(it.data(ROLE))
            self.set_ref(self.ref)
            self.changed.emit()


class CustodyEventDialog(QDialog):
    def __init__(self, parent, n=1):
        super().__init__(parent)
        self.setWindowTitle("Anotar un movimiento" + (f" ({n} imágenes)" if n > 1 else ""))
        self.resize(460, 0)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        import datetime
        self.date = QLineEdit(datetime.date.today().isoformat())
        form.addRow("Fecha:", self.date)
        self.event = QComboBox()
        self.event.addItems(list(C.CUSTODY_EVENTS))
        self.event.setEditable(True)
        form.addRow("Movimiento:", self.event)
        self.src = QLineEdit()
        self.src.setPlaceholderText("Quién lo entrega (persona o institución)")
        form.addRow("De:", self.src)
        self.dst = QLineEdit()
        self.dst.setPlaceholderText("Quién lo recibe")
        form.addRow("A:", self.dst)
        self.loc = QLineEdit()
        self.loc.setPlaceholderText("Dónde queda (dirección, sala, caja, estante…)")
        form.addRow("Ubicación:", self.loc)
        self.contact = QLineEdit()
        self.contact.setPlaceholderText("Teléfono, correo…")
        form.addRow("Contacto:", self.contact)
        self.notes = QPlainTextEdit()
        self.notes.setFixedHeight(60)
        self.notes.setPlaceholderText("Condiciones del préstamo, fecha de devolución prevista, estado físico…")
        form.addRow("Notas:", self.notes)
        lay.addLayout(form)
        self.update_chk = QCheckBox("Actualizar el estado, el propietario y la ubicación actuales")
        self.update_chk.setChecked(True)
        lay.addWidget(self.update_chk)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def values(self):
        return {"event": self.event.currentText().strip() or "Otro", "date": self.date.text().strip(),
                "from_party": self.src.text(), "to_party": self.dst.text(), "location": self.loc.text(),
                "contact": self.contact.text(), "notes": self.notes.toPlainText(),
                "update_current": self.update_chk.isChecked()}


class CustodyDialog(QDialog):
    """Propiedad y custodia de un libro (estado, propietario, ubicación, contacto, URL y movimientos)."""

    def __init__(self, parent, kind, ref, meta, title):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(520, 600)
        self.kind, self.ref = kind, ref
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.edits = {}
        for k, lbl in C.CUSTODY_FIELDS:
            if k == "status":
                e = QComboBox()
                e.setEditable(True)
                e.addItems([""] + C.STATUSES)
                e.setCurrentText(meta.get(k, ""))
            else:
                e = QLineEdit(meta.get(k, ""))
            self.edits[k] = e
            form.addRow(lbl + ":", e)
        lay.addLayout(form)
        lay.addWidget(_label("Línea de custodia", "section"))
        self.custody = CustodyList(self, kind)
        self.custody.set_ref(ref)
        lay.addWidget(self.custody, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Close)
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def custody_changed(self):
        m = C.book(self.ref)["meta"] if self.kind == "book" else C.image(self.ref)["meta"]
        for k, e in self.edits.items():
            e.setCurrentText(m.get(k, "")) if isinstance(e, QComboBox) else e.setText(m.get(k, ""))

    def _save(self):
        vals = {k: (e.currentText() if isinstance(e, QComboBox) else e.text()).strip() for k, e in self.edits.items()}
        C.set_custody_fields(self.kind, self.ref, vals)
        self.accept()
