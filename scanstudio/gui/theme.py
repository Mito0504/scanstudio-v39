"""Tema visual inspirado en las guías de interfaz de Apple (macOS): claro / oscuro / automático."""
from __future__ import annotations

import os
import tempfile

from PySide6.QtCore import QByteArray, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtSvg import QSvgRenderer

LIGHT = {
    "window": "#F5F5F7", "sidebar": "#ECECEF", "card": "#FFFFFF", "text": "#1D1D1F", "secondary": "#6E6E73",
    "tertiary": "#AEAEB2", "separator": "#D9D9DE", "control": "#FFFFFF", "control_border": "#C9C9CE",
    "hover": "rgba(0,0,0,0.055)", "pressed": "rgba(0,0,0,0.11)", "accent": "#007AFF", "accent_hover": "#1A88FF",
    "accent_soft": "rgba(0,122,255,0.14)", "segment": "#E3E3E8", "groove": "#D1D1D6", "canvas": "#E8E8ED",
    "scroll": "rgba(0,0,0,0.28)", "green": "#28A745", "orange": "#C77C02", "red": "#D70015",
}
DARK = {
    "window": "#1E1E1F", "sidebar": "#252527", "card": "#2C2C2E", "text": "#F5F5F7", "secondary": "#98989D",
    "tertiary": "#636366", "separator": "#3A3A3C", "control": "#3A3A3C", "control_border": "#4A4A4E",
    "hover": "rgba(255,255,255,0.07)", "pressed": "rgba(255,255,255,0.14)", "accent": "#0A84FF",
    "accent_hover": "#3395FF", "accent_soft": "rgba(10,132,255,0.25)", "segment": "#3A3A3C", "groove": "#48484A",
    "canvas": "#161617", "scroll": "rgba(255,255,255,0.3)", "green": "#32D74B", "orange": "#FF9F0A",
    "red": "#FF453A",
}

_ICONS = {
    "preview": '<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
    "scan": '<rect x="3" y="11" width="18" height="8" rx="2"/><path d="M5.5 11l2-6h9l2 6"/><path d="M7 15h6"/>',
    "stitch": '<rect x="3" y="3" width="11" height="11" rx="2.5"/><rect x="10" y="10" width="11" height="11" rx="2.5"/>',
    "open": '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
    "rotl": '<path d="M4 4v5h5"/><path d="M4.6 9A8 8 0 1 1 6 17.5"/>',
    "rotr": '<path d="M20 4v5h-5"/><path d="M19.4 9A8 8 0 1 0 18 17.5"/>',
    "save": '<path d="M12 3v12"/><path d="M7 10l5 5 5-5"/><path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2"/>',
    "saveall": '<rect x="4" y="7" width="13" height="14" rx="2"/><path d="M8 3h10a2 2 0 0 1 2 2v11"/>'
               '<path d="M10.5 11v6M8 14.5l2.5 2.5 2.5-2.5"/>',
    "pdf": '<path d="M6 2h8l5 5v13a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2z"/><path d="M14 2v5h5"/>'
           '<path d="M8 13h8M8 17h5"/>',
    "compress": '<path d="M4 14h6v6"/><path d="M20 10h-6V4"/><path d="M14 10l7-7"/><path d="M3 21l7-7"/>',
    "fit": '<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>',
    "zoom": '<circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/><path d="M11 8v6M8 11h6"/>',
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 11v6"/><path d="M12 7.5v.5"/>',
    "series": '<rect x="7" y="3" width="13" height="16" rx="2"/><path d="M4 7v12a2 2 0 0 0 2 2h10"/>'
              '<path d="M10.5 8h6M10.5 11.5h6M10.5 15h4"/>',
    "undo": '<path d="M9 14L4 9l5-5"/><path d="M4 9h11a5 5 0 0 1 0 10h-3"/>',
    "redo": '<path d="M15 14l5-5-5-5"/><path d="M20 9H9a5 5 0 0 0 0 10h3"/>',
    "compare": '<rect x="3" y="4" width="18" height="16" rx="2.5"/><path d="M12 4v16"/>'
               '<path d="M6.5 13l2-2.5 2 2.5"/>',
    "crop": '<path d="M6 2v14a2 2 0 0 0 2 2h14"/><path d="M2 6h14a2 2 0 0 1 2 2v14"/>',
    "lock": '<rect x="5" y="11" width="14" height="10" rx="2.5"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
}


def system_is_dark() -> bool:
    try:
        return QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
    except Exception:
        pass
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                           r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")
        return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except Exception:
        return False


def tokens(mode: str) -> dict:
    dark = system_is_dark() if mode == "auto" else mode == "dark"
    t = dict(DARK if dark else LIGHT)
    t["is_dark"] = dark
    return t


def icon(name: str, color: str, size: int = 20) -> QIcon:
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{c}" '
           'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">{p}</svg>').format(
        c=color, p=_ICONS[name])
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


def _asset(name, svg):
    d = os.path.join(tempfile.gettempdir(), "scanstudio_theme")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, name)
    with open(p, "w", encoding="utf-8") as fh:
        fh.write(svg)
    return p.replace("\\", "/")


def _font_family():
    fams = set(QFontDatabase.families())
    for f in ("SF Pro Text", "SF Pro Display", "Segoe UI Variable Text", "Segoe UI Variable", "Segoe UI",
              "Helvetica Neue", "Inter"):
        if f in fams:
            return f
    return QFont().family()


QSS = """
* {{ font-family: "{font}"; font-size: 10pt; color: {text}; }}
QMainWindow, QDialog {{ background: {window}; }}
QWidget#Sidebar, QWidget#Inspector, QScrollArea#SidebarScroll, QScrollArea#SidebarScroll > QWidget > QWidget
    {{ background: {sidebar}; }}
QLabel {{ background: transparent; }}
QLabel#Secondary {{ color: {secondary}; font-size: 9pt; }}
QLabel#Title {{ font-size: 15pt; font-weight: 600; }}
QLabel#Headline {{ font-size: 11pt; font-weight: 600; }}
QLabel#Badge {{ background: {accent_soft}; color: {accent}; border-radius: 9px; padding: 2px 9px; font-size: 9pt;
    font-weight: 600; }}

QToolBar {{ background: {window}; border: none; border-bottom: 1px solid {separator}; padding: 6px 10px; spacing: 2px; }}
QToolBar::separator {{ width: 1px; background: {separator}; margin: 6px 8px; }}
QToolButton {{ background: transparent; border: none; border-radius: 7px; padding: 5px 10px; }}
QToolButton:hover {{ background: {hover}; }}
QToolButton:pressed {{ background: {pressed}; }}
QToolButton:disabled {{ color: {tertiary}; }}
QToolButton#primary {{ background: {accent}; color: white; font-weight: 600; padding: 5px 16px; }}
QToolButton#primary:hover {{ background: {accent_hover}; }}
QToolButton#primary:disabled {{ background: {segment}; color: {tertiary}; }}

QGroupBox {{ background: {card}; border: 1px solid {separator}; border-radius: 12px; margin-top: 24px;
    padding: 10px 10px 8px 10px; }}
QGroupBox::title {{ subcontrol-origin: margin; subcontrol-position: top left; left: 8px; top: 2px; padding: 0 2px;
    color: {secondary}; font-weight: 600; font-size: 9pt; }}

QPushButton {{ background: {control}; border: 1px solid {control_border}; border-radius: 7px; padding: 5px 14px;
    min-height: 18px; }}
QPushButton:hover {{ background: {hover}; }}
QPushButton:pressed {{ background: {pressed}; }}
QPushButton:disabled {{ color: {tertiary}; border-color: {separator}; }}
QPushButton#primary, QPushButton:default {{ background: {accent}; color: white; border: 1px solid {accent};
    font-weight: 600; }}
QPushButton#primary:hover, QPushButton:default:hover {{ background: {accent_hover}; }}
QPushButton#primary:disabled, QPushButton:default:disabled {{ background: {segment}; border-color: {segment};
    color: {tertiary}; }}
QPushButton#flat {{ background: transparent; border: none; color: {accent}; padding: 4px 6px; }}
QPushButton#flat:hover {{ text-decoration: underline; }}

QComboBox, QLineEdit, QSpinBox {{ background: {control}; border: 1px solid {control_border}; border-radius: 7px;
    padding: 3px 9px; min-height: 22px; selection-background-color: {accent}; selection-color: white; }}
QComboBox:focus, QLineEdit:focus, QSpinBox:focus {{ border: 2px solid {accent}; padding: 2px 8px; }}
QComboBox:disabled, QLineEdit:disabled, QSpinBox:disabled {{ color: {tertiary}; }}
QComboBox::drop-down {{ border: none; width: 24px; }}
QComboBox::down-arrow {{ image: url({chevron}); width: 10px; height: 10px; }}
QComboBox QAbstractItemView {{ background: {card}; border: 1px solid {separator}; border-radius: 8px; padding: 4px;
    outline: 0; selection-background-color: {accent}; selection-color: white; }}
QSpinBox::up-button, QSpinBox::down-button {{ width: 16px; border: none; background: transparent; }}
QSpinBox::up-arrow {{ image: url({chevron_up}); width: 8px; height: 8px; }}
QSpinBox::down-arrow {{ image: url({chevron}); width: 8px; height: 8px; }}

QCheckBox {{ spacing: 8px; background: transparent; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 4px; border: 1px solid {control_border};
    background: {control}; }}
QCheckBox::indicator:checked {{ background: {accent}; border-color: {accent}; image: url({check}); }}
QCheckBox::indicator:disabled {{ background: {segment}; }}
QCheckBox:disabled {{ color: {tertiary}; }}

QSlider::groove:horizontal {{ height: 4px; background: {groove}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {accent}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: white; border: 1px solid rgba(0,0,0,0.18); width: 18px; height: 18px;
    margin: -8px 0; border-radius: 9px; }}
QSlider::handle:horizontal:hover {{ border: 1px solid {accent}; }}

QTabWidget::pane {{ border: none; background: transparent; }}
QTabWidget::tab-bar {{ alignment: center; }}
QTabBar {{ background: transparent; }}
QTabBar::tab {{ background: {segment}; border: none; padding: 5px 18px; margin: 8px 0 6px 0; min-width: 70px; }}
QTabBar::tab:first {{ border-top-left-radius: 8px; border-bottom-left-radius: 8px; }}
QTabBar::tab:last {{ border-top-right-radius: 8px; border-bottom-right-radius: 8px; }}
QTabBar::tab:selected {{ background: {card}; font-weight: 600; border: 2px solid {segment}; border-radius: 8px; }}

QScrollArea {{ border: none; background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {scroll}; border-radius: 3px; min-height: 30px; margin: 0 2px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {scroll}; border-radius: 3px; min-width: 30px; margin: 2px 0; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ background: none;
    border: none; width: 0; height: 0; }}

QDockWidget {{ border: none; }}
QMainWindow::separator {{ background: {window}; width: 6px; height: 6px; }}
QMainWindow::separator:hover {{ background: {accent}; }}
QWidget#Filmstrip {{ background: {window}; border-top: 1px solid {separator}; }}
QListWidget {{ background: transparent; border: none; outline: 0; }}
QListWidget::item {{ border-radius: 10px; padding: 6px; margin: 2px; color: {text}; }}
QListWidget::item:hover {{ background: {hover}; }}
QListWidget::item:selected {{ background: {accent_soft}; color: {text}; }}

QProgressBar {{ background: {segment}; border: none; border-radius: 3px; max-height: 6px; min-width: 160px; }}
QProgressBar::chunk {{ background: {accent}; border-radius: 3px; }}
QStatusBar {{ background: {window}; border-top: 1px solid {separator}; }}
QStatusBar QLabel {{ color: {secondary}; padding: 2px 6px; }}
QToolTip {{ background: {card}; color: {text}; border: 1px solid {separator}; border-radius: 6px; padding: 5px; }}
QMenu {{ background: {card}; border: 1px solid {separator}; border-radius: 8px; padding: 5px; }}
QMenu::item {{ padding: 5px 18px; border-radius: 5px; }}
QMenu::item:selected {{ background: {accent}; color: white; }}
QMessageBox {{ background: {window}; }}
QFrame#Banner {{ background: {card}; border: 1px solid {separator}; border-left: 4px solid {accent};
    border-radius: 10px; }}
"""


def apply(app, mode: str = "auto") -> dict:
    t = tokens(mode)
    sec = t["secondary"]
    t["chevron"] = _asset(f"chev_{sec[1:]}.svg",
                          f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 12 12"><path d="M2.5 4.5L6 8l3.5-3.5" '
                          f'fill="none" stroke="{sec}" stroke-width="1.6" stroke-linecap="round" '
                          f'stroke-linejoin="round"/></svg>')
    t["chevron_up"] = _asset(f"chevu_{sec[1:]}.svg",
                             f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 12 12"><path d="M2.5 7.5L6 4l3.5 3.5" '
                             f'fill="none" stroke="{sec}" stroke-width="1.6" stroke-linecap="round" '
                             f'stroke-linejoin="round"/></svg>')
    t["check"] = _asset("check.svg",
                        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16"><path d="M3.5 8.5l3 3 6-7" '
                        'fill="none" stroke="white" stroke-width="2" stroke-linecap="round" '
                        'stroke-linejoin="round"/></svg>')
    t["font"] = _font_family()
    app.setStyle("Fusion")
    pal = QPalette()
    for role, key in ((QPalette.Window, "window"), (QPalette.Base, "control"), (QPalette.AlternateBase, "card"),
                      (QPalette.Button, "control"), (QPalette.Text, "text"), (QPalette.WindowText, "text"),
                      (QPalette.ButtonText, "text"), (QPalette.ToolTipBase, "card"), (QPalette.ToolTipText, "text"),
                      (QPalette.Highlight, "accent"), (QPalette.PlaceholderText, "tertiary")):
        pal.setColor(role, QColor(t[key]))
    pal.setColor(QPalette.HighlightedText, QColor("white"))
    for role in (QPalette.Text, QPalette.WindowText, QPalette.ButtonText):
        pal.setColor(QPalette.Disabled, role, QColor(t["tertiary"]))
    app.setPalette(pal)
    f = QFont(t["font"])
    f.setPointSizeF(10)
    f.setHintingPreference(QFont.PreferNoHinting)
    app.setFont(f)
    app.setStyleSheet(QSS.format(**{k: v for k, v in t.items() if isinstance(v, str)}))
    return t


__all__ = ["apply", "icon", "tokens", "QSize"]
