"""Ventana principal de ScanStudio V39 (diseño inspirado en macOS)."""
from __future__ import annotations

import datetime as _dt
import json
import os
import sys
import uuid

import cv2
import numpy as np
from PySide6.QtCore import QFileSystemWatcher, QSettings, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QCursor, QIcon, QKeySequence, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDockWidget, QFileDialog,
                               QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMainWindow, QMessageBox, QProgressBar, QPushButton, QScrollArea,
                               QSizePolicy, QSpinBox, QStackedWidget, QTabWidget, QToolBar, QToolButton, QVBoxLayout,
                               QWidget)

from .. import APP_NAME, __version__, export, processing, v39
from .. import series_store as store
from ..imgio import downscale, imread, to_uint8
from ..scanner import ScanRequest, discover
from . import theme
from .stitch_wizard import StitchWizard, _read_dpi
from .widgets import AdjustPanel, ImageView, MetaPanel, SuggestionBanner, TaskManager, to_qimage

AREA_MODES = [("bed", "Cama completa"), ("selection", "Selección manual"),
              ("paper", "Tamaño de papel"), ("auto", "Detectar fotografía"),
              ("multi", "Varias fotos (separar)"), ("book", "Libro abierto (separar páginas)")]
APPEARANCE = [("auto", "Automática (según Windows)"), ("light", "Clara"), ("dark", "Oscura")]


class Page:
    counter = 0

    def __init__(self, raw, dpi, color, adj, name=None, source="", color_ref=None, meta=None):
        Page.counter += 1
        self.raw = raw
        self.dpi = int(dpi)
        self.color = color
        self.adj = dict(adj)
        self.meta = dict(meta or {})
        self.name = name or f"Página {Page.counter}"
        self.source = source
        self.color_ref = color_ref
        self.small, s = downscale(raw, 1800)
        self.small_dpi = max(30, int(self.dpi * s))
        self.saved_path = None
        self.crop_quads = None       # propuesta de recorte detectada (normalizada)
        self.origin = None           # {"src", "quad", "rot"}: escaneo del que salió (para editar el recorte)
        self.crop_dismissed = False

    def size_text(self):
        h, w = self.raw.shape[:2]
        bits = (16 if self.raw.dtype == np.uint16 else 8) * (3 if self.raw.ndim == 3 else 1)
        lock = " · color fijado" if self.color_ref else ""
        return (f"{w} × {h} px · {self.dpi} ppp · {v39.px_to_mm(w, self.dpi):.0f} × "
                f"{v39.px_to_mm(h, self.dpi):.0f} mm · {bits} bits{lock}")


# ------------------------------------------------------------ trabajos --------
def scan_job(backend, req, mode, orient=True, progress=None, hint=0, quads=None):
    from ..proc import CANCEL
    CANCEL.clear()
    img = backend.acquire(req, progress)
    imgs, warn = finish_scan(img, mode, getattr(backend, "last_warning", ""), progress, orient, hint, quads)
    return imgs, warn, _original_if_split(img, imgs, mode)


def zones_scan_job(backend, reqs, mode, orient=True, progress=None, hint=0, quads=None):
    """Escanea sólo las zonas de recorte (varias pasadas) y recorta cada una. Si una pasada falla, se
    conserva lo escaneado en las anteriores."""
    from ..proc import CANCEL
    from ..scanner import ScannerError
    CANCEL.clear()
    imgs, warns = [], []
    for k, req in enumerate(reqs, 1):
        sub = (lambda m, k=k: progress(f"Zona {k}/{len(reqs)}: {m}")) if progress else None
        try:
            img = backend.acquire(req, sub)
        except ScannerError as e:
            if not imgs:
                raise
            warns.append(f"Zona {k} falló ({e}); se conserva lo escaneado hasta entonces (INCOMPLETO).")
            break
        out, w = finish_scan(img, mode, getattr(backend, "last_warning", ""), progress, orient, hint,
                             quads[k - 1] if quads else None)
        imgs += out
        if w:
            warns.append(f"Zona {k}: {w}")
    return imgs, " ".join(warns)


def _is_test_leftover(path) -> bool:
    """Carpeta temporal que las pruebas automáticas dejaron en la configuración (tmpXXXX / hot48_XXXX en %TEMP%)."""
    import tempfile
    try:
        p = os.path.normcase(os.path.abspath(str(path or "")))
        tmp = os.path.normcase(os.path.abspath(tempfile.gettempdir()))
        name = os.path.basename(p)
        return p.startswith(tmp + os.sep) and (name.startswith("tmp") or name.startswith("hot48_"))
    except Exception:  # noqa: BLE001
        return False


def resume_job(backend, mode, orient=True, progress=None, hint=0, quads=None):
    """Continúa un escaneo detenido (sólo la parte que faltaba) y aplica los mismos recortes."""
    from ..proc import CANCEL
    CANCEL.clear()
    img = backend.resume(progress)
    imgs, warn = finish_scan(img, mode, getattr(backend, "last_warning", ""), progress, orient, hint, quads)
    return imgs, warn, _original_if_split(img, imgs, mode)


def raw_scan_job(backend, req, progress=None):
    """Sólo adquiere (para la doble pasada: se combinan dos escaneos antes de recortar)."""
    from ..proc import CANCEL
    CANCEL.clear()
    return backend.acquire(req, progress)


def combine_job(a, b, mode, orient=True, progress=None, hint=0, quads=None):
    from ..restore import combine_rotated_pair
    img, info = combine_rotated_pair(a, b, progress)
    imgs, warn = finish_scan(img, mode, "", progress, orient, hint, quads)
    return imgs, (info + ". " + warn).strip(" ."), _original_if_split(img, imgs, mode)


def _original_if_split(img, imgs, mode):
    """La página general escaneada, si de ella salieron VARIAS imágenes recortadas (se guarda aparte)."""
    return img if mode in ("auto", "multi") and len(imgs) > 1 else None


def finish_scan(img, mode, warn="", progress=None, orient=True, hint=0, quads=None):
    """Recortes posteriores al escaneo según el modo de área, sobre la imagen YA escaneada (un solo escaneo),
    más giro 90/180/270° y enderezado automáticos. Devuelve (imágenes, aviso)."""
    imgs, warn, used = _crop_scan(img, mode, warn, progress, quads)
    out, notes, rots = Crops(), [], []
    if mode == "book" and len(imgs) == 2 and used[0] and len(used[0]) > 2:
        # libro: siempre derecho y en orden de lectura (primero la página izquierda)
        oriented, order = _orient_book(imgs, used[0][2]["g"], hint, progress)
        imgs, used, oriented = [imgs[i] for i in order], [used[i] for i in order], [oriented[i] for i in order]
    else:
        oriented = _orient_pages(imgs, orient, hint, progress)
    for k, (im2, note, info) in enumerate(oriented):
        out.append(im2)
        if note:
            notes.append(f"{k + 1}: {note}" if len(imgs) > 1 else note)
        rots.append((info.get("rot", 0), info.get("skew", 0.0)))
    if notes:
        warn = (warn + " Automático: " + "; ".join(notes) + ".").strip()
    # de dónde sale cada página: permite editar después el recorte/enderezado sin perder calidad
    out.origins = [{"src": img if u else imgs[k], "quad": (u[1] if u else FULL_QUAD), "rot": rots[k][0],
                    "skew": rots[k][1]}
                   for k, u in enumerate(used)]
    for o, u in zip(out.origins, used):
        if u and len(u) > 2:  # página de un libro: de qué página doble sale (para mover después el lomo)
            o["spread"] = u[2]
    return out, warn


FULL_QUAD = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]


def _orient_one(im, hint=0, progress=None, label=""):
    """Giro 90/180/270° y enderezado automáticos de una imagen. Devuelve (imagen, nota, info)."""
    info = {"rot": 0}
    if im.shape[0] * im.shape[1] > processing.HUGE_PIXELS:  # enorme: se gira por bloques desde el disco
        if progress:
            progress(f"Orientando {label} (imagen muy grande)…")
        im2, note = processing.orient_any(im, hint, info=info)
    else:
        if progress:
            progress(f"Orientando y enderezando {label}…")
        im2, note = processing.straighten_and_orient(im, deskew="auto", orient=True, hint=hint, info=info)
    return im2, note, info


def _orient_pages(imgs, orient=True, hint=0, progress=None, book=False):
    """Orienta cada imagen. En un libro las dos páginas van giradas igual: si en una no se reconoce el texto
    (p. ej. una dedicatoria a mano) se usa el giro de la otra."""
    if not orient:
        return [(im, "", {"rot": 0}) for im in imgs]
    n = len(imgs)
    res = [_orient_one(im, hint, progress, f"{k + 1}/{n}") for k, im in enumerate(imgs)]
    if book and n == 2:
        sure = lambda r: r[2].get("why") not in (None, "", "vista previa", "como en la vista previa")  # noqa: E731
        if sure(res[0]) != sure(res[1]):
            good = res[0] if sure(res[0]) else res[1]
            rot = good[2].get("rot", 0)
            k = 1 if good is res[0] else 0
            if res[k][2].get("rot", 0) != rot:
                im = imgs[k]
                if im.shape[0] * im.shape[1] > processing.HUGE_PIXELS:
                    im2, info = (processing.rotate90_big(im, rot) if rot else im), {"rot": rot}
                else:
                    info = {"rot": rot}
                    im2 = processing.rotate90(im, rot) if rot else im
                    im2 = processing.straighten_and_orient(im2, deskew="auto", orient=False, info=info)[0]
                    info["rot"] = rot
                info["why"] = "como la otra página"
                res[k] = (im2, f"girada {rot}° (como la otra página del libro)" if rot else "", info)
    return res


def _orient_book(imgs, g, hint=0, progress=None):
    """Las dos páginas de un libro, giradas IGUAL para verse derechas (sólo los giros posibles según el lomo) y
    enderezadas. Devuelve (resultados como _orient_pages, orden de lectura [izquierda, derecha])."""
    if progress:
        progress("Orientando el libro…")
    rot, why = processing.book_rotation(imgs, g.get("axis", "v"), hint)
    res = []
    for im in imgs:
        info = {"rot": rot, "why": why or "libro"}
        if im.shape[0] * im.shape[1] > processing.HUGE_PIXELS:
            im2 = processing.rotate90_big(im, rot) if rot else im
            note = ""
        else:
            im2 = processing.rotate90(im, rot) if rot else im
            im2, note = processing.straighten_and_orient(im2, deskew="auto", orient=False, info=info)
            info["rot"], info["why"] = rot, why or "libro"
        res.append((im2, ", ".join(x for x in (f"girada {rot}°" if rot else "", note) if x), info))
    return res, processing.book_page_order(g.get("axis", "v"), rot)


COVER_DPI = 1200  # portada del libro: resolución de archivo
DOC_MAX_DPI = 600  # páginas del libro (PDF y OCR)


def _downscale_crops(imgs, f):
    """Las imágenes recortadas (y la imagen escaneada de la que salen) reducidas por f: el recorte sigue igual
    de editable (el recuadro es relativo)."""
    out = Crops()
    for im in imgs:
        h, w = im.shape[:2]
        out.append(cv2.resize(im, (max(1, round(w * f)), max(1, round(h * f))), interpolation=cv2.INTER_AREA))
    origins = getattr(imgs, "origins", None)
    if origins:
        done = {}
        out.origins = []
        for o in origins:
            o = dict(o)
            src = o.get("src")
            if src is not None and hasattr(src, "shape"):
                if id(src) not in done:
                    sh, sw = src.shape[:2]
                    done[id(src)] = cv2.resize(src, (max(1, round(sw * f)), max(1, round(sh * f))),
                                               interpolation=cv2.INTER_AREA)
                o["src"] = done[id(src)]
            out.origins.append(o)
    return out


class Crops(list):
    """Lista de imágenes resultado de un escaneo; .origins[k] = de dónde salió cada una (para poder editar
    después el recorte): {"src": imagen escaneada, "quad": recuadro normalizado en src, "rot": giro 90°}."""
    origins = None


def split_book_job(src, g, orient=True, file=None, fpage=0, progress=None):
    """Divide una página doble por la línea g (dict de restore.find_gutter, quizá ajustada a mano) desde el
    original. Cada página recuerda de qué página doble sale, para poder mover después la división."""
    from ..restore import split_quads
    out, sid = Crops(), uuid.uuid4().hex
    out.origins = []
    quads = split_quads(g, src)  # cada página, ajustada a su propio borde
    crops = []
    for k, q in enumerate(quads):
        if progress:
            progress(f"Página {k + 1}/2…")
        crops.append(processing.extract_quad(src, q, inset_px=0))
    oriented, order = _orient_book(crops, g, 0, progress)  # derechas y la página izquierda primero
    for k in order:
        q, (im, _note, info) = quads[k], oriented[k]
        out.append(im)
        o = {"quad": [list(map(float, pt)) for pt in q], "rot": info.get("rot", 0), "skew": info.get("skew", 0.0),
             "spread": {"id": sid, "g": dict(g), "part": k}}
        if file:
            o["file"], o["page"] = file, fpage
        else:
            o["src"] = src
        out.origins.append(o)
    return out


def _crop_scan(img, mode, warn="", progress=None, quads=None):
    imgs, warn, used = _crop_scan_q(img, mode, warn, progress, quads)
    return imgs, warn, used


def _crop_scan_q(img, mode, warn="", progress=None, quads=None):
    if mode == "book":
        from ..restore import find_gutter, single_page, single_page_quad, split_spread_q
        if progress:
            progress("Buscando el lomo del libro…")
        g = find_gutter(img)
        one, _why = single_page(img, g)
        if one:  # una hoja sola (portada, contraportada…): no se divide
            q = single_page_quad(img, g)
            return [processing.extract_quad(img, q, inset_px=0)], \
                (warn + " Libro: una sola página (sin lomo; p. ej. la portada), no se dividió. Si eran dos, "
                 "use «Dividir páginas».").strip(), [("src", q)]
        pages, g, qs = split_spread_q(img, g)
        sid = uuid.uuid4().hex
        how = (f"lomo {'vertical' if g['axis'] == 'v' else 'horizontal'}" if g["conf"] else
               "lomo poco visible: dividido por el centro")
        return pages, (warn + f" Libro: separado en 2 páginas ({how}; puede moverlo con «Dividir páginas»).").strip(), \
            [("src", q, {"id": sid, "g": g, "part": k}) for k, q in enumerate(qs)]
    if mode in ("auto", "multi") and quads:  # recuadros ajustados a mano en la vista previa: exactamente esos
        return [processing.extract_quad(img, q, inset_px=0) for q in quads], \
            (warn + " Recortado con el recuadro ajustado a mano.").strip(), [("src", q) for q in quads]
    if mode in ("auto", "multi"):
        if progress:
            progress("Detectando fotografías…")
        quads = processing.find_photos(img)
        if not quads:
            return [img], (warn + " No se detectaron fotografías; se conserva el área completa.").strip(), \
                [("src", FULL_QUAD)]
        return [processing.extract_quad(img, q) for q in quads], warn, [("src", q) for q in quads]
    return [img], warn, [("src", FULL_QUAD)]


def _quad_area(q, w, h):
    import cv2
    return cv2.contourArea((np.asarray(q) * [w, h]).astype(np.float32))


def process_job(img, adj, color, dpi, gen, color_ref=None, geometric=True, progress=None):
    return gen, processing.process(img, adj, color, dpi, geometric=geometric, color_ref=color_ref)


OWN = "propio:"  # dato de los perfiles propios en la lista «Perfil»
PRODUCTION_SIZES = [(3840, "4K (3840 px)"), (2560, "QHD (2560 px)"), (1920, "Full HD (1920 px)"),
                    (1280, "HD (1280 px)"), (0, "Otro tamaño…")]


def _tag(meta, word):
    kw = [k.strip() for k in (meta or {}).get("keywords", "").split(",") if k.strip()]
    if word not in kw:
        kw.append(word)
    return dict(meta or {}, keywords=", ".join(kw))


def save_production(master_paths, img, dpi, max_side, meta=None, by_type=False):
    """Copia de producción junto al master: PNG de 8 bits en sRGB, lado mayor ≤ max_side (nunca se agranda).
    «nombre_master.tif» → «nombre_produccion.png». Sustituye la copia anterior si el master se sobrescribió."""
    first = os.path.splitext(master_paths[0])[0]
    folder, name = os.path.split(first)
    if name.endswith("_master"):
        name = name[:-len("_master")]
    if by_type and os.path.basename(folder) in export.TYPE_DIRS.values():
        folder = os.path.join(os.path.dirname(folder), "PRODUCCION")  # proceso en bloque: carpeta por tipo
        os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, name + "_produccion.png")
    h, w = img.shape[:2]
    f = min(1.0, float(max_side) / max(h, w)) if max_side else 1.0
    small = to_uint8(img)
    if f < 1.0:
        small = cv2.resize(small, (max(1, round(w * f)), max(1, round(h * f))), interpolation=cv2.INTER_AREA)
    tmp = path + ".scanstudio-nuevo.png"
    export.save_image(tmp, small, max(1, round(dpi * f)), "png", meta=_tag(meta, "producción"))
    os.replace(tmp, path)
    return path


def save_job(items, folder, pattern, formats, quality, pdf_single, ocr, progress=None, doc_meta=None,
             production=None, doc_name=None):
    """items: lista de (raw, adj, color, dpi, color_ref, meta). formats: lista de formatos.
    ocr: None o dict(engine, lang, sidecar). Devuelve una lista de rutas por página.
    production: None o dict(max_side): los archivos guardados son los «master» (nombre_master, palabra clave
    «master») y además se crea una copia PNG de producción de ese tamaño máximo.
    En el PDF de lote cada página se comprime en cuanto se procesa y se libera su array (memoria acotada)."""
    from ..proc import cancel_event, check_cancel
    if cancel_event() is not __import__("scanstudio.proc", fromlist=["SAVE_CANCEL"]).SAVE_CANCEL:
        cancel_event().clear()  # (en segundo plano NO se toca: SAVE_CANCEL sólo se activa al cerrar la app)
    result = []
    compressed = []
    problems = []
    n = len(items)
    # OCR combinado: resultado (ya hecho o editado) de cada página; se completa al guardar y se devuelve
    ocr_res = list((ocr or {}).get("results") or [None] * n)
    ocr_res += [None] * (n - len(ocr_res))
    ocr_pdf = [None] * n  # (pdf, nº de página) donde quedó el texto de cada página
    for k, item in enumerate(items):
        raw, adj, color, dpi, ref, meta = item[:6]
        dest = item[6] if len(item) > 6 else None  # proceso en bloque: junto al original, una carpeta por tipo
        check_cancel()
        if progress:
            progress(f"Procesando página {k + 1} de {n} a resolución completa…", k / max(1, n) * 0.5)
        try:
            notes = []
            out = processing.process_any(raw, adj, color, dpi, color_ref=ref, notes=notes)
            problems.extend(f"Página {k + 1}: {n}" for n in notes)
        except Exception as e:  # noqa: BLE001  (cv2.error, MemoryError…): nunca perder el escaneo
            from ..proc import Cancelled, log
            if isinstance(e, Cancelled):
                raise
            log(f"save_job: ajustes fallaron en página {k + 1} ({raw.shape}): {e!r}")
            out = raw
            problems.append(f"Página {k + 1}: no se pudieron aplicar los ajustes ({str(e)[:80]}); "
                            "se guardó el escaneo original.")
        if pdf_single:
            compressed.append(export.page_bytes(out, dpi, quality))
            del out
            continue
        if progress:
            progress(f"Guardando página {k + 1} de {n} en {', '.join(f.upper() for f in formats)}…",
                     (k + 0.5) / max(1, n))
        o = (dict(ocr, deskew=not adj.get("deskew"), results=[ocr_res[k]], markdown=False, names=None)
             if ocr and "pdf" in formats else None)
        if production:
            meta = _tag(meta, "master")
            if dest and not dest.get("overwrite") and not dest["base"].endswith("_master"):
                dest = dict(dest, base=dest["base"] + "_master")
        if dest and dest.get("overwrite"):  # encima del archivo anterior (la página se modificó tras guardarla)
            base = dest["overwrite"]
            result.append(export.save_multi(os.path.dirname(base), pattern, out, dpi, formats, quality, o, progress,
                                            meta=meta, problems=problems, overwrite_base=base))
        elif dest:
            result.append(export.save_by_type(dest["dir"], dest["base"], out, dpi, formats, quality, o, progress,
                                              meta=meta, problems=problems))
        else:
            pat = pattern
            if production:
                pat = (pat if "{n" in pat else pat + "_{n:03d}") + "_master"
            result.append(export.save_multi(folder, pat, out, dpi, formats, quality, o, progress, meta=meta,
                                            problems=problems))
        if o and o["results"][0]:
            ocr_res[k] = o["results"][0]
            ocr_pdf[k] = next(((x, 0) for x in result[-1] if x.lower().endswith(".pdf")), None)
        if production:
            if progress:
                progress(f"Creando la copia de producción de la página {k + 1}…", (k + 0.9) / max(1, n))
            try:
                result[-1] = list(result[-1]) + [save_production(result[-1], out, dpi,
                                                                 production.get("max_side", 3840), meta,
                                                                 by_type=bool(dest))]
            except Exception as e:  # noqa: BLE001  (el master ya está guardado: sólo se avisa)
                from ..proc import Cancelled
                if isinstance(e, Cancelled):
                    raise
                problems.append(f"Página {k + 1}: no se pudo crear la copia de producción ({str(e)[:80]})")
        del out
    if pdf_single:
        check_cancel()
        path = (export.named_file(folder, doc_name, [".pdf", ".md", ".txt"]) if doc_name
                else export.next_filename(folder, pattern, ".pdf"))
        if progress:
            progress("Generando PDF…", 0.5)
        if ocr and any(isinstance(c, export.HugePage) for c in compressed):
            export.save_pdf(path, compressed, quality, meta=doc_meta)
            problems.append("PDF guardado SIN OCR: contiene páginas demasiado grandes para reconocer texto "
                            "(para OCR use 600 ppp o menos).")
        elif ocr:
            deskew = not any(it[1].get("deskew") for it in items)
            try:
                export.save_pdf_ocr(path, compressed, quality, progress, deskew=deskew, meta=doc_meta,
                                    **dict(ocr, results=ocr_res))
                ocr_pdf = [(path, k) if ocr_res[k] else None for k in range(n)]
            except Exception as e:  # noqa: BLE001  (páginas sin texto, etc.): el PDF se guarda igualmente
                from ..proc import Cancelled
                if isinstance(e, Cancelled):
                    raise
                export.save_pdf(path, compressed, quality, meta=doc_meta)
                problems.append("PDF guardado sin capa de texto (OCR: " +
                                ("no se encontró texto" if "few characters" in str(e).lower() else str(e)[:80]) + ")")
        else:
            export.save_pdf(path, compressed, quality, meta=doc_meta)
        try:  # editorial, fecha, dimensiones… (y XMP) en las propiedades del PDF
            export.set_pdf_details(path, doc_meta)
        except Exception as e:  # noqa: BLE001  (el PDF ya está guardado: sólo se avisa)
            problems.append(f"No se pudieron completar los datos del PDF ({str(e)[:80]})")
        result = [[path] for _ in items]
    return {"paths": result, "problems": problems, "ocr": ocr_res, "ocr_pdf": ocr_pdf}


def detect_figures_job(imgs, progress=None):
    """Imágenes dentro de cada página (y el texto de su pie). Devuelve [(índice, [figuras])] sólo con las que
    tienen alguna."""
    from .. import figures
    out = []
    for k, img in enumerate(imgs):
        if progress:
            progress(f"Buscando imágenes en la página {k + 1} de {len(imgs)}…")
        figs = figures.detect(img)
        for f in figs:
            f["caption"] = figures.caption_text(img, f.get("caption_box"))
            h, w = img.shape[:2]
            x0, y0, x1, y1 = f["box"]
            f["thumb"] = np.ascontiguousarray(img[int(y0 * h):int(y1 * h), int(x0 * w):int(x1 * w)])
        if figs:
            out.append((k, figs))
    return out


def crop_figures_job(items, progress=None):
    """Sin volver a escanear: cada imagen recortada de su página. items: [{"page_img", "box", ...}]."""
    from .. import figures
    out = []
    for it in items:
        img = it["page_img"]
        h, w = img.shape[:2]
        x0, y0, x1, y1 = it["box"]
        m = max(4, int(0.01 * max(h, w)))
        X0, Y0 = int(x0 * w), int(y0 * h)
        c = np.ascontiguousarray(img[max(0, Y0 - m):min(h, int(y1 * h) + m), max(0, X0 - m):min(w, int(x1 * w) + m)])
        out.append((figures.tighten(c, min(m, X0, Y0)) if min(X0, Y0) >= 2 else c, it))
    return out


def ocr_page_job(raw, adj, color, dpi, ref, lang, progress=None):
    """Reconoce el texto de una página (a resolución completa, con sus ajustes) con el OCR combinado."""
    from .. import ocr_combo
    if progress:
        progress("Preparando la página para reconocer el texto…", 0.05)
    out = processing.process_any(raw, adj, color, dpi, color_ref=ref)
    return ocr_combo.recognize(out, dpi, lang, progress)


def open_job(paths, progress=None):
    out = []
    for p in paths:
        if progress:
            progress(f"Abriendo {os.path.basename(p)}…")
        out.append((p, imread(p), _read_dpi(p) or 300))
    return out


def expand_job(paths, progress=None):
    from .. import importer
    if progress:
        progress("Buscando escaneos en lo seleccionado…")
    return importer.units_for(paths)


def join_pdf_job(parts, path, quality, ocr, progress=None):
    """Escribe el PDF único con todas las imágenes importadas (ya comprimidas), con OCR si se pidió."""
    from ..proc import CANCEL, Cancelled
    CANCEL.clear()
    note = ""
    if progress:
        progress(f"Uniendo {len(parts)} imágenes en un solo PDF…")
    if ocr and not any(isinstance(p, export.HugePage) for p in parts):
        try:
            export.save_pdf_ocr(path, parts, quality, progress, **ocr)
        except Exception as e:  # noqa: BLE001  (fotos sin texto, etc.): el PDF se guarda igualmente
            if isinstance(e, Cancelled):
                raise
            export.save_pdf(path, parts, quality)
            note = " (sin capa de texto: " + ("no se encontró texto" if "few characters" in str(e).lower()
                                              else str(e)[:80]) + ")"
    else:
        export.save_pdf(path, parts, quality)
    return {"path": path, "n": len(parts), "note": note}


def import_job(units, mode, orient, crop=True, progress=None, join_q=None):
    """Lee cada página (imagen, TIFF/GIF de varias páginas, PDF), la recorta (todas las fotos que tenga) y la
    gira/endereza. El origen de cada recorte apunta al ARCHIVO (no a la imagen en memoria): así 100 páginas no
    retienen 100 escaneos completos, y «Editar recorte» vuelve a leer el archivo cuando se necesita."""
    from .. import importer
    from ..proc import CANCEL
    CANCEL.clear()
    out, failed = [], []
    n = len(units)
    for k, (path, idx, total) in enumerate(units):
        if CANCEL.is_set():
            return out, failed, units[k:]
        label = importer.unit_label(path, idx, total)
        if progress:
            progress(f"Importando {k + 1}/{n}: {label}…", k / max(1, n))
        try:
            img, dpi = importer.read_page(path, idx)
        except Exception as e:  # noqa: BLE001
            failed.append((label, str(e) or type(e).__name__))
            continue
        try:
            imgs, warn = finish_scan(img, mode if crop else "bed", "", None, orient and crop)
        except Exception as e:  # noqa: BLE001  (si el recorte falla se conserva la página tal cual)
            imgs, warn = Crops([img]), f"sin recorte ({e})"
            imgs.origins = [{"src": img, "quad": FULL_QUAD, "rot": 0, "skew": 0.0}]
        for o in imgs.origins or []:
            if o.get("src") is img:
                o.pop("src")
                o["file"], o["page"] = path, idx
        parts = None
        if join_q:  # PDF único: cada imagen comprimida ya (no se retienen los arrays)
            try:
                parts = [export.page_bytes(im, dpi, join_q) for im in imgs]
            except Exception as e:  # noqa: BLE001
                failed.append((label + " (PDF único)", str(e)[:80]))
        out.append((path, idx, total, label, imgs, dpi, warn, parts))
        del img
    return out, failed, []


def hot_open_job(paths, mode="bed", orient=False, progress=None):
    """Abre los archivos que se puedan (los ilegibles, aún incompletos, se devuelven para reintentar) y les
    aplica el recorte del modo de área (fotos, varias fotos, libro) + giro/enderezado: así un escaneo de
    cama completa hecho en UNA pasada (p. ej. con VueScan) se recorta sobre el propio archivo."""
    ok, failed = [], []
    for p in paths:
        try:
            if progress:
                progress(f"Importando {os.path.basename(p)}…")
            img = imread(p)
            dpi = _read_dpi(p) or 300
        except Exception:  # noqa: BLE001
            failed.append(p)
            continue
        if mode in ("auto", "multi", "book") or orient:
            imgs, _ = finish_scan(img, mode if mode in ("auto", "multi", "book") else "bed", "", progress, orient)
        else:
            imgs = [img]
        ok += [(p, im, dpi) for im in imgs]
    return ok, failed


def _available_ram():
    """Memoria física disponible en bytes (Windows), o 0 si no se puede saber."""
    try:
        import ctypes

        class MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        m = MS()
        m.dwLength = ctypes.sizeof(MS)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return int(m.ullAvailPhys)
    except Exception:  # noqa: BLE001
        return 0


def _file_unlocked(path):
    """True si ningún programa mantiene el archivo abierto para escritura (Windows)."""
    try:
        with open(path, "r+b"):
            return True
    except OSError:
        return False


def ocr_info_job(progress=None):
    return export.ocr_engines(), export.ocr_languages(), export.ocr_description()


def secondary(text):
    lbl = QLabel(text)
    lbl.setObjectName("Secondary")
    lbl.setWordWrap(True)
    return lbl


# ------------------------------------------------------------ ventana ---------
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME}")
        self.resize(1500, 920)
        # las pruebas automáticas usan otra configuración (SCANSTUDIO_SETTINGS) para no tocar la del usuario
        self.settings = QSettings("ScanStudio", os.environ.get("SCANSTUDIO_SETTINGS", "ScanStudioV39"))
        from ..proc import log
        log(f"ScanStudio {__version__} iniciado ({'instalado' if getattr(sys, 'frozen', False) else 'desarrollo'}): "
            f"{sys.executable}")
        self.tasks = TaskManager(self)
        self.backends = []
        self.preview_img = None
        self.preview_quads = []
        self.current = None  # Page o None (vista previa)
        self._gen = 0
        self._busy_flag = False
        self.color_ref = None
        self.color_ref_label = ""
        self.t = theme.tokens("auto")

        self.view = ImageView()
        self.banner = SuggestionBanner()
        central = QWidget()
        cl = QVBoxLayout(central)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        self.series_bar = SuggestionBanner()
        self.series_bar.accepted.connect(self._scan)
        self.series_bar.dismissed.connect(self._series_finish)
        self.series_bar.disable_requested.connect(self._series_stop)
        self.series_bar.off_btn.setText("Pausar")
        cl.addWidget(self.series_bar)
        cl.addWidget(self.banner)
        cl.addWidget(self.view, 1)
        # menú principal (elegir función) y espacio de trabajo, en la misma zona central
        from .home import HomePanel
        self.home = HomePanel()
        self.home.chosen.connect(self._home_choice)
        self.home.workspace.connect(self._show_workspace)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.home)
        self.stack.addWidget(central)
        self.stack.setCurrentIndex(1)
        self.setCentralWidget(self.stack)
        self._suggest_ctx = None      # ("preview", quads) | ("page", Page)
        self._preview_dismissed = False
        self._preview_all_quads = []
        self.banner.accepted.connect(self._suggest_accept)
        self.banner.dismissed.connect(self._suggest_dismiss)
        self.banner.disable_requested.connect(lambda: self.suggest_chk.setChecked(False))
        self._hot_init()
        self._undo_init()
        self.setAcceptDrops(True)
        self.series = None  # páginas del escaneo en serie en curso (o None)
        self.series_kind = "series"  # «book» (libro) o «series» (documento página a página)
        self.series_started = None
        self.live_timer = QTimer(self)
        self.live_timer.setInterval(350)
        self.live_timer.timeout.connect(self._live_tick)
        # temporales: caducan a las 24 h de ORDENADOR ENCENDIDO (ver tempclean); al abrir y cada 10 min
        self.temp_timer = QTimer(self)
        self.temp_timer.setInterval(10 * 60 * 1000)
        self.temp_timer.timeout.connect(self._temp_tick)
        self.temp_timer.start()
        QTimer.singleShot(3000, self._temp_tick)
        self._preview_busy = False
        self._preview_pending = None
        self._build_left()
        self._build_right()
        self._build_batch()
        self._build_toolbar()
        self._build_status()
        self._load_settings()
        self._apply_default_config()
        QTimer.singleShot(600, self._series_offer_startup)
        self._apply_theme()
        self._refresh_devices()
        self.view.selection_changed.connect(self._update_info)
        self.view.quads_edited.connect(self._quads_edited)
        self.adjust.changed.connect(self._adjust_changed)
        self.adjust.reset_btn.clicked.connect(self._reset_adjust)
        self._apply_preset(self.preset_cb.currentIndex())
        self._update_lock_ui()
        self.tasks.run(ocr_info_job, on_done=self._ocr_info)
        show_home = self.settings.value("inicio/mostrar", True, type=bool)
        self.home.show_chk.setChecked(show_home)
        self.home.show_chk.toggled.connect(lambda on: self.settings.setValue("inicio/mostrar", bool(on)))
        if show_home and not os.environ.get("SCANSTUDIO_NO_HOME"):
            self._show_home()

    # ---------------------------------------------------------------- tema
    def _apply_theme(self):
        mode = self.appearance_cb.currentData() or "auto"
        self.t = theme.apply(QApplication.instance(), mode)
        self.view.set_canvas(self.t["canvas"], self.t["secondary"])
        self._refresh_icons()
        if hasattr(self, "home"):
            self.home.apply_theme(self.t)

    def _refresh_icons(self):
        c = self.t["text"]
        for a, name in self._icon_actions:
            a.setIcon(theme.icon(name, "#FFFFFF" if a is self.a_scan else c))
        self.lock_icon.setPixmap(theme.icon("lock", self.t["accent"], 16).pixmap(16, 16))
        self.banner.icon.setPixmap(theme.icon("crop", self.t["accent"], 20).pixmap(20, 20))
        self.refresh_btn.setIcon(theme.icon("rotr", self.t["text"], 16))

    # ---------------------------------------------------------------- UI
    def _card(self, title):
        g = QGroupBox(title)
        f = QFormLayout(g)
        f.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        f.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        f.setHorizontalSpacing(10)
        f.setVerticalSpacing(8)
        return g, f

    def _build_left(self):
        tabs = QTabWidget()
        tabs.setDocumentMode(False)

        # --- Escaneo
        w = QWidget()
        w.setObjectName("Sidebar")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 4, 12, 12)
        lay.setSpacing(4)

        # botón FIJO para continuar un escaneo detenido (también tras cerrar y abrir la app)
        self.resume_btn = QPushButton("Reanudar escaneo interrumpido")
        self.resume_btn.setObjectName("primary")
        self.resume_btn.setMinimumHeight(34)
        self.resume_btn.setEnabled(False)
        self.resume_btn.clicked.connect(self._resume_scan)
        self.discard_btn = QPushButton("Descartar")
        self.discard_btn.setToolTip("Descartar el escaneo pendiente (ya no se podrá continuar)")
        self.discard_btn.setEnabled(False)
        self.discard_btn.setMinimumHeight(34)
        self.discard_btn.clicked.connect(lambda: self._discard_resume(ask=True))
        row = QHBoxLayout()
        row.addWidget(self.resume_btn, 1)
        row.addWidget(self.discard_btn)
        lay.addLayout(row)
        self.resume_info_lbl = secondary("No hay ningún escaneo pendiente de reanudar.")
        self.resume_info_lbl.setWordWrap(True)
        lay.addWidget(self.resume_info_lbl)

        g, f = self._card("Escáner")
        dev_row = QHBoxLayout()
        self.device_cb = QComboBox()
        self.device_cb.setMinimumWidth(170)
        refresh = QPushButton()
        self.refresh_btn = refresh
        refresh.setToolTip("Buscar escáneres de nuevo")
        refresh.setFixedWidth(34)
        refresh.clicked.connect(self._refresh_devices)
        dev_row.addWidget(self.device_cb, 1)
        dev_row.addWidget(refresh)
        f.addRow(dev_row)
        self.device_info = secondary("")
        f.addRow(self.device_info)
        lay.addWidget(g)

        g, f = self._card("Original")
        self.preset_cb = QComboBox()
        for p in v39.PRESETS:
            self.preset_cb.addItem(p.name)
        self._fill_own_presets()
        self.preset_desc = secondary("")
        from PySide6.QtWidgets import QMenu, QToolButton
        self.preset_btn = QToolButton()
        self.preset_btn.setText("…")
        self.preset_btn.setToolTip("Perfiles propios: guardar la configuración actual como perfil, actualizarlo o "
                                   "eliminarlo")
        self.preset_btn.setPopupMode(QToolButton.InstantPopup)
        self._preset_menu = QMenu(self)
        self._preset_menu.aboutToShow.connect(self._fill_preset_menu)
        self.preset_btn.setMenu(self._preset_menu)
        prow = QHBoxLayout()
        prow.setSpacing(4)
        prow.addWidget(self.preset_cb, 1)
        prow.addWidget(self.preset_btn)
        f.addRow("Perfil", prow)
        f.addRow(self.preset_desc)
        self.area_cb = QComboBox()
        for k, n in AREA_MODES:
            self.area_cb.addItem(n, k)
        self.paper_cb = QComboBox()
        self.paper_cb.addItems(list(v39.PAPER_SIZES.keys()))
        f.addRow("Área", self.area_cb)
        f.addRow("Papel", self.paper_cb)
        self.suggest_chk = QCheckBox("Detectar imágenes y proponer recorte")
        self.suggest_chk.setToolTip("Tras la vista previa o un escaneo, cuenta cuántas imágenes hay sobre la cama "
                                    "y propone recortarlas y enderezarlas por separado.")
        f.addRow(self.suggest_chk)
        self.suggest_chk.toggled.connect(self._suggest_toggled)
        self.orient_chk = QCheckBox("Girar automáticamente para verlo derecho")
        self.orient_chk.setToolTip("En la vista previa y tras escanear: gira 90/180/270° para que el original se "
                                   "vea derecho, según las caras (fotos de personas) o el texto (Tesseract), y "
                                   "corrige la inclinación fina del texto.")
        f.addRow(self.orient_chk)
        self.double_chk = QCheckBox("Quitar polvo y rayas con doble pasada (girando la foto 180°)")
        self.double_chk.setToolTip(
            "Escanea dos veces, la segunda con la foto girada 180°. El polvo y las rayas proyectan sombra distinta "
            "según el lado del que llega la luz (y el polvo del cristal no gira con la foto), así que aparecen en una "
            "sola pasada: SÓLO esos píxeles se sustituyen por los reales de la otra pasada; el resto de la imagen no "
            "se toca. Es la alternativa física al Digital ICE (el V39 II no tiene lámpara infrarroja/UV). Tarda el "
            "doble.")
        f.addRow(self.double_chk)
        self.zones_chk = QCheckBox("Varias imágenes: escanear sólo cada zona (más rápido)")
        self.zones_chk.setToolTip("Desactivado (predeterminado): con varias imágenes se escanea la página general, se "
                                  "recorta cada imagen y el original completo se guarda en la carpeta «Originales».\n"
                                  "Activado: se escanea sólo la zona de cada imagen (más rápido, sin original).")
        f.addRow(self.zones_chk)
        self.book_series_chk = QCheckBox("Libros: escanear en serie (hasta pulsar «Terminar libro»)")
        self.book_series_chk.setChecked(True)
        self.book_series_chk.setToolTip(
            "Cada página doble escaneada se añade al mismo libro hasta pulsar «Terminar libro y crear PDF».\n"
            "Si no se termina (pausa, cierre de la app, corte de luz), la serie queda guardada y se puede "
            "continuar después.")
        f.addRow(self.book_series_chk)
        lay.addWidget(g)

        g, f = self._card("Calidad")
        self.dpi_cb = QComboBox()
        for d in v39.RESOLUTIONS:
            self.dpi_cb.addItem(v39.dpi_label(d), d)
        self.color_cb = QComboBox()
        for k, n in v39.COLOR_MODES.items():
            self.color_cb.addItem(n, k)
        self.depth_cb = QComboBox()
        self.depth_cb.addItem("8 bits por canal", 8)
        self.depth_cb.addItem("16 bits por canal (48 bits)", 16)
        f.addRow("Resolución", self.dpi_cb)
        f.addRow("Modo", self.color_cb)
        f.addRow("Profundidad", self.depth_cb)
        self.size_info = secondary("")
        self.size_info.setTextFormat(Qt.RichText)
        f.addRow(self.size_info)
        lay.addWidget(g)

        # Consistencia de color
        g = QGroupBox("Color consistente")
        v = QVBoxLayout(g)
        v.setSpacing(6)
        row = QHBoxLayout()
        self.lock_icon = QLabel()
        self.lock_chk = QCheckBox("Mantener colores idénticos entre escaneos")
        row.addWidget(self.lock_icon)
        row.addWidget(self.lock_chk, 1)
        v.addLayout(row)
        v.addWidget(secondary("Las correcciones automáticas (niveles, balance de blancos, restauración) se "
                              "calculan una sola vez sobre una referencia y se aplican exactamente igual a "
                              "todos los escaneos. El escáner trabaja siempre con brillo y contraste fijos y "
                              "los archivos llevan perfil sRGB incrustado."))
        self.lock_state = QLabel()
        self.lock_state.setObjectName("Badge")
        self.lock_state.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
        v.addWidget(self.lock_state)
        brow = QHBoxLayout()
        self.lock_set_btn = QPushButton("Usar página actual")
        self.lock_clear_btn = QPushButton("Borrar referencia")
        brow.addWidget(self.lock_set_btn)
        brow.addWidget(self.lock_clear_btn)
        v.addLayout(brow)
        lay.addWidget(g)
        self.lock_chk.toggled.connect(self._lock_toggled)
        self.lock_set_btn.clicked.connect(self._lock_from_current)
        self.lock_clear_btn.clicked.connect(self._lock_clear)

        tips = secondary("💡 " + "\n\n💡 ".join(v39.TIPS[:2]))
        lay.addWidget(tips)
        lay.addStretch(1)
        tabs.addTab(_scroll(w), "Escaneo")

        # --- Salida
        w = QWidget()
        w.setObjectName("Sidebar")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 4, 12, 12)
        lay.setSpacing(4)
        g, f = self._card("Archivos")
        frow = QHBoxLayout()
        self.folder_edit = QLineEdit()
        browse = QPushButton("Elegir…")
        browse.clicked.connect(self._choose_folder)
        frow.addWidget(self.folder_edit, 1)
        frow.addWidget(browse)
        f.addRow("Carpeta", frow)
        self.pattern_edit = QLineEdit("Escaneo_{fecha}_{n:03d}")
        self.pattern_edit.setToolTip("Variables: {fecha} {hora} {n:03d}")
        f.addRow("Nombre", self.pattern_edit)
        fbox = QWidget()
        fl = QVBoxLayout(fbox)
        fl.setContentsMargins(0, 0, 0, 0)
        fl.setSpacing(4)
        self.format_checks = {}
        for k, n in export.FORMAT_NAMES.items():
            cb = QCheckBox(n)
            if k == "jxl":
                cb.setToolTip("JPEG XL: muy ligero y admite 16 bits; con calidad 100 no pierde nada.")
            self.format_checks[k] = cb
            fl.addWidget(cb)
        fl.addWidget(secondary("Cada página se guarda en todos los formatos marcados, con el mismo nombre."))
        f.addRow("Formatos", fbox)
        self.quality_sp = QSpinBox()
        self.quality_sp.setRange(50, 100)
        self.quality_sp.setValue(92)
        f.addRow("Calidad JPEG", self.quality_sp)
        self.autosave_chk = QCheckBox("Guardar automáticamente cada escaneo")
        f.addRow(self.autosave_chk)
        lay.addWidget(g)

        g, f = self._card("Master y producción")
        self.prod_chk = QCheckBox("Crear también una copia de producción (PNG)")
        f.addRow(self.prod_chk)
        self.prod_cb = QComboBox()
        for px, label in PRODUCTION_SIZES:
            self.prod_cb.addItem(label, px)
        self.prod_sp = QSpinBox()
        self.prod_sp.setRange(256, 20000)
        self.prod_sp.setSingleStep(100)
        self.prod_sp.setSuffix(" px")
        self.prod_sp.setValue(3840)
        f.addRow("Tamaño máximo", self.prod_cb)
        f.addRow("Lado mayor", self.prod_sp)
        f.addRow(secondary("Los archivos de los formatos marcados son los «master» (nombre_master, a resolución "
                           "completa, con la palabra clave «master»). Además se guarda nombre_produccion.png en "
                           "8 bits, con el lado mayor reducido a ese tamaño (nunca se agranda), listo para usar."))
        self.prod_cb.currentIndexChanged.connect(self._prod_size_changed)
        self.prod_sp.valueChanged.connect(self._prod_value_changed)
        self.prod_chk.toggled.connect(lambda _on: self._prod_size_changed())
        lay.addWidget(g)

        g, f = self._card("Reconocimiento de texto (OCR)")
        self.ocr_chk = QCheckBox("PDF con texto buscable y seleccionable")
        f.addRow(self.ocr_chk)
        self.ocr_engine_cb = QComboBox()
        self.ocr_lang_cb = QComboBox()
        self.ocr_txt_chk = QCheckBox("Guardar también el texto (.txt)")
        f.addRow("Motor", self.ocr_engine_cb)
        f.addRow("Idioma", self.ocr_lang_cb)
        f.addRow(self.ocr_txt_chk)
        self.ocr_md_chk = QCheckBox("Al unir en un PDF: todo el texto en Markdown (.md)")
        self.ocr_md_chk.setChecked(True)
        self.ocr_md_chk.setToolTip("Junto al PDF final de varias páginas (serie, libro, «Exportar PDF», unir al "
                                   "importar) se guarda un .md con todo el texto reconocido, marcando dónde\n"
                                   "inicia y termina cada página (con lo revisado a mano en «Texto (OCR)»).")
        f.addRow(self.ocr_md_chk)
        self.ocr_info = secondary("Buscando motores OCR instalados…")
        f.addRow(self.ocr_info)
        lay.addWidget(g)

        g, f = self._card("Importación automática (48 bits)")
        self.hot_chk = QCheckBox("Importar automáticamente los archivos nuevos")
        hrow = QHBoxLayout()
        self.hot_edit = QLineEdit()
        hbrowse = QPushButton("Elegir…")
        hbrowse.clicked.connect(self._hot_choose)
        hrow.addWidget(self.hot_edit, 1)
        hrow.addWidget(hbrowse)
        f.addRow(self.hot_chk)
        f.addRow("Carpeta", hrow)
        f.addRow(secondary("Guarde aquí los TIFF de VueScan o de Epson Scan 2 (también de 48 bits). Cada archivo "
                           "nuevo se agrega al lote y se recorta, gira y endereza según el «Área» elegida "
                           "(fotografía, varias fotos, libro).\n\nVueScan usa su propio controlador y escanea la "
                           "cama completa a 4800 ppp en UNA pasada (el de Epson exige 2 franjas a partir de "
                           "~159 mm de ancho): escanee con VueScan y deje que ScanStudio recorte sobre ese archivo."))
        self.hot_state = QLabel()
        self.hot_state.setObjectName("Badge")
        self.hot_state.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
        f.addRow(self.hot_state)
        lay.addWidget(g)
        self.hot_chk.toggled.connect(self._hot_toggled)

        g, f = self._card("Apariencia")
        self.appearance_cb = QComboBox()
        for k, n in APPEARANCE:
            self.appearance_cb.addItem(n, k)
        f.addRow("Tema", self.appearance_cb)
        lay.addWidget(g)
        lay.addStretch(1)
        tabs.addTab(_scroll(w), "Salida")

        dock = QDockWidget("Configuración", self)
        dock.setObjectName("dock_left")
        dock.setWidget(tabs)
        dock.setTitleBarWidget(QWidget())
        dock.setFeatures(QDockWidget.NoDockWidgetFeatures)
        tabs.setObjectName("Sidebar")
        tabs.setMinimumWidth(350)
        self.addDockWidget(Qt.LeftDockWidgetArea, dock)
        self.left_dock = dock

        self.preset_cb.currentIndexChanged.connect(self._apply_preset)
        for cb in (self.area_cb, self.paper_cb, self.dpi_cb, self.color_cb, self.depth_cb):
            cb.currentIndexChanged.connect(self._update_info)
        self.area_cb.currentIndexChanged.connect(self._area_changed)
        self.paper_cb.currentIndexChanged.connect(self._area_changed)
        self.color_cb.currentIndexChanged.connect(self._color_changed)
        self.device_cb.currentIndexChanged.connect(self._device_changed)
        self.appearance_cb.currentIndexChanged.connect(self._apply_theme)
        self.ocr_chk.toggled.connect(self._ocr_toggled)

    def _build_right(self):
        self.adjust = AdjustPanel()
        self.adjust.setObjectName("Inspector")
        self.meta_panel = MetaPanel()
        lay = self.adjust.layout()
        lay.insertWidget(lay.count() - 1, self.meta_panel)  # antes del espacio elástico final
        self._meta_tpl = {}
        self.meta_panel.changed.connect(self._meta_changed)
        self.meta_panel.apply_all_btn.clicked.connect(self._meta_apply_all)
        holder = QWidget()
        holder.setObjectName("Inspector")
        v = QVBoxLayout(holder)
        v.setContentsMargins(10, 10, 10, 0)
        title = QLabel("Ajustes")
        title.setObjectName("Title")
        v.addWidget(title)
        self.adjust_target = secondary("Vista previa")
        v.addWidget(self.adjust_target)
        v.addWidget(_scroll(self.adjust), 1)
        dock = QDockWidget("Ajustes de imagen", self)
        dock.setObjectName("dock_right")
        dock.setWidget(holder)
        dock.setTitleBarWidget(QWidget())
        dock.setFeatures(QDockWidget.NoDockWidgetFeatures)
        holder.setMinimumWidth(330)
        self.addDockWidget(Qt.RightDockWidgetArea, dock)
        self.right_dock = dock

    def _build_batch(self):
        w = QWidget()
        w.setObjectName("Filmstrip")
        lay = QHBoxLayout(w)
        lay.setContentsMargins(12, 6, 12, 6)
        col0 = QVBoxLayout()
        hdr = QLabel("Lote")
        hdr.setObjectName("Headline")
        col0.addWidget(hdr)
        self.batch_count = secondary("Sin páginas")
        col0.addWidget(self.batch_count)
        self.ocr_btn = QToolButton()
        self.ocr_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.ocr_btn.setAutoRaise(True)
        self.ocr_btn.setCursor(Qt.PointingHandCursor)
        self.ocr_btn.clicked.connect(lambda: self._ocr_view())
        self.ocr_btn.hide()
        col0.addWidget(self.ocr_btn)
        col0.addStretch(1)
        lay.addLayout(col0)
        self.batch = QListWidget()
        self.batch.setViewMode(QListWidget.IconMode)
        self.batch.setFlow(QListWidget.LeftToRight)
        self.batch.setWrapping(False)
        self.batch.setIconSize(QSize(104, 104))
        self.batch.setMinimumHeight(60)
        self.batch.installEventFilter(self)  # miniaturas proporcionales a la altura del panel
        self.batch_vp = self.batch.viewport()
        self.batch_vp.installEventFilter(self)  # clic en el distintivo «T»: ver/editar el texto reconocido
        self.batch.setSpacing(4)
        self.batch.setMovement(QListWidget.Snap)
        self.batch.setDragDropMode(QAbstractItemView.InternalMove)
        self.batch.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.batch.currentItemChanged.connect(self._page_selected)
        self.batch.model().rowsInserted.connect(self._update_count)
        self.batch.model().rowsRemoved.connect(self._update_count)
        lay.addWidget(self.batch, 1)
        from PySide6.QtWidgets import QGridLayout, QSizePolicy
        col = QGridLayout()  # 2 filas: caben aunque el panel sea bajo (antes 4 filas se encimaban)
        col.setHorizontalSpacing(6)
        col.setVerticalSpacing(6)
        b_prev = QPushButton("Vista previa")
        b_prev.clicked.connect(self._show_preview)
        b_all = QPushButton("Aplicar a todas")
        b_all.setToolTip("Aplicar los ajustes de la página actual a todas las páginas")
        b_all.clicked.connect(self._apply_to_all)
        b_del = QPushButton("Eliminar")
        b_del.clicked.connect(self._delete_pages)
        order = QHBoxLayout()
        b_up = QPushButton("◀")
        b_up.setToolTip("Mover las páginas seleccionadas antes")
        b_up.clicked.connect(lambda: self._move_selected(-1))
        b_dn = QPushButton("▶")
        b_dn.setToolTip("Mover las páginas seleccionadas después")
        b_dn.clicked.connect(lambda: self._move_selected(1))
        b_rev = QPushButton("Invertir")
        b_rev.setToolTip("Invertir el orden de todas las páginas")
        b_rev.clicked.connect(self._reverse_order)
        for b in (b_up, b_dn):
            b.setFixedWidth(34)
            order.addWidget(b)
        order.addWidget(b_rev, 1)
        order.setSpacing(6)
        col.addLayout(order, 0, 0)
        col.addWidget(b_prev, 0, 1)
        col.addWidget(b_all, 1, 0)
        col.addWidget(b_del, 1, 1)
        for b in (b_up, b_dn, b_rev, b_prev, b_all, b_del):
            b.setSizePolicy(b.sizePolicy().horizontalPolicy(), QSizePolicy.Fixed)
        self.queue_btn = QPushButton("Siguiente lote")
        self.queue_btn.setObjectName("primary")
        self.queue_btn.clicked.connect(self._next_import_batch)
        self.queue_clear_btn = QPushButton("Vaciar cola")
        self.queue_clear_btn.clicked.connect(self._clear_import_queue)
        col.addWidget(self.queue_btn, 0, 2)
        col.addWidget(self.queue_clear_btn, 1, 2)
        for b in (self.queue_btn, self.queue_clear_btn):
            b.setSizePolicy(b.sizePolicy().horizontalPolicy(), QSizePolicy.Fixed)
            b.hide()
        col.setRowStretch(2, 1)
        lay.addLayout(col)
        # el mínimo lo marca el contenido (2 filas de botones), así el panel no puede encimarlos
        w.setMinimumHeight(max(80, col.sizeHint().height() + lay.contentsMargins().top()
                               + lay.contentsMargins().bottom()))
        dock = QDockWidget("Lote", self)
        dock.setObjectName("dock_batch")
        self.batch_dock = dock
        dock.setWidget(w)
        dock.setTitleBarWidget(QWidget())
        dock.setFeatures(QDockWidget.NoDockWidgetFeatures)
        self.addDockWidget(Qt.BottomDockWidgetArea, dock)

    def _build_toolbar(self):
        tb = QToolBar("Principal")
        tb.setObjectName("toolbar")
        tb.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        tb.setIconSize(QSize(18, 18))
        tb.setMovable(False)
        self.addToolBar(tb)
        self._icon_actions = []

        def act(text, key, slot, icon=None, tip=""):
            a = QAction(text, self)
            if key:
                a.setShortcut(QKeySequence(key))
            a.setToolTip(f"{tip or text}  ({key})" if key else (tip or text))
            a.triggered.connect(slot)
            tb.addAction(a)
            self.addAction(a)  # los atajos funcionan también desde el menú principal
            if icon:
                self._icon_actions.append((a, icon))
            return a

        self.a_home = act("Inicio", "Alt+Home", self._show_home, "fit",
                          "Menú principal: elegir qué hacer (escanear, libro, convertir, editar…)")
        act("Biblioteca", "Ctrl+B", lambda: self._open_library("library"), "pdf",
            "Todos los libros escaneados: datos, PDF, transcripción e imágenes extraídas")
        act("Galería", "Ctrl+G", lambda: self._open_library("gallery"), "open",
            "Todas las imágenes: carpetas, búsqueda (también por código), personas, lugares, versiones")
        tb.addSeparator()
        self.a_preview = act("Vista previa", "F5", self._preview, "preview")
        self.a_scan = act("Escanear", "F6", self._scan, "scan")
        tb.widgetForAction(self.a_scan).setObjectName("primary")
        self.a_stitch = act("Por partes", "F7", self._stitch_wizard, "stitch",
                            "Escanear una fotografía grande en varias tomas y unirlas")
        self.a_series = act("En serie", "F8", lambda: self._series_start(
            "book" if self.area_cb.currentData() == "book" else "series"), "series",
            "Escanear varias páginas seguidas y crear un PDF de varias páginas (o continuar la serie pendiente)")
        self.a_resume = act("Reanudar", "F9", self._resume_scan, "scan",
                            "Continuar un escaneo que se detuvo, justo donde quedó (no mueva el original)")
        self.a_resume.setEnabled(False)
        tb.addSeparator()
        self._tb = tb
        self.a_import = act("Importar", "Ctrl+I", self._import_folder, "open",
                            "Importar una CARPETA de escaneos ya hechos (con subcarpetas; imágenes de cualquier "
                            "formato o PDF) con recorte y enderezado automáticos, por lotes de 100. "
                            "La flecha ofrece elegir archivos sueltos y el registro de documentos ya procesados.")
        self._build_import_menu(tb)
        act("Abrir", "Ctrl+O", self._open_images, "open", "Abrir imágenes o PDF tal cual (sin recortar)")
        act("", "Ctrl+L", lambda: self._rotate(-90), "rotl", "Girar a la izquierda")
        act("", "Ctrl+R", lambda: self._rotate(90), "rotr", "Girar a la derecha")
        self.a_editcrop = act("Editar recorte", "Ctrl+E", self._edit_crop, "crop",
                              "Volver a ajustar a mano el recuadro de recorte (y el giro) de la página, "
                              "desde el escaneo original, sin perder calidad")
        self.a_splitbook = act("Dividir páginas", "Ctrl+D", self._split_book, "crop",
                               "Separar una página doble (libro abierto) en dos, moviendo a mano la línea del "
                               "lomo. Sirve para escaneos y para archivos importados; en páginas ya separadas "
                               "permite mover la división.")
        self.a_figures = act("Extraer imágenes", "Ctrl+Shift+E", self._extract_figures_current, "crop",
                             "Busca fotografías, grabados e ilustraciones en la página seleccionada y guarda cada "
                             "una por separado (master + producción). Tras escanear un libro se buscan solas y, "
                             "si el libro sigue en la cama, se vuelve a escanear sólo su zona con más calidad.")
        tb.addSeparator()
        self.a_undo = act("", "Ctrl+Z", self._undo_action, "undo", "Deshacer")
        self.a_redo = act("", "Ctrl+Y", self._redo_action, "redo", "Rehacer")
        self.a_compare = act("Antes/después", "", lambda: None, "compare",
                             "Mostrar el original sin ajustes (o mantenga pulsada la barra espaciadora)")
        self.a_compare.setCheckable(True)
        self.a_compare.toggled.connect(self._compare)
        self._update_undo_actions()
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        tb.addWidget(spacer)
        act("", "Ctrl+0", self.view.fit, "fit", "Ajustar a la ventana")
        act("", "Ctrl+1", self._zoom_100, "zoom", "Tamaño real (100 %)")
        tb.addSeparator()
        act("Guardar", "Ctrl+S", self._save_selected, "save", "Guardar las páginas seleccionadas")
        act("Guardar todas", "Ctrl+Shift+S", self._save_all, "saveall")
        act("PDF", "Ctrl+P", self._export_pdf, "pdf", "Exportar todo el lote a un PDF")
        act("Convertir", "Ctrl+Shift+C", self._convert_files, "saveall",
            "Suite de conversión: cambiar de formato (JPEG, PNG, TIFF, WebP, JPEG 2000, PDF…), tamaño, color o "
            "resolución de muchos archivos a la vez; unir en un PDF (con OCR), TIFF multipágina o separar PDF "
            "en imágenes")
        act("Comprimir", "Ctrl+Shift+K", self._compress_files, "compress",
            "Comprimir imágenes y PDF a un peso máximo (p. ej. 2 MB para un trámite) con la mejor calidad posible")
        self.a_config = act("Configuración", "", lambda: None, None,
                            "Guardar configuraciones y elegir cuál se carga al abrir ScanStudio")
        self._build_config_menu(tb)
        act("", "", self._about, "info", "Acerca de")

    def _build_status(self):
        self.status_lbl = QLabel("Listo")
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 0)
        self.progress.hide()
        self.cancel_btn = QPushButton("Cancelar")
        self.cancel_btn.setToolTip("Detiene el escaneo TWAIN, el OCR o el guardado en curso")
        self.cancel_btn.clicked.connect(self._cancel)
        self.cancel_btn.hide()
        self.statusBar().setSizeGripEnabled(False)
        self.statusBar().addWidget(self.status_lbl, 1)
        self.bg_lbl = QLabel()
        self.bg_lbl.setToolTip("Guardados en segundo plano: puede seguir escaneando mientras se guardan")
        self.bg_lbl.hide()
        self.bg_cancel_btn = QPushButton("✕")
        self.bg_cancel_btn.setToolTip("Cancelar los guardados en segundo plano (el escaneo sigue)")
        self.bg_cancel_btn.setFixedWidth(28)
        self.bg_cancel_btn.clicked.connect(self._cancel_saves)
        self.bg_cancel_btn.hide()
        self.statusBar().addPermanentWidget(self.bg_lbl)
        self.statusBar().addPermanentWidget(self.bg_cancel_btn)
        self.statusBar().addPermanentWidget(self.progress)
        self.statusBar().addPermanentWidget(self.cancel_btn)

    def _temp_tick(self):
        import threading
        self._sweep_temps()

        def work():
            try:
                from .. import tempclean
                tempclean.tick()
            except Exception as e:  # noqa: BLE001  (nunca debe molestar al usuario)
                from ..proc import log
                log(f"Temporales: no se pudo revisar la caducidad: {e!r}")
        threading.Thread(target=work, daemon=True).start()

    def _live_tick(self):
        """Muestra el escaneo TWAIN mientras avanza (franjas que ya llegaron) y el % exacto."""
        from ..scanner import live_preview
        res = live_preview(self.backend())
        if res is None:
            return
        img, pct, label = res
        self.progress.setRange(0, 100)
        self.progress.setValue(int(pct))
        self.view.set_image(img, bed_mode=False, keep_view=self._live_seen, rotation=self._preview_rot)
        self._live_seen = True
        self._status(f"{label + ' · ' if label else ''}Escaneando… {int(pct)} %  (se muestra mientras avanza)")

    def _cancel(self):
        from ..proc import CANCEL
        CANCEL.set()
        self._status("Cancelando… (un escaneo WIA en curso no se puede interrumpir; termina y se descarta)")

    def eventFilter(self, obj, ev):
        from PySide6.QtCore import QEvent
        if obj is getattr(self, "batch", None) and ev.type() == QEvent.Resize:
            side = int(max(40, min(320, ev.size().height() - 52)))
            if side != self.batch.iconSize().height():
                self.batch.setIconSize(QSize(side, side))
        elif obj is getattr(self, "batch_vp", None) and ev.type() == QEvent.MouseButtonRelease \
                and ev.button() == Qt.LeftButton:
            page = self._ocr_badge_hit(ev.position().toPoint())
            if page is not None:
                QTimer.singleShot(0, lambda: self._ocr_view(page))
                return True
        return super().eventFilter(obj, ev)

    def _ocr_badge_hit(self, pos):
        """La página cuyo distintivo «T» (texto reconocido) está bajo el clic, o None."""
        it = self.batch.itemAt(pos)
        page = it.data(Qt.UserRole) if it is not None else None
        if page is None or not getattr(page, "ocr", None):
            return None
        r = self.batch.visualItemRect(it)
        side = self.batch.iconSize().width()
        h, w = page.small.shape[:2]
        sc = side / max(h, w)
        pw, ph = w * sc, h * sc
        right = r.center().x() + pw / 2
        top = r.top() + 2 + (side - ph) / 2
        zone = max(14.0, 0.34 * min(pw, ph))
        return page if right - zone <= pos.x() <= right + 4 and top - 4 <= pos.y() <= top + zone else None

    # ---------------------------------------------------------------- antes / después
    def _compare(self, on):
        if on:
            src = self.current.small if self.current is not None else self.preview_img
            if src is not None:
                self.view.set_image(src, bed_mode=self.current is None, keep_view=True,
                                    rotation=self._preview_rot if self.current is None else 0)
                self._refresh_overlays()
                self._status("Mostrando el ORIGINAL sin ajustes")
        else:
            self._adjust_changed()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Space and not e.isAutoRepeat() and not self.a_compare.isChecked():
            self.a_compare.setChecked(True)
            self._space_compare = True
            return
        super().keyPressEvent(e)

    def keyReleaseEvent(self, e):
        if e.key() == Qt.Key_Space and not e.isAutoRepeat() and getattr(self, "_space_compare", False):
            self._space_compare = False
            self.a_compare.setChecked(False)
            return
        super().keyReleaseEvent(e)

    # ---------------------------------------------------------------- arrastrar y soltar
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        """Soltar archivos o carpetas = importarlos con recorte y enderezado automáticos (por lotes)."""
        from .. import importer
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.toLocalFile()]
        paths = [p for p in paths if os.path.isdir(p) or importer.is_supported(p)]
        if not paths:
            self._status("No hay imágenes ni PDF compatibles en lo que soltó.")
            return
        e.acceptProposedAction()
        self._start_import(paths)

    # ---------------------------------------------------------------- ajustes persistentes
    def _load_settings(self):
        s = self.settings
        default_dir = os.path.join(os.path.expanduser("~"), "Pictures", "ScanStudio")
        folder = s.value("folder", default_dir)
        if _is_test_leftover(folder):  # carpeta temporal que dejaron versiones anteriores de las pruebas
            folder = default_dir
        self.folder_edit.setText(folder)
        self.pattern_edit.setText(s.value("pattern", "Escaneo_{fecha}_{n:03d}"))
        self.quality_sp.setValue(int(s.value("quality", 92)))
        hot = s.value("hot_folder", os.path.join(default_dir, "Entrada 48 bits"))
        if _is_test_leftover(hot):
            hot = os.path.join(default_dir, "Entrada 48 bits")
        self.hot_edit.setText(hot)
        self.hot_state.setText("Desactivada")
        self.hot_chk.setChecked(s.value("hot_enabled", "false") in (True, "true"))
        self.zones_chk.setChecked(s.value("zones_only", "false") in (True, "true"))
        for k in str(s.value("formats", "") or "").split(","):
            if k in self.format_checks:
                self.format_checks[k].setChecked(True)
        self.autosave_chk.setChecked(s.value("autosave", "true") in (True, "true"))
        self.ocr_chk.setChecked(s.value("ocr", "true") in (True, "true"))
        self.ocr_txt_chk.setChecked(s.value("ocr_txt", "false") in (True, "true"))
        self.ocr_md_chk.setChecked(s.value("ocr_md", "true") in (True, "true"))
        self.appearance_cb.blockSignals(True)
        self.appearance_cb.setCurrentIndex(max(0, self.appearance_cb.findData(s.value("appearance", "auto"))))
        self.appearance_cb.blockSignals(False)
        own = s.value("preset_propio", "", str) or ""
        i = self.preset_cb.findData(OWN + own) if own else -1
        self.preset_cb.setCurrentIndex(i if i >= 0 else int(s.value("preset", 4)))
        self.prod_chk.setChecked(s.value("produccion", "false") in (True, "true"))
        self.prod_sp.setValue(int(s.value("produccion_px", 3840)))
        self._prod_value_changed(self.prod_sp.value())
        try:
            ref = json.loads(s.value("color_ref", "") or "null")
            if isinstance(ref, dict):
                self.color_ref = ref.get("params")
                self.color_ref_label = ref.get("label", "")
        except (ValueError, TypeError):
            pass
        self.suggest_chk.blockSignals(True)
        self.suggest_chk.setChecked(s.value("suggest_crop", "true") in (True, "true"))
        self.suggest_chk.blockSignals(False)
        self.double_chk.setChecked(s.value("double_pass", "false") in (True, "true"))
        self.orient_chk.setChecked(s.value("auto_orient", "true") in (True, "true"))
        self.book_series_chk.setChecked(s.value("libro_en_serie", "true") in (True, "true"))
        try:
            tpl = json.loads(s.value("meta_template", "") or "{}")
            self._meta_tpl = tpl if isinstance(tpl, dict) else {}
            if self._meta_tpl.get("title") == "Boda de los abuelos":  # plantilla de prueba que quedó guardada
                self._meta_tpl = {}
        except (ValueError, TypeError):
            self._meta_tpl = {}
        self.lock_chk.blockSignals(True)
        self.lock_chk.setChecked(s.value("color_lock", "false") in (True, "true"))
        self.lock_chk.blockSignals(False)
        geo = s.value("geometry")
        if geo:
            self.restoreGeometry(geo)
        st = s.value("dock_state")
        if st:
            self.restoreState(st)  # tamaño de los paneles (Lote, Ajustes, Configuración)
            # un estado guardado desde el menú principal no deja los paneles ocultos en el espacio de trabajo
            for d in (self.left_dock, self.right_dock, self.batch_dock):
                d.show()
            self._tb.show()
        else:
            self.resizeDocks([self.batch_dock], [190], Qt.Vertical)

    def _save_settings(self):
        s = self.settings
        s.setValue("folder", self.folder_edit.text())
        s.setValue("pattern", self.pattern_edit.text())
        s.setValue("quality", self.quality_sp.value())
        s.setValue("formats", ",".join(self._formats()))
        s.setValue("hot_folder", self.hot_edit.text())
        s.setValue("hot_enabled", self.hot_chk.isChecked())
        s.setValue("zones_only", self.zones_chk.isChecked())
        s.setValue("autosave", self.autosave_chk.isChecked())
        s.setValue("ocr", self.ocr_chk.isChecked())
        s.setValue("ocr_txt", self.ocr_txt_chk.isChecked())
        s.setValue("ocr_md", self.ocr_md_chk.isChecked())
        if self.ocr_engine_cb.count():
            s.setValue("ocr_motor", self.ocr_engine_cb.currentData() or "")
        s.setValue("ocr_lang", self.ocr_lang_cb.currentData() or "")
        s.setValue("appearance", self.appearance_cb.currentData())
        own = self._own_name()
        s.setValue("preset", self.preset_cb.currentIndex() if not own else self._own_presets()[own]["base"])
        s.setValue("preset_propio", own or "")
        s.setValue("produccion", self.prod_chk.isChecked())
        s.setValue("produccion_px", self.prod_sp.value())
        s.setValue("color_lock", self.lock_chk.isChecked())
        s.setValue("suggest_crop", self.suggest_chk.isChecked())
        s.setValue("double_pass", self.double_chk.isChecked())
        s.setValue("auto_orient", self.orient_chk.isChecked())
        s.setValue("libro_en_serie", self.book_series_chk.isChecked())
        s.setValue("meta_template", json.dumps(self._meta_tpl, ensure_ascii=False))
        s.setValue("color_ref", json.dumps({"params": self.color_ref, "label": self.color_ref_label})
                   if self.color_ref is not None else "")
        s.setValue("geometry", self.saveGeometry())
        if not self._in_home():  # en el menú principal los paneles están ocultos: se conserva el último estado
            s.setValue("dock_state", self.saveState())

    def closeEvent(self, e):
        if self.saves_pending:
            n = self.saves_pending
            if QMessageBox.question(self, APP_NAME, f"Hay {n} guardado(s) en curso en segundo plano. ¿Esperar a que "
                                    "terminen antes de salir? (Si no, lo que falte no se guardará.)") \
                    == QMessageBox.Yes:
                self._status("Terminando los guardados antes de salir…")
                QApplication.setOverrideCursor(Qt.BusyCursor)
                try:
                    while self.saves_pending:
                        QApplication.processEvents()
                        import time as _t
                        _t.sleep(0.05)
                finally:
                    QApplication.restoreOverrideCursor()
        if self.tasks.busy and self._busy_flag:
            if QMessageBox.question(self, APP_NAME, "Hay una tarea en curso. ¿Salir de todas formas?") \
                    != QMessageBox.Yes:
                e.ignore()
                return
        if self.series is not None or self._series_paused_pages():
            self.tasks.wait_all(30000)  # imágenes de la serie que aún se están escribiendo
            self._series_sync(wait=True)
        kept = {id(p) for p in self._series_paused_pages()} | {id(p) for p in (self.series or [])}
        unsaved = [p for p in self._pages() if not p.saved_path and id(p) not in kept]
        if unsaved and QMessageBox.question(
                self, APP_NAME, f"Hay {len(unsaved)} página(s) sin guardar. ¿Salir y descartarlas?") \
                != QMessageBox.Yes:
            e.ignore()
            return
        self._save_settings()
        try:  # último recuento de horas encendido de los temporales
            from .. import tempclean
            # temporales de lo ya guardado: se borran al salir (main.py) o, si siguen en uso, al volver a abrir
            for p in self._pages():
                self._note_saved_temps(p)
            tempclean.mark_for_deletion(sorted(self._to_release))
            tempclean.tick()
        except Exception:  # noqa: BLE001
            pass
        from ..proc import stop_children
        stop_children()  # nunca dejar un escaneo huérfano bloqueando el escáner
        from ..proc import CANCEL
        CANCEL.set()                 # mata el proceso TWAIN/OCR en curso en vez de esperarlo
        self.tasks.wait_all(5000)    # espera total acotada
        super().closeEvent(e)

    # ---------------------------------------------------------------- metadatos
    def _meta_template(self):
        return dict(self._meta_tpl)

    def _meta_changed(self):
        meta = self.meta_panel.get()
        if self.current is not None:
            self._push_undo("Datos de archivo")
            self.current.meta = meta
            self._status(f"Datos de archivo de «{self.current.name}» actualizados.")
        else:
            self._meta_tpl = meta
            self._status("Plantilla de datos de archivo: se aplicará a los próximos escaneos.")

    def _meta_apply_all(self):
        meta = self.meta_panel.get()
        pages = self._pages()
        if not pages:
            self._meta_tpl = meta
            return
        self._push_undo("Datos de archivo a todas")
        for p in pages:
            p.meta.update(meta)
        self._status(f"Datos de archivo copiados a {len(pages)} página(s).")

    # ---------------------------------------------------------------- deshacer / rehacer
    def _undo_init(self):
        self._undo, self._redo = [], []
        self._restoring = False

    def _snapshot(self, label):
        cur = self.current
        return {"label": label,
                "pages": [(p, dict(p.adj), dict(p.meta), p.color_ref) for p in self._pages()],
                "current": cur}

    def _push_undo(self, label):
        if self._restoring:
            return
        self._undo.append(self._snapshot(label))
        del self._undo[:-60]
        self._redo.clear()
        self._update_undo_actions()

    def _restore(self, snap):
        self._restoring = True
        try:
            self.batch.blockSignals(True)
            self.batch.clear()
            for p, adj, meta, ref in snap["pages"]:
                p.adj, p.meta, p.color_ref = dict(adj), dict(meta), ref
                it = QListWidgetItem(p.name)
                it.setData(Qt.UserRole, p)
                self.batch.addItem(it)
                self._update_thumb(p, it)
            self.batch.blockSignals(False)
            cur = snap["current"]
            if cur is not None and self._item_for(cur) is not None:
                self.current = None
                self._select_page(cur)
            elif self.batch.count():
                self.batch.setCurrentRow(0)
            else:
                self._show_preview()
            self._update_count()
        finally:
            self._restoring = False
        self._update_undo_actions()

    def _undo_action(self):
        if not self._undo:
            return
        snap = self._undo.pop()
        self._redo.append(self._snapshot(snap["label"]))
        self._restore(snap)
        self._status(f"Deshecho: {snap['label']}")

    def _redo_action(self):
        if not self._redo:
            return
        snap = self._redo.pop()
        self._undo.append(self._snapshot(snap["label"]))
        self._restore(snap)
        self._status(f"Rehecho: {snap['label']}")

    def _update_undo_actions(self):
        if hasattr(self, "a_undo"):
            self.a_undo.setEnabled(bool(self._undo))
            self.a_redo.setEnabled(bool(self._redo))
            self.a_undo.setToolTip("Deshacer" + (f": {self._undo[-1]['label']}" if self._undo else "") + "  (Ctrl+Z)")
            self.a_redo.setToolTip("Rehacer" + (f": {self._redo[-1]['label']}" if self._redo else "") + "  (Ctrl+Y)")

    # ---------------------------------------------------------------- carpeta vigilada (48 bits)
    HOT_EXTS = (".tif", ".tiff", ".png", ".jpg", ".jpeg")

    def _hot_init(self):
        self.hot_watcher = QFileSystemWatcher(self)
        self.hot_watcher.directoryChanged.connect(lambda *_: self._hot_scan())
        self.hot_timer = QTimer(self)
        self.hot_timer.setInterval(1000)
        self.hot_timer.timeout.connect(self._hot_poll)
        self._hot_seen = set()
        self._hot_pending = {}   # ruta -> [tamaño, segundos estable]
        self._hot_count = 0

    def _hot_folder(self):
        return os.path.normpath(self.hot_edit.text().strip()) if self.hot_edit.text().strip() else ""

    def _hot_choose(self):
        d = self._pick_dir("Carpeta de importación automática", self.hot_edit.text())
        if d:
            was = self.hot_chk.isChecked()
            self.hot_chk.setChecked(False)
            self.hot_edit.setText(d)
            self.hot_chk.setChecked(was)

    def _hot_files(self, folder):
        try:
            return {os.path.join(folder, n) for n in os.listdir(folder)
                    if n.lower().endswith(self.HOT_EXTS) and not n.startswith(("~", "."))}
        except OSError:
            return set()

    def _hot_toggled(self, on):
        for p in self.hot_watcher.directories():
            self.hot_watcher.removePath(p)
        self.hot_timer.stop()
        self._hot_pending.clear()
        if not on:
            self.hot_state.setText("Desactivada")
            return
        folder = self._hot_folder()
        out = os.path.normpath(self.folder_edit.text().strip()) if self.folder_edit.text().strip() else ""
        if not folder:
            self.hot_chk.setChecked(False)
            QMessageBox.information(self, APP_NAME, "Elija primero la carpeta que se vigilará.")
            return
        if out and os.path.normcase(folder) == os.path.normcase(out):
            self.hot_chk.setChecked(False)
            QMessageBox.warning(self, APP_NAME, "La carpeta vigilada no puede ser la misma que la carpeta de salida "
                                                "(la app volvería a importar lo que guarda).")
            return
        os.makedirs(folder, exist_ok=True)
        self._hot_seen = self._hot_files(folder)  # sólo archivos NUEVOS a partir de ahora
        self.hot_watcher.addPath(folder)
        self.hot_timer.start()
        self.hot_state.setText(f"Vigilando · {self._hot_count} importado(s)")

    def _hot_scan(self):
        folder = self._hot_folder()
        if not folder or not self.hot_chk.isChecked():
            return
        for p in self._hot_files(folder) - self._hot_seen:
            self._hot_pending.setdefault(p, [-1, 0])

    def _hot_poll(self):
        self._hot_scan()  # respaldo por si el sistema no avisó
        ready = []
        for p, st in list(self._hot_pending.items()):
            try:
                size = os.path.getsize(p)
            except OSError:
                self._hot_pending.pop(p, None)
                continue
            st[1] = st[1] + 1 if size == st[0] and size > 0 else 0
            st[0] = size
            if st[1] >= 2 and _file_unlocked(p):  # tamaño estable 2 s y nadie lo está escribiendo
                ready.append(p)
        if not ready:
            return
        for p in ready:
            self._hot_pending.pop(p, None)
            self._hot_seen.add(p)
        self.hot_state.setText(f"Importando {len(ready)} archivo(s)…")
        self.tasks.run(hot_open_job, ready, self.area_cb.currentData(), self.orient_chk.isChecked(),
                       on_done=self._hot_imported,
                       on_error=lambda m: self._status("No se pudo importar: " + m))

    _hot_retries = {}

    def _hot_imported(self, res):
        items, failed = res
        for p in failed:  # probablemente aún se está escribiendo: reintentar más tarde
            n = self._hot_retries.get(p, 0) + 1
            self._hot_retries[p] = n
            if n <= 30:
                self._hot_seen.discard(p)
                self._hot_pending[p] = [-1, 0]
            else:
                self._status(f"No se pudo leer {os.path.basename(p)} (¿archivo dañado?); se omite.")
        pages = []
        for path, img, dpi in items:
            color = "color" if img.ndim == 3 else "gray"
            pages += self._new_pages([img], dpi, color, v39.default_adjustments(),
                                     name=os.path.splitext(os.path.basename(path))[0], source=path)
        self._hot_count += len(pages)
        bits = {(16 if p.raw.dtype == np.uint16 else 8) * (3 if p.raw.ndim == 3 else 1) for p in pages}
        self.hot_state.setText(f"Vigilando · {self._hot_count} importado(s)")
        self._status(f"Importado(s) automáticamente: {', '.join(p.name for p in pages)} "
                     f"({'/'.join(str(b) for b in sorted(bits))} bits)")
        if pages:
            self._select_page(pages[-1])
        if self.autosave_chk.isChecked():
            self._save_pages(pages, silent=True)

    # ---------------------------------------------------------------- OCR
    def _ocr_info(self, res):
        engines, langs, desc = res
        self.ocr_engine_cb.clear()
        for k, n in engines:
            self.ocr_engine_cb.addItem(n, k)
        self.ocr_lang_cb.clear()
        names = {"spa+eng": "Español + inglés (predeterminado)", "spa": "Español", "eng": "Inglés",
                 "spa_old+spa": "Español antiguo + moderno (impresos antiguos)", "spa_old": "Español antiguo",
                 "fra": "Francés", "deu": "Alemán", "spa+fra": "Español + francés", "spa+deu": "Español + alemán",
                 "spa+eng+fra+deu": "Español + inglés + francés + alemán"}
        for l in langs:
            self.ocr_lang_cb.addItem(names.get(l, l), l)
        s = self.settings
        self.ocr_engine_cb.setCurrentIndex(max(0, self.ocr_engine_cb.findData(s.value("ocr_motor", "combinado"))))
        # (el español es siempre el predeterminado: «spa+eng» va primero en la lista)
        self.ocr_lang_cb.setCurrentIndex(max(0, self.ocr_lang_cb.findData(s.value("ocr_lang", ""))))
        ok = bool(engines)
        self.ocr_info.setText(("Detectado en este equipo: " + desc) if ok else
                              "No se encontró Tesseract ni OCRmyPDF. Instale Tesseract OCR para habilitar el OCR.")
        if not ok:
            self.ocr_chk.setChecked(False)
        self.ocr_chk.setEnabled(ok)
        self._ocr_toggled()

    def _ocr_toggled(self, *_):
        on = self.ocr_chk.isChecked() and self.ocr_chk.isEnabled()
        for w in (self.ocr_engine_cb, self.ocr_lang_cb, self.ocr_txt_chk, self.ocr_md_chk):
            w.setEnabled(on)

    def _ocr_opts(self, pages=None):
        if not (self.ocr_chk.isChecked() and self.ocr_chk.isEnabled() and self.ocr_engine_cb.count()):
            return None
        o = {"engine": self.ocr_engine_cb.currentData(), "lang": self.ocr_lang_cb.currentData() or "",
             "sidecar": self.ocr_txt_chk.isChecked(), "markdown": self.ocr_md_chk.isChecked()}
        if pages and o["engine"] == "combinado":
            o["results"] = [self._ocr_valid(p) for p in pages]  # (lo ya reconocido o revisado no se repite)
        return o

    # ---------------------------------------------------------------- texto reconocido (OCR) de cada página
    @staticmethod
    def _ocr_sig(p):
        import json
        return (id(p.raw), tuple(p.raw.shape), json.dumps(p.adj, sort_keys=True, default=str), p.color,
                id(p.color_ref))

    def _ocr_valid(self, p):
        """El texto de la página si sigue valiendo: lo revisado a mano siempre; lo automático, si la imagen no
        cambió desde que se reconoció."""
        r = getattr(p, "ocr", None)
        if r and (r.get("edited") or getattr(p, "ocr_sig", None) == self._ocr_sig(p)):
            return r
        return None

    def _set_ocr(self, p, res, pdf=None):
        p.ocr = res
        p.ocr_sig = self._ocr_sig(p)
        if pdf is not None:
            p.ocr_pdf = pdf
        self._update_thumb(p)
        self._update_count()

    def _ocr_view(self, page=None):
        from .ocr_dialog import OcrDialog
        pages = self._pages()
        if not pages:
            QMessageBox.information(self, APP_NAME, "El lote está vacío.")
            return
        page = page or self.current or next((p for p in pages if getattr(p, "ocr", None)), pages[0])
        dlg = OcrDialog(self, pages, pages.index(page) if page in pages else 0)
        dlg.exec()
        self._update_count()

    # ---------------------------------------------------------------- color consistente
    def _active_ref(self):
        return self.color_ref if self.lock_chk.isChecked() else None

    def _compute_ref(self, page):
        ref = {}
        processing.process(page.small, page.adj, page.color, page.small_dpi, geometric=False, ref_out=ref)
        return ref

    def _set_reference(self, page):
        self.color_ref = self._compute_ref(page)
        self.color_ref_label = f"{page.name} · {_dt.datetime.now():%d/%m %H:%M}"
        page.color_ref = self.color_ref
        self._update_lock_ui()
        self._save_settings()

    def _lock_toggled(self, on):
        if on and self.color_ref is None and self.current is not None:
            self._set_reference(self.current)
        self._update_lock_ui()
        self._adjust_changed()

    def _lock_from_current(self):
        if self.current is None:
            QMessageBox.information(self, APP_NAME, "Seleccione en el lote la página cuyo color quiere usar como "
                                                    "referencia.")
            return
        self._set_reference(self.current)
        if not self.lock_chk.isChecked():
            self.lock_chk.setChecked(True)
        self._status(f"Referencia de color fijada con «{self.current.name}».")

    def _lock_clear(self):
        self.color_ref = None
        self.color_ref_label = ""
        self._update_lock_ui()
        self._save_settings()

    def _update_lock_ui(self):
        on = self.lock_chk.isChecked()
        if not on:
            self.lock_state.setText("Desactivado: cada escaneo se corrige por separado")
        elif self.color_ref is None:
            self.lock_state.setText("Se fijará con el próximo escaneo")
        elif not self.color_ref:
            self.lock_state.setText(f"Fijado ({self.color_ref_label}) · sin correcciones automáticas")
        else:
            self.lock_state.setText(f"Fijado con {self.color_ref_label}")
        self.lock_clear_btn.setEnabled(self.color_ref is not None)

    # ---------------------------------------------------------------- dispositivos
    def _refresh_devices(self):
        self.device_cb.blockSignals(True)
        self.device_cb.clear()
        try:
            self.backends = discover()
        except Exception as e:  # noqa: BLE001
            from ..scanner import SimulatedScanner
            self.backends = [SimulatedScanner()]
            self._status(f"No se pudo consultar WIA: {e}")
        for b in self.backends:
            self.device_cb.addItem(b.name)
        self.device_cb.blockSignals(False)
        self._device_changed()

    def backend(self):
        i = self.device_cb.currentIndex()
        return self.backends[i] if 0 <= i < len(self.backends) else None

    def _device_changed(self, *_):
        b = self.backend()
        if b is None:
            self.device_info.setText("No hay escáneres.")
        elif b.is_simulator:
            self.device_info.setText("Modo de prueba sin hardware (máx. 300 ppp). Para el escaneo por partes "
                                     "simula una fotografía de 36 × 25 cm.")
        else:
            self.device_info.setText("Perfil V39 II · sensor CIS 4800 ppp · cama 216 × 297 mm · tapa desmontable"
                                     if "V39" in b.name.upper() else "Escáner WIA genérico (perfil V39 II).")
        if b is not None and hasattr(b, "capabilities"):
            self.tasks.run(lambda progress=None, b=b: b.capabilities(),
                           on_done=lambda c, b=b: self._caps_done(b, c),
                           on_error=lambda m: self._status("No se pudieron leer las capacidades del escáner: " + m))

    def _caps_done(self, b, caps):
        if b is not self.backend():
            return
        self.caps = caps
        i = self.device_cb.currentIndex()
        if i >= 0 and self.device_cb.itemText(i) != b.name:  # p. ej. «… (Epson directo)» tras la comprobación
            self.device_cb.setItemText(i, b.name)
        via = "TWAIN" if b.__class__.__name__ == "TwainScanner" else "WIA"
        optical = caps.get("optical_dpi", v39.OPTICAL_DPI)
        model = self.dpi_cb.model()
        for i in range(self.dpi_cb.count()):
            d = self.dpi_cb.itemData(i)
            ok = caps["min_dpi"] <= d <= caps["max_dpi"]
            model.item(i).setEnabled(ok)
            self.dpi_cb.setItemText(i, v39.dpi_label(d, optical) if ok else f"{d} ppp · no disponible por {via}")
        self.depth_cb.model().item(1).setEnabled(caps["depth16"])
        self.depth_cb.setItemText(1, "16 bits por canal (48 bits)" if caps["depth16"] else
                                  "16 bits · el controlador Epson no lo entrega")
        if not b.is_simulator:
            extra = ((f"\nEpson directo: cama completa en UNA pasada hasta {optical} ppp (8 bits); 16 bits e "
                      f"interpolado (hasta {caps['max_dpi']}) por TWAIN." if caps.get("direct") else
                      f"\nTWAIN (Epson Scan 2): {optical} ppp ópticos, hasta {caps['max_dpi']} interpolados.")
                     if via == "TWAIN" else
                     f"\nWIA: hasta {caps['max_dpi']} ppp; más rápido para documentos y vistas previas.")
            self.device_info.setText(self.device_info.text().split("\n")[0] + extra)
        if not getattr(self, "_default_cfg_done", False):
            # la detección del escáner rehace la lista de resoluciones: la configuración predeterminada se
            # aplica (otra vez) ahora, sobre la lista definitiva (una sola vez, al abrir)
            self._default_cfg_done = True
            self._apply_default_config()
        self._clamp_quality()
        self._update_info()
        self._update_resume_action()  # un escaneo pendiente guardado en disco (de una sesión anterior)

    caps = None

    def _clamp_quality(self):
        if not self.caps:
            return
        d = self.dpi_cb.currentData() or 300
        if d > self.caps["max_dpi"]:
            best = max(x for x in v39.RESOLUTIONS if x <= self.caps["max_dpi"])
            self.dpi_cb.setCurrentIndex(self.dpi_cb.findData(best))
            self._status(f"Resolución ajustada a {best} ppp (máximo de este modo). Para más resolución elija "
                         "el modo «alta resolución (TWAIN)».")
        if self.depth_cb.currentData() == 16 and not self.caps["depth16"]:
            self.depth_cb.setCurrentIndex(0)

    # ---------------------------------------------------------------- presets / info
    def _apply_preset(self, idx):
        if idx < 0:
            return
        own = self._own_name(idx)
        if idx >= len(v39.PRESETS) and not own:
            return  # (separador)
        if own:
            data = self._own_presets().get(own)
            if not data:
                return
            self._apply_factory(v39.PRESETS[data["base"]])
            self._config_apply(data["config"])
            self.preset_desc.setText(f"Perfil propio, basado en «{v39.PRESETS[data['base']].name}». "
                                     "Para cambiarlo: ajuste lo que quiera y use «…» → Actualizar.")
            return
        self._apply_factory(v39.PRESETS[idx])

    def _apply_factory(self, p):
        self.preset_desc.setText(p.description)
        self.dpi_cb.setCurrentIndex(max(0, self.dpi_cb.findData(p.dpi)))
        self.color_cb.setCurrentIndex(max(0, self.color_cb.findData(p.color)))
        self.depth_cb.setCurrentIndex(1 if p.depth == 16 else 0)
        self.area_cb.setCurrentIndex(max(0, self.area_cb.findData(p.area)))
        self.paper_cb.setCurrentText(p.paper)
        if not self._formats():  # el perfil sólo propone formato si no hay ninguno elegido
            self.format_checks[p.fmt].setChecked(True)
        self._clamp_quality()
        if self.current is None:
            self.adjust.set(p.adj())
        self._area_changed()
        self._update_info()
        if self.current is None:
            self._adjust_changed()

    def _color_changed(self):
        eight = self.color_cb.currentData() in ("bw", "color_fast")
        self.depth_cb.setEnabled(not eight)
        if eight:
            self.depth_cb.setCurrentIndex(0)

    def _area_changed(self, *_):
        mode = self.area_cb.currentData()
        self.paper_cb.setEnabled(mode == "paper")
        if self.current is None and self.preview_img is not None:
            if mode == "paper":
                w, h = v39.PAPER_SIZES[self.paper_cb.currentText()]
                bw, bh = self._bed_mm()
                self.view.set_selection((0, 0, min(1, w / bw), min(1, h / bh)))
            self._detect_preview_photos()
        self._update_info()

    def _bed_mm(self):
        b = self.backend()
        return b.bed_mm if b else (v39.BED_W_MM, v39.BED_H_MM)

    _last_sel = None

    def _area_mm(self):
        """Área a escanear en mm (x, y, w, h) o None para la cama completa."""
        mode = self.area_cb.currentData()
        bw, bh = self._bed_mm()
        sel = self.view.selection() if self.current is None else getattr(self, "_last_sel", None)
        if mode in ("bed", "paper") and sel and sel[2] * sel[3] > 0.0005:
            # zona marcada en la vista previa: sólo se escanea esa parte (más rápido)
            x, y, w, h = sel
            return (x * bw, y * bh, w * bw, h * bh)
        if mode == "paper":
            w, h = v39.PAPER_SIZES[self.paper_cb.currentText()]
            return (0.0, 0.0, min(w, bw), min(h, bh))
        if mode == "selection":
            sel = self.view.selection() if self.current is None else self._last_sel
            if sel:
                x, y, w, h = sel
                return (x * bw, y * bh, w * bw, h * bh)
            return None
        if mode in ("auto", "multi", "book") and self.preview_quads:
            pts = np.vstack(self.preview_quads)
            x0, y0 = pts.min(0)
            x1, y1 = pts.max(0)
            m = 4.0  # mm de margen
            x0, y0 = max(0, x0 * bw - m), max(0, y0 * bh - m)
            x1, y1 = min(bw, x1 * bw + m), min(bh, y1 * bh + m)
            return (x0, y0, x1 - x0, y1 - y0)
        return None

    def _update_info(self, *_):
        if self.current is None:
            self._last_sel = self.view.selection()
        area = self._area_mm()
        bw, bh = self._bed_mm()
        w, h = (area[2], area[3]) if area else (bw, bh)
        dpi = self.dpi_cb.currentData() or 300
        nbytes = v39.estimate_bytes(w, h, dpi, self.color_cb.currentData(), self.depth_cb.currentData())
        nx, ny, eta, _ = self._scan_plan(w, h, dpi, self.color_cb.currentData(), self.depth_cb.currentData())
        txt = (f"{w:.0f} × {h:.0f} mm → {v39.mm_to_px(w, dpi)} × {v39.mm_to_px(h, dpi)} px · "
               f"{v39.human_size(nbytes)} · ≈ {v39.human_time(eta)}")
        if nx * ny > 1:
            txt += (f"<br><span style='color:{self.t['orange']}'>Área mayor que el máximo del controlador Epson "
                    f"a {dpi} ppp: se escaneará en {nx * ny} bloques ({nx} × {ny}).</span>")
        if dpi > v39.OPTICAL_DPI:
            txt += (f"<br><span style='color:{self.t['orange']}'>Resolución interpolada: el escáner lee a "
                    f"{v39.OPTICAL_DPI} ppp y el resto se calcula; no añade detalle real.</span>")
        if dpi >= 1200 and h > w * 1.15 and h <= 216:
            saved = eta - v39.estimate_seconds(w, dpi, self.color_cb.currentData())
            txt += (f"<br><span style='color:{self.t['accent']}'>Más rápido: gire el original para que su lado "
                    f"largo quede a lo ancho de la cama (ahorra ≈ {v39.human_time(saved)}).</span>")
        if nbytes > 1.5e9:
            txt += f"<br><span style='color:{self.t['red']}'>Muy grande: reduzca el área o la resolución.</span>"
        elif dpi > 1200 and w * h > 150 * 100:
            txt += (f"<br><span style='color:{self.t['orange']}'>A más de 1200 ppp conviene seleccionar un área "
                    "pequeña.</span>")
        self.size_info.setText(txt)

    # ---------------------------------------------------------------- estado
    def _status(self, msg):
        self.status_lbl.setText(msg)

    def _set_busy(self, on, msg=""):
        if not on:  # la tarea cancelada ya terminó: la orden de cancelar no debe afectar a la siguiente
            from ..proc import CANCEL
            CANCEL.clear()
        self._busy_flag = on
        self.progress.setVisible(on)
        self.cancel_btn.setVisible(on)
        if on:
            self._live_seen = False
            self.live_timer.start()
        else:
            self.live_timer.stop()
        self.progress.setRange(0, 0)
        for a in (self.a_preview, self.a_scan, self.a_stitch):
            a.setEnabled(not on)
        self._update_resume_action()
        if msg:
            self._status(msg)
        if on:
            QApplication.setOverrideCursor(Qt.BusyCursor)
        else:
            QApplication.restoreOverrideCursor()

    def _progress(self, msg, frac=-1.0):
        self._status(msg)
        if frac >= 0:
            self.progress.setRange(0, 100)
            self.progress.setValue(int(frac * 100))

    def _error(self, msg):
        from ..proc import log
        log("Error mostrado al usuario: " + str(msg))
        self._set_busy(False)
        self._status("Error: " + msg)
        QMessageBox.warning(self, APP_NAME, msg)

    def _update_count(self, *_):
        n = self.batch.count()
        self.batch_count.setText("Sin páginas" if n == 0 else f"{n} página{'s' if n != 1 else ''}")
        q = len(self._import_queue or [])
        if q:
            self.batch_count.setText(self.batch_count.text() + f"\n{q} en cola")
        self._update_ocr_btn()

    def _update_ocr_btn(self):
        if not hasattr(self, "ocr_btn"):
            return
        from .. import ocr_combo
        pages = self._pages()
        done = [p for p in pages if getattr(p, "ocr", None)]
        if not done:
            self.ocr_btn.hide()
            return
        doubt = sum(ocr_combo.stats(p.ocr)["doubt"] for p in done if not p.ocr.get("edited"))
        pm = QPixmap(40, 40)
        pm.fill(Qt.transparent)
        flag = next((p.ocr for p in done if ocr_combo.stats(p.ocr)["doubt"] and not p.ocr.get("edited")),
                    {"lines": [], "edited": True})
        self.ocr_btn.setIcon(QIcon(self._ocr_badge(pm, flag, full=True)))
        self.ocr_btn.setText(f"Texto (OCR): {len(done)}/{len(pages)}")
        self.ocr_btn.setToolTip("Se reconoció el texto de " + (f"{len(done)} de {len(pages)} páginas" if len(done) <
                                len(pages) else "todas las páginas") + ".\nClic: ver y editar el texto" +
                                (f" ({doubt} palabras dudosas por revisar)." if doubt else "."))
        self.ocr_btn.show()

    # ---------------------------------------------------------------- vista previa
    def _preview(self):
        b = self.backend()
        if b is None or self._busy_flag:
            return
        req = ScanRequest(dpi=v39.PREVIEW_DPI, color="color", depth=8, preview=True)
        self._set_busy(True, "Vista previa…")
        auto = self.orient_chk.isChecked()

        def preview_job(progress=None):
            from ..proc import CANCEL
            CANCEL.clear()
            img = b.scan(req, progress)
            rot, why = 0, ""
            if auto:
                if progress:
                    progress("Orientando la vista previa…")
                try:
                    rot, why = processing.auto_orientation(img, v39.PREVIEW_DPI)
                except Exception:  # noqa: BLE001
                    rot, why = 0, ""
            return img, rot, why
        self.tasks.run(preview_job, on_done=self._preview_done, on_error=self._error, on_progress=self._progress)

    _preview_rot = 0

    def _preview_hint(self):
        """Giro detectado en la vista previa (se usa si la página escaneada sola no da pistas)."""
        return self._preview_rot if self.preview_img is not None else 0

    def _preview_done(self, res):
        img, rot, why = res if isinstance(res, tuple) else (res, 0, "")
        self._preview_rot = rot
        self._set_busy(False, "Vista previa lista" + (f" (girada {rot}° para verla derecha: {why})" if rot else "")
                       + ". Ajuste el recuadro (o arrastre para marcar una zona): sólo se escanea lo que está "
                         "dentro, y tarda menos.")
        self.preview_img = img
        self._preview_time = _dt.datetime.now()
        self._preview_dismissed = False
        self._manual_quads = False  # vista previa nueva: recuadros detectados de nuevo
        self._preview_all_quads = processing.find_photos(img)
        self._show_preview()
        self._area_changed()
        if getattr(self, "_scan_after_preview", False):
            self._scan_after_preview = False
            self.banner.hide()
            QTimer.singleShot(0, self._scan)

    def _show_preview(self):
        self._crop_edit = None
        if self._split_edit:
            self._split_edit = None
            self.view.set_split(None)
        self.current = None
        self.adjust_target.setText("Vista previa · los ajustes se aplicarán al próximo escaneo")
        self.meta_panel.set(self._meta_tpl)
        self.batch.blockSignals(True)
        self.batch.setCurrentItem(None)
        self.batch.clearSelection()
        self.batch.blockSignals(False)
        if self.preview_img is None:
            self.view.set_image(None)
            return
        self.view.set_image(self.preview_img, bed_mode=True, rotation=self._preview_rot)
        self._detect_preview_photos()
        self._adjust_changed()

    def _detect_preview_photos(self):
        self.preview_quads = []
        mode = self.area_cb.currentData()
        if self.preview_img is not None and mode in ("auto", "multi", "book"):
            # con varias imágenes se recortan TODAS (también en «Detectar fotografía»)
            quads = list(self._preview_all_quads)
            if mode == "book" and not getattr(self, "_manual_quads", False):
                # libro: un solo recuadro con el contorno del libro abierto (las páginas se separan al escanear)
                from ..restore import book_outline
                q = book_outline(self.preview_img)
                quads = [q] if q is not None else []  # el libro llena la cama: se escanea entera
                self._preview_all_quads = list(quads)
            self.preview_quads = quads
            self._status(f"{len(quads)} imagen(es) detectada(s) en la vista previa: se recortarán al escanear.")
        if self.current is None:
            self._suggest_for_preview()
            self._refresh_overlays()

    # ---------------------------------------------------------------- propuesta de recorte
    @staticmethod
    def _meaningful(quads):
        """Hay algo que proponer: varias imágenes, o una que no ocupa casi todo el escaneo."""
        if not quads:
            return False
        if len(quads) > 1:
            return True
        import cv2
        return cv2.contourArea(np.asarray(quads[0], np.float32)) < 0.88

    def _overlay_quads(self):
        """Polígonos a dibujar sobre la vista actual."""
        if self._crop_edit:
            return [self._crop_edit["quad"]]
        if self.current is None:
            if self.preview_quads:
                return self.preview_quads
            if self._suggest_ctx and self._suggest_ctx[0] == "preview":
                return self._suggest_ctx[1]
            return []
        p = self.current
        if (self._suggest_ctx and self._suggest_ctx[0] == "page" and self._suggest_ctx[1] is p
                and not p.adj.get("rotate") and not p.adj.get("deskew")):
            return p.crop_quads or []
        return []

    _manual_quads = False
    _scan_quads = None

    def _refresh_overlays(self):
        q = self._overlay_quads()
        self.view.set_overlays(q, editable=bool(q))  # el recuadro se puede ajustar arrastrando

    def _quads_edited(self, quads):
        """El usuario ajustó a mano un recuadro de recorte (esquinas, lados o posición)."""
        if self._crop_edit:
            if quads:
                self._crop_edit["quad"] = [[float(x), float(y)] for x, y in quads[0]]
            self._status("Recuadro ajustado: pulse «Aplicar recorte» (puede salirse del escaneo: esa parte "
                         "quedará transparente).")
            return
        if self.current is None:
            self.preview_quads = list(quads)
            self._preview_all_quads = list(quads)
            self._manual_quads = True
            if self._suggest_ctx and self._suggest_ctx[0] == "preview":
                self._suggest_ctx = ("preview", list(quads))
            self._update_info()
            self._status("Recuadro ajustado a mano: se escaneará y recortará exactamente esa zona.")
        else:
            self.current.crop_quads = list(quads)
            if self._suggest_ctx and self._suggest_ctx[0] == "page":
                self._suggest_ctx = ("page", self.current)
            self._status("Recuadro ajustado a mano: pulse «Recortar» para aplicarlo.")

    def _quads_in_area(self, area_mm):
        """Recuadros ajustados a mano (cama) expresados respecto al área escaneada; None si no hay."""
        if not self._manual_quads or not self.preview_quads:
            return None
        bw, bh = self._bed_mm()
        ax, ay, aw, ah = area_mm or (0.0, 0.0, bw, bh)
        out = []
        for q in self.preview_quads:
            q = np.asarray(q, np.float64)
            cx, cy = q.mean(0) * (bw, bh)
            if ax <= cx <= ax + aw and ay <= cy <= ay + ah:
                # sin recortar a [0, 1]: si el recuadro se sale del área escaneada, esa parte queda transparente
                out.append((((q * (bw, bh)) - (ax, ay)) / (aw, ah)).astype(np.float32))
        return out or None

    def _hide_suggestion(self):
        self._suggest_ctx = None
        self.banner.hide()

    def _suggest_toggled(self, on):
        if not on:
            self._hide_suggestion()
            self._status("Propuesta de recorte desactivada (puede reactivarla en Escaneo → Original).")
        elif self.current is None:
            self._preview_dismissed = False
            self._suggest_for_preview()
        else:
            self.current.crop_dismissed = False
            self._suggest_for_page(self.current)
        self._refresh_overlays()

    def _suggest_for_preview(self):
        self._hide_suggestion()
        quads = self._preview_all_quads
        if (not self.suggest_chk.isChecked() or self.preview_img is None or self._preview_dismissed
                or not self._meaningful(quads)):
            return
        n = len(quads)
        mode = self.area_cb.currentData()
        if mode in ("multi", "auto"):
            return  # ya se va a recortar así (todas las imágenes); el estado lo indica
        what = "una imagen" if n == 1 else f"<b>{n} imágenes</b>"
        if n == 1:
            html = (f"Se detectó {what} sobre la cama. <span style='color:gray'>Propuesta: escanear sólo esa "
                    "zona, recortada y enderezada.</span>")
            btn = "Escanear recortada"
        else:
            html = (f"Se detectaron {what} sobre la cama. <span style='color:gray'>Propuesta: escanear cada una "
                    "por separado, recortada y enderezada.</span>")
            btn = f"Escanear {n} por separado"
        self._suggest_ctx = ("preview", quads)
        self.banner.show_message(html, btn)

    def _suggest_for_page(self, page):
        self._hide_suggestion()
        if not self.suggest_chk.isChecked() or page.crop_dismissed or page.source == "stitch":
            return
        o = page.origin or {}
        q = o.get("quad")
        if o.get("spread") or (q is not None and not np.allclose(np.asarray(q, float), FULL_QUAD, atol=1e-3)):
            return  # ya recortada a su borde (página de un libro o recorte automático): el marco impreso no es foto
        if page.crop_quads is None:
            page.crop_quads = processing.find_photos(page.small)
        if not self._meaningful(page.crop_quads):
            return
        n = len(page.crop_quads)
        if n == 1:
            html = ("Se detectó una imagen con bordes sobrantes. <span style='color:gray'>Propuesta: recortarla "
                    "y enderezarla.</span>")
            btn = "Recortar"
        else:
            html = (f"Esta página contiene <b>{n} imágenes</b>. <span style='color:gray'>Propuesta: separarlas "
                    f"en {n} páginas recortadas y enderezadas.</span>")
            btn = f"Separar en {n}"
        self._suggest_ctx = ("page", page)
        self.banner.show_message(html, btn)

    def _suggest_accept(self):
        ctx = self._suggest_ctx
        self._hide_suggestion()
        if not ctx:
            return
        if ctx[0] == "edit":
            self._apply_crop_edit()
            return
        if ctx[0] == "split":
            self._apply_split_book()
            return
        if ctx[0] == "preview":
            n = len(ctx[1])
            self.area_cb.setCurrentIndex(self.area_cb.findData("multi" if n > 1 else "auto"))
            self._scan()
        else:
            self._split_page(ctx[1])

    def _suggest_dismiss(self):
        ctx = self._suggest_ctx
        self._hide_suggestion()
        if ctx and ctx[0] == "edit":
            self._cancel_crop_edit()
            return
        if ctx and ctx[0] == "split":
            self._cancel_split_book()
            return
        if ctx and ctx[0] == "preview":
            self._preview_dismissed = True
        elif ctx:
            ctx[1].crop_dismissed = True
        self._refresh_overlays()

    def _split_page(self, page):
        quads = page.crop_quads or []
        if not quads or self._busy_flag:
            return
        self._push_undo("Separar / recortar página")
        self._set_busy(True, "Recortando…")
        orient = self.orient_chk.isChecked()
        src = page.raw

        def job(progress=None):
            out = Crops()
            out.origins = []
            for q in quads:
                im, info = processing.extract_quad(src, q), {"rot": 0}
                if orient:
                    im = processing.straighten_and_orient(im, orient=True, info=info)[0]
                out.append(im)
                out.origins.append({"src": src, "quad": [list(map(float, pt)) for pt in q],
                                    "rot": info.get("rot", 0), "skew": info.get("skew", 0.0)})
            return out
        self.tasks.run(job, on_done=lambda imgs: self._split_done(page, imgs), on_error=self._error)

    def _split_done(self, page, imgs):
        self._set_busy(False, f"«{page.name}» se separó en {len(imgs)} imagen(es).")
        item = self._item_for(page)
        row = self.batch.row(item) if item else self.batch.count()
        new = []
        for k, img in enumerate(imgs):
            p = Page(img, page.dpi, page.color, page.adj,
                     name=page.name if len(imgs) == 1 else f"{page.name}.{k + 1}", color_ref=page.color_ref,
                     meta=page.meta)
            p.crop_dismissed = True
            p.unit = getattr(page, "unit", None)
            origins = getattr(imgs, "origins", None)
            if origins:
                p.origin = origins[k]
            new.append(p)
        if item:
            self.batch.takeItem(row)
        for k, p in enumerate(new):
            it = QListWidgetItem(p.name)
            it.setData(Qt.UserRole, p)
            self.batch.insertItem(row + k, it)
            self._update_thumb(p, it)
        if new:
            self._select_page(new[0])
        if self.autosave_chk.isChecked():
            self._save_pages(new, silent=True)

    # ---------------------------------------------------------------- dividir un libro a mano
    _split_edit = None

    def _origin_source(self, p):
        """(imagen original de la que salió la página, origen). Las importadas se vuelven a leer del archivo."""
        o = p.origin or {"src": p.raw, "quad": FULL_QUAD, "rot": 0, "skew": 0.0}
        src = o.get("src")
        if src is None and o.get("file"):
            from .. import importer
            try:
                QApplication.setOverrideCursor(Qt.WaitCursor)
                src = importer.read_page(o["file"], o.get("page", 0))[0]
            except Exception as ex:  # noqa: BLE001
                self._status(f"No se pudo volver a abrir el original ({ex}); se trabaja sobre la página.")
                src, o = None, None
            finally:
                QApplication.restoreOverrideCursor()
        if src is None:
            src, o = p.raw, {"src": p.raw, "quad": FULL_QUAD, "rot": 0, "skew": 0.0}
        return src, o

    def _spread_pages(self, sid):
        """Páginas del lote que salieron de la misma página doble."""
        out = []
        for i in range(self.batch.count()):
            q = self.batch.item(i).data(Qt.UserRole)
            sp = (getattr(q, "origin", None) or {}).get("spread")
            if q is not None and sp and sp.get("id") == sid:
                out.append(q)
        return out

    def _split_book(self):
        """Muestra el original de la página con la línea del lomo, que se ajusta arrastrando sus extremos."""
        p = self.current
        if p is None or self._busy_flag:
            if p is None:
                self._status("Seleccione en el lote la página doble (escaneada o importada) que quiere dividir.")
            return
        if self._crop_edit:
            self._cancel_crop_edit()
        if self.a_compare.isChecked():
            self.a_compare.setChecked(False)
        from ..restore import gutter_in_box
        src, o = self._origin_source(p)
        if "small" not in o:
            o["small"] = downscale(src, 2000)[0]
        sp = o.get("spread")
        if sp:  # ya dividida: se muestra la página doble completa con la división actual
            g, pages = dict(sp["g"]), self._spread_pages(sp["id"]) or [p]
        else:
            q = np.clip(np.asarray(o["quad"], np.float64), 0, 1)
            box = (float(q[:, 0].min()), float(q[:, 1].min()), float(q[:, 0].max()), float(q[:, 1].max()))
            g, pages = gutter_in_box(o["small"], box), [p]
        self._split_edit = {"page": p, "pages": pages, "src": src, "o": o, "g": g}
        self.view.set_image(o["small"], bed_mode=False, rotation=int(o.get("rot", 0)) % 360)
        self.view.set_overlays([])
        self.view.set_split(g)
        self._suggest_ctx = ("split", p)
        self._show_split_banner()
        self._status("Dividiendo «" + p.name + "»: arrastre los extremos rojos de la línea (o la línea entera) "
                     "hasta el lomo.")

    def _show_split_banner(self):
        g = self.view.split() or {}
        how = "" if g.get("conf", True) else " <b>No se ve un lomo claro</b>: la línea está en el centro."
        self.banner.show_message(
            "<b>Dividir páginas</b> · arrastre los extremos de la línea roja hasta el lomo (puede quedar "
            "inclinada) o la línea entera." + how, "Dividir en 2 páginas", "Cancelar", off=False,
            extras=[("Girar línea", self._split_toggle_axis), ("Detectar lomo", self._split_redetect)])

    def _split_toggle_axis(self):
        g = self.view.split()
        if g:
            g["axis"] = "h" if g["axis"] == "v" else "v"
            g["a"] = g["b"] = 0.5
            self.view.set_split(g)

    def _split_redetect(self):
        e = self._split_edit
        if not e:
            return
        from ..restore import gutter_in_box
        g = self.view.split()
        self.view.set_split(gutter_in_box(e["o"]["small"], g["box"]))
        self._show_split_banner()

    def _cancel_split_book(self):
        e, self._split_edit = self._split_edit, None
        self.view.set_split(None)
        if e and e["page"] is self.current:
            self.view.set_image(e["page"].small, bed_mode=False)
            self._refresh_overlays()
            self._adjust_changed()
        self._status("División cancelada.")

    def _apply_split_book(self):
        e, self._split_edit = self._split_edit, None
        g = self.view.split()
        self.view.set_split(None)
        if not e or not g:
            return
        o = e["o"]
        self._push_undo("Dividir páginas")
        self._set_busy(True, "Dividiendo la página doble…")
        self.tasks.run(split_book_job, e["src"], g, self.orient_chk.isChecked(), o.get("file"), o.get("page", 0),
                       on_done=lambda imgs: self._split_book_done(e["pages"], imgs), on_error=self._error)

    def _split_book_done(self, pages, imgs):
        first = pages[0]
        rows = sorted(self.batch.row(it) for it in (self._item_for(p) for p in pages) if it is not None)
        row = rows[0] if rows else self.batch.count()
        base = first.name
        if (first.origin or {}).get("spread") and len(base) > 2 and base[-2] == "." and base[-1].isdigit():
            base = base[:-2]
        for r in reversed(rows):
            self.batch.takeItem(r)
        new = []
        for k, img in enumerate(imgs):
            p = Page(img, first.dpi, first.color, first.adj, name=f"{base}.{k + 1}", source=first.source,
                     color_ref=first.color_ref, meta=first.meta)
            p.crop_dismissed = True
            p.unit = getattr(first, "unit", None)
            p.origin = imgs.origins[k]
            new.append(p)
        for k, p in enumerate(new):
            it = QListWidgetItem(p.name)
            it.setData(Qt.UserRole, p)
            self.batch.insertItem(row + k, it)
            self._update_thumb(p, it)
        self._set_busy(False, f"«{base}» dividida en {len(new)} páginas.")
        if new:
            self.current = None
            self._select_page(new[0])
        if self.autosave_chk.isChecked():
            self._save_pages(new, silent=True)

    # ---------------------------------------------------------------- editar recorte después
    _crop_edit = None

    def _edit_crop(self):
        """Muestra el escaneo del que salió la página con su recuadro editable (esquinas, lados, posición)."""
        p = self.current
        if p is None or self._busy_flag:
            if p is None:
                self._status("Seleccione una página del lote para editar su recorte.")
            return
        if self._crop_edit and self._crop_edit["page"] is p:
            return
        if self.a_compare.isChecked():
            self.a_compare.setChecked(False)
        o = p.origin or {"src": p.raw, "quad": FULL_QUAD, "rot": 0, "skew": 0.0}
        src = o.get("src")
        if src is None and o.get("file"):  # página importada: se vuelve a leer el archivo original
            from .. import importer
            try:
                QApplication.setOverrideCursor(Qt.WaitCursor)
                src = importer.read_page(o["file"], o.get("page", 0))[0]
            except Exception as ex:  # noqa: BLE001
                self._status(f"No se pudo volver a abrir el original ({ex}); se edita sobre la página.")
                src, o = p.raw, {"src": p.raw, "quad": FULL_QUAD, "rot": 0, "skew": 0.0}
            finally:
                QApplication.restoreOverrideCursor()
        if src is None:
            src = p.raw
        self._hide_suggestion()
        self._crop_edit = {"page": p, "src": src, "rot": int(o.get("rot", 0)) % 360, "file": o.get("file"),
                           "fpage": o.get("page", 0),
                           "skew": float(o.get("skew", 0.0)),
                           "quad": [[float(x), float(y)] for x, y in o["quad"]]}
        if "small" not in o:  # copia reducida para mostrar (el original puede ser enorme)
            o["small"] = downscale(src, 2000)[0]
        self.view.set_image(o["small"], bed_mode=False, rotation=self._crop_edit["rot"])
        self._refresh_overlays()
        self._suggest_ctx = ("edit", p)
        self.banner.show_message(
            "<b>Editar recorte</b> · arrastre las esquinas, los lados o el recuadro completo. "
            "<span style='color:gray'>Mover una sola esquina endereza la perspectiva; para un giro fino use "
            "«Enderezar (fino)» en Ajustes.</span>", "Aplicar recorte", "Cancelar", off=False)
        self._status("Editando el recorte de «" + p.name + "» sobre el escaneo original.")

    def _cancel_crop_edit(self):
        e, self._crop_edit = self._crop_edit, None
        if e and e["page"] is self.current:
            self.view.set_image(e["page"].small, bed_mode=False)
            self._refresh_overlays()
            self._adjust_changed()
        self._status("Edición del recorte cancelada.")

    def _apply_crop_edit(self):
        e, self._crop_edit = self._crop_edit, None
        if not e:
            return
        page = e["page"]
        origin = {"quad": e["quad"], "rot": e["rot"], "skew": e["skew"]}
        if e.get("file"):  # importada: el origen sigue siendo el archivo (no se retiene en memoria)
            origin["file"], origin["page"] = e["file"], e["fpage"]
        else:
            origin["src"] = e["src"]
        self._push_undo("Editar recorte")
        self._set_busy(True, "Recortando de nuevo desde el escaneo original…")
        self.tasks.run(lambda progress=None: processing.recrop(e["src"], e["quad"], e["rot"], e["skew"]),
                       on_done=lambda img: self._crop_edit_done(page, img, origin), on_error=self._error)

    def _crop_edit_done(self, page, img, origin):
        item = self._item_for(page)
        p = Page(img, page.dpi, page.color, page.adj, name=page.name, source=page.source,
                 color_ref=page.color_ref, meta=page.meta)
        p.origin, p.crop_dismissed = origin, True
        p.unit = getattr(page, "unit", None)
        if item is not None:
            item.setData(Qt.UserRole, p)
            self._update_thumb(p, item)
        self._set_busy(False, f"«{p.name}» recortada de nuevo: {p.size_text()}.")
        self.current = None
        if item is not None:
            self.batch.setCurrentItem(None)
            self.batch.setCurrentItem(item)
        if self.autosave_chk.isChecked():
            self._save_pages([p], silent=True)

    # ---------------------------------------------------------------- escaneo
    def _scan(self):
        b = self.backend()
        if b is None or self._busy_flag:
            return
        self._scan_single = None
        self._last_scan = None
        mode = self.area_cb.currentData()
        if mode == "book" and self.book_series_chk.isChecked() and self.series is None and \
                not getattr(self, "_series_later", False):
            if not self._series_start("book"):  # (o continúa la serie pendiente)
                # «Más tarde»: la serie pendiente se conserva y los escaneos van sueltos (no se vuelve a preguntar)
                self._series_later = True
                self._status("Serie pendiente conservada; este escaneo se hace fuera de la serie.")
        if mode == "selection" and not self._area_mm():
            if self.preview_img is None:
                QMessageBox.information(self, APP_NAME, "Haga primero una vista previa (F5) y arrastre para "
                                                        "seleccionar el área.")
                return
            mode = "bed"
        dpi = self.dpi_cb.currentData()
        # la portada del libro: a alta resolución, como imagen de archivo; al PDF va una copia a 400–600 ppp
        self._cover_ctx = None
        if self._cover_pending(mode):
            cover_dpi = int(self.settings.value("libro/portada_ppp", COVER_DPI))
            self._cover_ctx = {"dpi": max(dpi, cover_dpi), "doc_dpi": min(dpi, DOC_MAX_DPI)}
            dpi = self._cover_ctx["dpi"]
        if mode in ("auto", "multi", "book") and dpi >= 600 and self._preview_stale():
            # sin vista previa reciente no se sabe dónde están los originales: vista previa rápida (75 ppp)
            # para escanear a alta resolución SÓLO la zona que se va a recortar
            self._scan_after_preview = True
            self._status("Localizando los originales (vista previa rápida) para escanear sólo esa zona…")
            self._preview()
            return
        req = ScanRequest(dpi=dpi, color=self.color_cb.currentData(),
                          depth=self.depth_cb.currentData(), area_mm=self._area_mm())
        self._scan_ctx = (req.dpi, req.color, self.adjust.get())
        if self._cover_ctx:
            self._status(f"Portada: se escanea a {req.dpi} ppp para el archivo; al libro va una copia a "
                         f"{self._cover_ctx['doc_dpi']} ppp.")
        passes = self._zone_passes(mode, req)
        mode = self._crop_mode(mode)
        if not self._confirm_big_scan(max(passes, key=lambda r: r.area_mm[2] if r.area_mm else 1e9)):
            return
        req.dpi = passes[0].dpi = self._scan_ctx[0]
        for r in passes:
            r.dpi = req.dpi
        if len(passes) > 1 and not self.double_chk.isChecked():
            saved = self._passes_saving(mode, req, passes)
            self._set_busy(True, f"Escaneando sólo las zonas de recorte ({len(passes)} pasadas, ahorra ≈ "
                                 f"{v39.human_time(saved)})…")
            self.tasks.run(zones_scan_job, b, passes, mode, self.orient_chk.isChecked(), on_done=self._scan_done,
                           on_error=self._error, on_progress=self._progress, hint=self._preview_hint(),
                           quads=[self._quads_in_area(r.area_mm) for r in passes] if self._manual_quads else None)
            return
        if self.double_chk.isChecked():
            self._double = {"b": b, "req": req, "mode": mode, "quads": self._quads_in_area(req.area_mm)}
            self._set_busy(True, "Doble pasada 1/2: escaneando…")
            self.tasks.run(raw_scan_job, b, req, on_done=self._double_first, on_error=self._error,
                           on_progress=self._progress)
            return
        self._set_busy(True, "Escaneando…")
        bw, bh = self._bed_mm()
        # de qué zona de la cama sale cada página (para volver a escanear sólo una imagen de ella)
        self._last_scan = {"area": req.area_mm or (0.0, 0.0, bw, bh), "backend": b, "mode": mode,
                           "color": req.color, "bed": (bw, bh)}
        self._scan_single = (mode, req.color != "color_fast")  # sólo un escaneo de una pasada se puede reanudar
        self._scan_quads = self._quads_in_area(req.area_mm)
        self.tasks.run(scan_job, b, req, mode, self.orient_chk.isChecked(), on_done=self._scan_done,
                       on_error=self._error, on_progress=self._progress, hint=self._preview_hint(),
                       quads=self._scan_quads)

    def _cover_pending(self, mode):
        """¿Este escaneo es la portada? El primero de un libro en serie (si no se desactivó)."""
        return (self.series is not None and self.series_kind == "book" and not self.series
                and self._crop_mode(mode) == "book"
                and self.settings.value("libro/portada_aparte", True, type=bool))

    def _crop_mode(self, mode):
        """Con un libro en curso cada escaneo es una página (o dos) del libro: se recorta y se divide
        automáticamente aunque el área sea la cama completa o una selección (la selección sólo limita lo que se
        escanea). Fuera de un libro, el modo elegido."""
        if mode in ("bed", "selection") and self.series is not None and self.series_kind == "book":
            return "book"
        return mode

    # ---------------------------------------------------------------- reanudar un escaneo detenido
    _scan_single = None
    _resume_ctx = None

    def _can_resume(self):
        b = self.backend()
        return b is not None and getattr(b, "can_resume", lambda: False)()

    def _update_resume_action(self):
        ok = self._can_resume()
        info = self.backend().resume_info() if ok else ""
        if hasattr(self, "a_resume"):
            self.a_resume.setEnabled(ok and not self._busy_flag)
            self.a_resume.setToolTip(("Reanudar: " + info) if ok else
                                     "Continuar un escaneo que se detuvo, justo donde quedó")
        if hasattr(self, "discard_btn"):
            self.discard_btn.setEnabled(ok and not self._busy_flag)
        if hasattr(self, "resume_btn"):
            self.resume_btn.setEnabled(ok and not self._busy_flag)
            self.resume_btn.setText("Reanudar escaneo interrumpido (F9)" if ok else "Reanudar escaneo interrumpido")
            self.resume_info_lbl.setText(("Pendiente: " + info + " No mueva el original.") if ok else
                                         "No hay ningún escaneo pendiente de reanudar.")

    def _offer_resume(self, pages):
        """Tras un escaneo detenido: recordar el contexto y ofrecer continuar donde quedó."""
        mode, ok = self._scan_single or (None, False)
        b = self.backend()
        if not ok or not getattr(b, "can_resume", lambda: False)():
            self._resume_ctx = None
            return False
        self._resume_ctx = {"mode": mode, "ctx": self._scan_ctx, "pages": list(pages)}
        dpi, color, adj = self._scan_ctx
        self._resume_ctx["rot"] = self._preview_hint()
        q = getattr(self, "_scan_quads", None)
        self._resume_ctx["quads"] = q
        b.set_resume_meta({"mode": mode, "dpi": dpi, "color": color, "adj": adj, "rot": self._preview_hint(),
                           "quads": [np.asarray(x).tolist() for x in q] if q else None})  # se guarda en disco
        self._update_resume_action()
        box = QMessageBox(self)
        box.setWindowTitle(APP_NAME)
        box.setIcon(QMessageBox.Warning)
        box.setText("El escaneo se detuvo, pero se guardó lo que se alcanzó a escanear.\n\n"
                    f"{b.resume_info()}\n\nPuede continuarlo justo donde quedó: sólo se escanea lo que falta y se "
                    "une automáticamente. No mueva el original ni abra la tapa.\n\n"
                    "«Descartar» quita la parte incompleta del lote y envía su archivo a la Papelera.")
        now = box.addButton("Reanudar ahora", QMessageBox.AcceptRole)
        box.addButton("Más tarde (F9)", QMessageBox.RejectRole)
        discard = box.addButton("Descartar", QMessageBox.DestructiveRole)
        box.setDefaultButton(now)
        box.exec()
        if box.clickedButton() is now:
            self._resume_scan()
        elif box.clickedButton() is discard:
            self._discard_resume(ask=False)
        return True

    def _discard_resume(self, ask=True):
        """Descarta el escaneo pendiente de reanudar: la parte incompleta sale del lote y su archivo (lo parcial se
        guarda siempre) va a la Papelera; el temporal se borra."""
        b = self.backend()
        if b is None or not getattr(b, "can_resume", lambda: False)():
            return
        pages = [p for p in (self._resume_ctx or {}).get("pages", []) if self._item_for(p) is not None]
        files = sorted({x for p in pages for x in (getattr(p, "saved_paths", None) or [])})
        if ask:
            what = ("\n\nSe quitará del lote la parte ya escaneada"
                    + (" y se enviará a la Papelera:\n" + "\n".join(files[:6]) if files else "") + "."
                    if pages else "")
            if QMessageBox.question(self, APP_NAME, "¿Descartar el escaneo pendiente? Ya no se podrá continuar "
                                    "donde quedó." + what) != QMessageBox.Yes:
                return
        b._clear_resume()
        self._resume_ctx = None
        n = self._drop_partial(pages)
        self._update_resume_action()
        self._status("Escaneo pendiente descartado" + (f"; {n} archivo(s) incompleto(s) enviados a la Papelera."
                                                       if n else "."))

    def _drop_partial(self, pages):
        """Quita del lote las páginas de un escaneo incompleto y envía a la Papelera los archivos que se guardaron
        de ellas (si aún se están guardando, en cuanto terminen). Devuelve cuántos archivos se enviaron."""
        n = 0
        for p in pages:
            p.discarded = True
            n += self._trash(getattr(p, "saved_paths", None) or [])
            it = self._item_for(p)
            if it is not None:
                self.batch.takeItem(self.batch.row(it))
            if self.series is not None and p in self.series:
                self.series.remove(p)
            if self.current is p:
                self.current = None
            if self._suggest_ctx and self._suggest_ctx[1] is p:
                self._hide_suggestion()
            from .. import tempclean
            self._to_release = frozenset(self._to_release) | set(tempclean.array_files(p.raw))
        # deshacer no debe devolver (ni retener en disco) lo descartado
        for stack in (self._undo, self._redo):
            for snap in stack:
                snap["pages"] = [x for x in snap["pages"] if x[0] not in pages]
                if snap.get("current") in pages:
                    snap["current"] = None
        if self.batch.count() == 0:
            self._show_preview()
        QTimer.singleShot(300, self._sweep_temps)
        return n

    def _trash(self, paths):
        """Envía archivos a la Papelera de reciclaje (se pueden recuperar). Devuelve cuántos."""
        paths = [x for x in paths if x and os.path.isfile(x)]
        if not paths:
            return 0
        from ..proc import log
        try:
            from win32com.shell import shell, shellcon
            flags = shellcon.FOF_ALLOWUNDO | shellcon.FOF_NOCONFIRMATION | shellcon.FOF_SILENT | \
                shellcon.FOF_NOERRORUI
            res = shell.SHFileOperation((0, shellcon.FO_DELETE, "\0".join(os.path.abspath(x) for x in paths),
                                         None, flags, None, None))
            ok = res[0] == 0
        except Exception as e:  # noqa: BLE001
            log(f"No se pudo enviar a la Papelera: {e!r}")
            ok = False
        if ok:
            log("Enviado a la Papelera (escaneo incompleto descartado): " + " | ".join(paths))
        return len(paths) if ok else 0

    def _resume_scan(self):
        b = self.backend()
        if self._busy_flag or not self._can_resume():
            return
        meta = b.resume_meta() or {}
        if meta.get("mode") == "stitch":  # toma a medias de un escaneo por partes
            self._stitch_wizard(session=meta.get("session"))
            return
        if not self._resume_ctx:  # p. ej. tras cerrar y abrir la app: contexto guardado con el escaneo
            meta = b.resume_meta() or {}
            self._resume_ctx = {"mode": meta.get("mode", "bed"), "pages": [], "rot": int(meta.get("rot") or 0),
                                "quads": [np.asarray(x) for x in meta["quads"]] if meta.get("quads") else None,
                                "ctx": (meta.get("dpi", 300), meta.get("color", "color"),
                                        meta.get("adj") or self.adjust.get())}
        ctx = self._resume_ctx
        self._set_busy(True, "Reanudando el escaneo donde quedó…")
        self.tasks.run(resume_job, b, ctx["mode"], self.orient_chk.isChecked(), on_done=self._resume_done,
                       on_error=self._error, on_progress=self._progress,
                       hint=ctx.get("rot", self._preview_hint()), quads=ctx.get("quads"))

    def _resume_done(self, res):
        ctx = self._resume_ctx or {}
        # las páginas incompletas (y sus archivos guardados, a la Papelera) se sustituyen por la imagen unida
        self._drop_partial([p for p in ctx.get("pages", []) if self._item_for(p) is not None])
        self._scan_ctx = ctx.get("ctx") or getattr(self, "_scan_ctx", None) or \
            (self.dpi_cb.currentData() or 300, self.color_cb.currentData(), self.adjust.get())
        self._scan_single = (ctx.get("mode"), True)
        self._resume_ctx = None
        self._scan_done(res)

    def _preview_stale(self, max_age_s=180):
        t = getattr(self, "_preview_time", None)
        return self.preview_img is None or t is None or (_dt.datetime.now() - t).total_seconds() > max_age_s

    def _zone_passes(self, mode, req):
        """Pasadas a escanear: en «varias fotos» se agrupan por altura y se saltan los huecos verticales."""
        if (mode not in ("multi", "auto") or not self.zones_chk.isChecked() or len(self.preview_quads) < 2
                or self.preview_img is None):
            return [req]  # predeterminado: una sola pasada de la página general (se recorta después)
        bw, bh = self._bed_mm()
        rects = []
        for q in self.preview_quads:
            q = np.asarray(q)
            x0, y0 = q.min(0)
            x1, y1 = q.max(0)
            rects.append((x0 * bw, y0 * bh, (x1 - x0) * bw, (y1 - y0) * bh))
        areas = v39.plan_passes(rects, req.dpi, req.color, bed=(bw, bh))
        return [ScanRequest(dpi=req.dpi, color=req.color, depth=req.depth, area_mm=a) for a in areas]

    def _passes_saving(self, mode, req, passes):
        one = v39.estimate_seconds(req.area_mm[3], req.dpi, req.color) if req.area_mm else 0
        many = sum(v39.estimate_seconds(p.area_mm[3], p.dpi, p.color) for p in passes)
        return max(0.0, one - many)

    # ---------------------------------------------------------------- escaneo en serie (PDF de varias páginas)
    def _series_start(self, kind="series"):
        """Empieza (o continúa, si hay una pendiente) una serie. Devuelve False si el usuario lo dejó para luego."""
        if self.series is not None:
            return True
        if store.load() is not None:
            choice = self._series_offer()
            if choice == "resume":
                return self._series_resume()
            if choice != "discard":
                return False
        self.book_info = {}
        if kind == "book":
            from .book_dialog import BookInfoDialog
            dlg = BookInfoDialog(self, {}, first=True,
                                 cover=self.settings.value("libro/portada_aparte", True, type=bool),
                                 cover_dpi=int(self.settings.value("libro/portada_ppp", COVER_DPI)))
            accepted = dlg.exec() == QDialog.Accepted
            if accepted:
                self.book_info = dlg.info()
            self.settings.setValue("libro/portada_aparte", dlg.cover())
        self.series, self.series_kind = [], kind
        self.series_started = None
        self.series_bar.icon.setPixmap(theme.icon("series", self.t["accent"], 20).pixmap(20, 20))
        self._series_update()
        what = ("la portada del libro (se escanea a alta resolución para el archivo)" if kind == "book"
                else "la primera página")
        self._status(f"Modo serie: coloque {what} y pulse «Escanear» (F6).")
        return True

    def _series_update(self):
        if self.series is None:
            return
        self.series = [p for p in self.series if self._item_for(p) is not None]  # quitar las eliminadas
        n = len(self.series)
        if self.series_kind == "book":
            from html import escape as _esc
            title = getattr(self, "book_info", {}).get("title")
            self.series_bar.show_message(
                (f"<b>«{_esc(title)}»</b> · " if title else "<b>Libro en serie</b> · ") + f"<b>{n} pág.</b>"
                "<br><span style='color:gray'>Se guarda solo; puede continuarlo después.</span>",
                ("Escanear portada" if n == 0 and self.settings.value("libro/portada_aparte", True, type=bool)
                 else f"Escanear págs. {n + 1}–{n + 2}"), "Terminar libro y crear PDF",
                extras=[("Datos del libro…", self._edit_book_info)])
        else:
            self.series_bar.show_message(
                f"<b>Escaneo en serie</b> · {n} página{'s' if n != 1 else ''}. Coloque la siguiente página y pulse "
                "«Escanear». <span style='color:gray'>Ordene arrastrando las miniaturas o con ◀ ▶. Se guarda "
                "sola: puede continuar después.</span>",
                f"Escanear página {n + 1}", "Terminar y crear PDF")
        self.series_bar.ignore_btn.setEnabled(n > 0)
        self.series_bar.off_btn.setText("Pausar")
        self.series_bar.off_btn.setToolTip("Deja la serie guardada para continuarla después (también tras cerrar "
                                           "ScanStudio)")
        self._series_sync()

    # ---- guardado en disco (para continuar después)
    def _series_entry(self, p):
        return {"id": p.series_id, "name": p.name, "dpi": p.dpi, "color": p.color, "adj": dict(p.adj),
                "meta": dict(p.meta), "saved_path": p.saved_path}

    def _series_store(self, pages):
        """Escribe en disco (en segundo plano) las imágenes de páginas nuevas o cambiadas de la serie."""
        todo = []
        for p in pages:
            if not getattr(p, "series_id", None):
                p.series_id = store.new_id()
            if getattr(p, "series_raw", None) is not p.raw:
                p.series_raw = p.raw
                todo.append((p.series_id, p.raw))
        if todo:
            self.tasks.run(store.save_images, todo, on_error=lambda m: self._status(
                f"No se pudo guardar la serie para continuarla después: {m}"))

    def _series_sync(self, wait=False):
        """Orden, ajustes y datos de la serie en disco (y las imágenes que hayan cambiado)."""
        pages = self.series if self.series is not None else self._series_paused_pages()
        if self.series is None and not pages:
            return
        pages = [p for p in self._pages() if p in pages]  # en el orden actual del lote
        if wait:
            for p in pages:
                if not getattr(p, "series_id", None):
                    p.series_id = store.new_id()
                if getattr(p, "series_raw", None) is not p.raw:
                    store.save_image(p.series_id, p.raw)
                    p.series_raw = p.raw
        else:
            self._series_store(pages)
        try:
            d = store.write_manifest(self.series_kind, [self._series_entry(p) for p in pages], self.series_started,
                                     info=getattr(self, "book_info", None) or None)
            self.series_started = d["started"]
        except OSError as e:
            self._status(f"No se pudo guardar la serie para continuarla después: {e}")

    def _series_paused_pages(self):
        return [p for p in self._pages() if getattr(p, "series_paused", False)]

    def _series_finish(self):
        pages = [p for p in self._pages() if p in (self.series or [])]  # en el orden actual del lote
        if not pages:
            return
        self._series_sync()
        self.series = None
        self.series_bar.hide()
        for p in pages:
            p.series_paused = True  # hasta que el PDF esté guardado, la serie sigue en disco

        doc_meta = doc_name = None
        if self.series_kind == "book":
            from .book_dialog import average_size_mm, file_name, page_meta, size_text
            info = getattr(self, "book_info", {}) or {}
            doc_meta = dict(pages[0].meta, **page_meta(info))
            size = average_size_mm([(p.raw, p.dpi) for p in pages])
            if size:
                doc_meta["dimensions"] = size_text(size)
            doc_name = file_name(info)

        kind = self.series_kind
        info = dict(getattr(self, "book_info", {}) or {})

        def done():
            store.clear()  # PDF guardado: la serie ya no hace falta
            for p in pages:
                p.series_paused = False
            if kind == "book":
                self._register_book(pages, info, (doc_meta or {}).get("dimensions", ""))
            self._status(f"{'Libro terminado' if self.series_kind == 'book' else 'Serie terminada'}: PDF de "
                         f"{len(pages)} páginas guardado.")
        self._export_pdf(pages, after=done, doc_meta=doc_meta, doc_name=doc_name)

    def _open_library(self, tab="gallery"):
        from .library_window import LibraryWindow
        w = getattr(self, "_library_win", None)
        if w is None:
            w = self._library_win = LibraryWindow(None, tab)
            w.setWindowIcon(self.windowIcon())
        else:
            w.show_tab(tab)
        w.show()
        w.raise_()
        w.activateWindow()

    def _register_images(self, paths, pages):
        """Las imágenes recién guardadas pasan a la Galería (en segundo plano)."""
        items = []
        for k, p in enumerate(pages):
            files = [f for f in (paths[k] if k < len(paths) else []) if f]
            if any(os.path.splitext(f)[1].lower() in (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp", ".jxl",
                                                       ".jp2") for f in files):
                items.append((files, dict(p.meta or {}), p.dpi))
        if not items:
            return

        def job(progress=None):
            from .. import catalog
            for files, meta, dpi in items:
                known = catalog.db().execute("SELECT id FROM images WHERE files LIKE ?",
                                             ("%" + json.dumps(files[0])[1:-1].replace("%", "") + "%",)).fetchone()
                if known:  # (se volvió a guardar encima: se actualiza su miniatura)
                    continue
                catalog.add_image_files(files, meta, dpi)
        self.tasks.run(job, on_error=lambda m: self._status(f"Galería: no se pudo registrar ({m})"))

    def _register_book(self, pages, info, dimensions=""):
        """El libro terminado pasa a la Biblioteca (con su PDF, su transcripción y su portada)."""
        pdf = getattr(pages[0], "saved_path", None)
        if not pdf or not pdf.lower().endswith(".pdf"):
            return
        base = os.path.splitext(pdf)[0]
        md = base + ".md" if os.path.isfile(base + ".md") else None
        txt = base + ".txt" if os.path.isfile(base + ".txt") else None
        try:
            from .. import catalog
            from ..imgio import downscale, to_uint8
            cover = to_uint8(downscale(pages[0].raw, 800)[0])
            catalog.add_book(pdf, info, dimensions, len(pages), md, txt, cover=cover)
        except Exception as e:  # noqa: BLE001  (el PDF ya está guardado)
            from ..proc import log
            log(f"Biblioteca: no se pudo registrar el libro: {e!r}")

    def _edit_book_info(self):
        """Corrige los datos del libro en curso (también a sus páginas ya escaneadas)."""
        from .book_dialog import BookInfoDialog, page_meta
        old = page_meta(getattr(self, "book_info", {}))
        dlg = BookInfoDialog(self, getattr(self, "book_info", {}), first=False)
        if dlg.exec() != QDialog.Accepted:
            return
        self.book_info = dlg.info()
        new = page_meta(self.book_info)
        for p in self.series or []:
            for k in old:
                if p.meta.get(k) == old[k]:
                    p.meta.pop(k, None)
            p.meta.update(new)
        if self.current in (self.series or []):
            self.meta_panel.set(self.current.meta)
        self._series_update()

    def _series_stop(self):
        """«Pausar»: la serie queda guardada en disco para continuarla después (también tras cerrar la app)."""
        if self.series is None:
            self.series_bar.hide()
            return
        pages = list(self.series)
        for p in pages:
            p.series_paused = True
        self._series_sync()
        self.series = None
        self.series_bar.hide()
        if pages:
            self._status(f"Serie en pausa ({len(pages)} páginas): continúela cuando quiera con «En serie» (F8)"
                         + (" o «Escanear» con el libro." if self.series_kind == "book" else "."))
        else:
            store.clear()

    def _series_offer(self):
        """Pregunta qué hacer con la serie pendiente: «resume», «later» o «discard»."""
        d = store.load()
        if d is None:
            return "none"
        n = len(d["pages"])
        what = "un libro" if d.get("kind") == "book" else "una serie"
        when = (d.get("updated") or "").replace("T", " a las ")
        box = QMessageBox(QMessageBox.Question, APP_NAME,
                          f"Hay {what} sin terminar con {n} página{'s' if n != 1 else ''} (última vez: {when}).\n\n"
                          "¿Quiere continuarlo ahora?", parent=self)
        b_resume = box.addButton("Continuar", QMessageBox.AcceptRole)
        box.addButton("Más tarde", QMessageBox.RejectRole)
        b_discard = box.addButton("Descartarlo…", QMessageBox.DestructiveRole)
        box.setDefaultButton(b_resume)
        box.exec()
        if box.clickedButton() is b_resume:
            return "resume"
        if box.clickedButton() is b_discard:
            if QMessageBox.question(self, APP_NAME, f"¿Descartar {what} sin terminar? Se borrarán sus {n} "
                                    "páginas guardadas para continuar (los archivos que ya guardó usted no se "
                                    "tocan).") == QMessageBox.Yes:
                for p in self._series_paused_pages():
                    p.series_paused = False
                store.clear()
                return "discard"
        return "later"

    def _series_offer_startup(self):
        if self.series is None and not self._series_paused_pages() and store.load() is not None:
            if self._series_offer() == "resume":
                self._series_resume()

    def _series_resume(self):
        """Continúa la serie pendiente: si sus páginas siguen en el lote (pausa) se retoman; si no, se cargan."""
        d = store.load()
        if d is None:
            return False
        ids = [e["id"] for e in d["pages"]]
        here = {getattr(p, "series_id", None): p for p in self._pages()}
        pages = []
        self._show_workspace()
        for e in d["pages"]:
            p = here.get(e["id"])
            if p is None:
                img = store.read_image(e)
                if img is None:
                    continue
                p = Page(img, e.get("dpi", 300), e.get("color", "color"), e.get("adj") or v39.default_adjustments(),
                         name=e.get("name"), meta=e.get("meta") or {})
                p.series_id, p.series_raw = e["id"], p.raw
                p.saved_path = e.get("saved_path")
                p.crop_dismissed = True
                self._add_page(p)
            p.series_paused = False
            pages.append(p)
        self.series, self.series_kind = pages, d.get("kind", "series")
        self.series_started = d.get("started")
        self.book_info = dict(d.get("info") or {})
        self.series_bar.icon.setPixmap(theme.icon("series", self.t["accent"], 20).pixmap(20, 20))
        self._series_update()
        if pages:
            self._select_page(pages[-1])
        self._status(f"Serie retomada: {len(pages)} de {len(ids)} páginas. Coloque la siguiente y pulse «Escanear».")
        return True

    # ---------------------------------------------------------------- ordenar páginas
    def _move_selected(self, delta):
        rows = sorted(self.batch.row(i) for i in self.batch.selectedItems())
        if not rows:
            return
        if (delta < 0 and rows[0] == 0) or (delta > 0 and rows[-1] == self.batch.count() - 1):
            return
        self._push_undo("Mover páginas")
        pages = [self.batch.item(r).data(Qt.UserRole) for r in rows]
        for r in (rows if delta < 0 else reversed(rows)):
            it = self.batch.takeItem(r)
            self.batch.insertItem(r + delta, it)
        self.batch.clearSelection()
        for p in pages:
            self._item_for(p).setSelected(True)
        self.batch.setCurrentItem(self._item_for(pages[0]))

    def _reverse_order(self):
        n = self.batch.count()
        if n < 2:
            return
        self._push_undo("Invertir orden")
        items = [self.batch.takeItem(0) for _ in range(n)]
        for it in reversed(items):
            self.batch.addItem(it)
        self._status("Orden de las páginas invertido (útil para reversos escaneados del último al primero).")

    # ---------------------------------------------------------------- escaneos muy grandes
    def _scan_plan(self, w, h, dpi, color, depth):
        """(columnas, filas, segundos, bytes) que costará escanear un área con el dispositivo actual."""
        from ..scanner import TILE_OVERLAP_MM, ScanRequest, TwainScanner
        b = self.backend()
        nx, ny = b.tiles(w, h, ScanRequest(dpi=dpi, color=color, depth=depth)) \
            if isinstance(b, TwainScanner) else (1, 1)
        lines_h = h + (ny - 1) * TILE_OVERLAP_MM
        secs = nx * v39.estimate_seconds(lines_h, dpi, color) + (nx * ny - nx) * v39.SCAN_OVERHEAD_S
        return nx, ny, secs, v39.estimate_bytes(w, h, dpi, color, depth)

    def _confirm_big_scan(self, req):
        """Pregunta antes de un escaneo que necesita varios bloques o mucha memoria. Puede bajar la resolución."""
        from ..scanner import TWAIN_MAX_SIDE_PX, TwainScanner, max_single_pass_dpi
        w, h = (req.area_mm[2], req.area_mm[3]) if req.area_mm else self._bed_mm()
        nx, ny, secs, nbytes = self._scan_plan(w, h, req.dpi, req.color, req.depth)
        ram = _available_ram()
        if nx * ny == 1 and nbytes < 1.5e9:
            return True
        b = self.backend()
        max_w = b.max_width_px(req) if isinstance(b, TwainScanner) else TWAIN_MAX_SIDE_PX
        maxdpi = (self.caps or {}).get("max_dpi", req.dpi)
        alt = max_single_pass_dpi(w, h, [d for d in v39.RESOLUTIONS if d < req.dpi and d <= maxdpi], max_w)
        lines = [f"Área: {w:.0f} × {h:.0f} mm a {req.dpi} ppp → {v39.mm_to_px(w, req.dpi):,} × "
                 f"{v39.mm_to_px(h, req.dpi):,} px".replace(",", " ")]
        if nx * ny > 1:
            why = ("El controlador Epson (TWAIN)" if max_w <= TWAIN_MAX_SIDE_PX else "El escáner")
            lines.append(f"{why} sólo acepta hasta ~{25.4 * max_w / req.dpi:.0f} mm de ancho a esta "
                         f"resolución, así que se escanearía en <b>{nx * ny} bloques</b> ({nx} × {ny}) que se unen "
                         "automáticamente.")
        elif isinstance(b, TwainScanner) and b.uses_direct(req):
            lines.append("Modo <b>Epson directo</b>: la cama completa en <b>una sola pasada</b>.")
        lines.append(f"Tiempo estimado: <b>{v39.human_time(secs)}</b> · memoria: <b>{v39.human_size(nbytes)}</b>"
                     + (f" (disponible: {v39.human_size(ram)})" if ram else ""))
        if ram and nbytes > 0.7 * ram:
            lines.append("<span style='color:#d70015'>⚠ No hay memoria suficiente: el escaneo probablemente fallará."
                         "</span>")
        if req.dpi > 1200 and w * h > 150 * 200:
            lines.append("Para documentos, 300–600 ppp bastan; 2400–4800 ppp sirven para originales pequeños "
                         "(fotos, sellos, detalles).")
        box = QMessageBox(self)
        box.setWindowTitle("Escaneo muy grande")
        box.setIcon(QMessageBox.Warning)
        box.setTextFormat(Qt.RichText)
        box.setText("<br><br>".join(lines))
        go = box.addButton(f"Escanear en {nx * ny} bloques" if nx * ny > 1 else "Escanear igualmente",
                           QMessageBox.AcceptRole)
        alt_btn = None
        if alt:
            anx, any_, asecs, abytes = self._scan_plan(w, h, alt, req.color, req.depth)
            alt_btn = box.addButton(f"Usar {alt} ppp ({v39.human_time(asecs)}, {v39.human_size(abytes)})",
                                    QMessageBox.ActionRole)
        box.addButton("Cancelar", QMessageBox.RejectRole)
        box.setDefaultButton(alt_btn or go)
        box.exec()
        clicked = box.clickedButton()
        if clicked is go:
            return True
        if alt_btn is not None and clicked is alt_btn:
            req.dpi = alt
            self.dpi_cb.setCurrentIndex(self.dpi_cb.findData(alt))
            self._scan_ctx = (alt,) + self._scan_ctx[1:]
            return True
        self._status("Escaneo cancelado.")
        return False

    def _double_first(self, img):
        self._set_busy(False, "Primera pasada lista.")
        box = QMessageBox(self)
        box.setWindowTitle("Doble pasada")
        box.setText("<b>Gire la fotografía 180°</b> sobre el cristal (que quede dentro de la misma área) "
                    "y pulse «Segunda pasada».")
        box.setInformativeText("La luz del sensor llegará desde el lado opuesto: al combinar ambas pasadas se "
                               "cancelan la textura del papel y los reflejos, y se descarta el polvo.")
        go = box.addButton("Segunda pasada", QMessageBox.AcceptRole)
        box.addButton("Cancelar", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is not go:
            self._status("Doble pasada cancelada; se conserva sólo la primera pasada.")
            imgs, warn = finish_scan(img, self._double["mode"], orient=self.orient_chk.isChecked())
            self._scan_done((imgs, warn))
            return
        d = self._double
        self._set_busy(True, "Doble pasada 2/2: escaneando…")
        self.tasks.run(raw_scan_job, d["b"], d["req"],
                       on_done=lambda b2: self._double_second(img, b2), on_error=self._error,
                       on_progress=self._progress)

    def _double_second(self, a, b):
        self._set_busy(True, "Combinando las dos pasadas…")
        self.tasks.run(combine_job, a, b, self._double["mode"], self.orient_chk.isChecked(), on_done=self._scan_done,
                       on_error=self._error, on_progress=self._progress, hint=self._preview_hint(),
                       quads=self._double.get("quads"))

    def _new_pages(self, imgs, dpi, color, adj, **kw):
        kw.setdefault("meta", self._meta_template())
        pages = [Page(img, dpi, color, adj, **kw) for img in imgs]
        for p, o in zip(pages, getattr(imgs, "origins", None) or []):
            p.origin = o
        if self.lock_chk.isChecked():
            if self.color_ref is None and pages:
                self._set_reference(pages[0])
            for p in pages:
                p.color_ref = self.color_ref
        for p in pages:
            self._add_page(p)
        return pages

    def _scan_done(self, res):
        imgs, warn = res[0], res[1]
        original = res[2] if len(res) > 2 else None
        dpi, color, adj = self._scan_ctx
        self._set_busy(False, warn or f"Escaneo completado: {len(imgs)} imagen(es).")
        cover = getattr(self, "_cover_ctx", None)
        self._cover_ctx = None
        archive = None
        if cover and imgs and "INCOMPLETO" not in (warn or "") and cover["doc_dpi"] < dpi:
            archive = list(imgs)  # (a la resolución de archivo)
            imgs = _downscale_crops(imgs, cover["doc_dpi"] / dpi)
            dpi = cover["doc_dpi"]
        pages = self._new_pages(imgs, dpi, color, adj)
        if archive is not None:
            self._save_cover_archive(archive, self._scan_ctx[0], color, adj, pages)
        last = getattr(self, "_last_scan", None)
        if last:
            for p in pages:
                o = getattr(p, "origin", None)
                if o and "src" in o:
                    o["area_mm"] = tuple(last["area"])
        if pages:
            self._select_page(pages[-1])
        partial = "INCOMPLETO" in (warn or "") or "se conserva lo escaneado" in (warn or "")
        if partial:
            for p in pages:
                p.name += " (incompleto)"
                self._update_thumb(p)
        if self.autosave_chk.isChecked() or partial:  # lo parcial se guarda SIEMPRE
            self._save_pages(pages, silent=True)
        if original is not None and not partial:  # varias imágenes: la página general se guarda aparte
            self._save_original(original, dpi, color, adj, len(pages))
        if self.series is not None:
            if self.series_kind == "book" and getattr(self, "book_info", None):
                from .book_dialog import page_meta
                for p in pages:
                    p.meta.update(page_meta(self.book_info))
            self.series += pages
            self._series_store(pages)
            self._series_update()
        if partial:
            from ..proc import log
            log("Escaneo incompleto guardado: " + warn)
            if not self._offer_resume(pages):
                QMessageBox.warning(self, APP_NAME, "El escaneo no terminó, pero se guardó lo que se alcanzó a "
                                                   f"escanear.\n\n{warn}")
        else:
            self._resume_ctx = None
            if last and last["mode"] == "book" and pages:
                self._look_for_figures(pages, last)
        self._scan_single = None
        self._update_resume_action()

    # ---------------------------------------------------------------- imágenes dentro de las páginas
    def _look_for_figures(self, pages, scan=None):
        """Busca (en segundo plano) imágenes en las páginas; si hay, ofrece extraerlas todas de una vez."""
        from .. import figures
        if not figures.available() or not self.settings.value("libro/buscar_imagenes", True, type=bool):
            return
        self.tasks.run(detect_figures_job, [p.raw for p in pages],
                       on_done=lambda res: self._figures_found(pages, res, scan),
                       on_error=lambda m: self._status(f"No se pudieron buscar imágenes en las páginas: {m}"))

    def _page_number(self, p):
        if self.series and p in self.series:
            return self.series.index(p) + 1
        pages = self._pages()
        return pages.index(p) + 1 if p in pages else 0

    def _figures_found(self, pages, res, scan=None, ask=True):
        from .. import figures
        if not res:
            if not ask:
                self._status("No se encontraron imágenes en la página.")
            return
        items = []
        for k, figs in res:
            p = pages[k]
            if self._item_for(p) is None:
                continue
            o = getattr(p, "origin", None) or {}
            for j, f in enumerate(figs, 1):
                rect = figures.page_box_to_bed(o, f["box"], bed_mm=(scan or {}).get("bed")) if scan else None
                items.append({"page": p, "page_no": self._page_number(p), "n": j, "box": f["box"], "rect": rect,
                              "rot": o.get("rot", 0), "skew": o.get("skew", 0.0), "caption": f.get("caption", ""),
                              "kind": f.get("kind", "imagen"), "thumb": f["thumb"], "page_img": p.raw})
        if not items:
            return
        # volver a escanear sólo si el libro sigue en la cama: el escáner libre y nada escaneado después
        rescan = bool(scan) and all(it["rect"] for it in items) and not self._busy_flag \
            and getattr(self, "_last_scan", None) is scan
        s = self.settings
        dpi = int(s.value("libro/imagenes_ppp", 600))
        descreen = s.value("libro/imagenes_trama", True, type=bool)
        if ask and not s.value("libro/imagenes_siempre", False, type=bool):
            from .figures_dialog import FiguresDialog
            texts = [f"Pág. {it['page_no']} · {it['kind']} {it['n']}" + (f": {it['caption'][:40]}" if it["caption"]
                                                                          else "") for it in items]
            dlg = FiguresDialog(self, [(it["thumb"], t) for it, t in zip(items, texts)], dpi, descreen, rescan)
            if dlg.exec() != QDialog.Accepted:
                self._status(f"{len(items)} imagen(es) encontradas en las páginas; no se extrajeron.")
                return
            items = [items[k] for k in dlg.selected()]
            dpi, descreen = dlg.dpi_cb.currentData(), dlg.descreen_chk.isChecked()
            s.setValue("libro/imagenes_ppp", dpi)
            s.setValue("libro/imagenes_trama", descreen)
            if dlg.always_chk.isChecked():
                s.setValue("libro/imagenes_siempre", True)
            if not items:
                return
            rescan = rescan and getattr(self, "_last_scan", None) is scan and not self._busy_flag
        ctx = {"descreen": descreen, "dpi": dpi if rescan else None}
        if rescan:
            self._set_busy(True, f"Extrayendo {len(items)} imagen(es): escaneando sólo su zona…")
            self.tasks.run(figures.extract_job, scan["backend"], items, dpi,
                           "color" if scan.get("color") != "gray" else "gray",
                           on_done=lambda out: self._figures_extracted(out, ctx), on_error=self._error,
                           on_progress=self._progress)
        else:
            self._set_busy(True, f"Extrayendo {len(items)} imagen(es) de las páginas…")
            self.tasks.run(crop_figures_job, items, on_done=lambda out: self._figures_extracted(out, ctx),
                           on_error=self._error, on_progress=self._progress)

    def _extract_figures_current(self):
        """«Extraer imágenes» de la página seleccionada (recortadas de ella, sin volver a escanear)."""
        p = self.current
        if p is None or self._busy_flag:
            if p is None:
                self._status("Seleccione en el lote la página de la que quiere extraer las imágenes.")
            return
        from .. import figures
        if not figures.available():
            QMessageBox.information(self, APP_NAME, "Falta el modelo de detección de imágenes (PP-DocLayout).")
            return
        self._set_busy(True, "Buscando imágenes en la página…")

        def done(res):
            self._set_busy(False, "")
            self._figures_found([p], res, None, ask=True)
        self.tasks.run(detect_figures_job, [p.raw], on_done=done, on_error=self._error, on_progress=self._progress)

    def _figures_extracted(self, out, ctx):
        self._set_busy(False, "")
        if not out:
            self._status("No se pudo recortar ninguna imagen.")
            return
        from .. import export
        from .book_dialog import file_name, page_meta, safe_name
        info = dict(getattr(self, "book_info", {}) or {})
        from .. import catalog
        book = file_name(info) or "Imágenes extraídas"
        # dentro de la Galería: Libros\<Título - Autor> (carpeta de la galería y del disco a la vez)
        folder = os.path.join(catalog.root(), "Libros", safe_name(book))
        os.makedirs(folder, exist_ok=True)
        formats = ["pdf", "jxl" if export.jxl_available() else "tiff"]
        adj = v39.default_adjustments()
        adj["descreen"] = bool(ctx.get("descreen"))
        groups = {}
        for img, it in out:
            p = it["page"]
            meta = {k: v for k, v in (p.meta or {}).items() if k in ("people", "place", "rights")}
            ref = "«" + info["title"] + "»" if info.get("title") else "libro sin título"
            extra = ", ".join(x for x in (info.get("author"), info.get("publisher"), info.get("date")) if x)
            meta["source"] = f"{ref}{' — ' + extra if extra else ''}, pág. {it['page_no']}"
            meta["title"] = it["caption"] or f"{info.get('title') or 'Libro'}, pág. {it['page_no']}, " \
                                              f"{it['kind']} {it['n']}"
            if it["caption"]:
                meta["description"] = "Pie de imagen: " + it["caption"]
            meta["keywords"] = "imagen de libro"
            meta.update({"book_" + k: v for k, v in info.items()})
            meta["book_page"] = str(it["page_no"])
            pdpi = ctx.get("dpi") or p.dpi
            name = safe_name(f"{book} - pág. {it['page_no']:03d} - {it['kind']} {it['n']}")
            groups.setdefault(name, []).append((img, dict(adj), p.color if p.color != "bw" else "gray", pdpi, None,
                                                meta))
        for name, items in groups.items():
            self._bg_save(save_job, items, folder, name.replace("{", "(").replace("}", ")"), formats,
                          self.quality_sp.value(), False, None, label=f"imagen «{name}»",
                          production=self._production() or {"max_side": 3840},
                          on_done=lambda res, items=items: self._figures_saved(res, items))
        self._status(f"{len(out)} imagen(es) extraída(s); guardando en {folder}…")

    def _save_cover_archive(self, imgs, dpi, color, adj, pages):
        """La portada a resolución de archivo, como una imagen más: master (PDF + JPEG XL) y producción (PNG) en
        la Galería, «Libros / Título - Autor», con los datos del libro."""
        from .. import catalog, export
        from .book_dialog import file_name, safe_name
        info = dict(getattr(self, "book_info", {}) or {})
        book = file_name(info) or "Libro sin título"
        folder = os.path.join(catalog.root(), "Libros", safe_name(book))
        os.makedirs(folder, exist_ok=True)
        formats = ["pdf", "jxl" if export.jxl_available() else "tiff"]
        items = []
        for k, img in enumerate(imgs):
            ref = "«" + info["title"] + "»" if info.get("title") else "libro sin título"
            extra = ", ".join(x for x in (info.get("author"), info.get("publisher"), info.get("date")) if x)
            what = "Portada" if len(imgs) == 1 else ("Portada" if k == 0 else "Contraportada")
            meta = {"title": f"{what} de {ref}",
                    "source": f"{ref}{' — ' + extra if extra else ''}, {what.lower()}",
                    "keywords": "portada, imagen de libro", "book_page": what.lower()}
            if info.get("author"):
                meta["creator"] = info["author"]
            if info.get("publisher"):
                meta["publisher"] = info["publisher"]
            if info.get("date"):
                meta["date"] = info["date"]
            meta.update({"book_" + k2: v for k2, v in info.items()})
            items.append((img, dict(adj), color if color != "bw" else "gray", dpi, None, meta))
        name = safe_name(f"{book} - portada").replace("{", "(").replace("}", ")")
        self._bg_save(save_job, items, folder, name, formats, self.quality_sp.value(), False, None,
                      label="portada (archivo)", production=self._production() or {"max_side": 3840},
                      on_done=lambda res: self._figures_saved(res, items, "Portada guardada para el archivo "
                                                                         f"({dpi} ppp: master + producción)."))
        self._status(f"Portada: copia de archivo a {dpi} ppp guardándose en {folder}; al libro va a "
                     f"{pages[0].dpi if pages else dpi} ppp.")

    def _figures_saved(self, res, items, done_msg="Imagen extraída y guardada (master + producción)."):
        paths = res.get("paths") if isinstance(res, dict) else res
        try:
            from .. import catalog
            for files, it in zip(paths or [], items):
                catalog.add_image_files(files, it[5], it[3])
        except Exception as e:  # noqa: BLE001  (las imágenes ya están guardadas)
            from ..proc import log
            log(f"Catálogo: no se pudieron registrar imágenes extraídas: {e!r}")
        probs = res.get("problems") if isinstance(res, dict) else None
        self._status(done_msg + (" " + "; ".join(probs) if probs else ""))

    def _save_original(self, img, dpi, color, adj, n):
        """Guarda la página general (sin recortar) en «<carpeta>\\Originales», con los mismos formatos."""
        folder = self._out_folder()
        if not folder:
            return
        sub = os.path.join(folder, "Originales")
        os.makedirs(sub, exist_ok=True)
        a = dict(adj, rotate=0, deskew=False, dewarp=False)  # tal como está sobre la cama
        formats = self._formats() or ["tiff"]

        def done(res):
            paths = res["paths"] if isinstance(res, dict) else res
            flat = [p for g in paths for p in g]
            self._status(f"Original de la página ({n} imágenes recortadas) guardado en {sub}")
            from ..proc import log
            log("Original guardado: " + " | ".join(flat))
        self._bg_save(save_job, [(img, a, color, dpi, None, {})], sub, self.pattern_edit.text(), formats,
                      self.quality_sp.value(), False, None, on_done=done, label="original")

    def _stitch_wizard(self, session=None):
        b = self.backend()
        if b is None or self._busy_flag:
            return
        color = self.color_cb.currentData()
        dlg = StitchWizard(self, b, self.tasks, dpi=self.dpi_cb.currentData(),
                           color="gray" if color in ("gray", "bw") else "color", depth=self.depth_cb.currentData())
        if session:  # «Reanudar» de una toma de un escaneo por partes: se abre su sesión en el asistente
            from PySide6.QtCore import QTimer
            QTimer.singleShot(0, lambda: dlg.open_session(session))
        ok = dlg.exec()
        self._update_resume_action()
        if ok and dlg.result_image is not None:
            adj = self.adjust.get()
            adj["deskew"] = False
            pages = self._new_pages([dlg.result_image], dlg.result_dpi, dlg.color_cb.currentData(), adj,
                                    name=f"Unión {Page.counter + 1}", source="stitch")
            # recortada ya en el asistente; «Editar recorte» vuelve a la unión completa con ese recuadro
            pages[0].origin = getattr(dlg, "result_origin", None)
            pages[0].crop_dismissed = True
            # tomas de esta unión: se borran del disco cuando la unión quede guardada definitivamente
            pages[0].tile_dir = getattr(dlg, "session_dir", None)
            self._select_page(pages[0])
            self._status("Fotografía unida agregada al lote. " + " ".join(dlg.result.report[-1:]))
            if self.autosave_chk.isChecked():
                self._save_pages(pages, silent=True)

    def _file_filter(self):
        from .. import importer
        pats = " ".join("*" + e for e in importer.IMPORT_EXTS)
        return f"Escaneos e imágenes ({pats});;PDF (*.pdf);;Todos los archivos (*.*)"

    # ---- diálogos para ELEGIR ORIGINALES: de sólo lectura. El diálogo estándar de Windows permite, sin querer,
    # mover archivos (arrastrar la selección sobre una carpeta), borrarlos (Supr) o renombrarlos; éste no.
    def _safe_dialog(self, title, start, dirs_only=False, accept=None):
        from PySide6.QtCore import QUrl
        dlg = QFileDialog(self, title, start or os.path.expanduser("~"))
        dlg.setOption(QFileDialog.DontUseNativeDialog, True)
        dlg.setOption(QFileDialog.ReadOnly, True)  # sin borrar, renombrar ni crear carpetas
        if dirs_only:
            dlg.setFileMode(QFileDialog.Directory)
            dlg.setOption(QFileDialog.ShowDirsOnly, False)  # se ven los archivos de la carpeta
            dlg.setNameFilter(self._file_filter())
            dlg.setLabelText(QFileDialog.Accept, accept or "Elegir carpeta")
            dlg.setLabelText(QFileDialog.FileName, "Carpeta:")
        else:
            dlg.setFileMode(QFileDialog.ExistingFiles)
            dlg.setNameFilter(self._file_filter())
        home = os.path.expanduser("~")
        side = [home] + [os.path.join(home, n) for n in ("Desktop", "Escritorio", "Pictures", "Documents",
                                                         "Downloads")]
        side += sorted(os.path.join(home, n) for n in os.listdir(home) if n.startswith("OneDrive"))
        side += [f"{c}:\\" for c in "CDEFGHIJ" if os.path.isdir(f"{c}:\\")]  # unidades
        dlg.setSidebarUrls([QUrl.fromLocalFile(p) for p in side if os.path.isdir(p)])
        for v in dlg.findChildren(QAbstractItemView):  # nada de arrastrar archivos dentro del diálogo
            v.setDragEnabled(False)
            v.setDragDropMode(QAbstractItemView.NoDragDrop)
            v.setAcceptDrops(False)
        dlg.resize(900, 560)
        if not dlg.exec():
            return []
        return dlg.selectedFiles()

    def _pick_files(self, title, start=""):
        return self._safe_dialog(title, start)

    def _pick_dir(self, title, start="", accept=None):
        sel = self._safe_dialog(title, start, dirs_only=True, accept=accept)
        return sel[0] if sel else ""

    def _open_images(self):
        files = self._pick_files("Abrir imágenes (sin recortar)", self.settings.value("import_dir", ""))
        if files:
            self._start_import(files, crop=False)

    # ---------------------------------------------------------------- importar escaneos ya hechos
    _import_queue = None
    _import_running = False

    def _build_import_menu(self, tb):
        from PySide6.QtWidgets import QMenu, QToolButton
        m = QMenu(self)
        m.addAction("Carpeta completa (con subcarpetas)…", self._import_folder)
        m.addAction("Archivos sueltos (imágenes, PDF…)…", self._import_files)
        m.addAction("Procesar carpeta en bloque (guardar junto a cada original)…", self._block_folder)
        m.addSeparator()
        self.a_skip_done = m.addAction("Saltar documentos ya procesados")
        self.a_skip_done.setCheckable(True)
        self.a_skip_done.setChecked(self.settings.value("skip_processed", True, type=bool))
        self.a_skip_done.toggled.connect(lambda on: self.settings.setValue("skip_processed", on))
        self.a_skip_done.setToolTip("Al volver a cargar una carpeta, se omiten las páginas cuyos recortes ya "
                                    "se guardaron (aunque la carpeta se haya movido o renombrado)")
        self.a_join_pdf = m.addAction("Unir todas las imágenes en un solo PDF")
        self.a_join_pdf.setCheckable(True)
        self.a_join_pdf.setChecked(self.settings.value("join_pdf", False, type=bool))
        self.a_join_pdf.toggled.connect(lambda on: self.settings.setValue("join_pdf", on))
        self.a_join_pdf.setToolTip("Al terminar la importación, todas las imágenes recortadas (en orden) en un "
                                   "único PDF, además de lo que se guarde por separado")
        m.addSeparator()
        m.addAction("Ver registro de procesados", self._show_processed_log)
        m.addAction("Olvidar registro de procesados…", self._forget_processed)
        self._import_menu_widget = m
        b = tb.widgetForAction(self.a_import)
        if isinstance(b, QToolButton):
            b.setMenu(m)
            b.setPopupMode(QToolButton.MenuButtonPopup)  # clic: carpeta · flecha: más opciones

    def _import_menu(self):
        w = self._tb.widgetForAction(self.a_import)
        self._import_menu_widget.exec(w.mapToGlobal(w.rect().bottomLeft()) if w else QCursor.pos())

    def _show_processed_log(self):
        from .. import processed
        p = processed.csv_path()
        n = processed.REGISTRY.count()
        if not os.path.exists(p):
            QMessageBox.information(self, APP_NAME, "Todavía no hay documentos procesados registrados.\n\n"
                                    "Una página queda registrada cuando sus recortes se guardan.")
            return
        self._status(f"Registro de procesados: {n} página(s) · {p}")
        os.startfile(p)

    def _forget_processed(self):
        from .. import processed
        n = processed.REGISTRY.count()
        if QMessageBox.question(self, APP_NAME, f"¿Olvidar las {n} página(s) registradas como procesadas?\n\n"
                                "Al volver a importar, se procesarán de nuevo. (No se borra ningún archivo; "
                                "el historial legible procesados.csv se conserva.)") == QMessageBox.Yes:
            processed.REGISTRY.forget()
            self._status("Registro de procesados vaciado.")

    # ---------------------------------------------------------------- proceso en bloque
    _block_files = None  # {ruta original: nº de páginas}

    def _block_folder(self):
        """Carpeta ya dividida en subcarpetas: todo se procesa solo, y en CADA subcarpeta los recortes se guardan
        en una carpeta por tipo (PDF, PNG, JXL…) y los originales pasan a «Originales» (al terminar cada uno)."""
        if not self._formats():
            QMessageBox.information(self, APP_NAME, "Marque al menos un formato en Salida → Formatos.")
            return
        d = self._pick_dir("Procesar en bloque: elija la carpeta principal (con sus subcarpetas)",
                           self.settings.value("import_dir", ""), accept="Procesar en bloque")
        if d:
            self.settings.setValue("import_dir", d)
            self._start_import([d], crop="block")

    def _block_move_originals(self, pages):
        """Mueve a «<su carpeta>\\Originales» cada original cuyas páginas YA están todas guardadas (y registradas).
        Nunca sobrescribe; si algo falla, el original se queda donde estaba."""
        from .. import export
        from ..processed import REGISTRY
        from ..proc import log
        files = self._block_files or {}
        touched = {p.unit[0] for p in pages if getattr(p, "block_dest", None) and getattr(p, "unit", None)}
        moved = {}
        for src in touched:
            total = files.get(src)
            if not total or not os.path.isfile(src):
                continue
            if not all(REGISTRY.is_done(src, i) for i in range(total)):
                continue  # aún faltan páginas de este documento
            dst_dir = os.path.join(os.path.dirname(src), "Originales")
            try:
                os.makedirs(dst_dir, exist_ok=True)
                stem, ext = os.path.splitext(os.path.basename(src))
                dst = export.unique_base(dst_dir, stem, [ext]) + ext
                import shutil
                shutil.move(src, dst)
                moved[src] = dst
                files.pop(src, None)
                log(f"Bloque: original movido a Originales: {src} -> {dst}")
            except OSError as e:
                log(f"Bloque: NO se pudo mover {src}: {e!r} (se queda donde estaba)")
        for p in self._pages() + list(pages):  # las páginas siguen apuntando a su original
            u = getattr(p, "unit", None)
            if u and u[0] in moved:
                p.unit = (moved[u[0]],) + tuple(u[1:])
                p.source = moved[u[0]]
                if p.origin and p.origin.get("file") == u[0]:
                    p.origin = dict(p.origin, file=moved[u[0]])
        return moved

    _join = None  # PDF único de la importación en curso: {"parts", "dir", "name", "block"}

    def _finish_join(self):
        j = self._join
        if not j:
            return
        if self._busy_flag or self.tasks.busy or self.saves_pending:  # (aún guardando): reintentar
            QTimer.singleShot(400, self._finish_join)
            return
        self._join = None
        if not j["parts"]:
            return
        from ..proc import log
        os.makedirs(j["dir"], exist_ok=True)
        if j["block"]:
            export.mark_output_dir(j["dir"])
        path = export.unique_base(j["dir"], j["name"], [".pdf"]) + ".pdf"
        n = len(j["parts"])
        self._set_busy(True, f"Uniendo {n} imágenes en un solo PDF…")

        def done(res):
            self._set_busy(False, f"PDF único con {res['n']} imágenes: {res['path']}{res['note']}")
            log(f"PDF único de la importación ({res['n']} imágenes): {res['path']}{res['note']}")
            self.last_join_pdf = res["path"]
        self.tasks.run(join_pdf_job, j["parts"], path, self.quality_sp.value(), self._ocr_opts(),
                       on_done=done, on_error=self._error, on_progress=self._progress)

    def _block_summary(self):
        probs = getattr(self, "_block_problem_list", [])
        self._block_problem_list = []
        left = [f for f in (self._block_files or {}) if os.path.isfile(f)]
        if not probs and not left:
            self._status("Proceso en bloque terminado: todo guardado y los originales en «Originales».")
            return
        msg = "Proceso en bloque terminado, con avisos."
        if left:
            msg += (f"\n\n{len(left)} original(es) NO se movieron porque no se guardaron todos sus formatos "
                    "(siguen en su carpeta; al repetir el bloque se reintentan):\n"
                    + "\n".join("• " + os.path.basename(f) for f in left[:10]))
        if probs:
            uniq = list(dict.fromkeys(probs))
            msg += "\n\nAvisos:\n" + "\n".join("• " + p[:150] for p in uniq[:8])
        QMessageBox.warning(self, APP_NAME, msg)

    def _import_files(self):
        files = self._pick_files("Importar escaneos (recorte y enderezado automáticos)",
                                 self.settings.value("import_dir", ""))
        if files:
            self.settings.setValue("import_dir", os.path.dirname(files[0]))
            self._start_import(files)

    def _import_folder(self):
        d = self._pick_dir("Importar una carpeta de escaneos: entre en ella (o selecciónela) y pulse «Importar esta "
                           "carpeta»", self.settings.value("import_dir", ""), accept="Importar esta carpeta")
        if d:
            self.settings.setValue("import_dir", d)
            self._start_import([d])

    def _start_import(self, paths, crop=True):
        """Añade archivos/carpetas a la cola de importación y empieza (o sigue) por lotes de 100 páginas."""
        if self._busy_flag:
            QMessageBox.information(self, APP_NAME, "Espere a que termine la tarea en curso.")
            return
        self._pending_roots = list(paths)
        self._set_busy(True, "Buscando escaneos…")
        self.tasks.run(expand_job, list(paths), on_done=lambda units: self._enqueue(units, crop),
                       on_error=self._error, on_progress=self._progress)

    def _enqueue(self, units, crop):
        from .. import importer
        from ..proc import log
        self._set_busy(False)
        if units:
            files = sorted({u[0] for u in units})
            log(f"Importación ({'con' if crop else 'sin'} recorte): {len(files)} archivo(s) originales, sólo "
                "lectura: " + " | ".join(files))
        if not units:
            self._status("No se encontraron escaneos compatibles en lo seleccionado.")
            QMessageBox.information(self, APP_NAME, "No se encontraron imágenes ni PDF compatibles.")
            return
        skipped = 0
        if crop and self.a_skip_done.isChecked():
            from ..processed import REGISTRY
            keep = [u for u in units if not REGISTRY.is_done(u[0], u[1])]
            skipped = len(units) - len(keep)
            units = keep
            if skipped:
                log(f"Importación: {skipped} página(s) ya procesadas antes; se omiten.")
            if not units:
                self._status(f"Todo ya estaba procesado ({skipped} página(s)); no hay nada nuevo que importar.")
                QMessageBox.information(self, APP_NAME, f"Las {skipped} página(s) ya se habían procesado y guardado "
                                        "antes.\n\nPara procesarlas de nuevo, desactive «Saltar documentos ya "
                                        "procesados» en la flecha del botón Importar.")
                return
        self._last_skipped = skipped
        if crop == "block":
            from .. import export
            dirs = sorted({os.path.dirname(u[0]) for u in units})
            n_files = len({u[0] for u in units})
            fmts = ", ".join(export.TYPE_DIRS.get(f, f.upper()) for f in self._formats())
            if QMessageBox.question(
                    self, APP_NAME,
                    f"Procesar en bloque {len(units)} página(s) de {n_files} archivo(s) en {len(dirs)} carpeta(s)"
                    + (f" ({skipped} ya procesadas se omiten)" if skipped else "") + ".\n\n"
                    f"En cada carpeta:\n• los recortes se guardan en carpetas por tipo: {fmts}\n"
                    "• cada original se MUEVE a «Originales» en cuanto todas sus páginas estén guardadas "
                    "(si algo falla, se queda donde está)\n\nSe procesa y guarda todo solo, por lotes de 100. "
                    "¿Empezar?") != QMessageBox.Yes:
                self._status("Proceso en bloque cancelado.")
                return
            if self._block_files is None:
                self._block_files = {}
            for u in units:
                self._block_files[u[0]] = u[2]
        if crop and self.a_join_pdf.isChecked() and self._join is None:
            roots = getattr(self, "_pending_roots", []) or []
            one = roots[0] if len(roots) == 1 else ""
            name = (os.path.basename(one.rstrip("\\/")) if os.path.isdir(one)
                    else os.path.splitext(os.path.basename(one))[0] if one
                    else "Importación " + _dt.datetime.now().strftime("%Y-%m-%d %H%M"))
            if crop == "block" and os.path.isdir(one):
                dest = os.path.join(one, "PDF")  # junto a la carpeta principal (carpeta marcada: no se reimporta)
            else:
                dest = self.folder_edit.text().strip() or os.path.join(os.path.expanduser("~"), "Pictures",
                                                                       "ScanStudio")
            self._join = {"parts": [], "dir": dest, "name": name or "Importación", "block": crop == "block"}
        if self._import_queue is None:
            self._import_queue = []
        self._import_queue += [(u, crop) for u in units]
        n_files = len({u[0] for u in units})
        extra = len(self._import_queue) - importer.BATCH_LIMIT
        self._status(f"{len(units)} página(s) de {n_files} archivo(s) en la cola de importación"
                     + (f" ({skipped} ya procesadas, omitidas)" if skipped else "")
                     + (f"; se procesan por lotes de {importer.BATCH_LIMIT}." if extra > 0 else "."))
        self._update_queue_ui()
        if not self._import_running:
            self._next_import_batch()

    def _next_import_batch(self):
        from .. import importer
        q = self._import_queue or []
        if not q or self._busy_flag:
            self._update_queue_ui()
            return
        crop = q[0][1]
        batch = []
        while q and len(batch) < importer.BATCH_LIMIT and q[0][1] == crop:
            batch.append(q.pop(0)[0])
        self._import_running = True
        self._update_queue_ui()
        mode = self.area_cb.currentData()
        mode = "book" if mode == "book" else "multi"  # todas las fotos que haya en cada página
        self._set_busy(True, f"Importando {len(batch)} página(s)…")
        # importar = recorte + giro/enderezado SIEMPRE (es su propósito); «Abrir» (crop=False) los deja tal cual
        orient = True if crop else False
        if getattr(self, "_import_orient_override", None) is not None:  # (pruebas: más rápido sin OCR/caras)
            orient = self._import_orient_override
        join_q = self.quality_sp.value() if (self._join is not None and crop) else None
        self.tasks.run(import_job, batch, mode, orient, crop, join_q=join_q,
                       on_done=lambda res: self._import_done(res, crop), on_error=self._import_error,
                       on_progress=self._progress)

    def _import_error(self, msg):
        self._import_running = False
        self._error(msg)
        self._update_queue_ui()

    def _import_done(self, res, crop):
        done, failed, rest = res
        # los originales sólo se leen; si alguno ya no está (otro programa, sincronización, el explorador),
        # se avisa EN SEGUIDA y queda registrado, para poder recuperarlo a tiempo
        gone = sorted({d[0] for d in done if not os.path.exists(d[0])})
        if gone:
            from ..proc import log
            log("AVISO: originales que ya no están en su carpeta tras importar: " + " | ".join(gone))
            QMessageBox.warning(self, APP_NAME, "Atención: estos originales ya no están en su carpeta (ScanStudio "
                                "sólo los lee; revise la Papelera o la papelera de OneDrive):\n\n"
                                + "\n".join(gone[:20]))
        if rest:  # cancelado: lo que faltaba vuelve al principio de la cola
            self._import_queue[:0] = [(u, crop) for u in rest]
        pages, multi = [], 0
        for row in done:
            path, idx, total, label, imgs, dpi, warn = row[:7]
            if len(row) > 7 and row[7] and self._join is not None:
                self._join["parts"] += row[7]
            color = "color" if imgs and imgs[0].ndim == 3 else "gray"
            names = [label] if len(imgs) == 1 else [f"{label} · {k + 1}" for k in range(len(imgs))]
            multi += len(imgs) > 1
            origins = getattr(imgs, "origins", None) or [None] * len(imgs)
            stem0, ext0 = os.path.splitext(os.path.basename(path))
            if crop == "block":  # otro original con el mismo nombre en la carpeta (album.jpg y album.png)
                from .. import importer as _imp
                twins = [n for n in os.listdir(os.path.dirname(path) or ".")
                         if os.path.splitext(n)[0] == stem0 and n != os.path.basename(path) and _imp.is_supported(n)]
                if twins:
                    stem0 += "_" + ext0.lstrip(".").lower()
            stem = stem0 + (f"_p{idx + 1:02d}" if total > 1 else "")
            for kk, (img, name, o) in enumerate(zip(imgs, names, origins)):
                one = Crops([img])
                one.origins = [o] if o else None
                p = self._new_pages(one, dpi, color, v39.default_adjustments(), name=name, source=path)[0]
                p.crop_dismissed = crop  # ya está recortada: no volver a proponer recorte
                p.unit = (path, idx, total) if crop else None  # para el registro de procesados
                if crop == "block":
                    p.block_dest = {"dir": os.path.dirname(path),
                                    "base": stem + (f"_{kk + 1}" if len(imgs) > 1 else "")}
                pages.append(p)
        left = len(self._import_queue or [])
        sk, self._last_skipped = getattr(self, "_last_skipped", 0), 0
        msg = (f"Importadas {len(pages)} imagen(es) de {len(done)} página(s)"
               + (f" · {sk} ya procesadas, omitidas" if sk else "")
               + (f" ({multi} con varias fotos, separadas)" if multi else "")
               + (f" · {len(failed)} no se pudieron leer" if failed else "")
               + (f" · {left} en cola" if left else "") + ".")
        self._import_running = False
        self._set_busy(False, msg)
        if pages:
            self._select_page(pages[0])
        if failed:
            from ..proc import log
            log("Importación, archivos ilegibles: " + " | ".join(f"{a}: {b}" for a, b in failed))
            QMessageBox.warning(self, APP_NAME, "No se pudieron leer:\n\n" + "\n".join(
                f"• {a}: {b}" for a, b in failed[:15]) + (f"\n… y {len(failed) - 15} más" if len(failed) > 15 else ""))
        self._update_queue_ui()
        if rest:
            return  # cancelado por el usuario: no seguir solo
        last = not left
        if (self.autosave_chk.isChecked() or crop == "block") and pages:
            # guardado automático (o en bloque): se guarda el lote y, si queda cola, sigue solo con el siguiente
            self._save_pages(pages, silent=True, after=self._auto_next_batch if left else
                             (self._finish_join if self._join is not None else None))
        elif last and self._join is not None:
            QTimer.singleShot(0, self._finish_join)

    def _auto_next_batch(self):
        """Con guardado automático: libera de la lista las páginas importadas YA GUARDADAS (están en la carpeta
        de salida) para que la memoria no crezca sin límite, y continúa con el siguiente lote de la cola."""
        done = [p for p in self._pages() if p.saved_path and os.path.isfile(p.source or "")]
        for p in done:
            it = self._item_for(p)
            if it is not None:
                self.batch.takeItem(self.batch.row(it))
        if done:
            self._undo.clear()
            self._redo.clear()
            self._update_undo_actions()
            self.current = None
            QTimer.singleShot(300, self._sweep_temps)
        self._next_import_batch()

    def _clear_import_queue(self):
        n = len(self._import_queue or [])
        if n and QMessageBox.question(self, APP_NAME, f"¿Quitar de la cola las {n} página(s) pendientes?") \
                == QMessageBox.Yes:
            self._import_queue = []
            self._status("Cola de importación vaciada.")
            if self._join is not None:  # lo ya importado se une igualmente en el PDF único
                QTimer.singleShot(0, self._finish_join)
        self._update_queue_ui()

    def _update_queue_ui(self):
        from .. import importer
        n = len(self._import_queue or [])
        show = n > 0
        self.queue_btn.setVisible(show)
        self.queue_clear_btn.setVisible(show)
        nxt = min(n, importer.BATCH_LIMIT)
        self.queue_btn.setText(f"Siguiente lote ({nxt})")
        self.queue_btn.setToolTip(f"{n} página(s) en la cola de importación. Importar las siguientes {nxt}.")
        self.queue_btn.setEnabled(not self._import_running)
        self._update_count()

    def _opened(self, items):
        self._set_busy(False, f"{len(items)} imagen(es) abiertas.")
        last = None
        for path, img, dpi in items:
            color = "color" if img.ndim == 3 else "gray"
            last = self._new_pages([img], dpi, color, v39.default_adjustments(), name=os.path.basename(path),
                                   source=path)[0]
        if last:
            self._select_page(last)

    # ---------------------------------------------------------------- lote
    def _pages(self):
        return [self.batch.item(i).data(Qt.UserRole) for i in range(self.batch.count())]

    # ---------------------------------------------------------------- menú principal
    def _in_home(self):
        return self.stack.currentWidget() is self.home

    def _show_home(self):
        if self._crop_edit:
            self._cancel_crop_edit()
        if getattr(self, "_split_edit", None):
            self._cancel_split_book()
        for d in (self.left_dock, self.right_dock, self.batch_dock):
            d.hide()
        self._tb.hide()
        self.home.apply_theme(self.t)
        self.stack.setCurrentWidget(self.home)
        n = self.batch.count()
        self.home.ws_btn.setText(f"Volver al lote ({n} página{'s' if n != 1 else ''})" if n else
                                 "Ir al espacio de trabajo")

    def _show_workspace(self):
        if not self._in_home():
            return
        self.stack.setCurrentIndex(1)
        self._tb.show()
        for d in (self.left_dock, self.right_dock, self.batch_dock):
            d.show()

    def _preset_by_area(self, area):
        return next((i for i, p in enumerate(v39.PRESETS) if p.area == area), -1)

    def _home_choice(self, key):
        if key in ("convert", "compress"):  # ventana propia: el menú sigue debajo
            (self._convert_files if key == "convert" else self._compress_files)()
            return
        self._show_workspace()
        if key in ("scan", "book", "multi"):
            cur = self._base_preset().area if self.preset_cb.currentIndex() >= 0 else ""
            idx = (self._preset_by_area(key) if key != "scan" else
                   (self.preset_cb.currentIndex() if cur not in ("book", "multi") else self._preset_by_area("auto")))
            if idx >= 0:
                self.preset_cb.setCurrentIndex(idx)
            what = {"scan": "el documento o la foto", "book": "el libro abierto, boca abajo",
                    "multi": "las fotos (separadas ≥ 5 mm)"}[key]
            if key == "book" and self.book_series_chk.isChecked() and self.series is None:
                self._series_start("book")
            self._status(f"Coloque {what} sobre el cristal y pulse «Vista previa» (F5) para ajustar el recorte; "
                         "luego «Escanear» (F6).")
        elif key == "stitch":
            self._stitch_wizard()
        elif key == "series":
            self._series_start("series")
        elif key == "edit":
            self._open_images()
        elif key == "import":
            self._import_folder()

    def _add_page(self, page):
        self._show_workspace()
        it = QListWidgetItem(page.name)
        it.setData(Qt.UserRole, page)
        it.setToolTip(page.size_text())
        self.batch.addItem(it)
        self._update_thumb(page, it)
        return page

    def _item_for(self, page):
        for i in range(self.batch.count()):
            if self.batch.item(i).data(Qt.UserRole) is page:
                return self.batch.item(i)
        return None

    def _update_thumb(self, page, item=None, img=None):
        item = item or self._item_for(page)
        if item is None:
            return
        src = img if img is not None else page.small
        pm = QPixmap.fromImage(to_qimage(src, 320))
        if getattr(page, "ocr", None):
            pm = self._ocr_badge(pm, getattr(page, "ocr", None))
        item.setIcon(QIcon(pm))
        item.setText(("✓ " if page.saved_path else "") + page.name)
        item.setToolTip(page.size_text() + (f"\n{page.saved_path}" if page.saved_path else ""))

    def _ocr_badge(self, pm, res, full=False):
        """Distintivo «T» (texto reconocido) en la esquina de la miniatura; naranja si hay palabras dudosas."""
        from PySide6.QtGui import QPainter, QColor, QFont
        from .. import ocr_combo
        pm = QPixmap(pm)
        d = pm.width() - 2 if full else max(22, int(min(pm.width(), pm.height()) * 0.24))
        doubt = ocr_combo.stats(res)["doubt"] and not res.get("edited")
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#E8890C" if doubt else "#1F8F4E"))
        r = (pm.rect().adjusted(1, 1, -1, -1) if full else
             pm.rect().adjusted(pm.width() - d - 3, 3, -3, -(pm.height() - d - 3)))
        p.drawRoundedRect(r, d * 0.25, d * 0.25)
        p.setPen(QColor("white"))
        f = QFont()
        f.setBold(True)
        f.setPixelSize(int(d * 0.62))
        p.setFont(f)
        p.drawText(r, Qt.AlignCenter, "T")
        p.end()
        return pm

    def _select_page(self, page):
        it = self._item_for(page)
        if it:
            self.batch.setCurrentItem(it)

    def _page_selected(self, item, _prev=None):
        if item is None:
            return
        self._crop_edit = None
        if self._split_edit:
            self._split_edit = None
            self.view.set_split(None)
            self._hide_suggestion()
        page = item.data(Qt.UserRole)
        self.current = page
        self.adjust_target.setText(page.name + (" · color fijado" if page.color_ref else ""))
        self.adjust.set(page.adj)
        self.meta_panel.set(page.meta)
        self.color_cb.blockSignals(True)
        self.color_cb.setCurrentIndex(max(0, self.color_cb.findData(page.color)))
        self.color_cb.blockSignals(False)
        self.view.set_image(page.small, bed_mode=False)
        self._status(page.size_text() + (f" · guardado en {page.saved_path}" if page.saved_path else ""))
        self._suggest_for_page(page)
        self._refresh_overlays()
        self._adjust_changed()

    def _delete_pages(self):
        items = self.batch.selectedItems() or ([self.batch.currentItem()] if self.batch.currentItem() else [])
        if items:
            self._push_undo(f"Eliminar {len(items)} página(s)")
        for it in items:
            page = it.data(Qt.UserRole)
            if not page.saved_path and QMessageBox.question(
                    self, APP_NAME, f"«{page.name}» no está guardada. ¿Eliminarla?") != QMessageBox.Yes:
                continue
            if self._suggest_ctx and self._suggest_ctx[1] is page:
                self._hide_suggestion()
            self.batch.takeItem(self.batch.row(it))
        if self.batch.count() == 0:
            self._show_preview()
        QTimer.singleShot(300, self._sweep_temps)

    def _apply_to_all(self):
        self._push_undo("Aplicar ajustes a todas")
        adj = self.adjust.get()
        ref = self._active_ref()
        for p in self._pages():
            p.adj = dict(adj)
            if ref is not None:
                p.color_ref = ref
        self._status("Ajustes aplicados a todas las páginas del lote"
                     + (" con la referencia de color fijada." if ref is not None else "."))

    def _rotate(self, deg):
        if self.current is None:
            return
        self._push_undo("Girar")
        a = self.adjust.get()
        a["rotate"] = (a["rotate"] + deg) % 360
        self.adjust.set(a)
        self.current.adj = dict(a)  # un solo paso de deshacer (no otro por «ajustes»)
        self._adjust_changed()

    def _reset_adjust(self):
        if self.current is not None:
            self._push_undo("Restablecer ajustes")
        self.adjust.set(self._base_preset().adj() if self.current is None
                        else v39.default_adjustments())
        if self.current is not None:
            self.current.adj = self.adjust.get()
        self._adjust_changed()

    # ---------------------------------------------------------------- vista con ajustes
    def _adjust_changed(self):
        adj = self.adjust.get()
        self._gen += 1
        gen = self._gen
        if self.current is not None:
            p = self.current
            if adj != p.adj and not self._restoring:
                self._push_undo("Ajustes de imagen")
            p.adj = adj
            import weakref
            # referencia débil: una vista previa pendiente no debe retener la página (ni su escaneo en disco)
            self._run_preview(process_job, p.small, adj, p.color, p.small_dpi, gen, p.color_ref,
                              on_done=lambda r, ref=weakref.ref(p): ref() is not None and self._processed(r, ref()))
        elif self.preview_img is not None:
            a = dict(adj)
            a["deskew"] = False
            a["rotate"] = 0
            self._run_preview(process_job, self.preview_img, a, self.color_cb.currentData(), v39.PREVIEW_DPI, gen,
                              self._active_ref(), on_done=lambda r: self._processed(r, None))

    def _run_preview(self, fn, *args, on_done):
        """Un solo cálculo de vista previa a la vez; si llegan más mientras tanto, sólo se hace el último."""
        if self._preview_busy:
            self._preview_pending = (fn, args, on_done)
            return
        self._preview_busy = True

        def done(res):
            self._preview_busy = False
            on_done(res)
            self._next_preview()

        def fail(msg):
            self._preview_busy = False
            self._status(msg)
            self._next_preview()
        self.tasks.run(fn, *args, on_done=done, on_error=fail)

    def _next_preview(self):
        if self._preview_pending:
            fn, args, cb = self._preview_pending
            self._preview_pending = None
            self._run_preview(fn, *args, on_done=cb)

    def _processed(self, res, page):
        if self.a_compare.isChecked() or self._crop_edit:
            return
        gen, img = res
        if gen != self._gen or page is not self.current:
            return
        if page is None:
            self.view.set_image(img, bed_mode=True, keep_view=True, rotation=self._preview_rot)
            self._refresh_overlays()
        else:
            self.view.set_image(img, bed_mode=False, keep_view=True)
            self._refresh_overlays()
            self._update_thumb(page, img=img)

    def _zoom_100(self):
        if self.current is not None:
            self.view.zoom_100(self.current.raw.shape[1] / max(1, self.current.small.shape[1]))
        else:
            self.view.zoom_100()

    # ---------------------------------------------------------------- guardar
    def _out_folder(self):
        folder = self.folder_edit.text().strip()
        if not folder:
            self._choose_folder()
            folder = self.folder_edit.text().strip()
        if folder:
            os.makedirs(folder, exist_ok=True)
        return folder

    def _choose_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Carpeta de salida", self.folder_edit.text())
        if d:
            self.folder_edit.setText(d)

    def _items(self, pages, overwrite=()):
        """overwrite: páginas que se guardan ENCIMA de su archivo anterior (mismo nombre)."""
        out = []
        for p in pages:
            it = (p.raw, p.adj, p.color, p.dpi, p.color_ref, dict(p.meta))
            if getattr(p, "block_dest", None):
                it += (p.block_dest,)
            elif p in overwrite and p.saved_path:
                it += ({"overwrite": os.path.splitext(p.saved_path)[0]},)
            out.append(it)
        return out

    @staticmethod
    def _page_sig(p):
        """Huella de lo que se guarda de una página: si cambia después de guardar, la página está modificada."""
        import json
        return (id(p.raw), tuple(p.raw.shape), json.dumps(p.adj, sort_keys=True, default=str),
                json.dumps(p.meta, sort_keys=True, default=str), p.color, id(p.color_ref))

    def _modified_since_save(self, p):
        return bool(p.saved_path) and getattr(p, "saved_sig", None) != self._page_sig(p)

    def _save_selected(self):
        items = self.batch.selectedItems() or ([self.batch.currentItem()] if self.batch.currentItem() else [])
        pages = [i.data(Qt.UserRole) for i in items]
        if not pages:
            QMessageBox.information(self, APP_NAME, "Seleccione una o más páginas del lote.")
            return
        self._save_pages(pages)

    def _save_all(self):
        pages = self._pages()
        if pages:
            self._save_pages(pages)

    def _save_pages(self, pages, silent=False, after=None):
        folder = self._out_folder()
        if not folder:
            return
        formats = self._formats()
        if not formats:
            QMessageBox.information(self, APP_NAME, "Marque al menos un formato en Salida → Formatos.")
            return
        # ya guardadas y sin cambios: no se vuelven a guardar (no se duplican)
        plain = [p for p in pages if not getattr(p, "block_dest", None)]
        same = [p for p in plain if p.saved_path and getattr(p, "save_complete", True)
                and not self._modified_since_save(p) and getattr(p, "saved_sig", None) is not None]
        pages = [p for p in pages if p not in same]
        if not pages:
            self._status("Ya está guardado y no tiene cambios: no se crea otra copia.")
            if not silent:
                QMessageBox.information(self, APP_NAME, "Ya está guardado y no tiene cambios desde entonces "
                                        "(no se crea otra copia):\n\n" + "\n".join(p.saved_path for p in same[:6]))
            if after:
                QTimer.singleShot(0, after)
            return
        changed = [p for p in pages if not getattr(p, "block_dest", None) and self._modified_since_save(p)]
        overwrite = set()
        if not silent:
            ask_meta = self.settings.value("guardar/pedir_datos", True, type=bool)
            if ask_meta or changed:
                from .save_dialog import SaveDialog
                first = pages[0].meta if pages else {}
                dlg = SaveDialog(self, len(pages), folder, formats, first, [p.saved_path for p in changed], ask_meta)
                if dlg.exec() != QDialog.Accepted:
                    self._status("Guardado cancelado.")
                    return
                self.settings.setValue("guardar/pedir_datos", dlg.ask_chk.isChecked())
                if ask_meta:
                    new = dlg.meta()
                    edited = {k: v for k, v in new.items() if v != first.get(k, "")}
                    for p in pages:
                        for k, v in edited.items():
                            if v:
                                p.meta[k] = v
                            else:
                                p.meta.pop(k, None)
                    if self.current in pages:
                        self.meta_panel.set(self.current.meta)
                if dlg.overwrite_chosen():
                    overwrite = set(changed)
        for p in pages:  # qué debe existir al terminar (para saber si se guardó TODO)
            p.want_exts = [export.FORMATS[f] for f in formats]
        n = len(pages)
        self._bg_save(save_job, self._items(pages, overwrite), folder, self.pattern_edit.text(), formats,
                      self.quality_sp.value(), False, self._ocr_opts(pages) if "pdf" in formats else None,
                      label=f"{n} página{'s' if n != 1 else ''}", production=self._production(),
                      on_done=lambda paths: (self._saved(paths, pages, silent, after=after) if after
                                             else self._saved(paths, pages, silent)))

    def _mark_processed(self, pages):
        """Una página de un documento importado queda «procesada» cuando TODAS las imágenes que salieron de ella
        (las que siguen en el lote) están guardadas."""
        from ..processed import REGISTRY
        units = {}
        for p in list(self._pages()) + list(pages):
            u = getattr(p, "unit", None)
            if u:
                units.setdefault(u, {})[id(p)] = p
        items = []
        for u, group in units.items():
            ps = list(group.values())
            if any(getattr(p, "unit_marked", False) for p in ps) or not any(p in pages for p in ps):
                continue
            if all(p.saved_path and getattr(p, "save_complete", True) for p in ps):
                items.append((u[0], u[1], u[2], [x for p in ps for x in getattr(p, "saved_paths", [p.saved_path])]))
                for p in ps:
                    p.unit_marked = True
        if items:
            REGISTRY.mark_many(items)

    def _formats(self):
        return [k for k, cb in self.format_checks.items() if cb.isChecked()]

    def _export_pdf(self, pages=None, after=None, doc_meta=None, doc_name=None):
        pages = pages if pages else self._pages()
        if not pages:
            QMessageBox.information(self, APP_NAME, "El lote está vacío.")
            return
        folder = self._out_folder()
        if not folder:
            return
        self._bg_save(save_job, self._items(pages), folder, self.pattern_edit.text(), ["pdf"], self.quality_sp.value(),
                      True, self._ocr_opts(pages), label=f"PDF de {len(pages)} páginas",
                      on_done=lambda paths: self._saved(paths, pages, False, True, after=after),
                      doc_meta=dict(doc_meta if doc_meta is not None else pages[0].meta), doc_name=doc_name)

    # ---------------------------------------------------------------- guardado en segundo plano
    _bg_queue = None
    _bg_running = False

    @property
    def saves_pending(self):
        return len(self._bg_queue or []) + (1 if self._bg_running else 0)

    def _bg_save(self, fn, *args, on_done=None, label="", **kw):
        """Encola un guardado: se hacen de uno en uno en segundo plano, SIN bloquear escanear ni editar.
        Usan su propia señal de cancelación (el «Cancelar» de un escaneo no los interrumpe)."""
        if self._bg_queue is None:
            self._bg_queue = []
        self._bg_queue.append((fn, args, kw, on_done, label))
        self._bg_update()
        self._bg_next()

    def _bg_next(self):
        if self._bg_running or not self._bg_queue:
            self._bg_update()
            return
        fn, args, kw, on_done, label = self._bg_queue.pop(0)
        self._bg_running = True
        self._bg_label = label

        def wrapped(*a, progress=None, **k):
            from ..proc import SAVE_CANCEL, use_cancel
            use_cancel(SAVE_CANCEL)
            return fn(*a, progress=progress, **k)
        wrapped.__name__ = getattr(fn, "__name__", "guardado")

        def done(res):
            self._bg_running = False
            try:
                if on_done:
                    on_done(res)
            finally:
                self._bg_next()

        def fail(msg):
            from ..proc import SAVE_CANCEL, log
            self._bg_running = False
            self._bg_last_error = msg
            if "cancel" in msg.lower():
                self._status("Guardado cancelado.")
                if not self._bg_queue:
                    SAVE_CANCEL.clear()
                self._bg_next()
                return
            log(f"Guardado en segundo plano falló ({label}): {msg}")
            self._status("No se pudo guardar: " + msg)
            self._bg_next()
            QMessageBox.warning(self, APP_NAME, f"No se pudo guardar ({label}):\n\n{msg}")
        self.tasks.run(wrapped, *args, on_done=done, on_error=fail, on_progress=self._bg_progress, **kw)
        self._bg_update()

    def _cancel_saves(self):
        """Cancela el guardado en curso y los pendientes (lo ya escrito se queda)."""
        from ..proc import SAVE_CANCEL
        n = len(self._bg_queue or [])
        self._bg_queue = []
        if self._bg_running:
            SAVE_CANCEL.set()
        self._status(f"Cancelando el guardado en curso" + (f" y {n} pendiente(s)…" if n else "…"))
        self._bg_update()

    def _bg_progress(self, msg, frac=-1.0):
        n = self.saves_pending
        pct = f" {int(frac * 100)} %" if frac >= 0 else ""
        self.bg_lbl.setText(f"💾 {msg[:70]}{pct}" + (f" · {n - 1} más en cola" if n > 1 else ""))
        self.bg_lbl.setVisible(True)
        self.bg_cancel_btn.setVisible(True)

    def _bg_update(self):
        n = self.saves_pending
        if n:
            self.bg_lbl.setText(f"💾 Guardando en segundo plano ({getattr(self, '_bg_label', '')})"
                                + (f" · {n - 1} más en cola" if n > 1 else ""))
        self.bg_lbl.setVisible(bool(n))
        self.bg_cancel_btn.setVisible(bool(n))

    # ---------------------------------------------------------------- temporales de lo ya guardado
    _to_release = frozenset()

    def _note_saved_temps(self, p):
        """Si la página está guardada en TODOS los formatos pedidos, sus temporales (escaneo en disco, origen,
        tomas de una unión por partes) pasan a la lista de borrado."""
        if not (getattr(p, "saved_path", None) and getattr(p, "save_complete", True)):
            return
        from .. import tempclean
        files = tempclean.array_files(getattr(p, "raw", None), (getattr(p, "origin", None) or {}).get("src"))
        td = getattr(p, "tile_dir", None)
        if td and tempclean.is_managed(td):
            files.add(os.path.abspath(td))
        if files:
            self._to_release = set(self._to_release) | files

    def _sweep_temps(self):
        """Borra los temporales de archivos ya guardados que ya nadie usa (los que siguen abiertos, p. ej. de una
        página que sigue en el lote, se borrarán al quitarla, al salir o al volver a abrir ScanStudio)."""
        if not self._to_release:
            return
        import gc
        from .. import tempclean
        from ..proc import log
        gc.collect()  # cierra los mapas de memoria de páginas ya descartadas
        pend = sorted(self._to_release)
        left = set(tempclean.delete_now(pend))
        gone = [p for p in pend if p not in left]
        self._to_release = left
        if gone:
            log("Temporales de archivos ya guardados borrados: " + " | ".join(gone))

    def _saved(self, res, pages, silent, single=False, after=None):
        paths, problems = (res["paths"], res["problems"]) if isinstance(res, dict) else (res, [])
        if problems:
            from ..proc import log
            log("Avisos al guardar: " + " | ".join(problems))
            if any(getattr(p, "block_dest", None) for p in pages):  # en bloque: no detener el proceso
                self._block_problem_list = getattr(self, "_block_problem_list", []) + list(problems)
            else:
                QMessageBox.warning(self, APP_NAME, "Se guardó, con avisos:\n\n" + "\n".join(problems))
        if isinstance(res, dict) and res.get("ocr"):
            for k, p in enumerate(pages):
                if k < len(res["ocr"]) and res["ocr"][k]:
                    self._set_ocr(p, res["ocr"][k], (res.get("ocr_pdf") or [None] * len(pages))[k])
        for k, p in enumerate(pages):
            p.saved_path = paths[k][0]
            p.saved_paths = paths[k]
            p.saved_sig = self._page_sig(p)
            if getattr(p, "discarded", False):  # se descartó mientras se guardaba
                self._trash(paths[k])
            # completo = TODOS los formatos pedidos existen; si no, no cuenta como procesado (ni se mueve)
            p.save_complete = all(any(x.lower().endswith(e) for x in paths[k])
                                  for e in getattr(p, "want_exts", []))
            self._update_thumb(p)
            self._note_saved_temps(p)
        QTimer.singleShot(300, self._sweep_temps)
        try:
            self._mark_processed(pages)
            moved = self._block_move_originals(pages)
            if moved:
                self._status(f"{len(moved)} original(es) movido(s) a «Originales».")
            if any(getattr(p, "block_dest", None) for p in pages) and not self._import_queue:
                QTimer.singleShot(0, self._block_summary)  # fin del bloque: resumen (con avisos, si hubo)
        except Exception as e:  # noqa: BLE001  (el registro nunca impide guardar)
            from ..proc import log
            log(f"No se pudo actualizar el registro de procesados: {e!r}")
        if not single and not any(getattr(p, "block_dest", None) for p in pages):
            try:
                self._register_images(paths, pages)
            except Exception as e:  # noqa: BLE001  (la galería nunca impide guardar)
                from ..proc import log
                log(f"Galería: {e!r}")
        flat = sorted({x for group in paths for x in group})
        exts = sorted({os.path.splitext(x)[1].upper().lstrip(".") for x in flat})
        msg = (f"Guardado: {flat[0]}" if len(flat) == 1 else
               f"{len(flat)} archivos ({', '.join(exts)}) guardados en {os.path.dirname(flat[0])}")
        paths = flat
        self._status(msg)
        if not silent:
            box = QMessageBox(self)
            box.setWindowTitle(APP_NAME)
            box.setText(msg)
            open_btn = box.addButton("Mostrar en carpeta", QMessageBox.ActionRole)
            box.addButton(QMessageBox.Ok)
            box.exec()
            if box.clickedButton() is open_btn:
                os.startfile(os.path.dirname(paths[0]))
        if after:
            QTimer.singleShot(0, after)

    # ---------------------------------------------------------------- configuraciones
    CONFIG_WIDGETS = ("preset_cb", "dpi_cb", "color_cb", "depth_cb", "area_cb", "paper_cb", "suggest_chk",
                      "orient_chk", "double_chk", "zones_chk", "lock_chk", "quality_sp", "ocr_chk",
                      "ocr_engine_cb", "ocr_lang_cb", "ocr_txt_chk", "ocr_md_chk", "folder_edit", "pattern_edit", "autosave_chk",
                      "prod_chk", "prod_sp", "book_series_chk")

    def _config_get(self):
        """La configuración actual (escaneo, salida, OCR, ajustes, importación) como diccionario JSON."""
        c = {}
        for n in self.CONFIG_WIDGETS:
            w = getattr(self, n, None)
            if isinstance(w, QComboBox):
                d = w.currentData()
                c[n] = {"index": w.currentIndex(), "data": d if isinstance(d, (str, int, float, bool)) else None}
            elif isinstance(w, QCheckBox):
                c[n] = w.isChecked()
            elif isinstance(w, QSpinBox):
                c[n] = w.value()
            elif isinstance(w, QLineEdit):
                c[n] = w.text()
        c["formats"] = self._formats()
        c["adjust"] = self.adjust.get() if self.current is None else dict(self._preview_adj or self.adjust.get())
        for n in ("a_skip_done", "a_join_pdf"):
            if hasattr(self, n):
                c[n] = getattr(self, n).isChecked()
        return c

    _preview_adj = None

    def _config_apply(self, c):
        """Aplica una configuración guardada (primero el perfil, que fija resolución, etc.; luego el resto)."""
        names = ["preset_cb"] + [n for n in self.CONFIG_WIDGETS if n != "preset_cb"]
        for n in names:
            if n not in c:
                continue
            w, v = getattr(self, n, None), c[n]
            if isinstance(w, QComboBox) and isinstance(v, dict):
                i = w.findData(v.get("data")) if v.get("data") is not None else -1
                i = i if i >= 0 else int(v.get("index", -1))
                if 0 <= i < w.count():
                    w.setCurrentIndex(i)
            elif isinstance(w, QCheckBox):
                w.setChecked(bool(v))
            elif isinstance(w, QSpinBox):
                w.setValue(int(v))
            elif isinstance(w, QLineEdit):
                w.setText(str(v))
        if "formats" in c:
            for k, cb in self.format_checks.items():
                cb.setChecked(k in c["formats"])
        if c.get("adjust") and self.current is None:
            a = v39.default_adjustments()
            a.update(c["adjust"])
            self.adjust.set(a)
            self._adjust_changed()
        for n in ("a_skip_done", "a_join_pdf"):
            if n in c and hasattr(self, n):
                getattr(self, n).setChecked(bool(c[n]))

    def _configs(self):
        s = self.settings
        s.beginGroup("configuraciones")
        names = list(s.childKeys())
        out = {}
        for n in names:
            try:
                out[n] = json.loads(s.value(n))
            except (TypeError, ValueError):
                pass
        s.endGroup()
        return out

    def _config_save_as(self):
        from PySide6.QtWidgets import QInputDialog
        name, ok = QInputDialog.getText(self, APP_NAME, "Nombre de esta configuración:",
                                        text=self.preset_cb.currentText().split(" (")[0])
        name = (name or "").strip().replace("/", "-").replace("\\", "-")
        if not ok or not name:
            return
        self.settings.setValue(f"configuraciones/{name}", json.dumps(self._config_get(), ensure_ascii=False))
        if QMessageBox.question(self, APP_NAME, f"Configuración «{name}» guardada.\n\n¿Usarla como "
                                "predeterminada al abrir ScanStudio?") == QMessageBox.Yes:
            self.settings.setValue("config_predeterminada", name)
        self._status(f"Configuración «{name}» guardada.")

    def _config_use(self, name):
        """name: una configuración guardada o «perfil:<n>» (perfil de fábrica)."""
        if name.startswith("perfil:"):
            self.preset_cb.setCurrentIndex(int(name.split(":", 1)[1]))
            self._status(f"Perfil «{self.preset_cb.currentText()}» aplicado.")
            return
        c = self._configs().get(name)
        if c:
            self._config_apply(c)
            self._status(f"Configuración «{name}» aplicada.")

    def _config_set_default(self, name):
        self.settings.setValue("config_predeterminada", name)
        label = ("la última usada" if not name else
                 f"el perfil «{self.preset_cb.itemText(int(name.split(':', 1)[1]))}»" if name.startswith("perfil:")
                 else f"«{name}»")
        self._status(f"Al abrir ScanStudio se cargará {label}.")

    def _config_delete(self, name):
        if QMessageBox.question(self, APP_NAME, f"¿Eliminar la configuración «{name}»?") == QMessageBox.Yes:
            self.settings.remove(f"configuraciones/{name}")
            if self.settings.value("config_predeterminada", "") == name:
                self.settings.setValue("config_predeterminada", "")

    def _build_config_menu(self, tb):
        from PySide6.QtWidgets import QMenu, QToolButton
        m = QMenu(self)
        self._config_menu = m
        m.aboutToShow.connect(self._fill_config_menu)
        b = tb.widgetForAction(self.a_config)
        if isinstance(b, QToolButton):
            b.setMenu(m)
            b.setPopupMode(QToolButton.InstantPopup)

    def _fill_config_menu(self):
        from . import dialogs
        m = self._config_menu
        m.clear()
        cfgs = self._configs()
        default = self.settings.value("config_predeterminada", "") or ""
        m.addAction("Guardar la configuración actual como…", self._config_save_as)
        ap = m.addMenu("Aplicar")
        for n in sorted(cfgs):
            ap.addAction(n, lambda n=n: self._config_use(n))
        if cfgs:
            ap.addSeparator()
        for i in range(len(v39.PRESETS)):
            ap.addAction(f"Perfil: {self.preset_cb.itemText(i)}", lambda i=i: self._config_use(f"perfil:{i}"))
        dm = m.addMenu("Predeterminada al abrir")
        opts = [("", "La última usada (como hasta ahora)")] + [(n, n) for n in sorted(cfgs)] + \
               [(f"perfil:{i}", f"Perfil: {self.preset_cb.itemText(i)}") for i in range(len(v39.PRESETS))]
        for key, label in opts:
            a = dm.addAction(label, lambda key=key: self._config_set_default(key))
            a.setCheckable(True)
            a.setChecked(key == default)
        if cfgs:
            dl = m.addMenu("Eliminar")
            for n in sorted(cfgs):
                dl.addAction(n, lambda n=n: self._config_delete(n))
        m.addSeparator()
        k = dialogs.hidden_count(self.settings)
        a = m.addAction(f"Restablecer avisos ocultos ({k})",
                        lambda: (dialogs.reset_hidden(self.settings),
                                 self._status("Se volverán a mostrar todos los avisos.")))
        a.setEnabled(k > 0)

    # ---------------------------------------------------------------- master y producción
    def _production(self):
        return {"max_side": self.prod_sp.value()} if self.prod_chk.isChecked() else None

    def _prod_size_changed(self, *_):
        px = self.prod_cb.currentData()
        on = self.prod_chk.isChecked()
        self.prod_cb.setEnabled(on)
        self.prod_sp.setEnabled(on and not px)
        if px:
            self.prod_sp.blockSignals(True)
            self.prod_sp.setValue(px)
            self.prod_sp.blockSignals(False)

    def _prod_value_changed(self, v):
        i = self.prod_cb.findData(int(v))
        self.prod_cb.blockSignals(True)
        self.prod_cb.setCurrentIndex(i if i >= 0 else self.prod_cb.findData(0))
        self.prod_cb.blockSignals(False)
        self._prod_size_changed()

    # ---------------------------------------------------------------- perfiles propios
    def _own_presets(self):
        s = self.settings
        s.beginGroup("perfiles_propios")
        out = {}
        for n in s.childKeys():
            try:
                d = json.loads(s.value(n))
                if isinstance(d, dict) and 0 <= int(d.get("base", -1)) < len(v39.PRESETS):
                    out[n] = d
            except (TypeError, ValueError):
                pass
        s.endGroup()
        return out

    def _own_name(self, idx=None):
        d = self.preset_cb.itemData(self.preset_cb.currentIndex() if idx is None else idx)
        return d[len(OWN):] if isinstance(d, str) and d.startswith(OWN) else None

    def _base_preset(self):
        own = self._own_name()
        if own and own in self._own_presets():
            return v39.PRESETS[self._own_presets()[own]["base"]]
        return v39.PRESETS[min(max(0, self.preset_cb.currentIndex()), len(v39.PRESETS) - 1)]

    def _fill_own_presets(self, select=None):
        cb = self.preset_cb
        cb.blockSignals(True)
        while cb.count() > len(v39.PRESETS):
            cb.removeItem(cb.count() - 1)
        own = self._own_presets()
        if own:
            cb.insertSeparator(cb.count())
            for n in sorted(own, key=str.lower):
                cb.addItem(f"★ {n}", OWN + n)
        if select:
            i = cb.findData(OWN + select)
            if i >= 0:
                cb.setCurrentIndex(i)
        cb.blockSignals(False)

    def _fill_preset_menu(self):
        m = self._preset_menu
        m.clear()
        m.addAction("Guardar la configuración actual como perfil propio…", self._own_save_as)
        own = self._own_name()
        if own:
            m.addAction(f"Actualizar «{own}» con la configuración actual", lambda: self._own_store(own, True))
            m.addAction(f"Cambiar el nombre de «{own}»…", lambda: self._own_rename(own))
            m.addAction(f"Eliminar «{own}»", lambda: self._own_delete(own))

    def _own_store(self, name, update=False):
        cfg = self._config_get()
        cfg.pop("preset_cb", None)
        cfg.pop("folder_edit", None)  # la carpeta de salida no forma parte del perfil
        base = self._own_presets()[name]["base"] if update and name in self._own_presets() else \
            self.preset_cb.currentIndex() if self.preset_cb.currentIndex() < len(v39.PRESETS) else \
            v39.PRESETS.index(self._base_preset())
        self.settings.setValue(f"perfiles_propios/{name}",
                               json.dumps({"base": int(base), "config": cfg}, ensure_ascii=False))
        self._fill_own_presets(select=name)
        self._apply_preset(self.preset_cb.currentIndex())
        self._status(f"Perfil propio «{name}» {'actualizado' if update else 'guardado'}.")

    def _ask_own_name(self, title, text=""):
        from PySide6.QtWidgets import QInputDialog
        name, ok = QInputDialog.getText(self, APP_NAME, title, text=text)
        name = (name or "").strip().replace("/", "-").replace("\\", "-")
        return name if ok and name else None

    def _own_save_as(self):
        name = self._ask_own_name("Nombre del perfil propio:", self._base_preset().name.split(" (")[0] + " (mío)")
        if not name:
            return
        if name in self._own_presets() and QMessageBox.question(
                self, APP_NAME, f"Ya existe el perfil «{name}». ¿Reemplazarlo?") != QMessageBox.Yes:
            return
        self._own_store(name)

    def _own_rename(self, old):
        new = self._ask_own_name("Nuevo nombre del perfil:", old)
        if not new or new == old:
            return
        if new in self._own_presets():
            QMessageBox.information(self, APP_NAME, f"Ya existe un perfil llamado «{new}».")
            return
        self.settings.setValue(f"perfiles_propios/{new}", self.settings.value(f"perfiles_propios/{old}"))
        self.settings.remove(f"perfiles_propios/{old}")
        self._fill_own_presets(select=new)
        self._status(f"Perfil «{old}» renombrado a «{new}».")

    def _own_delete(self, name):
        if QMessageBox.question(self, APP_NAME, f"¿Eliminar el perfil propio «{name}»?") != QMessageBox.Yes:
            return
        base = self._own_presets().get(name, {}).get("base", 0)
        self.settings.remove(f"perfiles_propios/{name}")
        self._fill_own_presets()
        self.preset_cb.setCurrentIndex(int(base))
        self._status(f"Perfil propio «{name}» eliminado.")

    def _apply_default_config(self):
        name = self.settings.value("config_predeterminada", "") or ""
        if not name:
            return
        if name.startswith("perfil:"):
            try:
                self.preset_cb.setCurrentIndex(int(name.split(":", 1)[1]))
            except ValueError:
                return
        elif name in self._configs():
            self._config_apply(self._configs()[name])
        else:
            return
        self._status(f"Configuración predeterminada aplicada: {name.replace('perfil:', 'perfil ')}")

    def _convert_files(self, paths=None):
        from .convert_dialog import ConvertDialog
        dlg = ConvertDialog(self, TaskManager(self), self.settings)
        if paths:
            dlg.add_paths(paths)
        dlg.exec()

    def _compress_files(self, paths=None):
        from .compress_dialog import CompressDialog
        dlg = CompressDialog(self, TaskManager(self), self.settings)
        if paths:
            dlg.add_paths(paths)
        dlg.exec()

    def _about(self):
        QMessageBox.about(self, APP_NAME, (
            f"<h3>{APP_NAME} {__version__}</h3>"
            "<p>Escaneo profesional de documentos y fotografías optimizado para el "
            "<b>Epson Perfection V39 II</b> (WIA 2.0).</p>"
            "<ul><li>Vista previa con selección, detección y separación de varias fotos</li>"
            "<li>8 y 16 bits por canal · TIFF, PNG, JPEG y PDF con resolución y perfil sRGB</li>"
            "<li>Color consistente entre escaneos con referencia fijada</li>"
            "<li>Restauración de color, polvo, destramado, enfoque y limpieza de documentos</li>"
            "<li>OCR con OCRmyPDF / Tesseract instalados en el equipo</li>"
            "<li><b>Escaneo por partes</b> de fotografías grandes con alineación SIFT + ECC</li>"
            "</ul>"))


class _SideScroll(QScrollArea):
    """Panel lateral con desplazamiento vertical que nunca queda más estrecho que su contenido (sin barra
    horizontal, lo que no cupiera quedaría cortado): si falta sitio, cede la zona central."""

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        w = self.widget()
        if w is None:
            return hint
        need = w.minimumSizeHint().width() + self.verticalScrollBar().sizeHint().width() + 2
        return QSize(max(hint.width(), need), hint.height())


def _scroll(w):
    # las listas desplegables no exigen el ancho de su opción más larga (se ven enteras al abrirlas)
    for cb in w.findChildren(QComboBox):
        cb.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        cb.setMinimumContentsLength(12)
    # las casillas con texto largo no se pueden partir solas: la explicación entre paréntesis, en otra línea
    for chk in w.findChildren(QCheckBox):
        t = chk.text()
        if len(t) > 38 and " (" in t and "\n" not in t:
            chk.setText(t.replace(" (", "\n(", 1))
    sa = _SideScroll()
    sa.setObjectName("SidebarScroll")
    sa.setWidget(w)
    sa.setWidgetResizable(True)
    sa.setFrameShape(QScrollArea.NoFrame)
    sa.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    return sa
