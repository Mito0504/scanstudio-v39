"""Metadatos de archivo para fotos y documentos escaneados.

Se escriben en los estándares que leen los programas de fotos y de archivo:
  · XMP (Dublin Core + IPTC Core/Extension + Photoshop) incrustado o en archivo .xmp «sidecar»
  · EXIF (ImageDescription, Artist, Copyright, DateTimeOriginal, Software)
  · etiquetas XP de Windows (el Explorador muestra Título, Asunto, Comentarios, Etiquetas, Autores)
  · propiedades del PDF (Title, Author, Subject, Keywords)
"""
from __future__ import annotations

import os
import re
from xml.sax.saxutils import escape

FIELDS = [
    ("title", "Título"),
    ("date", "Fecha (p. ej. 1958, ca. 1950, 1958-07-14)"),
    ("place", "Lugar"),
    ("people", "Personas (separadas por comas)"),
    ("source", "Álbum / procedencia"),
    ("creator", "Autor / fotógrafo"),
    ("publisher", "Editorial / editor"),
    ("rights", "Derechos"),
    ("keywords", "Palabras clave (separadas por comas)"),
    ("description", "Descripción / notas"),
]
SOFTWARE = "ScanStudio V39 (Epson Perfection V39 II)"


def clean(meta: dict | None) -> dict:
    return {k: str(v).strip() for k, v in (meta or {}).items() if v and str(v).strip()}


def _list(s):
    return [x.strip() for x in re.split(r"[,;]", s or "") if x.strip()]


def iso_date(s: str):
    """Fecha ISO (AAAA, AAAA-MM o AAAA-MM-DD) si el texto la contiene; si no, None."""
    m = re.search(r"\b(1[5-9]\d\d|20\d\d)(?:[-/.](\d{1,2})(?:[-/.](\d{1,2}))?)?\b", s or "")
    if not m:
        return None
    y, mo, d = m.group(1), m.group(2), m.group(3)
    out = y
    if mo and 1 <= int(mo) <= 12:
        out += f"-{int(mo):02d}"
        if d and 1 <= int(d) <= 31:
            out += f"-{int(d):02d}"
    return out


def xmp_packet(meta: dict) -> bytes:
    m = clean(meta)
    if not m:
        return b""

    def alt(tag, val):
        return f"<{tag}><rdf:Alt><rdf:li xml:lang='x-default'>{escape(val)}</rdf:li></rdf:Alt></{tag}>"

    def bag(tag, vals):
        items = "".join(f"<rdf:li>{escape(v)}</rdf:li>" for v in vals)
        return f"<{tag}><rdf:Bag>{items}</rdf:Bag></{tag}>"

    def seq(tag, vals):
        items = "".join(f"<rdf:li>{escape(v)}</rdf:li>" for v in vals)
        return f"<{tag}><rdf:Seq>{items}</rdf:Seq></{tag}>"

    parts = []
    if "title" in m:
        parts.append(alt("dc:title", m["title"]))
    desc = m.get("description", "")
    if desc:
        parts.append(alt("dc:description", desc))
    if "creator" in m:
        parts.append(seq("dc:creator", [m["creator"]]))
    if "publisher" in m:
        parts.append(bag("dc:publisher", [m["publisher"]]))
    if "dimensions" in m:
        parts.append(f"<scanstudio:Dimensiones>{escape(m['dimensions'])}</scanstudio:Dimensiones>")
    if "rights" in m:
        parts.append(alt("dc:rights", m["rights"]))
    if "source" in m:
        parts.append(f"<dc:source>{escape(m['source'])}</dc:source>")
    subjects = _list(m.get("keywords")) + _list(m.get("people"))
    if subjects:
        parts.append(bag("dc:subject", subjects))
    iso = iso_date(m.get("date", ""))
    if iso:
        parts.append(f"<photoshop:DateCreated>{iso}</photoshop:DateCreated>")
        parts.append(seq("dc:date", [iso]))
    if "date" in m and not iso or ("date" in m and iso and m["date"] != iso):
        parts.append(f"<scanstudio:FechaTexto>{escape(m['date'])}</scanstudio:FechaTexto>")
    if "place" in m:
        parts.append(f"<Iptc4xmpCore:Location>{escape(m['place'])}</Iptc4xmpCore:Location>")
        parts.append(f"<photoshop:City>{escape(m['place'])}</photoshop:City>")
    if _list(m.get("people")):
        parts.append(bag("Iptc4xmpExt:PersonInImage", _list(m["people"])))
    parts.append(f"<xmp:CreatorTool>{escape(SOFTWARE)}</xmp:CreatorTool>")
    body = "".join(parts)
    xml = ("<?xpacket begin='﻿' id='W5M0MpCehiHzreSzNTczkc9d'?>"
           "<x:xmpmeta xmlns:x='adobe:ns:meta/'><rdf:RDF xmlns:rdf='http://www.w3.org/1999/02/22-rdf-syntax-ns#'>"
           "<rdf:Description rdf:about=''"
           " xmlns:dc='http://purl.org/dc/elements/1.1/'"
           " xmlns:xmp='http://ns.adobe.com/xap/1.0/'"
           " xmlns:photoshop='http://ns.adobe.com/photoshop/1.0/'"
           " xmlns:Iptc4xmpCore='http://iptc.org/std/Iptc4xmpCore/1.0/xmlns/'"
           " xmlns:Iptc4xmpExt='http://iptc.org/std/Iptc4xmpExt/2008-02-29/'"
           " xmlns:scanstudio='https://scanstudio.local/ns/1.0/'>"
           f"{body}</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end='w'?>")
    return xml.encode("utf-8")


def exif_for(meta: dict):
    """Objeto Exif de Pillow con los campos principales + etiquetas XP de Windows."""
    from PIL import Image
    m = clean(meta)
    ex = Image.Exif()
    ex[0x0131] = SOFTWARE
    if not m:
        return ex
    desc = m.get("title", "")
    if m.get("description"):
        desc = f"{desc} — {m['description']}" if desc else m["description"]
    if desc:
        ex[0x010E] = desc                       # ImageDescription
    if m.get("creator"):
        ex[0x013B] = m["creator"]               # Artist
    if m.get("rights"):
        ex[0x8298] = m["rights"]                # Copyright
    iso = iso_date(m.get("date", ""))
    if iso:
        y, mo, d = (iso + "-01-01").split("-")[:3]
        ex.get_ifd(0x8769)[0x9003] = f"{y}:{mo}:{d} 00:00:00"  # DateTimeOriginal

    def xp(s):
        return (s + "\0").encode("utf-16-le")
    if m.get("title"):
        ex[0x9C9B] = xp(m["title"])            # XPTitle
    comment = "; ".join(f"{lbl.split(' (')[0]}: {m[k]}" for k, lbl in FIELDS
                        if k in m and k not in ("title", "keywords"))
    if comment:
        ex[0x9C9C] = xp(comment)               # XPComment
    tags = _list(m.get("keywords")) + _list(m.get("people"))
    if tags:
        ex[0x9C9E] = xp(";".join(tags))        # XPKeywords
    if m.get("creator"):
        ex[0x9C9D] = xp(m["creator"])          # XPAuthor
    if m.get("source"):
        ex[0x9C9F] = xp(m["source"])           # XPSubject
    return ex


def pdf_info(meta: dict) -> dict:
    m = clean(meta)
    out = {}
    if m.get("title"):
        out["title"] = m["title"]
    if m.get("creator"):
        out["author"] = m["creator"]
    subj = "; ".join(x for x in (m.get("description"), m.get("source"), m.get("place"),
                                 f"Editorial: {m['publisher']}" if m.get("publisher") else "", m.get("date"),
                                 f"Dimensiones: {m['dimensions']}" if m.get("dimensions") else "") if x)
    if subj:
        out["subject"] = subj
    kw = _list(m.get("keywords")) + _list(m.get("people"))
    if kw:
        out["keywords"] = ", ".join(kw)
    return out


def write_sidecar(image_path: str, meta: dict) -> str | None:
    """Archivo .xmp junto a la imagen (para formatos donde no se puede incrustar, p. ej. TIFF/PNG de 16 bits)."""
    pkt = xmp_packet(meta)
    if not pkt:
        return None
    import os
    path = os.path.splitext(image_path)[0] + ".xmp"
    with open(path, "wb") as fh:
        fh.write(pkt)
    return path


# ------------------------------------------------------------------ lectura (al importar)
_NS = {"rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#", "dc": "http://purl.org/dc/elements/1.1/",
       "photoshop": "http://ns.adobe.com/photoshop/1.0/", "xmp": "http://ns.adobe.com/xap/1.0/",
       "Iptc4xmpCore": "http://iptc.org/std/Iptc4xmpCore/1.0/xmlns/",
       "Iptc4xmpExt": "http://iptc.org/std/Iptc4xmpExt/2008-02-29/",
       "scanstudio": "https://scanstudio.local/ns/1.0/", "exif": "http://ns.adobe.com/exif/1.0/"}


def _xmp_bytes(path):
    side = os.path.splitext(path)[0] + ".xmp"
    if os.path.isfile(side):
        with open(side, "rb") as fh:
            return fh.read()
    with open(path, "rb") as fh:
        data = fh.read(16 * 1024 * 1024)
    a = data.find(b"<x:xmpmeta")
    b = data.find(b"</x:xmpmeta>", a)
    return data[a:b + len(b"</x:xmpmeta>")] if a >= 0 and b > a else b""


def parse_xmp(data: bytes) -> dict:
    import xml.etree.ElementTree as ET
    if not data:
        return {}
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return {}

    def items(tag):
        out = []
        for el in root.iter("{%s}%s" % (_NS[tag.split(":")[0]], tag.split(":")[1])):
            lis = [x.text for x in el.iter("{%s}li" % _NS["rdf"]) if x.text]
            out += lis or ([el.text] if el.text and el.text.strip() else [])
        return [x.strip() for x in out if x and x.strip()]
    m = {}
    for key, tag in (("title", "dc:title"), ("description", "dc:description"), ("creator", "dc:creator"),
                     ("publisher", "dc:publisher"), ("rights", "dc:rights"), ("source", "dc:source"),
                     ("dimensions", "scanstudio:Dimensiones"), ("place", "Iptc4xmpCore:Location")):
        v = items(tag)
        if v:
            m[key] = ", ".join(dict.fromkeys(v))
    date = items("scanstudio:FechaTexto") or items("photoshop:DateCreated") or items("dc:date")
    if date:
        m["date"] = date[0]
    if "place" not in m:
        v = items("photoshop:City")
        if v:
            m["place"] = v[0]
    people = items("Iptc4xmpExt:PersonInImage")
    if people:
        m["people"] = ", ".join(people)
    subj = [s for s in items("dc:subject") if s not in people]
    if subj:
        m["keywords"] = ", ".join(subj)
    return m


def _exif_meta(path):
    from PIL import Image
    m = {}
    try:
        with Image.open(path) as im:
            ex = im.getexif()
            if not ex:
                return m
            for tag, key in ((0x010E, "description"), (0x013B, "creator"), (0x8298, "rights")):
                if ex.get(tag):
                    m[key] = str(ex[tag]).strip()
            sub = ex.get_ifd(0x8769)
            dt = sub.get(0x9003) or ex.get(0x0132)
            if dt:
                d = str(dt)[:10].replace(":", "-")
                m["date"] = d
            gps = ex.get_ifd(0x8825)
            if gps and 2 in gps and 4 in gps:
                def deg(v):
                    return float(v[0]) + float(v[1]) / 60 + float(v[2]) / 3600
                lat, lon = deg(gps[2]), deg(gps[4])
                if str(gps.get(1, "N")).upper().startswith("S"):
                    lat = -lat
                if str(gps.get(3, "E")).upper().startswith("W"):
                    lon = -lon
                m["lat"], m["lon"] = f"{lat:.6f}", f"{lon:.6f}"
    except Exception:  # noqa: BLE001
        pass
    return m


def read_meta(path: str) -> dict:
    """Datos que ya trae un archivo (EXIF, incluidas las coordenadas GPS, y XMP incrustado o al lado)."""
    m = _exif_meta(path) if path.lower().endswith((".jpg", ".jpeg", ".tif", ".tiff", ".png", ".webp", ".heic")) else {}
    try:
        m.update({k: v for k, v in parse_xmp(_xmp_bytes(path)).items() if v})
    except OSError:
        pass
    return m
