"""Perfil del Epson Perfection V39 II: características físicas, presets y consejos."""
from __future__ import annotations

from dataclasses import dataclass, field

MODEL_NAME = "EPSON Perfection V39II"
USB_VID = 0x04B8
USB_PID = 0x013F

# Área de escaneo: 216 × 297 mm (8,5 × 11,7 pulgadas). Sensor CIS, 4800 ppp ópticos.
BED_W_MM = 216.0
BED_H_MM = 297.0
OPTICAL_DPI = 4800
RESOLUTIONS = [75, 100, 150, 200, 300, 400, 600, 800, 1200, 2400, 3200, 4800, 6400, 9600]  # >4800 = interpolado


def dpi_label(d: int, optical: int = OPTICAL_DPI) -> str:
    if d > optical:
        return f"{d} ppp · interpolado"
    if d == optical:
        return f"{d} ppp · óptica máx."
    return f"{d} ppp"
PREVIEW_DPI = 75

PAPER_SIZES = {
    "Carta (216 × 279 mm)": (215.9, 279.4),
    "A4 (210 × 297 mm)": (210.0, 297.0),
    "A5 (148 × 210 mm)": (148.0, 210.0),
    "Media carta (140 × 216 mm)": (139.7, 215.9),
    "Foto 9 × 13 cm": (89.0, 127.0),
    "Foto 10 × 15 cm": (102.0, 152.0),
    "Foto 13 × 18 cm": (127.0, 178.0),
    "Foto 20 × 25 cm": (203.0, 254.0),
    "Tarjeta / INE (86 × 54 mm)": (85.6, 54.0),
}

COLOR_MODES = {"color": "Color", "color_fast": "Color rápido (detalle en gris + color, ~2.5× más rápido)",
               "gray": "Escala de grises (~3× más rápido)", "bw": "Blanco y negro"}


def default_adjustments() -> dict:
    return {
        "auto_levels": False,
        "restore_color": False,
        "white_balance": False,
        "brightness": 0,
        "contrast": 0,
        "gamma": 100,        # 100 = 1.0
        "angle": 0.0,        # enderezado manual en grados (positivo = horario)
        "saturation": 0,
        "sharpen": 0,        # 0..200 %
        "denoise": 0,        # 0..100
        "dust": 0,           # 0 = no, 1 bajo, 2 medio, 3 alto
        "scratches": 0,      # rayas y grietas: 0 = no, 1 bajo, 2 medio, 3 alto
        "gutter": False,     # quitar sombra del lomo / iluminación desigual
        "dewarp": False,     # enderezar renglones curvados (libros)
        "descreen": False,
        "deskew": False,
        "doc_clean": False,
        "bw_threshold": 0,   # -50..50 desplazamiento del umbral adaptativo
        "rotate": 0,         # 0, 90, 180, 270
    }


@dataclass
class Preset:
    name: str
    dpi: int
    color: str            # color | gray | bw
    depth: int            # 8 | 16 bits por canal
    area: str             # bed | selection | paper | auto | multi
    fmt: str              # tiff | png | jpg | pdf
    adjustments: dict = field(default_factory=dict)
    paper: str = "Carta (216 × 279 mm)"
    description: str = ""

    def adj(self) -> dict:
        a = default_adjustments()
        a.update(self.adjustments)
        return a


PRESETS = [
    Preset("Documento de texto (OCR)", 300, "gray", 8, "paper", "pdf",
           {"doc_clean": True, "deskew": True, "sharpen": 40},
           description="Escala de grises a 300 ppp, fondo blanqueado y enderezado. Ideal para PDF con OCR."),
    Preset("Documento blanco y negro (archivo ligero)", 300, "bw", 8, "paper", "pdf",
           {"doc_clean": True, "deskew": True},
           description="1 bit por píxel con umbral adaptativo. Archivos muy pequeños para contratos y facturas."),
    Preset("Documento a color", 300, "color", 8, "paper", "pdf",
           {"doc_clean": True, "deskew": True, "sharpen": 30},
           description="Formularios con sellos, firmas o marcas de color."),
    Preset("Revista / impreso (destramado)", 600, "color", 8, "selection", "jpg",
           {"descreen": True, "sharpen": 60, "auto_levels": True},
           description="Elimina el moiré de la trama de impresión offset."),
    Preset("Fotografía (uso general)", 600, "color", 8, "auto", "jpg",
           {"auto_levels": True, "sharpen": 40},
           description="600 ppp, recorte y enderezado automáticos."),
    Preset("Fotografía de archivo (48 bits)", 1200, "color", 16, "auto", "tiff",
           {},
           description="Máxima fidelidad para preservación: 1200 ppp, 16 bits por canal, TIFF sin pérdida."),
    Preset("Restaurar foto antigua / desvanecida", 600, "color", 16, "auto", "tiff",
           {"restore_color": True, "denoise": 25, "sharpen": 50},
           description="Recupera colores desvanecidos. Para quitar polvo, rayas y grietas SIN retocar la imagen "
                       "active «Quitar polvo y rayas con doble pasada»."),
    Preset("Libro antiguo (páginas dobles)", 400, "color", 8, "book", "pdf",
           {},
           description="Libro abierto boca abajo: separa las dos páginas y recorta cada una a su borde. Conserva los "
                       "colores tal cual (sin filtros). Si hace falta, active en Ajustes «Quitar sombra del lomo» o "
                       "«Enderezar renglones curvados». Quite la tapa y presione el lomo con suavidad."),
    Preset("Varias fotos a la vez (separar)", 600, "color", 8, "multi", "jpg",
           {"auto_levels": True, "sharpen": 40},
           description="Coloque varias fotos separadas ≥ 5 mm: se detectan, enderezan y guardan por separado."),
    Preset("Ampliación para impresión (2400 ppp)", 2400, "color", 16, "selection", "tiff",
           {"sharpen": 30},
           description="Para fotos pequeñas que se ampliarán mucho. Use una selección pequeña."),
]

TIPS = [
    "El V39 II usa un sensor CIS de poca profundidad de campo: la fotografía debe quedar totalmente plana sobre el cristal.",
    "La tapa del V39 II se puede retirar: para fotografías grandes quítela y presione suavemente con un libro o cartulina blanca.",
    "Por encima de 1200 ppp el detalle real de una foto en papel casi no aumenta; 2400–4800 ppp sólo vale la pena para originales pequeños.",
    "Limpie el cristal con un paño de microfibra: el módulo de eliminación de polvo funciona mejor si sólo queda polvo fino.",
    "Para el escaneo por partes deje un solapamiento del 30 % o más entre tomas y no doble la fotografía.",
]


# Medido en el V39 II real: ms por línea del carro según resolución y modo.
# Color: 300 ≈ 1.4 · 1200 ≈ 8.4 · 2400 ≈ 15 · 4800 ≈ 27.7 (Epson directo; TWAIN ≈ 31.5).
# Gris (1 sola exposición del LED): 4800 ≈ 9.2.  El tiempo por línea NO depende del ancho (2" y 8,5" tardan lo
# mismo: lo limita el motor/LED, no el USB), así que una pasada de ancho completo cuesta lo mismo que una estrecha.
# Por encima de 4800 se escanea a 4800 y se interpola.
_MS_PER_LINE = {
    "color": [(75, 0.6), (300, 1.4), (1200, 8.4), (2400, 15.2), (4800, 27.7)],
    "gray": [(75, 0.4), (300, 0.8), (1200, 2.9), (2400, 5.5), (4800, 9.2)],
}
SCAN_OVERHEAD_S = 8.0


def estimate_seconds(h_mm: float, dpi: int, color: str = "color") -> float:
    if color == "color_fast":
        chroma = int(max(150, min(1200, dpi // 4)))
        return estimate_seconds(h_mm, dpi, "gray") + estimate_seconds(h_mm, chroma, "color")
    return _estimate(h_mm, dpi, "gray" if color in ("gray", "bw") else "color")


def _estimate(h_mm: float, dpi: int, mode: str) -> float:
    import math
    d = min(dpi, OPTICAL_DPI)
    pts = _MS_PER_LINE[mode]
    if d <= pts[0][0]:
        ms = pts[0][1]
    else:
        for (d0, m0), (d1, m1) in zip(pts, pts[1:]):
            if d <= d1:
                t = (math.log(d) - math.log(d0)) / (math.log(d1) - math.log(d0))
                ms = m0 + (m1 - m0) * t
                break
        else:
            ms = pts[-1][1]
    lines = h_mm / 25.4 * d
    return SCAN_OVERHEAD_S + lines * ms / 1000.0


def plan_passes(rects_mm, dpi, color="color", margin_mm=4.0, bed=(BED_W_MM, BED_H_MM)):
    """Agrupa las zonas a escanear (x, y, w, h en mm) en el mínimo de pasadas que ahorra tiempo.

    El carro recorre el ALTO del área: dos fotos a la misma altura comparten pasada (cuesta lo mismo que una);
    si entre dos grupos hay un hueco vertical cuyo recorrido cuesta más que iniciar otra pasada (~8 s), se
    separan y el hueco no se escanea. Devuelve una lista de áreas (x, y, w, h)."""
    if not rects_mm:
        return []
    bw, bh = bed
    boxes = []
    for x, y, w, h in rects_mm:
        x0, y0 = max(0.0, x - margin_mm), max(0.0, y - margin_mm)
        x1, y1 = min(bw, x + w + margin_mm), min(bh, y + h + margin_mm)
        boxes.append([x0, y0, x1, y1])
    boxes.sort(key=lambda b: b[1])
    s_per_mm = (estimate_seconds(25.4, dpi, color) - SCAN_OVERHEAD_S) / 25.4
    min_gap = SCAN_OVERHEAD_S / max(s_per_mm, 1e-6)  # mm de hueco que «pagan» una pasada extra
    groups = [boxes[0][:]]
    for b in boxes[1:]:
        g = groups[-1]
        if b[1] - g[3] <= min_gap:  # se solapan en altura o el hueco es pequeño: misma pasada
            g[0], g[1], g[2], g[3] = min(g[0], b[0]), min(g[1], b[1]), max(g[2], b[2]), max(g[3], b[3])
        else:
            groups.append(b[:])
    return [(g[0], g[1], g[2] - g[0], g[3] - g[1]) for g in groups]


def human_time(s: float) -> str:
    return f"{s:.0f} s" if s < 90 else f"{s / 60:.1f} min"


def mm_to_px(mm: float, dpi: int) -> int:
    return int(round(mm / 25.4 * dpi))


def px_to_mm(px: float, dpi: int) -> float:
    return px * 25.4 / dpi


def estimate_bytes(w_mm: float, h_mm: float, dpi: int, color: str, depth: int) -> int:
    ch = 3 if color in ("color", "color_fast") else 1
    bpc = 2 if depth == 16 and color != "bw" else 1
    return mm_to_px(w_mm, dpi) * mm_to_px(h_mm, dpi) * ch * bpc


def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} GB"
