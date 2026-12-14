"""Menú principal: elegir qué hacer (escanear, libro, varias fotos, por partes, en serie, editar, importar,
comprimir, convertir)."""
from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                               QSizePolicy, QVBoxLayout, QWidget)

from . import theme

# (clave, título, descripción, icono)
TILES = [
    ("scan", "Escanear", "Documentos y fotografías, con recorte y enderezado automáticos.", "scan"),
    ("book", "Escanear un libro", "Libro abierto: separa las dos páginas y recorta cada una. Colores sin filtros.",
     "series"),
    ("multi", "Varias fotos a la vez", "Varias fotografías sobre la cama: cada una se guarda por separado.", "stitch"),
    ("stitch", "Foto grande por partes", "Para originales más grandes que la cama: varias tomas que se unen.",
     "stitch"),
    ("series", "Varias páginas a un PDF", "Escanee página tras página y cree un PDF (con OCR si lo desea).", "pdf"),
    ("edit", "Editar archivos", "Abrir imágenes o PDF para recortar, dividir páginas, ajustar y guardar.", "crop"),
    ("import", "Importar una carpeta", "Escaneos ya hechos: recorte y enderezado automáticos por lotes.", "open"),
    ("compress", "Comprimir archivos", "Elija el peso máximo (p. ej. 2 MB) y obtenga la mejor calidad que cabe.",
     "compress"),
    ("convert", "Convertir archivos", "Cambiar formato, tamaño o color de muchos archivos; unir o separar PDF.",
     "saveall"),
]


class Tile(QPushButton):
    def __init__(self, key, title, desc, icon_name):
        super().__init__()
        self.key, self.icon_name = key, icon_name
        self.setObjectName("HomeTile")
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumSize(180, 120)
        self.setMaximumHeight(190)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(6)
        self.ico = QLabel()
        self.ico.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.title = QLabel(title)
        self.title.setObjectName("HomeTileTitle")
        self.title.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.desc = QLabel(desc)
        self.desc.setObjectName("HomeTileDesc")
        self.desc.setWordWrap(True)
        self.desc.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.desc.setAttribute(Qt.WA_TransparentForMouseEvents)
        lay.addWidget(self.ico)
        lay.addWidget(self.title)
        lay.addWidget(self.desc, 1)
        self.setAccessibleName(title)
        self.setToolTip(desc)


class HomePanel(QWidget):
    chosen = Signal(str)
    workspace = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("Home")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(48, 36, 48, 24)
        outer.setSpacing(14)
        head = QLabel("ScanStudio V39")
        head.setObjectName("HomeHead")
        sub = QLabel("¿Qué quiere hacer?")
        sub.setObjectName("HomeSub")
        outer.addWidget(head)
        outer.addWidget(sub)
        # las fichas se reparten en 3, 2 o 1 columnas según el ancho (nunca obligan a ensanchar la ventana)
        body = QWidget()
        body.setObjectName("HomeBody")
        self.grid = QGridLayout(body)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(14)
        self.tiles = {}
        for key, title, desc, ico in TILES:
            t = Tile(key, title, desc, ico)
            t.clicked.connect(lambda _=False, k=key: self.chosen.emit(k))
            self.tiles[key] = t
        self._cols = 0
        self._relayout(3)
        wrap = QWidget()
        wrap.setObjectName("HomeBody")
        wl = QVBoxLayout(wrap)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.addWidget(body)
        wl.addStretch(1)
        self.scroll = QScrollArea()
        self.scroll.setObjectName("HomeScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setWidget(wrap)
        outer.addWidget(self.scroll, 1)
        foot = QHBoxLayout()
        self.show_chk = QCheckBox("Mostrar este menú al abrir ScanStudio")
        self.show_chk.setChecked(True)
        foot.addWidget(self.show_chk)
        foot.addStretch(1)
        self.ws_btn = QPushButton("Ir al espacio de trabajo")
        self.ws_btn.clicked.connect(self.workspace.emit)
        foot.addWidget(self.ws_btn)
        outer.addLayout(foot)

    def _relayout(self, cols):
        if cols == self._cols:
            return
        self._cols = cols
        for t in self.tiles.values():
            self.grid.removeWidget(t)
        for i, t in enumerate(self.tiles.values()):
            self.grid.addWidget(t, i // cols, i % cols)
        for c in range(4):
            self.grid.setColumnStretch(c, 1 if c < cols else 0)

    def resizeEvent(self, e):
        m = self.layout().contentsMargins()
        avail = self.width() - m.left() - m.right()
        self._relayout(max(1, min(3, (avail + 14) // (250 + 14))))
        super().resizeEvent(e)

    def apply_theme(self, t):
        for tile in self.tiles.values():
            tile.ico.setPixmap(theme.icon(tile.icon_name, t["accent"], 30).pixmap(QSize(30, 30)))
        self.setStyleSheet(f"""
            #Home, #HomeBody, #HomeScroll {{ background: {t['window']}; }}
            #HomeHead {{ font-size: 26px; font-weight: 700; color: {t['text']}; }}
            #HomeSub {{ font-size: 15px; color: {t['secondary']}; margin-bottom: 6px; }}
            #HomeTile {{ background: {t['card']}; border: 1px solid {t['separator']}; border-radius: 14px;
                         text-align: left; }}
            #HomeTile:hover {{ border: 1px solid {t['accent']}; }}
            #HomeTile:pressed {{ background: {t['hover']}; }}
            #HomeTileTitle {{ font-size: 16px; font-weight: 600; color: {t['text']}; background: transparent; }}
            #HomeTileDesc {{ font-size: 12.5px; color: {t['secondary']}; background: transparent; }}
        """)
