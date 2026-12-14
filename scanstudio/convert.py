"""Suite de conversión de archivos: imágenes y PDF de cualquier formato admitido a otro formato, con cambio de
tamaño/resolución, color, profundidad y compresión; unir en un PDF (con OCR opcional) o en un TIFF multipágina, y
separar documentos de varias páginas en imágenes sueltas. Nunca sobrescribe: si el nombre existe, «nombre (2)»."""
from __future__ import annotations

import os
from dataclasses import dataclass, field

import cv2
import numpy as np

from . import export, importer
from .imgio import to_gray, to_uint8

# (id, nombre visible, extensión)
OUTPUTS = [
    ("jpg", "JPEG (ligero, para compartir)", ".jpg"),
    ("png", "PNG (sin pérdida)", ".png"),
    ("tiff", "TIFF (sin pérdida, archivo)", ".tif"),
    ("webp", "WebP (web, muy ligero)", ".webp"),
    ("jp2", "JPEG 2000 (sin pérdida)", ".jp2"),
    ("jxl", "JPEG XL (moderno)", ".jxl"),
    ("pdf", "PDF · uno por archivo", ".pdf"),
    ("pdf_one", "PDF · todos en un solo PDF", ".pdf"),
    ("tiff_multi", "TIFF multipágina · uno por archivo", ".tif"),
    ("txt", "Texto (OCR) · .txt por archivo", ".txt"),
]
EXT = {k: e for k, _n, e in OUTPUTS}
PER_PAGE = {"jpg", "png", "tiff", "webp", "jp2", "jxl"}  # una imagen por página


@dataclass
class Options:
    fmt: str = "jpg"
    out_dir: str = ""
    quality: int = 90
    max_side: int = 0         # px; 0 = sin límite
    dpi: int = 0              # ppp de salida (remuestrea según los ppp del original); 0 = igual
    scale: float = 1.0        # factor adicional (p. ej. 0.5)
    color: str = "keep"       # keep | gray | bw
    to8: bool = False         # 16 → 8 bits
    ocr: dict | None = None   # dict(engine, lang) para PDF/TXT
    one_name: str = "Documento unido"
    pages: str = ""           # «1-3,5» (vacío = todas)
    errors: list = field(default_factory=list)


def parse_pages(spec: str, total: int):
    """«1-3,5,8-» → índices 0-based válidos (vacío = todas)."""
    spec = (spec or "").replace(" ", "")
    if not spec:
        return list(range(total))
    out = []
    for part in spec.split(","):
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            a = int(a) if a else 1
            b = int(b) if b else total
        else:
            a = b = int(part)
        out += [k - 1 for k in range(max(1, a), min(total, b) + 1)]
    seen = set()
    return [k for k in out if not (k in seen or seen.add(k))]


def transform(img, dpi, o: Options):
    """Aplica tamaño/resolución, color y profundidad. Devuelve (imagen, ppp)."""
    f = float(o.scale or 1.0)
    if o.dpi and dpi:
        f *= o.dpi / float(dpi)
    h, w = img.shape[:2]
    if o.max_side and max(h, w) * f > o.max_side:
        f = o.max_side / float(max(h, w))
    if abs(f - 1.0) > 1e-3:
        size = (max(1, int(round(w * f))), max(1, int(round(h * f))))
        img = cv2.resize(np.ascontiguousarray(img), size, interpolation=cv2.INTER_AREA if f < 1 else cv2.INTER_CUBIC)
        dpi = max(1, int(round(dpi * f)))
    if o.to8 or o.color == "bw":
        img = to_uint8(img)
    if o.color in ("gray", "bw") and img.ndim == 3:
        img = to_gray(img[..., :3] if img.shape[2] == 4 else img)
    if o.color == "bw":
        _t, img = cv2.threshold(img, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    return img, int(dpi or 300)


def _out_base(folder, stem, suffix, ext):
    return export.unique_base(folder, stem + suffix, [ext])


def _ocr_text(img, dpi, ocr):
    """Texto de una página (para .txt): con el OCR combinado si es el motor elegido (o el predeterminado)."""
    import subprocess
    import tempfile
    engines = [e for e, _ in export.ocr_engines()]
    if engines and (ocr or {}).get("engine", engines[0]) in ("combinado", "auto") and engines[0] == "combinado":
        from . import ocr_combo
        return ocr_combo.reading_text(ocr_combo.recognize(img, dpi, (ocr or {}).get("lang", ""))) + "\n"
    exe = export.find_tesseract()
    if not exe:
        raise RuntimeError("No hay Tesseract instalado para reconocer texto.")
    lang = (ocr or {}).get("lang") or (export.ocr_languages() or ["eng"])[0]
    with tempfile.TemporaryDirectory(prefix="scanstudio_ocr_") as d:
        p = os.path.join(d, "p.png")
        cv2.imwrite(p, to_uint8(img if img.ndim == 2 or img.shape[2] == 3 else img[..., :3]))
        r = subprocess.run([exe, p, "stdout", "-l", lang, "--dpi", str(int(dpi))], capture_output=True,
                           timeout=600, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.stdout.decode("utf-8", "replace")


def convert(paths, o: Options, progress=None):
    """Convierte archivos/carpetas. Devuelve dict(out=[rutas creadas], failed=[(etiqueta, error)], pages=n)."""
    from .proc import CANCEL, Cancelled
    CANCEL.clear()
    if o.fmt not in EXT:
        raise ValueError(f"Formato de salida desconocido: {o.fmt}")
    os.makedirs(o.out_dir, exist_ok=True)
    files = importer.expand_paths(paths, skip_dirs=())
    if not files:
        raise ValueError("No hay archivos compatibles para convertir.")
    created, failed, n_pages = [], [], 0
    one_parts = []  # PDF único: páginas ya comprimidas
    total_files = len(files)
    for fi, path in enumerate(files):
        if CANCEL.is_set():
            raise Cancelled("Conversión cancelada.")
        stem = os.path.splitext(os.path.basename(path))[0]
        try:
            total = importer.page_count(path)
            idxs = parse_pages(o.pages, total)
        except Exception as e:  # noqa: BLE001
            failed.append((os.path.basename(path), str(e)[:160]))
            continue
        doc_parts, texts, tiff_writer, tiff_path = [], [], None, None
        try:
            for k, idx in enumerate(idxs):
                if CANCEL.is_set():
                    raise Cancelled("Conversión cancelada.")
                label = importer.unit_label(path, idx, total)
                if progress:
                    progress(f"Convirtiendo {fi + 1}/{total_files}: {label}…",
                             (fi + k / max(1, len(idxs))) / max(1, total_files))
                try:
                    img, dpi = importer.read_page(path, idx)
                    img, dpi = transform(img, dpi, o)
                except Exception as e:  # noqa: BLE001
                    failed.append((label, str(e)[:160]))
                    continue
                n_pages += 1
                if o.fmt in PER_PAGE:
                    suffix = f"_p{idx + 1:03d}" if total > 1 else ""
                    base = _out_base(o.out_dir, stem, suffix, EXT[o.fmt])
                    try:
                        created.append(export.save_image(base + EXT[o.fmt], img, dpi, o.fmt, o.quality))
                    except Exception as e:  # noqa: BLE001
                        failed.append((label, str(e)[:160]))
                elif o.fmt in ("pdf", "pdf_one"):
                    part = export.page_bytes(img, dpi, o.quality)
                    (one_parts if o.fmt == "pdf_one" else doc_parts).append(part)
                elif o.fmt == "tiff_multi":
                    import tifffile
                    if tiff_writer is None:
                        tiff_path = _out_base(o.out_dir, stem, "", ".tif") + ".tif"
                        tiff_writer = tifffile.TiffWriter(tiff_path, bigtiff=True)
                    a = img
                    if a.ndim == 3:
                        a = cv2.cvtColor(np.ascontiguousarray(a), cv2.COLOR_BGRA2RGBA if a.shape[2] == 4
                                         else cv2.COLOR_BGR2RGB)
                    tiff_writer.write(np.ascontiguousarray(a), compression="zlib",
                                      photometric="minisblack" if a.ndim == 2 else "rgb",
                                      resolution=(dpi, dpi), resolutionunit="INCH",
                                      extrasamples=("unassalpha",) if a.ndim == 3 and a.shape[2] == 4 else None)
                elif o.fmt == "txt":
                    texts.append(_ocr_text(img, dpi, o.ocr))
                del img
            if o.fmt == "pdf" and doc_parts:
                created.append(_write_pdf(o, stem, doc_parts, progress))
            elif o.fmt == "txt" and texts:
                p = _out_base(o.out_dir, stem, "", ".txt") + ".txt"
                with open(p, "w", encoding="utf-8") as fh:
                    fh.write("\n\f\n".join(texts))
                created.append(p)
        finally:
            if tiff_writer is not None:
                tiff_writer.close()
                created.append(tiff_path)
    if o.fmt == "pdf_one" and one_parts:
        created.append(_write_pdf(o, o.one_name or "Documento unido", one_parts, progress, union=True))
    if progress:
        progress("Conversión terminada.", 1.0)
    return {"out": created, "failed": failed, "pages": n_pages}


def _write_pdf(o: Options, stem, parts, progress=None, union=False):
    path = _out_base(o.out_dir, stem, "", ".pdf") + ".pdf"
    if o.ocr and not any(isinstance(p, export.HugePage) for p in parts):
        try:
            return export.save_pdf_ocr(path, parts, o.quality, progress,
                                       **dict(o.ocr, markdown=union and o.ocr.get("markdown", True)))
        except Exception as e:  # noqa: BLE001  (sin motor OCR o página sin texto: PDF sin capa de texto)
            from .proc import Cancelled
            if isinstance(e, Cancelled):
                raise
            o.errors.append(f"{os.path.basename(path)}: sin texto buscable ({str(e)[:80]})")
    return export.save_pdf(path, parts, o.quality)
