"""Diccionario para revisar el texto reconocido (como el corrector de Word).

Las palabras salen de los propios modelos de Tesseract instalados (spa, spa_old, eng…: su lista de palabras se
extrae una sola vez con las herramientas que trae Tesseract y se guarda en caché), más un diccionario del usuario
(«Agregar al diccionario»). No descarga nada.

known(palabra) dice si está en el diccionario; suggest(palabra) propone correcciones ordenadas: primero las que
sólo cambian una tilde o una confusión típica del OCR (rn/m, l/1, c/e…), luego las de 1 y 2 cambios."""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
import threading
import unicodedata

_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ALPHABET = "abcdefghijklmnopqrstuvwxyzáéíóúüñ"
_WORDS = None
_USER = None
_LOCK = threading.Lock()
_CACHE = {}
# confusiones típicas del OCR (cuestan menos que un cambio cualquiera)
CONFUSIONS = {("rn", "m"), ("m", "rn"), ("cl", "d"), ("d", "cl"), ("li", "h"), ("h", "li"), ("vv", "w"), ("w", "vv"),
              ("ii", "u"), ("u", "ii"), ("ni", "m"), ("in", "m"), ("l", "i"), ("i", "l"), ("1", "l"), ("l", "1"),
              ("0", "o"), ("o", "0"), ("c", "e"), ("e", "c"), ("n", "u"), ("u", "n"), ("f", "t"), ("t", "f"),
              ("I", "l"), ("5", "s"), ("s", "5"), ("8", "B"), ("ſ", "s"), ("a", "o"), ("o", "a"), ("h", "b"),
              ("b", "h"), ("y", "v"), ("v", "y"), ("q", "g"), ("g", "q"), ("10", "lo"), ("EI", "El")}
# las que son casi seguras (las únicas que usa «Corregir automáticamente»)
STRONG = {("rn", "m"), ("cl", "d"), ("li", "h"), ("vv", "w"), ("ii", "u"), ("1", "l"), ("0", "o"), ("10", "lo"),
          ("t", "f"), ("b", "h"), ("5", "s"), ("ſ", "s"), ("c", "e"), ("e", "c"), ("I", "l")}
TOKEN = re.compile(r"[^\W\d_]+(?:[-'’][^\W\d_]+)*", re.UNICODE)


def folder():
    d = os.environ.get("SCANSTUDIO_DICT_DIR") or os.path.join(
        os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "ScanStudio", "diccionario")
    os.makedirs(d, exist_ok=True)
    return d


def _strip_accents(s):
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")


def _extract(lang):
    """Lista de palabras de un modelo de Tesseract instalado (combine_tessdata + dawg2wordlist)."""
    from . import export
    tess = export.find_tesseract()
    if not tess:
        return []
    base = os.path.dirname(tess)
    td = os.path.join(base, "tessdata", lang + ".traineddata")
    comb = os.path.join(base, "combine_tessdata.exe" if os.name == "nt" else "combine_tessdata")
    d2w = os.path.join(base, "dawg2wordlist.exe" if os.name == "nt" else "dawg2wordlist")
    if not (os.path.isfile(td) and os.path.isfile(comb) and os.path.isfile(d2w)):
        return []
    with tempfile.TemporaryDirectory(prefix="scanstudio_dic_") as d:
        pre = os.path.join(d, lang + ".")
        subprocess.run([comb, "-u", td, pre], capture_output=True, timeout=120, creationflags=_NOWIN)
        for uni, dawg in (("lstm-unicharset", "lstm-word-dawg"), ("unicharset", "word-dawg")):
            if os.path.isfile(pre + uni) and os.path.isfile(pre + dawg):
                out = os.path.join(d, "words.txt")
                subprocess.run([d2w, pre + uni, pre + dawg, out], capture_output=True, timeout=120,
                               creationflags=_NOWIN)
                if os.path.isfile(out):
                    with open(out, encoding="utf-8", errors="replace") as fh:
                        return [w.strip() for w in fh if w.strip()]
    return []


def _load():
    global _WORDS, _USER
    with _LOCK:
        if _WORDS is not None:
            return
        words = set()
        from . import ocr_combo
        for lang in ocr_combo.tesseract_models():
            cache = os.path.join(folder(), lang + ".txt")
            if not os.path.isfile(cache):
                try:
                    lst = _extract(lang)
                except Exception:  # noqa: BLE001
                    lst = []
                if lst:
                    with open(cache, "w", encoding="utf-8") as fh:
                        fh.write("\n".join(lst))
            if os.path.isfile(cache):
                with open(cache, encoding="utf-8") as fh:
                    words.update(w.strip().lower().replace("ſ", "s") for w in fh if w.strip())
        _USER = set()
        up = os.path.join(folder(), "usuario.txt")
        if os.path.isfile(up):
            with open(up, encoding="utf-8") as fh:
                _USER = {w.strip().lower() for w in fh if w.strip()}
        _WORDS = words


def available():
    _load()
    return bool(_WORDS)


def add_user_word(word):
    _load()
    w = core(word).lower()
    if not w or w in _USER:
        return
    _USER.add(w)
    _CACHE.clear()
    with open(os.path.join(folder(), "usuario.txt"), "a", encoding="utf-8") as fh:
        fh.write(w + "\n")


def core(token):
    """La palabra sin la puntuación de alrededor («¿Qué» → «Qué», «rocín,» → «rocín»)."""
    m = TOKEN.search(token or "")
    return m.group(0) if m else ""


def known(token):
    """¿Está la palabra en el diccionario? (Números, siglas cortas y lo que no es una palabra cuentan como bien.)"""
    w = core(token)
    if len(w) <= 1 or not _WORDS and not available():
        return True
    lw = w.lower()
    if lw in _WORDS or lw in _USER:
        return True
    if w.isupper() and len(w) <= 4:  # siglas
        return True
    return re.fullmatch(r"[ivxlcdm]+", lw) is not None  # números romanos


def in_dictionary(token):
    """Búsqueda estricta (sin las excepciones de known() para letras sueltas, siglas o números romanos)."""
    w = core(token)
    if not w or (not _WORDS and not available()):
        return False
    lw = w.lower()
    return lw in _WORDS or lw in _USER


def _edits1(w):
    splits = [(w[:i], w[i:]) for i in range(len(w) + 1)]
    out = set()
    for a, b in splits:
        if b:
            out.add(a + b[1:])
            for c in ALPHABET:
                out.add(a + c + b[1:])
        if len(b) > 1:
            out.add(a + b[1] + b[0] + b[2:])
        for c in ALPHABET:
            out.add(a + c + b)
    return out


def _confusions(w, pairs=CONFUSIONS):
    out = set()
    for a, b in pairs:
        a, b = a.lower(), b.lower()
        i = w.find(a)
        while i >= 0:
            out.add(w[:i] + b + w[i + len(a):])
            i = w.find(a, i + 1)
    return out


def _case_like(model, w):
    if model.isupper() and len(model) > 1:
        return w.upper()
    if model[:1].isupper():
        return w[:1].upper() + w[1:]
    return w


def suggest(token, n=6, extra=()):
    """Correcciones propuestas para una palabra (con su puntuación y mayúsculas). extra: otras lecturas del OCR
    (las que estén en el diccionario van primero)."""
    w = core(token)
    if not w:
        return []
    key = (token, tuple(extra))
    if key in _CACHE:
        return list(_CACHE[key])
    if not available():
        return []
    lw = w.lower()
    pre, post = token.split(w, 1) if w in token else ("", "")
    dic = _WORDS | _USER
    ranked = {}

    def add(cand, cost):
        if cand != lw and cand in dic and cost < ranked.get(cand, 9):
            ranked[cand] = cost
    base = _strip_accents(lw)
    for e in extra:
        c = core(e).lower()
        if c:
            add(c, 0.2)
    for c in _confusions(lw):
        add(c, 0.6)
    e1 = _edits1(lw)
    for c in e1:
        add(c, 0.4 if _strip_accents(c) == base else 1.0)  # (sólo una tilde: lo más probable)
    if not ranked and 4 <= len(lw) <= 14:
        for c1 in e1:
            for c in _confusions(c1) | (_edits1(c1) if len(lw) <= 9 else set()):
                add(c, 1.6 if _strip_accents(c) != base else 0.8)
    out = [pre + _case_like(w, c) + post for c, _k in sorted(ranked.items(), key=lambda kv: (kv[1], kv[0]))][:n]
    _CACHE[key] = out
    return list(out)


def auto_fix(token, extra=()):
    """Corrección segura (para «Corregir automáticamente»): sólo si la palabra no está en el diccionario y hay
    una única propuesta clara (otra lectura del OCR que sí está, o una tilde/confusión típica sin rivales)."""
    if known(token):
        return None
    w = core(token)
    dic = _WORDS | _USER
    ocr = [e for e in extra if core(e) and core(e).lower() in dic]
    if len({core(e).lower() for e in ocr}) == 1:
        return ocr[0]
    lw = w.lower()
    base = _strip_accents(lw)
    accent = {c for c in _edits1(lw) if c in dic and _strip_accents(c) == base}
    conf = {c for c in _confusions(lw, STRONG) if c in dic}
    cands = accent or conf
    if len(cands) == 1:
        c = cands.pop()
        pre, post = token.split(w, 1) if w in token else ("", "")
        return pre + _case_like(w, c) + post
    return None
