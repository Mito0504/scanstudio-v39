"""Catálogo de ScanStudio: biblioteca de libros y galería de imágenes.

Base de datos SQLite (con búsqueda de texto completo FTS5) en %LOCALAPPDATA%\\ScanStudio\\catalogo. Los archivos
NO se guardan dentro: la galería tiene una carpeta raíz en el disco y cada carpeta de la galería es una carpeta
real dentro de ella. Cada imagen tiene un código único (IMG-000123) y cada libro el suyo (LIB-0001).

Versiones: varias imágenes pueden ser la misma (otra copia, otro escaneo, sacada de un libro…). Se enlazan a una
principal —por defecto la de mejor calidad— y las demás quedan como «demás versiones».
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import shutil
import sqlite3
import threading

import cv2
import numpy as np

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp", ".jxl", ".jp2", ".bmp", ".heic", ".heif"}
MASTER_EXTS = {".tif", ".tiff", ".jxl", ".jp2", ".pdf"}
DEFAULT_CATEGORIES = ["Políticos", "Diplomáticos", "Presidentes", "Comerciantes", "Militares", "Religiosos",
                      "Artistas", "Escritores", "Científicos", "Educadores", "Deportistas", "Familia", "Retratos",
                      "Grupos", "Eventos", "Paisajes", "Arquitectura", "Ciudades", "Transporte", "Agricultura",
                      "Documentos", "Mapas", "Grabados", "Ilustraciones"]
# campos de una imagen que se pueden editar (clave, etiqueta)
MEDIUMS = ["Fotografía", "Negativo", "Diapositiva", "Postal", "Documento", "Carta", "Manuscrito", "Recorte de prensa",
           "Mapa", "Plano", "Pintura", "Acuarela", "Dibujo", "Grabado", "Litografía", "Ilustración", "Afiche",
           "Tarjeta", "Otro"]
FIELDS = [("title", "Título"), ("medium", "Medio"), ("description", "Descripción"), ("date", "Fecha"),
          ("creator", "Autor / fotógrafo"), ("engraver", "Grabador"), ("studio", "Estudio"),
          ("publisher", "Editorial"), ("source", "Imagen sacada de"), ("url", "URL de origen (si se descargó)"),
          ("people", "Personas en la imagen"),
          ("place", "Lugar (país, provincia, ciudad…)"), ("view", "Vista"), ("lat", "Latitud"),
          ("lon", "Longitud"), ("keywords", "Palabras clave"), ("rights", "Derechos"),
          ("status", "Estado"), ("owner", "Propietario actual"), ("holder_location", "Ubicación actual del original"),
          ("contact", "Contacto (teléfono, correo, dirección)"), ("notes", "Notas")]
# datos de propiedad y custodia (también de los libros)
CUSTODY_FIELDS = [("status", "Estado"), ("owner", "Propietario actual"),
                  ("holder_location", "Ubicación actual del original"), ("contact", "Contacto"),
                  ("url", "URL de origen (si se descargó)")]
STATUSES = ["En custodia", "En préstamo", "En exhibición", "En restauración", "En tránsito", "Devuelto al propietario",
            "Donado", "Vendido", "Extraviado", "Perdido", "Robado", "Destruido", "Sólo copia digital",
            "Desconocido"]
CUSTODY_EVENTS = {  # movimiento → estado en que queda (None: no cambia)
    "Ingreso / adquisición": "En custodia", "Préstamo (sale)": "En préstamo", "Devolución (vuelve)": "En custodia",
    "Traslado": None, "Exhibición": "En exhibición", "Restauración": "En restauración",
    "Devolución al propietario": "Devuelto al propietario", "Donación": "Donado", "Venta": "Vendido",
    "Extravío": "Extraviado", "Pérdida": "Perdido", "Robo": "Robado", "Hallazgo / recuperación": "En custodia",
    "Destrucción": "Destruido", "Digitalización": None, "Revisión / inventario": None, "Otro": None}
TEXT_FIELDS = [k for k, _ in FIELDS if k not in ("lat", "lon")]
_LOCK = threading.RLock()
_DB = None
_DB_PATH = None


def folder():
    d = os.environ.get("SCANSTUDIO_CATALOG_DIR") or os.path.join(
        os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "ScanStudio", "catalogo")
    os.makedirs(d, exist_ok=True)
    return d


def thumbs_dir():
    d = os.path.join(folder(), "miniaturas")
    os.makedirs(d, exist_ok=True)
    return d


SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS folders(id INTEGER PRIMARY KEY, name TEXT NOT NULL, parent INTEGER,
    UNIQUE(name, parent));
CREATE TABLE IF NOT EXISTS books(id INTEGER PRIMARY KEY, code TEXT UNIQUE, title TEXT, author TEXT,
    publisher TEXT, date TEXT, dimensions TEXT, pages INTEGER, pdf TEXT, md TEXT, txt TEXT, created TEXT,
    meta TEXT);
CREATE TABLE IF NOT EXISTS images(id INTEGER PRIMARY KEY, code TEXT UNIQUE, folder INTEGER, production TEXT,
    files TEXT, width INTEGER, height INTEGER, dpi INTEGER, depth INTEGER, quality REAL, book INTEGER,
    book_page INTEGER, primary_id INTEGER, phash TEXT, favorite INTEGER DEFAULT 0, rating INTEGER DEFAULT 0,
    lat REAL, lon REAL, created TEXT, meta TEXT, faces_done INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS categories(name TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS image_categories(image INTEGER, category TEXT, PRIMARY KEY(image, category));
CREATE TABLE IF NOT EXISTS persons(id INTEGER PRIMARY KEY, name TEXT UNIQUE, categories TEXT, notes TEXT);
CREATE TABLE IF NOT EXISTS faces(id INTEGER PRIMARY KEY, image INTEGER, box TEXT, emb BLOB, person INTEGER,
    suggested INTEGER, score REAL, rejected TEXT);
CREATE TABLE IF NOT EXISTS link_ignored(a INTEGER, b INTEGER, PRIMARY KEY(a, b));
CREATE TABLE IF NOT EXISTS custody(id INTEGER PRIMARY KEY, kind TEXT, ref INTEGER, date TEXT, event TEXT,
    from_party TEXT, to_party TEXT, location TEXT, contact TEXT, notes TEXT, created TEXT);
CREATE INDEX IF NOT EXISTS i_custody ON custody(kind, ref);
CREATE INDEX IF NOT EXISTS i_img_folder ON images(folder);
CREATE INDEX IF NOT EXISTS i_img_book ON images(book);
CREATE INDEX IF NOT EXISTS i_img_primary ON images(primary_id);
CREATE INDEX IF NOT EXISTS i_face_img ON faces(image);
CREATE INDEX IF NOT EXISTS i_face_person ON faces(person);
CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(kind UNINDEXED, ref UNINDEXED, code, body,
    tokenize='unicode61 remove_diacritics 2');
"""


def db():
    """Conexión (una por proceso, protegida con un cerrojo)."""
    global _DB, _DB_PATH
    path = os.path.join(folder(), "catalogo.db")
    with _LOCK:
        if _DB is None or _DB_PATH != path:
            _DB = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
            _DB.row_factory = sqlite3.Row
            _DB.execute("PRAGMA journal_mode=WAL")
            _DB.execute("PRAGMA foreign_keys=OFF")
            _DB.executescript(SCHEMA)
            if not _DB.execute("SELECT 1 FROM categories LIMIT 1").fetchone():
                _DB.executemany("INSERT OR IGNORE INTO categories(name) VALUES(?)",
                                [(c,) for c in DEFAULT_CATEGORIES])
            _DB_PATH = path
        return _DB


def close():
    global _DB
    with _LOCK:
        if _DB is not None:
            _DB.close()
            _DB = None


def _now():
    return _dt.datetime.now().isoformat(timespec="seconds")


def setting(key, default=None):
    r = db().execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def set_setting(key, value):
    with _LOCK:
        db().execute("INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)", (key, str(value)))


# ------------------------------------------------------------------ carpetas (también en el disco)
def root():
    """Carpeta raíz de la galería en el disco."""
    r = os.environ.get("SCANSTUDIO_GALLERY_DIR") or setting("raiz")
    if not r:
        r = os.path.join(os.path.expanduser("~"), "Pictures", "ScanStudio Galería")
        set_setting("raiz", r)
    os.makedirs(r, exist_ok=True)
    return r


def set_root(path):
    set_setting("raiz", path)
    os.makedirs(path, exist_ok=True)


def folder_chain(fid):
    names = []
    while fid:
        r = db().execute("SELECT name, parent FROM folders WHERE id=?", (fid,)).fetchone()
        if r is None:
            break
        names.append(r["name"])
        fid = r["parent"]
    return list(reversed(names))


def folder_dir(fid):
    return os.path.join(root(), *folder_chain(fid)) if fid else root()


def _clean_name(name):
    import re
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", name or "").strip(" .")
    return re.sub(r"\s+", " ", s)[:120] or "Carpeta"


def make_folder(name, parent=None):
    """Crea (o devuelve) una carpeta de la galería, también en el disco."""
    name = _clean_name(name)
    with _LOCK:
        r = db().execute("SELECT id FROM folders WHERE name=? AND parent IS ?", (name, parent)).fetchone()
        fid = r["id"] if r else db().execute("INSERT INTO folders(name, parent) VALUES(?, ?)",
                                              (name, parent)).lastrowid
    os.makedirs(folder_dir(fid), exist_ok=True)
    return fid


def folder_path(names):
    """Carpeta por su ruta (lista de nombres), creándola si hace falta."""
    fid = None
    for n in names:
        fid = make_folder(n, fid)
    return fid


def folders(parent=None):
    return [dict(r) for r in db().execute("SELECT * FROM folders WHERE parent IS ? ORDER BY name", (parent,))]


def all_folders():
    return [dict(r) for r in db().execute("SELECT * FROM folders ORDER BY name")]


def rename_folder(fid, name):
    """Renombra la carpeta (y la del disco)."""
    name = _clean_name(name)
    old = folder_dir(fid)
    with _LOCK:
        db().execute("UPDATE folders SET name=? WHERE id=?", (name, fid))
        new = folder_dir(fid)
        if os.path.isdir(old) and not os.path.exists(new):
            os.rename(old, new)
            _rebase_paths(old, new)


def _rebase_paths(old, new):
    old_n = os.path.normcase(os.path.abspath(old)) + os.sep
    for r in db().execute("SELECT id, production, files FROM images").fetchall():
        files = json.loads(r["files"] or "[]")
        moved = [new + f[len(old):] if os.path.normcase(os.path.abspath(f)).startswith(old_n) else f for f in files]
        prod = r["production"]
        if prod and os.path.normcase(os.path.abspath(prod)).startswith(old_n):
            prod = new + prod[len(old):]
        if moved != files or prod != r["production"]:
            db().execute("UPDATE images SET files=?, production=? WHERE id=?", (json.dumps(moved), prod, r["id"]))


def delete_folder(fid):
    """Quita una carpeta VACÍA (de la galería y del disco). Devuelve False si tiene imágenes o subcarpetas."""
    if db().execute("SELECT 1 FROM images WHERE folder=?", (fid,)).fetchone() or folders(fid):
        return False
    d = folder_dir(fid)
    with _LOCK:
        db().execute("DELETE FROM folders WHERE id=?", (fid,))
    try:
        os.rmdir(d)
    except OSError:
        pass
    return True


# ------------------------------------------------------------------ calidad, huellas, miniaturas
def _read(path, side=None):
    from .importer import read_page
    try:
        img = read_page(path, 0)[0]
    except Exception:  # noqa: BLE001
        img = None
    if img is None:
        return None
    if side:
        from .imgio import downscale
        img, _ = downscale(img, side)
    from .imgio import to_uint8
    img = to_uint8(img)
    if img.ndim == 3 and img.shape[2] == 4:
        img = np.ascontiguousarray(img[..., :3])
    return img


def phash(img):
    """Huella perceptiva (DCT 32×32 → 64 bits) en hexadecimal."""
    g = img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    g = cv2.resize(g, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    d = cv2.dct(g)[:8, :8].flatten()
    bits = d[1:] > np.median(d[1:])
    v = 0
    for b in bits:
        v = (v << 1) | int(b)
    return f"{v:016x}"


def hamming(a, b):
    return bin(int(a, 16) ^ int(b, 16)).count("1") if a and b else 64


def _thumb_path(code):
    return os.path.join(thumbs_dir(), code + ".jpg")


def make_thumb(code, img, side=320):
    from .imgio import downscale
    t, _ = downscale(img, side)
    cv2.imencode(".jpg", t, [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tofile(_thumb_path(code))


def thumb(code):
    p = _thumb_path(code)
    return p if os.path.isfile(p) else None


def quality_of(w, h, depth=8):
    return float(w) * float(h) * (2.0 if depth and depth > 8 else 1.0)


# ------------------------------------------------------------------ imágenes
def _code(prefix, n, width):
    return f"{prefix}-{n:0{width}d}"


def _index(kind, ref, code, body):
    with _LOCK:
        db().execute("DELETE FROM search WHERE kind=? AND ref=?", (kind, ref))
        db().execute("INSERT INTO search(kind, ref, code, body) VALUES(?, ?, ?, ?)", (kind, ref, code, body))


def _image_body(r, meta):
    cats = [c["category"] for c in db().execute("SELECT category FROM image_categories WHERE image=?", (r["id"],))]
    persons = [f"{p['name']} {p['categories'] or ''}" for p in db().execute(
        "SELECT DISTINCT p.name, p.categories FROM faces f JOIN persons p ON p.id=f.person WHERE f.image=?",
        (r["id"],))]
    book = ""
    if r["book"]:
        b = db().execute("SELECT title, author, code FROM books WHERE id=?", (r["book"],)).fetchone()
        if b:
            book = " ".join(x or "" for x in (b["title"], b["author"], b["code"]))
    folder_names = " ".join(folder_chain(r["folder"]))
    parts = [meta.get(k, "") for k in TEXT_FIELDS] + cats + persons + [book, folder_names]
    parts += [meta.get(k, "") for k in ("book_title", "book_author", "book_publisher", "book_date")]
    files = " ".join(os.path.basename(f) for f in json.loads(r["files"] or "[]"))
    files += " " + " ".join(" ".join(str(c[k] or "") for k in ("event", "from_party", "to_party", "location"))
                            for c in custody_of("img", r["id"]))
    return " ".join(str(x) for x in parts if x) + " " + files


def reindex_image(iid):
    r = db().execute("SELECT * FROM images WHERE id=?", (iid,)).fetchone()
    if r:
        _index("img", iid, r["code"], _image_body(r, json.loads(r["meta"] or "{}")))


def _production_of(files):
    for f in files:
        if os.path.splitext(f)[0].endswith("_produccion"):
            return f
    for f in files:
        if os.path.splitext(f)[1].lower() in (".png", ".jpg", ".jpeg", ".webp"):
            return f
    return next((f for f in files if os.path.splitext(f)[1].lower() in IMAGE_EXTS), None)


def _best_readable(files):
    """El archivo de mejor calidad que se puede leer (para medir y comparar)."""
    order = [".tif", ".tiff", ".png", ".jxl", ".jp2", ".webp", ".jpg", ".jpeg", ".bmp", ".heic", ".heif"]
    for ext in order:
        for f in files:
            if os.path.splitext(f)[1].lower() == ext and not os.path.splitext(f)[0].endswith("_produccion"):
                return f
    return _production_of(files)


def add_image(files, meta=None, dpi=None, folder_id=None, book_id=None, book_page=None, img=None,
              categories=None, link_matches=True):
    """Registra una imagen (sus archivos: producción, masters…). Devuelve el id. img: la imagen en memoria si
    ya se tiene (si no, se lee del archivo)."""
    files = [os.path.abspath(f) for f in files if f and os.path.isfile(f)]
    if not files:
        return None
    meta = {k: str(v) for k, v in (meta or {}).items() if v not in (None, "")}
    prod = _production_of(files)
    if img is None:
        img = _read(_best_readable(files) or prod)
    h, w = img.shape[:2] if img is not None else (0, 0)
    depth = 16 if img is not None and img.dtype == np.uint16 else 8
    small = None
    if img is not None:
        from .imgio import downscale, to_uint8
        small = to_uint8(downscale(img, 640)[0])
        if small.ndim == 3 and small.shape[2] == 4:
            small = np.ascontiguousarray(small[..., :3])
    ph = phash(small) if small is not None else None
    lat = _num(meta.pop("lat", None))
    lon = _num(meta.pop("lon", None))
    if book_id is None and meta.get("book_title"):
        book_id = find_book(meta.get("book_title"), meta.get("book_author"))
    if book_page is None and meta.get("book_page", "").isdigit():
        book_page = int(meta["book_page"])
    with _LOCK:
        c = db()
        iid = c.execute("INSERT INTO images(folder, production, files, width, height, dpi, depth, quality, book, "
                        "book_page, phash, lat, lon, created, meta) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (folder_id, prod, json.dumps(files), w, h, dpi, depth, quality_of(w, h, depth), book_id,
                         book_page, ph, lat, lon, _now(), json.dumps(meta, ensure_ascii=False))).lastrowid
        code = _code("IMG", iid, 6)
        c.execute("UPDATE images SET code=? WHERE id=?", (code, iid))
        for cat in categories or []:
            add_category(cat)
            c.execute("INSERT OR IGNORE INTO image_categories(image, category) VALUES(?, ?)", (iid, cat))
    if small is not None:
        make_thumb(code, small)
    reindex_image(iid)
    if link_matches:
        auto_link(iid)
    return iid


def _num(v):
    try:
        return float(str(v).replace(",", ".")) if v not in (None, "") else None
    except ValueError:
        return None


def add_image_files(files, meta=None, dpi=None):
    """Imagen recién guardada por ScanStudio (escaneo o extraída de un libro). Va a la carpeta de la galería que
    le corresponde según dónde se guardó (si está dentro de la raíz) y queda registrada."""
    files = [f for f in files if f]
    if not files:
        return None
    fid = folder_for_path(os.path.dirname(files[0]))
    return add_image(files, meta, dpi, folder_id=fid)


def folder_for_path(d):
    """Carpeta de la galería que corresponde a una carpeta del disco (dentro de la raíz); None si está fuera.
    Las carpetas por tipo de archivo (PDF, JXL, PRODUCCION…) no cuentan."""
    from .export import TYPE_DIRS
    r = os.path.normcase(os.path.abspath(root()))
    d = os.path.abspath(d)
    if not os.path.normcase(d).startswith(r):
        return None
    rel = os.path.relpath(d, root())
    names = [] if rel in (".", "") else rel.split(os.sep)
    while names and names[-1] in set(TYPE_DIRS.values()) | {"PRODUCCION"}:
        names.pop()
    return folder_path(names) if names else None


def image(iid):
    r = db().execute("SELECT * FROM images WHERE id=?", (iid,)).fetchone()
    return _row(r) if r else None


def image_by_code(code):
    r = db().execute("SELECT * FROM images WHERE code=? COLLATE NOCASE", ((code or "").strip(),)).fetchone()
    return _row(r) if r else None


def _row(r):
    d = dict(r)
    d["files"] = json.loads(d.get("files") or "[]")
    d["meta"] = json.loads(d.get("meta") or "{}")
    d["categories"] = [c["category"] for c in db().execute(
        "SELECT category FROM image_categories WHERE image=? ORDER BY category", (d["id"],))]
    return d


def update_image(iid, meta=None, categories=None, favorite=None, rating=None, write_files=True):
    """Cambia los datos de una imagen y los escribe también en sus archivos."""
    r = image(iid)
    if r is None:
        return
    with _LOCK:
        c = db()
        if meta is not None:
            meta = {k: str(v).strip() for k, v in meta.items() if v not in (None,) and str(v).strip()}
            lat, lon = _num(meta.pop("lat", None)), _num(meta.pop("lon", None))
            keep = {k: v for k, v in r["meta"].items() if k.startswith("book_")}
            meta = dict(keep, **meta)
            c.execute("UPDATE images SET meta=?, lat=?, lon=? WHERE id=?",
                      (json.dumps(meta, ensure_ascii=False), lat, lon, iid))
        if categories is not None:
            c.execute("DELETE FROM image_categories WHERE image=?", (iid,))
            for cat in categories:
                add_category(cat)
                c.execute("INSERT OR IGNORE INTO image_categories(image, category) VALUES(?, ?)", (iid, cat))
        if favorite is not None:
            c.execute("UPDATE images SET favorite=? WHERE id=?", (1 if favorite else 0, iid))
        if rating is not None:
            c.execute("UPDATE images SET rating=? WHERE id=?", (int(rating), iid))
    reindex_image(iid)
    if write_files and meta is not None:
        write_file_meta(image(iid))


def file_meta(r):
    """Metadatos que se escriben en los archivos (formato de metadata.py)."""
    m = dict(r["meta"])
    extra = []
    for k, lbl in (("medium", "Medio"), ("engraver", "Grabador"), ("studio", "Estudio"), ("view", "Vista"),
                   ("url", "URL de origen"), ("status", "Estado"), ("owner", "Propietario actual"),
                   ("holder_location", "Ubicación actual del original"), ("contact", "Contacto"), ("notes", "Notas")):
        if m.get(k):
            extra.append(f"{lbl}: {m[k]}")
    if r.get("lat") is not None and r.get("lon") is not None:
        extra.append(f"Coordenadas: {r['lat']:.6f}, {r['lon']:.6f}")
    if r.get("categories"):
        extra.append("Categorías: " + ", ".join(r["categories"]))
    cs = custody_summary("img", r["id"])
    if cs:
        extra.append("Custodia: " + cs)
    extra.append(f"Código: {r['code']}")
    m["description"] = "; ".join(x for x in [m.get("description", "")] + extra if x)
    kw = [k.strip() for k in m.get("keywords", "").split(",") if k.strip()] + list(r.get("categories") or [])
    if r["meta"].get("medium"):
        kw.append(r["meta"]["medium"])
    kw.append(r["code"])
    m["keywords"] = ", ".join(dict.fromkeys(kw))
    return {k: v for k, v in m.items() if not k.startswith("book_") and k not in ("engraver", "studio", "view",
                                                                                   "notes", "medium", "url", "status",
                                                                                   "owner", "holder_location",
                                                                                   "contact")}


def write_file_meta(r):
    """Escribe los datos en los archivos de la imagen: PNG (XMP incrustado, sin recomprimir la imagen), PDF
    (propiedades + XMP) y, en los demás formatos, un .xmp al lado."""
    from . import export
    from . import metadata as md
    meta = file_meta(r)
    errors = []
    for f in r["files"]:
        ext = os.path.splitext(f)[1].lower()
        try:
            if ext == ".pdf":
                export.set_pdf_details(f, meta)
            elif ext == ".png":
                _rewrite_png_meta(f, meta)
            elif ext in IMAGE_EXTS:
                md.write_sidecar(f, meta)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{os.path.basename(f)}: {e}")
    return errors


def _rewrite_png_meta(path, meta):
    from PIL import Image
    from .export import _png_info
    with Image.open(path) as im:
        im.load()
        dpi = im.info.get("dpi")
        icc = im.info.get("icc_profile")
        tmp = path + ".scanstudio-meta.png"
        kw = {"pnginfo": _png_info(meta)}
        if dpi:
            kw["dpi"] = dpi
        if icc:
            kw["icc_profile"] = icc
        im.save(tmp, "PNG", **kw)
    os.replace(tmp, path)


def move_image(iid, folder_id):
    """Pasa la imagen (y TODOS sus archivos) a otra carpeta de la galería, también en el disco."""
    r = image(iid)
    if r is None:
        return
    dst = folder_dir(folder_id)
    os.makedirs(dst, exist_ok=True)
    new_files, prod = [], r["production"]
    for f in r["files"]:
        if not os.path.isfile(f):
            new_files.append(f)
            continue
        target = _free(os.path.join(dst, os.path.basename(f)))
        shutil.move(f, target)
        side = os.path.splitext(f)[0] + ".xmp"
        if os.path.isfile(side):
            shutil.move(side, os.path.splitext(target)[0] + ".xmp")
        if f == r["production"]:
            prod = target
        new_files.append(target)
    with _LOCK:
        db().execute("UPDATE images SET folder=?, files=?, production=? WHERE id=?",
                     (folder_id, json.dumps(new_files), prod, iid))
    reindex_image(iid)


def _free(path):
    if not os.path.exists(path):
        return path
    b, e = os.path.splitext(path)
    k = 2
    while os.path.exists(f"{b} ({k}){e}"):
        k += 1
    return f"{b} ({k}){e}"


def custody_summary(kind, ref):
    """La línea de custodia en texto (para los archivos y la exportación)."""
    return " | ".join(f"{c['date']}: {c['event']}" + (f", de {c['from_party']}" if c["from_party"] else "") +
                      (f" a {c['to_party']}" if c["to_party"] else "") +
                      (f" ({c['location']})" if c["location"] else "") for c in custody_of(kind, ref))


def remove_image(iid):
    """Quita la imagen del catálogo (los archivos NO se borran)."""
    r = image(iid)
    with _LOCK:
        c = db()
        c.execute("UPDATE images SET primary_id=NULL WHERE primary_id=?", (iid,))
        c.execute("DELETE FROM image_categories WHERE image=?", (iid,))
        c.execute("DELETE FROM faces WHERE image=?", (iid,))
        c.execute("DELETE FROM custody WHERE kind='img' AND ref=?", (iid,))
        c.execute("DELETE FROM images WHERE id=?", (iid,))
        c.execute("DELETE FROM search WHERE kind='img' AND ref=?", (iid,))
    if r and thumb(r["code"]):
        try:
            os.remove(_thumb_path(r["code"]))
        except OSError:
            pass


# ------------------------------------------------------------------ categorías
def categories():
    return [r["name"] for r in db().execute("SELECT name FROM categories ORDER BY name")]


def add_category(name):
    name = (name or "").strip()
    if name:
        with _LOCK:
            db().execute("INSERT OR IGNORE INTO categories(name) VALUES(?)", (name,))


# ------------------------------------------------------------------ versiones (imágenes repetidas)
def group_of(iid):
    """Todas las versiones de la misma imagen (la principal primero)."""
    r = db().execute("SELECT id, primary_id FROM images WHERE id=?", (iid,)).fetchone()
    if r is None:
        return []
    main = r["primary_id"] or r["id"]
    rows = db().execute("SELECT * FROM images WHERE id=? OR primary_id=? ORDER BY (id=?) DESC, quality DESC",
                        (main, main, main)).fetchall()
    return [_row(x) for x in rows]


def link(a, b):
    """Marca a y b como la misma imagen. La principal del grupo es la de mejor calidad."""
    ids = {x["id"] for x in group_of(a)} | {x["id"] for x in group_of(b)}
    rows = [image(i) for i in ids]
    main = max(rows, key=lambda x: (x["quality"] or 0, -x["id"]))
    _set_group(main["id"], ids)
    return main["id"]


def _set_group(main, ids):
    with _LOCK:
        c = db()
        for i in ids:
            c.execute("UPDATE images SET primary_id=? WHERE id=?", (None if i == main else main, i))


def set_primary(iid):
    """La elegida pasa a ser la principal de su grupo."""
    ids = {x["id"] for x in group_of(iid)}
    _set_group(iid, ids)


def unlink(iid):
    """Separa una versión de su grupo."""
    g = group_of(iid)
    rest = [x["id"] for x in g if x["id"] != iid]
    with _LOCK:
        db().execute("UPDATE images SET primary_id=NULL WHERE id=?", (iid,))
        db().execute("INSERT OR IGNORE INTO link_ignored(a, b) VALUES(?, ?)", (min(iid, rest[0]), max(iid, rest[0]))) \
            if rest else None
    if rest:
        best = max((image(i) for i in rest), key=lambda x: (x["quality"] or 0, -x["id"]))
        _set_group(best["id"], set(rest))


def ignore_suggestion(a, b):
    with _LOCK:
        db().execute("INSERT OR IGNORE INTO link_ignored(a, b) VALUES(?, ?)", (min(a, b), max(a, b)))


def _ignored(a, b):
    return db().execute("SELECT 1 FROM link_ignored WHERE a=? AND b=?", (min(a, b), max(a, b))).fetchone()


SAME_HASH = 6     # casi idénticas (otra copia del mismo archivo, recompresión)
SIMILAR_HASH = 14  # parecidas: se comprueba con puntos característicos


def matches(iid, limit=8):
    """Imágenes iguales o parecidas a iid (que no estén ya enlazadas): [(id, distancia, «igual»|«parecida»)].
    Huella perceptiva para encontrar candidatas y verificación geométrica (ORB + RANSAC) para las dudosas: así
    se reconoce la misma foto aunque esté recortada, con otro color o escaneada de un libro."""
    r = image(iid)
    if r is None or not r["phash"]:
        return []
    mine = {x["id"] for x in group_of(iid)}
    out = []
    for o in db().execute("SELECT id, phash, width, height FROM images WHERE id<>? AND phash IS NOT NULL",
                          (iid,)).fetchall():
        if o["id"] in mine or _ignored(iid, o["id"]):
            continue
        d = hamming(r["phash"], o["phash"])
        if d <= SAME_HASH:
            out.append((o["id"], d, "igual"))
        elif d <= SIMILAR_HASH:
            out.append((o["id"], d, "parecida"))
    # verificación de las parecidas (y búsqueda por puntos de las demás si hay pocas imágenes)
    good = []
    for oid, d, kind in sorted(out, key=lambda x: x[1]):
        if kind == "igual" or _orb_match(iid, oid):
            good.append((oid, d, kind))
        if len(good) >= limit:
            break
    return good


def _orb_match(a, b, min_inliers=25):
    ia, ib = _thumb_img(a), _thumb_img(b)
    if ia is None or ib is None:
        return False
    orb = cv2.ORB_create(1500)
    ga = cv2.cvtColor(ia, cv2.COLOR_BGR2GRAY) if ia.ndim == 3 else ia
    gb = cv2.cvtColor(ib, cv2.COLOR_BGR2GRAY) if ib.ndim == 3 else ib
    ka, da = orb.detectAndCompute(ga, None)
    kb, dbb = orb.detectAndCompute(gb, None)
    if da is None or dbb is None or len(ka) < 10 or len(kb) < 10:
        return False
    m = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(da, dbb, k=2)
    good = [x[0] for x in m if len(x) == 2 and x[0].distance < 0.75 * x[1].distance]
    if len(good) < min_inliers:
        return False
    pa = np.float32([ka[g.queryIdx].pt for g in good])
    pb = np.float32([kb[g.trainIdx].pt for g in good])
    H, mask = cv2.findHomography(pa, pb, cv2.RANSAC, 6.0)
    return H is not None and int(mask.sum()) >= min_inliers


def _thumb_img(iid):
    r = image(iid)
    p = thumb(r["code"]) if r else None
    return cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR) if p else None


def auto_link(iid):
    """Una copia idéntica (misma huella, casi mismo tamaño de proporción) se enlaza sola; las parecidas quedan
    como sugerencia (link_suggestions)."""
    r = image(iid)
    for oid, d, kind in matches(iid):
        o = image(oid)
        if kind == "igual" and d <= 2 and o and _same_aspect(r, o):
            link(iid, oid)
            return oid
    return None


def _same_aspect(a, b, tol=0.03):
    if not (a["width"] and a["height"] and b["width"] and b["height"]):
        return False
    return abs(a["width"] / a["height"] - b["width"] / b["height"]) <= tol * (a["width"] / a["height"])


def link_suggestions(limit=50):
    """Pares de imágenes que parecen la misma y no están enlazadas: [(a, b, distancia, tipo)]."""
    rows = db().execute("SELECT id, phash, primary_id FROM images WHERE phash IS NOT NULL").fetchall()
    out = []
    seen = set()
    for i, r in enumerate(rows):
        for o in rows[i + 1:]:
            ga, gb = r["primary_id"] or r["id"], o["primary_id"] or o["id"]
            if ga == gb or (ga, gb) in seen or _ignored(r["id"], o["id"]):
                continue
            d = hamming(r["phash"], o["phash"])
            if d <= SIMILAR_HASH:
                if d <= SAME_HASH or _orb_match(r["id"], o["id"]):
                    out.append((r["id"], o["id"], d, "igual" if d <= SAME_HASH else "parecida"))
                    seen.add((ga, gb))
        if len(out) >= limit:
            break
    return sorted(out, key=lambda x: x[2])


# ------------------------------------------------------------------ búsqueda y listados
def _fts_query(text):
    import re
    words = re.findall(r"[\w\-]+", text or "", flags=re.UNICODE)
    return " ".join(f'"{w}"*' for w in words)


def search_images(text="", folder_id=None, recursive=True, category=None, person=None, book=None, place=None,
                  year=None, favorites=False, only_primary=True, limit=5000, medium=None, view=None, recent=False,
                  status=None):
    """Imágenes que cumplen los filtros (texto libre, código, carpeta, categoría, persona, libro, lugar, año…).
    Por defecto sólo la versión principal de cada grupo."""
    where, args = [], []
    text = (text or "").strip()
    if text:
        r = image_by_code(text)
        if r:
            return [r]
        q = _fts_query(text)
        if q:
            where.append("i.id IN (SELECT ref FROM search WHERE kind='img' AND search MATCH ?)")
            args.append(q)
    if folder_id is not None:
        ids = [folder_id] + (_descendants(folder_id) if recursive else [])
        where.append(f"i.folder IN ({','.join('?' * len(ids))})")
        args += ids
    if category:
        # la categoría de la imagen o la de alguna persona que aparece en ella
        where.append("(i.id IN (SELECT image FROM image_categories WHERE category=?) OR i.id IN "
                     "(SELECT f.image FROM faces f JOIN persons p ON p.id=f.person WHERE p.categories LIKE ?))")
        args += [category, f"%{category}%"]
    if person:
        where.append("i.id IN (SELECT image FROM faces WHERE person=?)")
        args.append(person)
    if book:
        where.append("i.book=?")
        args.append(book)
    if place:
        where.append("json_extract(i.meta, '$.place') LIKE ?")
        args.append(place + "%")
    if year:
        where.append("json_extract(i.meta, '$.date') LIKE ?")
        args.append(f"%{year}%")
    if favorites:
        where.append("i.favorite=1")
    if medium:
        where.append("json_extract(i.meta, '$.medium')=?")
        args.append(medium)
    if status:
        where.append("json_extract(i.meta, '$.status')=?")
        args.append(status)
    if view:
        where.append("json_extract(i.meta, '$.view')=?")
        args.append(view)
    if only_primary and not text:
        where.append("i.primary_id IS NULL")
    sql = "SELECT i.* FROM images i" + (" WHERE " + " AND ".join(where) if where else "") + \
          " ORDER BY i.created DESC, i.id DESC LIMIT ?"
    if recent:
        limit = min(limit, 200)
    return [_row(r) for r in db().execute(sql, args + [limit]).fetchall()]


def _descendants(fid):
    out = []
    for f in folders(fid):
        out.append(f["id"])
        out += _descendants(f["id"])
    return out


def places():
    """Lugares con número de imágenes, jerárquicos («País, Provincia, Ciudad»): {lugar: n}."""
    out = {}
    for r in db().execute("SELECT json_extract(meta, '$.place') AS p FROM images WHERE p IS NOT NULL"):
        out[r["p"]] = out.get(r["p"], 0) + 1
    return out


def mediums():
    """Medios con número de imágenes (y una imagen de portada): {medio: (n, código)}."""
    out = {}
    for r in db().execute("SELECT json_extract(meta, '$.medium') AS m, code FROM images WHERE m IS NOT NULL "
                          "AND m<>'' AND primary_id IS NULL ORDER BY id DESC"):
        n, c = out.get(r["m"], (0, r["code"]))
        out[r["m"]] = (n + 1, c)
    return out


def category_counts():
    """Categorías con imágenes: {categoría: (n, código de portada)} (incluye las de las personas que aparecen)."""
    out = {}
    for c in categories():
        rows = search_images(category=c, limit=100000)
        if rows:
            out[c] = (len(rows), rows[0]["code"])
    return out


def cover_for(**filters):
    rows = search_images(limit=1, **filters)
    return rows[0]["code"] if rows else None


def views():
    out = {}
    for r in db().execute("SELECT json_extract(meta, '$.view') AS v FROM images WHERE v IS NOT NULL"):
        out[r["v"]] = out.get(r["v"], 0) + 1
    return out


def years():
    import re
    out = {}
    for r in db().execute("SELECT json_extract(meta, '$.date') AS d FROM images WHERE d IS NOT NULL"):
        m = re.search(r"\b(1[5-9]\d\d|20\d\d)\b", r["d"] or "")
        if m:
            out[m.group(1)] = out.get(m.group(1), 0) + 1
    return dict(sorted(out.items()))


# ------------------------------------------------------------------ libros
def add_book(pdf, info=None, dimensions="", pages=0, md=None, txt=None, cover=None):
    """Registra (o actualiza, si ya estaba ese PDF) un libro."""
    info = dict(info or {})
    pdf = os.path.abspath(pdf)
    with _LOCK:
        c = db()
        r = c.execute("SELECT id FROM books WHERE pdf=?", (pdf,)).fetchone()
        vals = (info.get("title", ""), info.get("author", ""), info.get("publisher", ""), info.get("date", ""),
                dimensions, pages, md, txt, json.dumps(info, ensure_ascii=False))
        if r:
            bid = r["id"]
            c.execute("UPDATE books SET title=?, author=?, publisher=?, date=?, dimensions=?, pages=?, md=?, txt=?, "
                      "meta=? WHERE id=?", vals + (bid,))
        else:
            bid = c.execute("INSERT INTO books(title, author, publisher, date, dimensions, pages, md, txt, meta, pdf, "
                            "created) VALUES(?,?,?,?,?,?,?,?,?,?,?)", vals + (pdf, _now())).lastrowid
            c.execute("UPDATE books SET code=? WHERE id=?", (_code("LIB", bid, 4), bid))
        # imágenes que ya se habían extraído de este libro (antes de terminarlo)
        if info.get("title"):
            c.execute("UPDATE images SET book=? WHERE book IS NULL AND json_extract(meta, '$.book_title')=?",
                      (bid, info["title"]))
    if cover is not None:
        make_thumb(_code("LIB", bid, 4), cover, 400)
    _index_book(bid)
    return bid


def _index_book(bid):
    b = book(bid)
    if b:
        _index("book", bid, b["code"], " ".join(str(b.get(k) or "") for k in ("title", "author", "publisher",
                                                                               "date", "dimensions")) + " " +
               " ".join(str(b["meta"].get(k) or "") for k, _ in CUSTODY_FIELDS))


def book(bid):
    r = db().execute("SELECT * FROM books WHERE id=?", (bid,)).fetchone()
    if r is None:
        return None
    d = dict(r)
    d["meta"] = json.loads(d.get("meta") or "{}")
    d["images"] = db().execute("SELECT COUNT(*) FROM images WHERE book=?", (bid,)).fetchone()[0]
    return d


def find_book(title, author=None):
    if not title:
        return None
    r = db().execute("SELECT id FROM books WHERE title=? AND (? IS NULL OR author=?) ORDER BY id DESC",
                     (title, author, author)).fetchone()
    return r["id"] if r else None


def books(text=""):
    text = (text or "").strip()
    if text:
        r = db().execute("SELECT id FROM books WHERE code=? COLLATE NOCASE", (text,)).fetchone()
        if r:
            return [book(r["id"])]
        q = _fts_query(text)
        ids = [x["ref"] for x in db().execute("SELECT ref FROM search WHERE kind='book' AND search MATCH ?", (q,))]
        return [book(i) for i in ids if book(i)]
    return [book(r["id"]) for r in db().execute("SELECT id FROM books ORDER BY title COLLATE NOCASE")]


def update_book(bid, info, progress=None):
    """Cambia los datos de un libro y los lleva a TODOS sus archivos: el PDF, el .md y cada imagen extraída de él
    (su procedencia y sus metadatos)."""
    from . import export
    b = book(bid)
    if b is None:
        return []
    info = {k: v.strip() for k, v in info.items() if v and v.strip()}
    old_meta = dict(b["meta"])
    merged = dict(old_meta, **info)
    for k in ("title", "author", "publisher", "date"):
        if k not in info:
            merged.pop(k, None)
    errors = []
    with _LOCK:
        db().execute("UPDATE books SET title=?, author=?, publisher=?, date=?, meta=? WHERE id=?",
                     (merged.get("title", ""), merged.get("author", ""), merged.get("publisher", ""),
                      merged.get("date", ""), json.dumps(merged, ensure_ascii=False), bid))
    doc = {"title": merged.get("title"), "creator": merged.get("author"), "publisher": merged.get("publisher"),
           "date": merged.get("date"), "dimensions": b.get("dimensions")}
    if b["pdf"] and os.path.isfile(b["pdf"]):
        try:
            export.set_pdf_details(b["pdf"], {k: v for k, v in doc.items() if v})
        except Exception as e:  # noqa: BLE001
            errors.append(f"PDF: {e}")
    if b.get("md") and os.path.isfile(b["md"]):
        try:
            _update_md_header(b["md"], old_meta, merged)
        except Exception as e:  # noqa: BLE001
            errors.append(f"Markdown: {e}")
    rows = db().execute("SELECT id FROM images WHERE book=?", (bid,)).fetchall()
    for k, r in enumerate(rows):
        if progress:
            progress(f"Actualizando la imagen {k + 1} de {len(rows)}…", k / max(1, len(rows)))
        im = image(r["id"])
        m = dict(im["meta"])
        for kk in ("title", "author", "publisher", "date"):
            m.pop("book_" + kk, None)
        m.update({"book_" + kk: v for kk, v in merged.items() if kk in ("title", "author", "publisher", "date")})
        m["source"] = book_reference(merged, im.get("book_page"))
        if m.get("title", "").startswith(f"{old_meta.get('title') or 'Libro'}, pág."):
            m["title"] = m["title"].replace(old_meta.get("title") or "Libro", merged.get("title") or "Libro", 1)
        with _LOCK:
            db().execute("UPDATE images SET meta=? WHERE id=?", (json.dumps(m, ensure_ascii=False), im["id"]))
        reindex_image(im["id"])
        errors += write_file_meta(image(im["id"]))
    _index_book(bid)
    return errors


def book_reference(info, page=None):
    ref = "«" + info["title"] + "»" if info.get("title") else "libro sin título"
    extra = ", ".join(x for x in (info.get("author"), info.get("publisher"), info.get("date")) if x)
    return f"{ref}{' — ' + extra if extra else ''}" + (f", pág. {page}" if page else "")


def _update_md_header(path, old, new):
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    lines = text.split("\n")
    if lines and lines[0].startswith("# ") and new.get("title"):
        lines[0] = "# " + new["title"]
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))


def book_images(bid):
    return [_row(r) for r in db().execute("SELECT * FROM images WHERE book=? ORDER BY book_page, id", (bid,))]


# ------------------------------------------------------------------ personas
def persons():
    rows = db().execute("SELECT p.*, (SELECT COUNT(DISTINCT image) FROM faces WHERE person=p.id) AS n FROM persons p "
                        "ORDER BY p.name COLLATE NOCASE").fetchall()
    return [dict(r) for r in rows]


def person_id(name, create=True):
    name = (name or "").strip()
    if not name:
        return None
    r = db().execute("SELECT id FROM persons WHERE name=? COLLATE NOCASE", (name,)).fetchone()
    if r:
        return r["id"]
    if not create:
        return None
    with _LOCK:
        return db().execute("INSERT INTO persons(name, categories) VALUES(?, '')", (name,)).lastrowid


def set_person_categories(pid, cats):
    with _LOCK:
        db().execute("UPDATE persons SET categories=? WHERE id=?", (", ".join(cats), pid))
    for c in cats:
        add_category(c)
    for r in db().execute("SELECT DISTINCT image FROM faces WHERE person=?", (pid,)).fetchall():
        reindex_image(r["image"])


def stats():
    c = db()
    return {"images": c.execute("SELECT COUNT(*) FROM images").fetchone()[0],
            "books": c.execute("SELECT COUNT(*) FROM books").fetchone()[0],
            "persons": c.execute("SELECT COUNT(*) FROM persons").fetchone()[0],
            "faces": c.execute("SELECT COUNT(*) FROM faces").fetchone()[0],
            "folders": c.execute("SELECT COUNT(*) FROM folders").fetchone()[0]}


def _iou(a, b):
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / u if u > 0 else 0.0


# ------------------------------------------------------------------ importar
def _logical(path):
    """(carpeta lógica, nombre lógico) de un archivo: sin las carpetas por tipo (PDF, JXL, PRODUCCION…) ni los
    sufijos _master/_produccion, para juntar las versiones de una misma imagen guardadas por ScanStudio."""
    from .export import TYPE_DIRS
    d, name = os.path.split(os.path.abspath(path))
    if os.path.basename(d) in set(TYPE_DIRS.values()) | {"PRODUCCION"}:
        d = os.path.dirname(d)
    base = os.path.splitext(name)[0]
    for suf in ("_master", "_produccion"):
        if base.endswith(suf):
            base = base[:-len(suf)]
    return d, base


def scan_import(paths):
    """Agrupa lo que se va a importar: [(subcarpetas relativas, [archivos de una misma imagen])].
    paths: archivos y/o carpetas (las carpetas se recorren con sus subcarpetas)."""
    from .export import OUTPUT_MARK  # noqa: F401  (las carpetas de resultados también se importan)
    groups = {}
    order = []
    for p in paths:
        p = os.path.abspath(p)
        if os.path.isdir(p):
            top = os.path.dirname(p)
            for d, dirs, files in os.walk(p):
                dirs.sort()
                for f in sorted(files):
                    _collect(os.path.join(d, f), top, groups, order)
        elif os.path.isfile(p):
            _collect(p, os.path.dirname(p), groups, order)
    out = []
    for key in order:
        rel, files = groups[key]
        if any(os.path.splitext(f)[1].lower() in IMAGE_EXTS for f in files):
            out.append((rel, files))
    return out


def _collect(path, top, groups, order):
    ext = os.path.splitext(path)[1].lower()
    if ext not in IMAGE_EXTS and ext != ".pdf":
        return
    d, base = _logical(path)
    rel = os.path.relpath(d, top)
    rel = [] if rel in (".", "") else rel.split(os.sep)
    key = (os.path.normcase(d), base.lower())
    if key not in groups:
        groups[key] = (rel, [])
        order.append(key)
    groups[key][1].append(path)


def import_files(paths, folder_id=None, copy=True, categories=None, meta=None, progress=None):
    """Importa imágenes sueltas o carpetas enteras (respetando las subcarpetas, que pasan a ser carpetas de la
    galería y del disco). Con copy=True los archivos se COPIAN a la galería (los originales no se tocan).
    Devuelve {"added": [ids], "same": [(nuevo, existente)], "similar": [(nuevo, existente)], "skipped": n}."""
    from .importer import _dpi
    plan = scan_import(paths)
    res = {"added": [], "same": [], "similar": [], "skipped": 0, "errors": []}
    known = {os.path.normcase(f) for r in db().execute("SELECT files FROM images") for f in json.loads(r["files"])}
    by_size = {}
    for f in known:
        try:
            by_size.setdefault(os.path.getsize(f), []).append(f)
        except OSError:
            pass
    for k, (rel, files) in enumerate(plan):
        if progress:
            progress(f"Importando {k + 1} de {len(plan)}: {os.path.basename(files[0])}", k / max(1, len(plan)))
        if any(os.path.normcase(os.path.abspath(f)) in known or _same_bytes(f, by_size) for f in files):
            res["skipped"] += 1  # (ese mismo archivo ya está en la galería: no se duplica)
            continue
        fid = folder_id
        for name in rel:
            fid = make_folder(name, fid)
        try:
            if copy:
                dst = folder_dir(fid)
                os.makedirs(dst, exist_ok=True)
                files = [_copy(f, dst) for f in files]
            img_file = next((f for f in files if os.path.splitext(f)[1].lower() in IMAGE_EXTS), files[0])
            iid = add_image(files, dict(meta or {}, **_embedded_meta(img_file)), _dpi(img_file), fid,
                            categories=categories, link_matches=False)
        except Exception as e:  # noqa: BLE001  (un archivo dañado no detiene la importación)
            res["errors"].append(f"{os.path.basename(files[0])}: {e}")
            continue
        if iid is None:
            continue
        res["added"].append(iid)
        linked = auto_link(iid)
        if linked:
            res["same"].append((iid, linked))
            continue
        for oid, d, kind in matches(iid, 3):
            res["same" if kind == "igual" else "similar"].append((iid, oid))
    return res


def _sha1(path):
    import hashlib
    h = hashlib.sha1()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _same_bytes(path, by_size):
    try:
        cands = by_size.get(os.path.getsize(path), [])
        if not cands:
            return False
        h = _sha1(path)
        return any(os.path.isfile(c) and _sha1(c) == h for c in cands)
    except OSError:
        return False


def _copy(src, dst_dir):
    target = os.path.join(dst_dir, os.path.basename(src))
    if os.path.normcase(os.path.abspath(src)) == os.path.normcase(os.path.abspath(target)):
        return target
    target = _free(target)
    shutil.copy2(src, target)
    side = os.path.splitext(src)[0] + ".xmp"
    if os.path.isfile(side):
        shutil.copy2(side, os.path.splitext(target)[0] + ".xmp")
    return target


def _embedded_meta(path):
    """Título, autor, fecha… ya escritos en el archivo (XMP incrustado o .xmp al lado)."""
    try:
        from . import metadata as md
        m = {k: v for k, v in (md.read_meta(path) or {}).items() if v}
        if m.get("description") and m["description"] == m.get("title"):
            m.pop("description")
        return m
    except Exception:  # noqa: BLE001
        return {}



# ------------------------------------------------------------------ línea de custodia
def custody_of(kind, ref):
    """Movimientos de una imagen («img») o un libro («book»), del más antiguo al más reciente."""
    return [dict(r) for r in db().execute("SELECT * FROM custody WHERE kind=? AND ref=? ORDER BY date, id",
                                          (kind, ref))]


def add_custody(kind, ref, event, date="", from_party="", to_party="", location="", contact="", notes="",
                update_current=True):
    """Anota un movimiento (préstamo, devolución, traslado, venta…) y, si update_current, deja al día el
    propietario o tenedor, la ubicación, el contacto y el estado del original."""
    date = (date or _now()[:10]).strip()
    with _LOCK:
        cid = db().execute("INSERT INTO custody(kind, ref, date, event, from_party, to_party, location, contact, "
                           "notes, created) VALUES(?,?,?,?,?,?,?,?,?,?)",
                           (kind, ref, date, event, from_party.strip(), to_party.strip(), location.strip(),
                            contact.strip(), notes.strip(), _now())).lastrowid
    if update_current:
        changes = {}
        if to_party.strip() and event not in ("Préstamo (sale)", "Exhibición", "Restauración", "Traslado",
                                              "Extravío", "Pérdida", "Robo", "Destrucción"):
            changes["owner"] = to_party.strip()
        if location.strip():
            changes["holder_location"] = location.strip()
        if contact.strip():
            changes["contact"] = contact.strip()
        st = CUSTODY_EVENTS.get(event)
        if st:
            changes["status"] = st
        if event == "Préstamo (sale)" and to_party.strip():
            changes["status"] = "En préstamo"
            changes["holder_location"] = location.strip() or to_party.strip()
        set_custody_fields(kind, ref, changes)
    elif kind == "img":
        reindex_image(ref)
    return cid


def remove_custody(cid):
    r = db().execute("SELECT kind, ref FROM custody WHERE id=?", (cid,)).fetchone()
    with _LOCK:
        db().execute("DELETE FROM custody WHERE id=?", (cid,))
    if r and r["kind"] == "img":
        reindex_image(r["ref"])


def set_custody_fields(kind, ref, fields):
    """Estado, propietario, ubicación, contacto, URL de una imagen o un libro."""
    if not fields:
        return
    if kind == "img":
        r = image(ref)
        if r:
            update_image(ref, meta=dict(r["meta"], **fields, lat=r.get("lat") or "", lon=r.get("lon") or ""))
    else:
        b = book(ref)
        if b:
            m = dict(b["meta"])
            for k, v in fields.items():
                if v:
                    m[k] = v
                else:
                    m.pop(k, None)
            with _LOCK:
                db().execute("UPDATE books SET meta=? WHERE id=?", (json.dumps(m, ensure_ascii=False), ref))
            _index_book(ref)


def statuses():
    """Estados con número de imágenes y portada: {estado: (n, código)}."""
    out = {}
    for r in db().execute("SELECT json_extract(meta, '$.status') AS s, code FROM images WHERE s IS NOT NULL "
                          "AND s<>'' AND primary_id IS NULL ORDER BY id DESC"):
        n, c = out.get(r["s"], (0, r["code"]))
        out[r["s"]] = (n + 1, c)
    return out


# ------------------------------------------------------------------ exportar en 7z
def export_7z(path, ids=None, books_too=True, progress=None):
    """Exporta a un .7z: los archivos de las imágenes (con sus carpetas), los libros (PDF y transcripción) y un
    catálogo legible (catalogo.json, catalogo.csv, LEEME.txt) con todos los datos, versiones, personas y la línea
    de custodia; además, una copia de la base de datos para restaurar. ids=None: todo."""
    import csv
    import io
    import tempfile
    import py7zr
    rows = [image(i) for i in ids] if ids else [_row(r) for r in db().execute("SELECT * FROM images ORDER BY id")]
    rows = [r for r in rows if r]
    bks = []
    if books_too:
        bids = ({r["book"] for r in rows if r.get("book")} if ids else
                [r["id"] for r in db().execute("SELECT id FROM books ORDER BY id")])
        bks = [book(b) for b in bids if book(b)]
    tmp = tempfile.mkdtemp(prefix="scanstudio_7z_")
    used = set()
    data = {"generado": _now(), "imagenes": [], "libros": []}

    def arc(name):
        base, ext = os.path.splitext(name)
        k, out = 2, name
        while out.lower() in used:
            out = f"{base} ({k}){ext}"
            k += 1
        used.add(out.lower())
        return out
    files = []
    for r in rows:
        sub = "/".join(["Galería"] + [_clean_name(n) for n in folder_chain(r["folder"])])
        names = []
        for f in r["files"]:
            if os.path.isfile(f):
                a = arc(f"{sub}/{os.path.basename(f)}")
                files.append((f, a))
                names.append(a)
                side = os.path.splitext(f)[0] + ".xmp"
                if os.path.isfile(side):
                    files.append((side, arc(os.path.splitext(a)[0] + ".xmp")))
        persons = [x["name"] for x in db().execute(
            "SELECT DISTINCT p.name FROM faces f JOIN persons p ON p.id=f.person WHERE f.image=?", (r["id"],))]
        main = r["primary_id"]
        data["imagenes"].append({
            "codigo": r["code"], "archivos": names, "carpeta": " / ".join(folder_chain(r["folder"])),
            "ancho": r["width"], "alto": r["height"], "ppp": r["dpi"], "datos": r["meta"],
            "categorias": r["categories"], "personas_reconocidas": persons, "favorita": bool(r["favorite"]),
            "latitud": r["lat"], "longitud": r["lon"],
            "version_de": image(main)["code"] if main and image(main) else None,
            "libro": book(r["book"])["code"] if r.get("book") and book(r["book"]) else None,
            "pagina_del_libro": r.get("book_page"), "custodia": custody_of("img", r["id"])})
    for b in bks:
        sub = "Libros/" + _clean_name(f"{b['code']} {b['title'] or ''}")
        names = []
        for f in (b["pdf"], b.get("md"), b.get("txt")):
            if f and os.path.isfile(f):
                a = arc(f"{sub}/{os.path.basename(f)}")
                files.append((f, a))
                names.append(a)
        data["libros"].append({"codigo": b["code"], "titulo": b["title"], "autor": b["author"],
                               "editorial": b["publisher"], "fecha": b["date"], "dimensiones": b["dimensions"],
                               "paginas": b["pages"], "archivos": names, "datos": b["meta"],
                               "custodia": custody_of("book", b["id"])})
    with open(os.path.join(tmp, "catalogo.json"), "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    cols = ["codigo", "titulo", "medio", "fecha", "autor", "grabador", "estudio", "editorial", "sacada_de", "url",
            "personas", "lugar", "latitud", "longitud", "categorias", "estado", "propietario", "ubicacion_actual",
            "contacto", "custodia", "archivos"]
    buf = io.StringIO()
    wr = csv.writer(buf, delimiter=";")
    wr.writerow(cols)
    for r, d in zip(rows, data["imagenes"]):
        m = r["meta"]
        wr.writerow([r["code"], m.get("title", ""), m.get("medium", ""), m.get("date", ""), m.get("creator", ""),
                     m.get("engraver", ""), m.get("studio", ""), m.get("publisher", ""), m.get("source", ""),
                     m.get("url", ""), m.get("people", ""), m.get("place", ""), r["lat"] or "", r["lon"] or "",
                     ", ".join(r["categories"]), m.get("status", ""), m.get("owner", ""),
                     m.get("holder_location", ""), m.get("contact", ""), custody_summary("img", r["id"]),
                     " | ".join(d["archivos"])])
    with open(os.path.join(tmp, "catalogo.csv"), "w", encoding="utf-8-sig", newline="") as fh:
        fh.write(buf.getvalue())
    with open(os.path.join(tmp, "LEEME.txt"), "w", encoding="utf-8") as fh:
        fh.write(f"Exportado desde ScanStudio el {_now()}.\n\n{len(rows)} imagen(es) y {len(bks)} libro(s).\n"
                 "Galería/: las imágenes, en sus carpetas (master, producción y demás versiones).\n"
                 "Libros/: el PDF y la transcripción de cada libro.\n"
                 "catalogo.csv: una fila por imagen (se abre con Excel).\n"
                 "catalogo.json: todos los datos, versiones, personas y la línea de custodia.\n"
                 "catalogo.db: copia de la base de datos de ScanStudio (para restaurar).\n")
    bak = sqlite3.connect(os.path.join(tmp, "catalogo.db"))
    with _LOCK:
        db().backup(bak)
    bak.close()
    for n in ("catalogo.json", "catalogo.csv", "LEEME.txt", "catalogo.db"):
        files.append((os.path.join(tmp, n), n))
    total = sum(os.path.getsize(f) for f, _ in files) or 1
    done = 0
    part = path + ".parcial"
    try:
        with py7zr.SevenZipFile(part, "w") as z:
            for f, a in files:
                if progress:
                    progress(f"Comprimiendo {os.path.basename(f)}…", done / total)
                z.write(f, a)
                done += os.path.getsize(f)
        os.replace(part, path)
    finally:
        if os.path.exists(part):
            os.remove(part)
        shutil.rmtree(tmp, ignore_errors=True)
    return {"path": path, "images": len(rows), "books": len(bks), "files": len(files)}
