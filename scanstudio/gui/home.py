"""Menú principal: elegir qué hacer (escanear, libro, varias fotos, por partes, en serie, editar, importar,
convertir)."""
from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QGridLayout, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout,
                               QWidget)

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
    ("convert", "Convertir archivos", "Cambiar formato, tamaño o color de muchos archivos; unir o separar PDF.",
     "saveall"),
]


class Tile(QPushButton):
    def __init__(self, key, title, desc, icon_name):
        super().__init__()
        self.key, self.icon_name = key, icon_name
        self.setObjectName("HomeTile")
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumSize(230, 130)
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
        grid = QGridLayout()
        grid.setSpacing(14)
        self.tiles = {}
        for i, (key, title, desc, ico) in enumerate(TILES):
            t = Tile(key, title, desc, ico)
            t.clicked.connect(lambda _=False, k=key: self.chosen.emit(k))
            grid.addWidget(t, i // 4, i % 4)
            self.tiles[key] = t
        outer.addLayout(grid)
        outer.addStretch(1)
        foot = QHBoxLayout()
        self.show_chk = QCheckBox("Mostrar este menú al abrir ScanStudio")
        self.show_chk.setChecked(True)
        foot.addWidget(self.show_chk)
        foot.addStretch(1)
        self.ws_btn = QPushButton("Ir al espacio de trabajo")
        self.ws_btn.clicked.connect(self.workspace.emit)
        foot.addWidget(self.ws_btn)
        outer.addLayout(foot)

    def apply_theme(self, t):
        for tile in self.tiles.values():
            tile.ico.setPixmap(theme.icon(tile.icon_name, t["accent"], 30).pixmap(QSize(30, 30)))
        self.setStyleSheet(f"""
            #Home {{ background: {t['window']}; }}
            #HomeHead {{ font-size: 26px; font-weight: 700; color: {t['text']}; }}
            #HomeSub {{ font-size: 15px; color: {t['secondary']}; margin-bottom: 6px; }}
            #HomeTile {{ background: {t['card']}; border: 1px solid {t['separator']}; border-radius: 14px;
                         text-align: left; }}
            #HomeTile:hover {{ border: 1px solid {t['accent']}; }}
            #HomeTile:pressed {{ background: {t['hover']}; }}
            #HomeTileTitle {{ font-size: 16px; font-weight: 600; color: {t['text']}; background: transparent; }}
            #HomeTileDesc {{ font-size: 12.5px; color: {t['secondary']}; background: transparent; }}
        """)
