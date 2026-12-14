"""Compresor con peso máximo: deja cada archivo (o un PDF único) por debajo del peso elegido con la MEJOR calidad
posible. Primero baja la calidad JPEG hasta un mínimo razonable; sólo si no basta reduce la resolución. En los PDF
recomprime únicamente las imágenes incrustadas: el texto buscable, los vectores y los enlaces se conservan. Nunca
toca el original ni sobrescribe: guarda «nombre (comprimido)»."""
from __future__ import annotations

import io
import os
import shutil
from dataclasses import dataclass, field

import cv2
import numpy as np

from . import export, importer
from .imgio import to_uint8

Q_MAX, Q_GOOD, Q_MIN = 95, 60, 15   # calidad máxima, mínima antes de reducir resolución, mínima absoluta
MIN_SIDE = 320                       # px: por debajo de esto ya no se reduce más la resolución
FORMATS = {"jpg": ".jpg", "webp": ".webp", "jxl": ".jxl"}
UNITS = {"KB": 1000, "MB": 1000 * 1000}  # unidades decimales: el resultado cabe también si el límite es en KiB/MiB


@dataclass
class Options:
    max_bytes: int = 1000 * 1000
    out_dir: str = ""
    fmt: str = "jpg"              # formato de salida de las imágenes (los PDF siguen siendo PDF)
    one_pdf: bool = False         # unir todo en un solo PDF bajo el peso máximo
    one_name: str = "Documento comprimido"
    gray: bool = False            # pasar a escala de grises (ahorra mucho en documentos)
    errors: list = field(default_factory=list)


def human(n: int) -> str:
    return f"{n / 1e6:.2f} MB" if n >= 1e6 else f"{n / 1e3:.0f} KB"


# ------------------------------------------------------------ búsqueda --------
def fit(encode, target, min_side_px):
    """encode(q, s) → bytes. Busca la mayor calidad y escala (≤ 1) que quepan en `target` bytes.
    Devuelve (bytes, q, s, cabe)."""
    cache = {}

    def enc(q, s):
        k = (int(q), round(s, 4))
        if k not in cache:
            cache[k] = encode(int(q), s)
        return cache[k]

    def best_q(s, lo):
        b = enc(Q_MAX, s)
        if len(b) <= target:
            return b, Q_MAX
        b = enc(lo, s)
        if len(b) > target:
            return None, lo
        lo_q, hi_q, best = lo, Q_MAX, (b, lo)
        while hi_q - lo_q > 2:
            mid = (lo_q + hi_q) // 2
            b = enc(mid, s)
            if len(b) <= target:
                lo_q, best = mid, (b, mid)
            else:
                hi_q = mid
        return best

    s_min = min(1.0, MIN_SIDE / float(max(1, min_side_px)))
    s = 1.0
    for _ in range(14):  # reducir resolución sólo lo necesario (el peso va aprox. con s²)
        b, q = best_q(s, Q_GOOD)
        if b is not None:
            # afinar: la escala más grande que aún cabe con calidad ≥ Q_GOOD
            if s < 1.0:
                lo_s, hi_s = s, min(1.0, s * 1.25)
                for _ in range(4):
                    mid = (lo_s + hi_s) / 2
                    bb, qq = best_q(mid, Q_GOOD)
                    if bb is not None:
                        lo_s, b, q = mid, bb, qq
                    else:
                        hi_s = mid
                s = lo_s
            return b, q, s, True
        if s <= s_min + 1e-6:
            break
        size = len(enc(Q_GOOD, s))
        s = max(s_min, s * min(0.9, (target / size) ** 0.5 * 0.97))
    # ni a la resolución mínima con calidad 60: bajar la calidad
    b, q = best_q(s, Q_MIN)
    if b is not None:
        return b, q, s, True
    b = enc(Q_MIN, s)
    return b, Q_MIN, s, False


def _resize(img, s):
    if s >= 0.9999:
        return img
    h, w = img.shape[:2]
    return cv2.resize(img, (max(1, round(w * s)), max(1, round(h * s))), interpolation=cv2.INTER_AREA)


def _prep(img, gray):
    img = to_uint8(export.flatten_alpha(img))
    if gray and img.ndim == 3:
        img = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return img


def encode_image(img, fmt, q, dpi=None):
    """Imagen BGR/gris 8 bits → bytes en JPEG/WebP/JPEG XL con calidad q."""
    if fmt == "jxl":
        from imagecodecs import jpegxl_encode
        a = img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
        return bytes(jpegxl_encode(a, distance=export.jxl_distance(q), effort=5))
    from PIL import Image
    pil = Image.fromarray(img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2RGB))
    buf = io.BytesIO()
    if fmt == "webp":
        pil.save(buf, format="WEBP", quality=int(q), method=4)
    else:
        extra = {"dpi": (dpi, dpi)} if dpi else {}
        pil.save(buf, format="JPEG", quality=int(q), optimize=True, progressive=True, **extra)
    return buf.getvalue()


# ------------------------------------------------------------ imágenes --------
def compress_image(path, o: Options, out_path):
    img, dpi = importer.read_page(path, 0)
    img = _prep(img, o.gray)
    h, w = img.shape[:2]
    data, q, s, ok = fit(lambda q, s: encode_image(_resize(img, s), o.fmt, q,
                                                   max(1, round(dpi * s)) if dpi else None),
                         o.max_bytes, max(h, w))
    with open(out_path, "wb") as fh:
        fh.write(data)
    return dict(q=q, scale=s, ok=ok, size=len(data))


# ------------------------------------------------------------ PDF -------------
def _pdf_images(pdf):
    """Imágenes recomprimibles de un PDF: [(xobj, imagen BGR/gris uint8)] (únicas)."""
    import pikepdf
    from pikepdf import PdfImage
    seen, out = set(), []
    for page in pdf.pages:
        for _name, raw in page.images.items():
            try:
                key = raw.objgen
                if key in seen or key == (0, 0):
                    continue
                seen.add(key)
                if raw.get("/ImageMask", False) or "/Decode" in raw or int(raw.get("/BitsPerComponent", 8)) < 8:
                    continue  # máscaras y blanco y negro (G4/JBIG2): ya son mínimos
                if int(raw.Width) * int(raw.Height) < 64 * 64:
                    continue
                pil = PdfImage(raw).as_pil_image()
                if pil.mode not in ("L", "RGB"):
                    pil = pil.convert("RGB")
                a = np.asarray(pil)
                a = a if a.ndim == 2 else cv2.cvtColor(a, cv2.COLOR_RGB2BGR)
                out.append((raw, a))
            except (pikepdf.PdfError, NotImplementedError, ValueError, OSError, KeyError, TypeError):
                continue  # formato de imagen no admitido: se deja tal cual
    return out


def _pdf_save_bytes(pdf):
    buf = io.BytesIO()
    pdf.save(buf, compress_streams=True, object_stream_mode=__import__("pikepdf").ObjectStreamMode.generate)
    return buf.getvalue()


def compress_pdf(path, o: Options, out_path):
    import pikepdf
    with pikepdf.open(path) as pdf:
        imgs = _pdf_images(pdf)
        orig = {}
        for raw, _a in imgs:
            orig[raw.objgen] = len(raw.read_raw_bytes())
        base = len(_pdf_save_bytes(pdf)) - sum(orig.values())  # texto, fuentes, vectores: no cambian
        if not imgs:
            data = _pdf_save_bytes(pdf)
            with open(out_path, "wb") as fh:
                fh.write(data)
            return dict(q=None, scale=1.0, ok=len(data) <= o.max_bytes, size=len(data), no_images=True)
        imgs = [(raw, _prep(a, o.gray)) for raw, a in imgs]
        biggest = max(max(a.shape[:2]) for _r, a in imgs)

        def parts(q, s):
            return [encode_image(_resize(a, s), "jpg", q) for _r, a in imgs]

        def apply(blobs, s):
            for (raw, a), b in zip(imgs, blobs):
                h, w = _resize(a, s).shape[:2]
                raw.write(b, filter=pikepdf.Name.DCTDecode)
                raw.Width, raw.Height, raw.BitsPerComponent = w, h, 8
                raw.ColorSpace = pikepdf.Name.DeviceGray if a.ndim == 2 else pikepdf.Name.DeviceRGB
                for k in ("/DecodeParms", "/Decode", "/Intent"):
                    if k in raw:
                        del raw[k]

        target = o.max_bytes - max(0, base)
        if target <= 0:
            o.errors.append(f"{os.path.basename(path)}: el texto y las fuentes ya pesan {human(base)}")
            target = 1
        for attempt in range(4):  # el peso real del PDF puede diferir un poco: se ajusta y se repite
            cache = {}

            def enc(q, s):
                k = (q, round(s, 4))
                if k not in cache:
                    cache[k] = parts(q, s)
                return b"\0" * sum(len(b) for b in cache[k])  # sólo cuenta el tamaño

            _b, q, s, ok = fit(enc, target, biggest)
            apply(cache[(q, round(s, 4))], s)
            data = _pdf_save_bytes(pdf)
            if len(data) <= o.max_bytes or not ok:
                break
            target -= len(data) - o.max_bytes + 2048
        with open(out_path, "wb") as fh:
            fh.write(data)
        return dict(q=q, scale=s, ok=len(data) <= o.max_bytes, size=len(data))


# ------------------------------------------------------------ PDF único -------
def compress_to_one_pdf(files, o: Options, out_path, progress=None):
    """Todas las páginas de todos los archivos en un solo PDF bajo el peso máximo."""
    import img2pdf
    from .proc import CANCEL, Cancelled
    pages = []
    for fi, path in enumerate(files):
        n = importer.page_count(path)
        for i in range(n):
            if CANCEL.is_set():
                raise Cancelled("Compresión cancelada.")
            if progress:
                progress(f"Leyendo {os.path.basename(path)} ({i + 1}/{n})…", 0.4 * fi / max(1, len(files)))
            img, dpi = importer.read_page(path, i)
            pages.append((_prep(img, o.gray), int(dpi or 300)))
    if not pages:
        raise ValueError("No hay páginas que comprimir.")
    biggest = max(max(a.shape[:2]) for a, _d in pages)

    def build(q, s):
        if CANCEL.is_set():
            raise Cancelled("Compresión cancelada.")
        if progress:
            progress(f"Probando calidad {q} a {round(s * 100)} % de resolución…", 0.6)
        blobs = [encode_image(_resize(a, s), "jpg", q, max(1, round(d * s))) for a, d in pages]
        return img2pdf.convert(blobs)

    data, q, s, ok = fit(build, o.max_bytes, biggest)
    with open(out_path, "wb") as fh:
        fh.write(data)
    return dict(q=q, scale=s, ok=ok, size=len(data))


# ------------------------------------------------------------ lote ------------
def compress(paths, o: Options, progress=None):
    """Comprime archivos/carpetas. Devuelve dict(items=[(origen, destino, antes, después, info)], failed=[...])."""
    from .proc import CANCEL, Cancelled
    CANCEL.clear()
    if o.max_bytes < 10 * 1000:
        raise ValueError("El peso máximo es demasiado pequeño (mínimo 10 KB).")
    os.makedirs(o.out_dir, exist_ok=True)
    files = importer.expand_paths(paths, skip_dirs=())
    if not files:
        raise ValueError("No hay archivos compatibles para comprimir.")
    items, failed = [], []
    if o.one_pdf:
        out = export.unique_base(o.out_dir, o.one_name or "Documento comprimido", [".pdf"]) + ".pdf"
        info = compress_to_one_pdf(files, o, out, progress)
        before = sum(os.path.getsize(f) for f in files)
        items.append((f"{len(files)} archivo(s)", out, before, info["size"], info))
    else:
        for fi, path in enumerate(files):
            if CANCEL.is_set():
                raise Cancelled("Compresión cancelada.")
            name = os.path.basename(path)
            if progress:
                progress(f"Comprimiendo {fi + 1}/{len(files)}: {name}…", fi / len(files))
            stem, ext = os.path.splitext(name)
            is_pdf = ext.lower() == ".pdf"
            before = os.path.getsize(path)
            try:
                if before <= o.max_bytes and not o.gray and (is_pdf or FORMATS[o.fmt] == ext.lower().replace(
                        ".jpeg", ".jpg")):
                    # ya pesa menos: copia idéntica (recomprimir sólo empeoraría la calidad)
                    out = export.unique_base(o.out_dir, stem + " (comprimido)", [ext]) + ext
                    shutil.copy2(path, out)
                    info = dict(ok=True, size=before, q=None, scale=1.0, copied=True)
                elif is_pdf:
                    out = export.unique_base(o.out_dir, stem + " (comprimido)", [".pdf"]) + ".pdf"
                    info = compress_pdf(path, o, out)
                else:
                    if importer.page_count(path) > 1:
                        o.errors.append(f"{name}: tiene varias páginas; se comprimió sólo la primera "
                                        "(use «Unir en un solo PDF» para todas)")
                    e = FORMATS[o.fmt]
                    out = export.unique_base(o.out_dir, stem + " (comprimido)", [e]) + e
                    info = compress_image(path, o, out)
                items.append((path, out, before, info["size"], info))
            except Cancelled:
                raise
            except Exception as e:  # noqa: BLE001
                failed.append((name, str(e)[:160]))
    if progress:
        progress("Compresión terminada.", 1.0)
    return {"items": items, "failed": failed}
