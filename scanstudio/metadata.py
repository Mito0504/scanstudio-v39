"""Metadatos de archivo para fotos y documentos escaneados.

Se escriben en los estándares que leen los programas de fotos y de archivo:
  · XMP (Dublin Core + IPTC Core/Extension + Photoshop) incrustado o en archivo .xmp «sidecar»
  · EXIF (ImageDescription, Artist, Copyright, DateTimeOriginal, Software)
  · etiquetas XP de Windows (el Explorador muestra Título, Asunto, Comentarios, Etiquetas, Autores)
  · propiedades del PDF (Title, Author, Subject, Keywords)
"""
from __future__ import annotations

import re
from xml.sax.saxutils import escape

FIELDS = [
    ("title", "Título"),
    ("date", "Fecha (p. ej. 1958, ca. 1950, 1958-07-14)"),
    ("place", "Lugar"),
    ("people", "Personas (separadas por comas)"),
    ("source", "Álbum / procedencia"),
    ("creator", "Autor / fotógrafo"),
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
    subj = "; ".join(x for x in (m.get("description"), m.get("source"), m.get("place"), m.get("date")) if x)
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
