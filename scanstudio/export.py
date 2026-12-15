"""Guardado en TIFF/PNG/JPEG/PDF con resolución incrustada, y PDF con OCR opcional (Tesseract)."""
from __future__ import annotations

import datetime as _dt
import io
import os
import shutil
import subprocess
import tempfile

import cv2
import numpy as np
from PIL import Image

from .imgio import imwrite, is_binary, to_uint8

FORMATS = {"tiff": ".tif", "png": ".png", "jpg": ".jpg", "webp": ".webp", "jp2": ".jp2", "jxl": ".jxl",
           "pdf": ".pdf"}
FORMAT_NAMES = {
    "tiff": "TIFF (sin pérdida, archivo)",
    "png": "PNG (sin pérdida)",
    "jpg": "JPEG (compartir, ligero)",
    "webp": "WebP (web, muy ligero)",
    "jp2": "JPEG 2000 (sin pérdida, archivo)",
    "jxl": "JPEG XL (moderno, muy ligero)",
    "pdf": "PDF (documentos, con OCR opcional)",
}


def _pil(img8):
    if img8.ndim == 2:
        return Image.fromarray(img8, "L")
    if img8.shape[2] == 4:  # zona transparente (recorte que se sale del escaneo)
        return Image.fromarray(cv2.cvtColor(img8, cv2.COLOR_BGRA2RGBA), "RGBA")
    return Image.fromarray(cv2.cvtColor(img8, cv2.COLOR_BGR2RGB), "RGB")


def _has_alpha(img):
    return img is not None and img.ndim == 3 and img.shape[2] == 4


def flatten_alpha(img):
    """Para formatos sin transparencia (JPEG, PDF): la zona transparente se rellena de blanco. Por bloques."""
    if not _has_alpha(img):
        return img
    from .scanner import _big_array
    full = 65535.0 if img.dtype == np.uint16 else 255.0
    out = _big_array(img.shape[:2] + (3,), img.dtype)
    for y in range(0, img.shape[0], 2048):
        blk = np.asarray(img[y:y + 2048]).astype(np.float32)
        a = blk[..., 3:4] / full
        out[y:y + 2048] = np.clip(blk[..., :3] * a + full * (1 - a) + 0.5, 0, full).astype(img.dtype)
    return out


_SRGB = None


def srgb_icc() -> bytes:
    """Perfil ICC sRGB para que otros programas muestren exactamente los mismos colores."""
    global _SRGB
    if _SRGB is None:
        try:
            from PIL import ImageCms
            _SRGB = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        except Exception:
            _SRGB = b""
    return _SRGB


def _icc(pil):
    return {"icc_profile": srgb_icc()} if pil.mode == "RGB" and srgb_icc() else {}


def _tiff_tags(meta):
    from PIL import TiffImagePlugin
    from . import metadata as md
    ifd = TiffImagePlugin.ImageFileDirectory_v2()
    ifd[305] = md.SOFTWARE
    m = md.clean(meta)
    if m:
        import unicodedata

        def ascii_(s):  # las etiquetas TIFF ASCII no admiten acentos; el texto completo va en el XMP (700)
            return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
        desc = " - ".join(x for x in (m.get("title"), m.get("description")) if x)
        if desc:
            ifd[270] = ascii_(desc)
        if m.get("creator"):
            ifd[315] = ascii_(m["creator"])
        if m.get("rights"):
            ifd[33432] = ascii_(m["rights"])
        pkt = md.xmp_packet(meta)
        if pkt:
            ifd[700] = pkt
    return ifd


def _png_info(meta):
    from PIL.PngImagePlugin import PngInfo
    from . import metadata as md
    info = PngInfo()
    info.add_text("Software", md.SOFTWARE)
    m = md.clean(meta)
    for k, key in (("title", "Title"), ("description", "Description"), ("creator", "Author"),
                   ("rights", "Copyright"), ("source", "Source")):
        if m.get(k):
            info.add_itxt(key, m[k])
    pkt = md.xmp_packet(meta)
    if pkt:
        info.add_itxt("XML:com.adobe.xmp", pkt.decode("utf-8"))
    return info


def save_image(path: str, img: np.ndarray, dpi: int, fmt: str, quality: int = 92, meta: dict | None = None) -> str:
    """Guarda con resolución, perfil sRGB y metadatos (incrustados o en .xmp si el formato no los admite)."""
    from . import metadata as md
    fmt = fmt.lower()
    sidecar = False
    if fmt in ("pdf", "jpg"):  # sin canal alfa: lo transparente queda blanco
        img = flatten_alpha(img)
    if fmt == "pdf":
        save_pdf(path, [(img, dpi)], quality, meta=meta)
        return path
    if is_binary(img) and fmt in ("tiff", "png"):
        pil = Image.fromarray(img, "L").convert("1")
        if fmt == "tiff":
            pil.save(path, compression="group4", dpi=(dpi, dpi), tiffinfo=_tiff_tags(meta))
        else:
            pil.save(path, dpi=(dpi, dpi), optimize=True, pnginfo=_png_info(meta))
        return path
    if fmt == "tiff" and (img.nbytes > HUGE_BYTES or is_huge(img)):
        save_huge_tiff(path, img, dpi, meta)
        return path
    if fmt == "jxl":
        save_jxl(path, img, quality)
        md.write_sidecar(path, meta)  # (JPEG XL: resolución y metadatos en el .xmp de al lado)
        return path
    if is_huge(img) and fmt in ("jpg", "png", "jp2", "webp"):
        return save_huge_image(path, img, dpi, fmt, quality, meta)
    if fmt == "tiff" and img.dtype == np.uint8:
        pil = _pil(img)
        pil.save(path, compression="tiff_lzw", dpi=(dpi, dpi), tiffinfo=_tiff_tags(meta), **_icc(pil))
    elif fmt == "tiff":
        params = [cv2.IMWRITE_TIFF_RESUNIT, 2, cv2.IMWRITE_TIFF_XDPI, int(dpi), cv2.IMWRITE_TIFF_YDPI, int(dpi),
                  cv2.IMWRITE_TIFF_COMPRESSION, 5]  # LZW sin pérdida
        imwrite(path, img, params)
        sidecar = True
    elif fmt == "png":
        if img.dtype == np.uint16:
            imwrite(path, img, [cv2.IMWRITE_PNG_COMPRESSION, 4])
            sidecar = True
        else:
            pil = _pil(img)
            pil.save(path, dpi=(dpi, dpi), compress_level=6, pnginfo=_png_info(meta),
                     exif=md.exif_for(meta), **_icc(pil))
    elif fmt == "jpg":
        pil = _pil(to_uint8(img))
        extra = {"xmp": md.xmp_packet(meta)} if md.clean(meta) else {}
        pil.save(path, quality=int(quality), dpi=(dpi, dpi), subsampling=0 if quality >= 90 else 2,
                 optimize=True, exif=md.exif_for(meta), **extra, **_icc(pil))
    elif fmt == "webp":
        pil = _pil(to_uint8(img))
        extra = {"xmp": md.xmp_packet(meta)} if md.clean(meta) else {}
        pil.save(path, format="WEBP", quality=int(quality), method=4, exif=md.exif_for(meta), **extra,
                 **_icc(pil))
    elif fmt == "jp2":
        # sin pérdida; conserva 16 bits por canal
        imwrite(path, img, [cv2.IMWRITE_JPEG2000_COMPRESSION_X1000, 1000])
        sidecar = True
    else:
        raise ValueError(f"Formato desconocido: {fmt}")
    if sidecar:
        md.write_sidecar(path, meta)
    return path


def jxl_available() -> bool:
    try:
        import imagecodecs
        return bool(imagecodecs.JPEGXL.available)
    except Exception:  # noqa: BLE001
        return False


def jxl_distance(quality: int) -> float:
    """Calidad estilo JPEG (1-100) -> «distancia» de libjxl (0 = sin pérdida; 1 = visualmente sin pérdida)."""
    q = int(quality)
    if q >= 100:
        return 0.0
    if q >= 30:
        return round(0.1 + (100 - q) * 0.09, 3)
    return round(6.4 + 2.5 ** ((30 - q) / 30.0) - 1.0, 3)


def save_jxl(path, img, quality=92):
    """JPEG XL con libjxl (imagecodecs): 8 o 16 bits, gris/color/alfa; calidad 100 = sin pérdida."""
    try:  # importación directa del códec (la carga diferida de imagecodecs falla en el programa empaquetado)
        from imagecodecs._jpegxl import jpegxl_encode
    except ImportError:
        try:
            from imagecodecs import jpegxl_encode
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(f"falta el códec JPEG XL (imagecodecs): {e}") from e
    a = np.asarray(img)
    if a.ndim == 3 and a.shape[2] == 1:
        a = a[..., 0]
    if a.ndim == 3:
        a = a[..., [2, 1, 0, 3]] if a.shape[2] == 4 else a[..., ::-1]  # BGR(A) -> RGB(A)
    a = np.ascontiguousarray(a)
    d = jxl_distance(quality)
    data = jpegxl_encode(a, effort=7, distance=d, lossless=(d == 0.0),
                         numthreads=max(1, (os.cpu_count() or 2) - 1))
    with open(path, "wb") as fh:
        fh.write(data)
    return path


HUGE_BYTES = 1_000_000_000  # a partir de aquí el TIFF se escribe por bloques (BigTIFF) sin copiar la imagen


def save_huge_tiff(path, img, dpi, meta=None):
    """TIFF de imágenes enormes (p. ej. 4800 ppp) escrito por mosaicos desde el array (o np.memmap)
    sin cargarlo entero en memoria. BigTIFF, compresión sin pérdida (deflate)."""
    import tifffile
    from . import metadata as md
    xmp = md.xmp_packet(meta)
    extratags = [(700, 1, len(xmp), xmp, False)] if xmp else []
    common = dict(bigtiff=True, tile=(512, 512), compression="zlib", resolution=(dpi, dpi), resolutionunit="INCH",
                  software=md.SOFTWARE, extratags=extratags)
    if _has_alpha(img):  # RGBA (zona transparente) por mosaicos, sin copiar la imagen entera
        h, w = img.shape[:2]

        def tiles():
            for y in range(0, h, 512):
                for x in range(0, w, 512):
                    t = np.zeros((512, 512, 4), img.dtype)
                    blk = np.asarray(img[y:y + 512, x:x + 512])
                    t[:blk.shape[0], :blk.shape[1]] = blk[..., [2, 1, 0, 3]]
                    yield t
        tifffile.imwrite(path, tiles(), shape=(h, w, 4), dtype=img.dtype, photometric="rgb",
                         extrasamples=["unassalpha"], **common)
        return path
    data = img[..., ::-1] if img.ndim == 3 else img  # BGR -> RGB (vista, sin copia)
    tifffile.imwrite(path, data, photometric="rgb" if img.ndim == 3 else "minisblack", **common)
    return path


TYPE_DIRS = {"tiff": "TIFF", "png": "PNG", "jpg": "JPG", "webp": "WEBP", "jp2": "JP2", "jxl": "JXL", "pdf": "PDF"}


OUTPUT_MARK = ".scanstudio_salida"


def mark_output_dir(folder: str):
    """Marca (archivo oculto) una carpeta de RESULTADOS para que ninguna importación la tome como originales."""
    p = os.path.join(folder, OUTPUT_MARK)
    if os.path.exists(p):
        return
    try:
        with open(p, "w", encoding="utf-8") as fh:
            fh.write("Carpeta de resultados de ScanStudio: no se importa como originales.\n")
        import ctypes
        ctypes.windll.kernel32.SetFileAttributesW(p, 0x02)  # oculto
    except Exception:  # noqa: BLE001
        pass


def unique_base(folder: str, name: str, exts) -> str:
    """«folder/name» libre para todas las extensiones; si ya existe, «name (2)», «name (3)»… (nunca sobrescribe)."""
    name = "".join(ch for ch in name if ch not in '<>:"/\\|?*').strip() or "imagen"
    base, k = os.path.join(folder, name), 1
    while any(os.path.exists(base + e) for e in exts):
        k += 1
        base = os.path.join(folder, f"{name} ({k})")
    return base


def save_by_type(dest_dir: str, basename: str, img, dpi, formats, quality=92, ocr=None, progress=None, meta=None,
                 problems=None, skip_existing=True) -> list:
    """Guarda cada formato en su propia carpeta junto al original: dest_dir/PDF/nombre.pdf, dest_dir/PNG/…"""
    paths = []
    for f in sorted(formats, key=lambda f: 0 if f == "tiff" else 1):
        folder = os.path.join(dest_dir, TYPE_DIRS.get(f, f.upper()))
        os.makedirs(folder, exist_ok=True)
        mark_output_dir(folder)
        done = os.path.join(folder, basename + FORMATS[f])
        if skip_existing and os.path.isfile(done) and os.path.getsize(done) > 0:
            paths.append(done)  # reintento: este formato ya se guardó la vez anterior (no se duplica)
            continue
        try:
            paths += save_multi(folder, "", img, dpi, [f], quality, ocr if f == "pdf" else None, progress,
                                meta=meta, problems=problems, basename=basename)
        except RuntimeError as e:  # ese formato falló (ya anotado en problems): se siguen los demás
            if problems is not None and not any(str(e)[:40] in p for p in problems):
                problems.append(str(e)[:160])
    if not paths:
        raise RuntimeError("No se pudo guardar en ningún formato: " + "; ".join(problems or []))
    return paths


def save_multi(folder: str, pattern: str, img: np.ndarray, dpi: int, formats, quality: int = 92,
               ocr: dict | None = None, progress=None, meta: dict | None = None, problems: list | None = None,
               basename: str | None = None, overwrite_base: str | None = None) -> list:
    """Guarda la misma imagen en varios formatos con un nombre base común. Devuelve las rutas.
    Si un formato falla (p. ej. falta memoria con imágenes enormes) se siguen guardando los demás; los fallos
    se anotan en `problems`. Sólo se lanza error si no se pudo guardar ninguno."""
    # el TIFF primero: con imágenes enormes es el único que se escribe sin copiar la imagen en memoria
    order = sorted(formats, key=lambda f: 0 if f == "tiff" else 1)
    exts = [FORMATS[f] for f in order]
    if overwrite_base:  # sustituye el archivo guardado antes (mismo nombre): sin copias
        base = overwrite_base
    else:
        base = unique_base(folder, basename, exts) if basename else next_basename(folder, pattern, exts)
    paths, errors = [], []
    for f in order:
        final = base + FORMATS[f]
        # al sobrescribir se escribe aparte y se sustituye al final: si algo falla, el anterior queda intacto
        path = base + ".scanstudio-nuevo" + FORMATS[f] if overwrite_base else final
        try:
            if f == "pdf" and ocr and is_huge(img):
                save_image(path, img, dpi, f, quality, meta=meta)
                errors.append(f"PDF: guardado SIN OCR (página de {img.shape[1]} × {img.shape[0]} px, demasiado "
                              "grande para reconocer texto; para OCR use 600 ppp o menos)")
            elif f == "pdf" and ocr:
                try:
                    save_pdf_ocr(path, [(img, dpi)], quality, progress, meta=meta, **ocr)
                except Exception as e:  # noqa: BLE001  (p. ej. una foto sin texto: «Too few characters»)
                    from .proc import Cancelled
                    if isinstance(e, Cancelled):
                        raise
                    save_image(path, img, dpi, "pdf", quality, meta=meta)  # el PDF se guarda igualmente
                    why = "no se encontró texto" if "few characters" in str(e).lower() else str(e)[:80]
                    errors.append(f"PDF: guardado sin capa de texto (OCR: {why})")
            else:
                save_image(path, img, dpi, f, quality, meta=meta)
            if path != final:
                os.replace(path, final)
                side = os.path.splitext(path)[0] + ".xmp"  # datos aparte (TIFF/PNG de 16 bits, JPEG 2000)
                if os.path.exists(side):
                    os.replace(side, os.path.splitext(final)[0] + ".xmp")
                path = final
            paths.append(path)
        except Exception as e:  # noqa: BLE001  (un formato que falla no impide guardar los demás)
            from .proc import Cancelled, log
            if isinstance(e, Cancelled):
                raise
            log(f"save_multi: {f} falló para {getattr(img, 'shape', '?')}: {e!r}")
            if os.path.exists(path):
                try:
                    os.remove(path)
                except OSError:
                    pass
            msg = "memoria insuficiente" if isinstance(e, MemoryError) or "memory" in str(e).lower() else str(e)
            errors.append(f"{f.upper()}: {msg[:120]}")
    if problems is not None:
        problems.extend(errors)
    if not paths:
        raise RuntimeError("No se pudo guardar en ningún formato: " + "; ".join(errors))
    return paths


# ------------------------------------------------------------ imágenes enormes ---
# Pillow/img2pdf rechazan más de ~179 Mpx y convertir una página de 4800 ppp (2 200 Mpx, 6,5 GB) a RGB en memoria
# hace fallar a OpenCV («Unknown C++ exception»). Por encima de este tamaño se trabaja directamente desde el
# array en disco: JPEG/PNG con OpenCV (BGR nativo, sin copias) y PDF propio con la página en franjas JPEG.
HUGE_PIXELS = 150_000_000


def is_huge(img) -> bool:
    return img is not None and hasattr(img, "shape") and img.shape[0] * img.shape[1] > HUGE_PIXELS


class HugePage:
    """Página enorme comprimida en franjas JPEG (cada una pequeña), para colocarlas juntas en una página PDF."""
    ROWS = 1024  # múltiplo de 16: sin artefactos de bloque en las uniones

    def __init__(self, img, dpi, quality=88):
        self.h, self.w = img.shape[:2]
        self.dpi = int(dpi)
        self.gray = img.ndim == 2 or img.shape[2] == 1
        self.strips = []  # (y0, filas, bytes JPEG); cada franja lleva 1 fila extra para que no quede rendija
        for y0 in range(0, self.h, self.ROWS):
            blk = np.ascontiguousarray(to_uint8(img[y0:min(self.h, y0 + self.ROWS + 1)]))
            if blk.ndim == 3 and blk.shape[2] == 1:
                blk = blk[..., 0]
            ok, buf = cv2.imencode(".jpg", blk, [cv2.IMWRITE_JPEG_QUALITY, int(quality)])
            if not ok:
                raise ValueError("no se pudo comprimir una franja de la página")
            self.strips.append((y0, blk.shape[0], buf.tobytes()))


def _pdf_str(s) -> bytes:
    """Texto PDF en UTF-16BE (admite acentos)."""
    return b"<FEFF" + str(s).encode("utf-16-be").hex().upper().encode() + b">"


def _write_pdf(path, pages, meta=None):
    """PDF escrito directamente en disco (memoria acotada). pages: HugePage o bytes de page_bytes()."""
    import zlib
    from . import metadata as md
    prepared = []  # por página: (ancho_pt, alto_pt, [(x, y, w, h, diccionario, datos)])
    for p in pages:
        if isinstance(p, HugePage):
            k = 72.0 / p.dpi
            cs = b"/DeviceGray" if p.gray else b"/DeviceRGB"
            imgs = []
            for y0, n, data in p.strips:
                d = (b"/Width %d /Height %d /ColorSpace %s /BitsPerComponent 8 /Filter /DCTDecode"
                     % (p.w, n, cs))
                imgs.append((0.0, (p.h - y0 - n) * k, p.w * k, n * k, d, data))
            prepared.append((p.w * k, p.h * k, imgs))
            continue
        im = Image.open(io.BytesIO(p))
        dpi = float((im.info.get("dpi") or (300, 300))[0]) or 300.0
        k = 72.0 / dpi
        w, h = im.size
        if im.format == "JPEG":
            cs = b"/DeviceGray" if im.mode == "L" else b"/DeviceRGB"
            d = b"/Width %d /Height %d /ColorSpace %s /BitsPerComponent 8 /Filter /DCTDecode" % (w, h, cs)
            data = bytes(p)
        else:  # blanco y negro: 1 bit por píxel, sin pérdida
            bits = np.packbits(np.asarray(im.convert("1"), dtype=bool), axis=1)
            d = b"/Width %d /Height %d /ColorSpace /DeviceGray /BitsPerComponent 1 /Filter /FlateDecode" % (w, h)
            data = zlib.compress(bits.tobytes(), 6)
        prepared.append((w * k, h * k, [(0.0, 0.0, w * k, h * k, d, data)]))
    # numeración: 1 catálogo, 2 páginas, 3 info; luego por página: página, contenido, imágenes
    nums, n = [], 4
    for _, _, imgs in prepared:
        nums.append((n, n + 1, list(range(n + 2, n + 2 + len(imgs)))))
        n += 2 + len(imgs)
    offsets = {}
    with open(path, "wb") as f:
        f.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")

        def obj(num, body, stream=None):
            offsets[num] = f.tell()
            f.write(b"%d 0 obj\n" % num)
            if stream is None:
                f.write(body + b"\nendobj\n")
            else:
                f.write(body[:-2] + b" /Length %d >>\nstream\n" % len(stream))
                f.write(stream)
                f.write(b"\nendstream\nendobj\n")
        obj(1, b"<< /Type /Catalog /Pages 2 0 R >>")
        kids = b" ".join(b"%d 0 R" % pn for pn, _, _ in nums)
        obj(2, b"<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, len(nums)))
        info = md.pdf_info(meta) if meta else {}
        entries = [b"/Producer " + _pdf_str(md.SOFTWARE), b"/Creator " + _pdf_str(md.SOFTWARE),
                   b"/CreationDate (D:" + _dt.datetime.now().strftime("%Y%m%d%H%M%S").encode() + b")"]
        for key, name in (("title", b"/Title"), ("author", b"/Author"), ("subject", b"/Subject"),
                          ("keywords", b"/Keywords")):
            if info.get(key):
                v = info[key]
                entries.append(name + b" " + _pdf_str(", ".join(v) if isinstance(v, (list, tuple)) else v))
        obj(3, b"<< " + b" ".join(entries) + b" >>")
        for (pw, ph, imgs), (pn, cn, ins) in zip(prepared, nums):
            xo = b" ".join(b"/Im%d %d 0 R" % (i, num) for i, num in enumerate(ins))
            obj(pn, b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %.4f %.4f] /Resources << /XObject << %s >> >> "
                    b"/Contents %d 0 R >>" % (pw, ph, xo, cn))
            content = b"".join(b"q %.4f 0 0 %.4f %.4f %.4f cm /Im%d Do Q\n" % (w, h, x, y, i)
                               for i, (x, y, w, h, _, _) in enumerate(imgs))
            obj(cn, b"<< >>", content)
            for (x, y, w, h, d, data), num in zip(imgs, ins):
                obj(num, b"<< /Type /XObject /Subtype /Image " + d + b" >>", data)
        xref = f.tell()
        f.write(b"xref\n0 %d\n0000000000 65535 f \n" % n)
        for i in range(1, n):
            f.write(b"%010d 00000 n \n" % offsets[i])
        f.write(b"trailer\n<< /Size %d /Root 1 0 R /Info 3 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (n, xref))
    return path


def _jfif_dpi(path, dpi):
    """Escribe la resolución en la cabecera JFIF de un JPEG hecho por OpenCV (sin reescribir el archivo)."""
    with open(path, "r+b") as f:
        head = f.read(20)
        if head[6:11] == b"JFIF\x00":
            f.seek(13)
            f.write(bytes([1]) + int(dpi).to_bytes(2, "big") * 2)


def _png_dpi(path, dpi):
    """Inserta el bloque pHYs (resolución) tras la cabecera de un PNG hecho por OpenCV."""
    import struct
    import zlib
    ppm = int(round(dpi / 0.0254))
    body = b"pHYs" + struct.pack(">IIB", ppm, ppm, 1)
    chunk = struct.pack(">I", 9) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
    tmp = path + ".tmp"
    with open(path, "rb") as src, open(tmp, "wb") as dst:
        head = src.read(33)  # firma (8) + IHDR (25)
        dst.write(head + chunk)
        shutil.copyfileobj(src, dst, 16 << 20)
    os.replace(tmp, path)


def save_huge_image(path, img, dpi, fmt, quality=92, meta=None):
    """JPEG/PNG/JPEG 2000 de imágenes enormes directamente desde el array (o el archivo en disco)."""
    from . import metadata as md
    a = img if img.flags["C_CONTIGUOUS"] else np.ascontiguousarray(img)
    if a.ndim == 3 and a.shape[2] == 1:
        a = a[..., 0]
    if fmt == "jpg":
        ok = cv2.imwrite(path, to_uint8(a), [cv2.IMWRITE_JPEG_QUALITY, int(quality)])
        if ok:
            _jfif_dpi(path, dpi)
    elif fmt == "png":
        ok = cv2.imwrite(path, a, [cv2.IMWRITE_PNG_COMPRESSION, 3])
        if ok:
            _png_dpi(path, dpi)
    elif fmt == "jp2":
        ok = cv2.imwrite(path, a, [cv2.IMWRITE_JPEG2000_COMPRESSION_X1000, 1000])
    elif fmt == "webp":
        raise ValueError(f"WebP no admite más de 16 383 px por lado (esta imagen mide {a.shape[1]} × {a.shape[0]}); "
                         "use TIFF, PNG o JPEG")
    else:
        raise ValueError(f"Formato desconocido: {fmt}")
    if not ok:
        raise ValueError(f"no se pudo escribir el {fmt.upper()}")
    md.write_sidecar(path, meta)
    return path


def page_bytes(img, dpi, quality=88):
    """Página comprimida para PDF (JPEG, o TIFF G4 si es blanco y negro). Permite liberar el array enseguida.
    Las páginas enormes se comprimen en franjas (HugePage)."""
    img = flatten_alpha(img)  # el PDF no admite la zona transparente: blanco
    if is_huge(img):
        return HugePage(img, dpi, quality)
    buf = io.BytesIO()
    if is_binary(img):
        Image.fromarray(img, "L").convert("1").save(buf, format="TIFF", compression="group4", dpi=(dpi, dpi))
    else:
        pil = _pil(to_uint8(img))
        pil.save(buf, format="JPEG", quality=int(quality), dpi=(dpi, dpi), optimize=True, **_icc(pil))
    return buf.getvalue()


_page_bytes = page_bytes  # compatibilidad


def _as_bytes(item, quality):
    return item if isinstance(item, (bytes, bytearray, HugePage)) else page_bytes(item[0], item[1], quality)


def save_pdf(path: str, pages, quality: int = 88, meta: dict | None = None):
    """pages: lista de (imagen, ppp) o de bytes ya comprimidos con page_bytes()."""
    import img2pdf
    from . import metadata as md
    data = [_as_bytes(p, quality) for p in pages]
    if any(isinstance(d, HugePage) for d in data):
        return _write_pdf(path, data, meta)  # img2pdf/Pillow no admiten páginas de miles de megapíxeles
    info = md.pdf_info(meta)
    if "keywords" in info:
        info["keywords"] = [k.strip() for k in info["keywords"].split(",")]
    with open(path, "wb") as fh:
        fh.write(img2pdf.convert(data, producer=md.SOFTWARE, creator=md.SOFTWARE, **info))
    return path


# ------------------------------------------------------------ OCR --------------
def find_tesseract():
    exe = shutil.which("tesseract")
    if exe:
        return exe
    for base in (os.environ.get("ProgramFiles", r"C:\Program Files"),
                 os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs")):
        cand = os.path.join(base, "Tesseract-OCR", "tesseract.exe")
        if os.path.isfile(cand):
            return cand
    return None


def tesseract_langs(exe):
    try:
        out = subprocess.run([exe, "--list-langs"], capture_output=True, text=True, timeout=20,
                             creationflags=_NOWIN).stdout
        return [l.strip() for l in out.splitlines()[1:] if l.strip()]
    except Exception:
        return []


_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def find_ocrmypdf():
    """Devuelve la orden para ejecutar OCRmyPDF (lista) o None."""
    exe = shutil.which("ocrmypdf")
    if exe:
        return [exe]
    import importlib.util
    import sys
    if getattr(sys, "frozen", False):
        # en el .exe no hay intérprete: buscar el ocrmypdf.exe instalado con Python
        for base in (os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Python"),):
            if os.path.isdir(base):
                for d in sorted(os.listdir(base), reverse=True):
                    cand = os.path.join(base, d, "Scripts", "ocrmypdf.exe")
                    if os.path.isfile(cand):
                        return [cand]
        return None
    if importlib.util.find_spec("ocrmypdf"):
        return [sys.executable, "-m", "ocrmypdf"]
    return None


def _ocr_env():
    env = dict(os.environ)
    t = find_tesseract()
    if t:
        env["PATH"] = os.path.dirname(t) + os.pathsep + env.get("PATH", "")
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def ocr_engines():
    """Motores OCR instalados en el equipo: [(id, nombre_visible)]."""
    out = []
    tess = find_tesseract()
    from . import ocr_combo
    if tess or ocr_combo.windows_languages():
        out.append(("combinado", "Combinado: todos los modelos instalados (recomendado)"))
    if tess and find_ocrmypdf():
        out.append(("ocrmypdf", "OCRmyPDF + Tesseract (recomendado: endereza y gira páginas)"))
    if tess:
        out.append(("tesseract", "Tesseract directo"))
    return out


def ocr_languages():
    tess = find_tesseract()
    langs = [l for l in tesseract_langs(tess) if l != "osd"] if tess else []
    combos = []
    if "spa" in langs and "eng" in langs:
        combos.append("spa+eng")  # (siempre el primero: el español es el idioma predeterminado)
    if "spa_old" in langs and "spa" in langs:
        combos.append("spa_old+spa")  # impresos antiguos: ſ larga, ç, abreviaturas, ortografía histórica
    for other in ("fra", "deu"):
        if "spa" in langs and other in langs:
            combos.append("spa+" + other)
    if all(l in langs for l in ("spa", "eng", "fra", "deu")):
        combos.append("spa+eng+fra+deu")
    order = {"spa": 0, "spa_old": 1, "eng": 2, "fra": 3, "deu": 4}
    return combos + sorted(langs, key=lambda l: (order.get(l, 9), l))


def ocr_description():
    tess = find_tesseract()
    parts = []
    if tess:
        try:
            v = subprocess.run([tess, "--version"], capture_output=True, text=True, timeout=10,
                               creationflags=_NOWIN).stdout.split("\n")[0]
        except Exception:
            v = "Tesseract"
        parts.append(v.strip())
    om = find_ocrmypdf()
    if om:
        try:
            v = subprocess.run(om + ["--version"], capture_output=True, text=True, timeout=30,
                               creationflags=_NOWIN, env=_ocr_env()).stdout.strip()
            parts.append(f"OCRmyPDF {v}")
        except Exception:
            parts.append("OCRmyPDF")
    from . import ocr_combo
    if ocr_combo.rapid_available():
        parts.append("PaddleOCR PP-OCRv5 (RapidOCR)")
    win = ocr_combo.windows_languages()
    if win:
        parts.append("OCR de Windows (" + ", ".join(win) + ")")
    return " · ".join(parts) if parts else "No se encontró ningún motor OCR."


def save_pdf_ocr(path: str, pages, quality: int = 88, progress=None, engine: str = "auto",
                 lang: str = "", sidecar: bool = False, deskew: bool = False, meta: dict | None = None,
                 results: list | None = None, markdown: bool = False, names: list | None = None) -> str:
    """PDF con capa de texto buscable. engine: auto | combinado | ocrmypdf | tesseract.
    results (sólo «combinado»): lista con el resultado ya hecho (o editado) de cada página; se completa con lo
    reconocido, para conservarlo y poder revisarlo.
    markdown (uniones finales): escribe además nombre.md con todo el texto, marcando inicio y fin de cada página
    (names: nombre de cada página, opcional).
    pages: lista de (imagen, ppp) o de bytes ya comprimidos (page_bytes) para no retener los arrays."""
    engines = [e for e, _ in ocr_engines()]
    if not engines:
        raise RuntimeError("No hay un motor OCR instalado (Tesseract / OCRmyPDF).")
    if engine == "auto" or engine not in engines:
        engine = engines[0]
    langs = ocr_languages()
    if not lang or any(l not in tesseract_langs(find_tesseract()) for l in lang.split("+")):
        lang = langs[0] if langs else "eng"
    pages = [_as_bytes(p, quality) for p in pages]
    if engine == "combinado":
        from . import ocr_combo
        if results is None:
            results = []
        ocr_combo.save_pdf(path, pages, quality, progress, lang, sidecar, meta, results)
        texts = [ocr_combo.reading_text(r) for r in results]
        label = "combinado (" + ", ".join((next((r for r in results if r), {}) or {}).get("engines", [])) + ")"
    else:
        if engine == "ocrmypdf":
            _ocr_ocrmypdf(path, pages, quality, lang, sidecar, progress, deskew, meta)
        else:
            _ocr_tesseract(path, pages, lang, sidecar, progress, meta)
        texts = pdf_page_texts(path) if markdown else []
        label = "OCRmyPDF + Tesseract" if engine == "ocrmypdf" else "Tesseract"
    if markdown:
        write_markdown(os.path.splitext(path)[0] + ".md", texts, meta=meta, engine=f"{label}, idioma {lang}",
                       names=names, pdf_name=os.path.basename(path))
    return path


def pdf_page_texts(path):
    """Texto de cada página de un PDF (capa de texto)."""
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(path)
    try:
        return [doc[i].get_textpage().get_text_range().replace("\r\n", "\n") for i in range(len(doc))]
    finally:
        doc.close()


def _md_paragraphs(text):
    """Texto de una página → párrafos de Markdown: une las líneas de cada párrafo (y las palabras partidas con
    guion a final de línea) y escapa lo que Markdown tomaría por formato."""
    import re
    from .ocr_combo import dehyphenate
    out = []
    for block in re.split(r"\n\s*\n", dehyphenate(text or "").strip()):
        lines = [l.strip() for l in block.splitlines() if l.strip()]
        if not lines:
            continue
        para = " ".join(lines)  # (las palabras partidas con guion ya vienen unidas)
        para = re.sub(r"([\\`*_\[\]<>|])", r"\\\1", para)
        para = re.sub(r"^(#{1,6}\s|>|[-+]\s|\d+[.)]\s|=+$|-{3,}$)", r"\\\1", para)
        out.append(para)
    return out


def _join_across_pages(texts):
    """Una palabra partida con guion al final de una página y terminada en la siguiente («hidal-» | «go»): queda
    completa al final de la página donde empieza (y se quita del principio de la siguiente)."""
    import re
    from .ocr_combo import HYPHENS, _continues, join_hyphen
    out = [t or "" for t in texts]
    end = re.compile(r"([^\W\d_]+)[%s]\s*$" % HYPHENS)
    start = re.compile(r"^\s*([^\W\d_]+)([^\w\s]*)[ \t]*\n?")
    for k in range(len(out) - 1):
        m1, m2 = end.search(out[k]), start.match(out[k + 1])
        if m1 and m2 and _continues(m1.group(1), m2.group(1)):
            out[k] = out[k][:m1.start()] + join_hyphen(m1.group(1), m2.group(1)) + m2.group(2)
            out[k + 1] = out[k + 1][m2.end():]
    return out


def write_markdown(md_path, texts, meta=None, engine="", names=None, pdf_name=""):
    """Conglomerado final en Markdown: todo el texto del documento, con el inicio y el fin de cada página
    marcados (encabezado + comentario de inicio, línea y comentario de fin)."""
    import datetime as _d
    title = (meta or {}).get("title") or os.path.splitext(pdf_name or os.path.basename(md_path))[0]
    n = len(texts)
    lines = [f"# {title}", "",
             f"> Texto reconocido (OCR) de **{n} página{'s' if n != 1 else ''}**" +
             (f" · PDF: `{pdf_name}`" if pdf_name else "") + f" · {_d.date.today().isoformat()}" +
             (f" · OCR: {engine}" if engine else ""), ""]
    texts = _join_across_pages(texts)
    for k, t in enumerate(texts, 1):
        name = (names or [None] * n)[k - 1] if names and k - 1 < len(names) else None
        head = f"Página {k} de {n}" + (f" · {name}" if name and name != f"Página {k}" else "")
        lines += ["---", "", f"<!-- INICIO DE PÁGINA {k} -->", f"## {head}", ""]
        paras = _md_paragraphs(t)
        lines += [x for p in paras for x in (p, "")] if paras else ["*(página sin texto reconocido)*", ""]
        lines += [f"*— Fin de la página {k} —*", f"<!-- FIN DE PÁGINA {k} -->", ""]
    with open(md_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines))
    return md_path


def _ocr_timeout(n_pages):
    return 180 + 120 * n_pages


def _page_progress(progress, total, label, pattern):
    import re
    rx = re.compile(pattern)

    def on_line(line):
        if not progress:
            return
        m = rx.search(line)
        if m:
            n = min(total, int(m.group(1)))
            progress(f"{label}: página {n} de {total}…", 0.5 + 0.45 * n / max(1, total))
    return on_line


def _ocr_ocrmypdf(path, pages, quality, lang, sidecar, progress, deskew=False, meta=None):
    from . import metadata as md
    from .proc import run_lines
    tmpdir = tempfile.mkdtemp(prefix="scanstudio_ocr_")
    try:
        src = os.path.join(tmpdir, "in.pdf")
        save_pdf(src, pages, quality)
        out = os.path.join(tmpdir, "out.pdf")
        cmd = find_ocrmypdf() + ["-l", lang, "--output-type", "pdf", "--rotate-pages", "--skip-text",
                                 "--jobs", str(max(1, (os.cpu_count() or 2) - 1))]
        if deskew:
            cmd.append("--deskew")
        for k, v in md.pdf_info(meta).items():
            cmd += [f"--{k}", v]
        if sidecar:
            cmd += ["--sidecar", os.path.join(tmpdir, "out.txt")]
        cmd += [src, out]
        if progress:
            progress(f"OCRmyPDF: reconociendo texto ({lang}) en {len(pages)} página(s)…")
        code, tail = run_lines(cmd, _page_progress(progress, len(pages), "OCRmyPDF", r"^\s*(\d+)\s"),
                               timeout=_ocr_timeout(len(pages)), env=_ocr_env())
        if code not in (0, 10) or not os.path.exists(out):  # 10 = advertencia PDF/A
            raise RuntimeError("OCRmyPDF falló: " + "\n".join(tail)[-500:])
        shutil.move(out, path)
        if sidecar and os.path.exists(os.path.join(tmpdir, "out.txt")):
            shutil.move(os.path.join(tmpdir, "out.txt"), os.path.splitext(path)[0] + ".txt")
        return path
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _set_pdf_meta(path, meta):
    """Propiedades del PDF para la vía Tesseract (si pikepdf está disponible)."""
    from . import metadata as md
    info = md.pdf_info(meta)
    if not info:
        return
    try:
        import pikepdf
    except ImportError:
        return
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        for k, key in (("title", "/Title"), ("author", "/Author"), ("subject", "/Subject"), ("keywords", "/Keywords")):
            if k in info:
                pdf.docinfo[key] = info[k]
        pdf.save(path)


def set_pdf_details(path, meta):
    """Datos de catálogo del PDF que no admiten img2pdf/OCRmyPDF: propiedades del documento (también editorial,
    fecha y dimensiones, que Windows/Acrobat muestran como propiedades personalizadas) y XMP Dublin Core."""
    from . import metadata as md
    m = md.clean(meta)
    if not m:
        return False
    try:
        import pikepdf
    except ImportError:
        return False
    info = md.pdf_info(m)
    iso = md.iso_date(m.get("date", ""))
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        for k, key in (("title", "/Title"), ("author", "/Author"), ("subject", "/Subject"),
                       ("keywords", "/Keywords")):
            if k in info:
                pdf.docinfo[key] = info[k]
        for k, key in (("publisher", "/Publisher"), ("date", "/Fecha"), ("dimensions", "/Dimensiones")):
            if m.get(k):
                pdf.docinfo[key] = m[k]
        with pdf.open_metadata(set_pikepdf_as_editor=False) as x:
            if m.get("title"):
                x["dc:title"] = m["title"]
            if m.get("creator"):
                x["dc:creator"] = [m["creator"]]
            if m.get("publisher"):
                x["dc:publisher"] = {m["publisher"]}
            if iso:
                x["dc:date"] = [iso]
            if info.get("subject"):
                x["dc:description"] = info["subject"]
            x["xmp:CreatorTool"] = md.SOFTWARE
        pdf.save(path)
    return True


def _ocr_tesseract(path, pages, lang, sidecar, progress, meta=None):
    from .proc import run_lines
    exe = find_tesseract()
    tmpdir = tempfile.mkdtemp(prefix="scanstudio_ocr_")
    try:
        files = []
        for i, data in enumerate(pages):
            ext = ".tif" if data[:2] in (b"II", b"MM") else ".jpg"
            p = os.path.join(tmpdir, f"p{i:04d}{ext}")
            with open(p, "wb") as fh:
                fh.write(data)
            files.append(p)
        lst = os.path.join(tmpdir, "pages.txt")
        with open(lst, "w", encoding="utf-8") as fh:
            fh.write("\n".join(files))
        base = os.path.join(tmpdir, "out")
        if progress:
            progress(f"Reconociendo texto (OCR, idioma: {lang})…")
        outs = ["pdf"] + (["txt"] if sidecar else [])
        code, tail = run_lines([exe, lst, base, "-l", lang] + outs,
                               _page_progress(progress, len(pages), "Tesseract", r"Page (\d+)"),
                               timeout=_ocr_timeout(len(pages)), env=_ocr_env())
        if code != 0 or not os.path.exists(base + ".pdf"):
            raise RuntimeError("Tesseract falló: " + "\n".join(tail)[-400:])
        shutil.move(base + ".pdf", path)
        _set_pdf_meta(path, meta)
        if sidecar and os.path.exists(base + ".txt"):
            shutil.move(base + ".txt", os.path.splitext(path)[0] + ".txt")
        return path
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


# ------------------------------------------------------------ nombres ----------
def named_file(folder: str, name: str, exts) -> str:
    """«nombre.ext» en la carpeta; si ya existe (con cualquiera de las extensiones), «nombre (2).ext»…"""
    exts = [exts] if isinstance(exts, str) else list(exts)
    k = 1
    while True:
        base = os.path.join(folder, name if k == 1 else f"{name} ({k})")
        if not any(os.path.exists(base + e) for e in exts):
            return base + exts[0]
        k += 1


def next_basename(folder: str, pattern: str, exts) -> str:
    """Ruta base (sin extensión) libre para TODAS las extensiones indicadas."""
    return os.path.splitext(next_filename(folder, pattern, list(exts)))[0]


def next_filename(folder: str, pattern: str, ext) -> str:
    """ext puede ser una extensión o una lista: el nombre debe estar libre para todas."""
    exts = [ext] if isinstance(ext, str) else list(ext)
    now = _dt.datetime.now()
    if "{n" not in pattern:
        pattern += "_{n:03d}"
    n = 1
    while True:
        try:
            name = pattern.format(fecha=now.strftime("%Y-%m-%d"), hora=now.strftime("%H%M%S"), n=n)
        except (KeyError, ValueError, IndexError):
            name = f"escaneo_{n:03d}"
        name = "".join(ch for ch in name if ch not in '<>:"/\\|?*')
        base = os.path.join(folder, name)
        if not any(os.path.exists(base + e) for e in exts):
            return base + exts[0]
        n += 1
