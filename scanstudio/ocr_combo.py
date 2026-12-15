"""OCR combinado: reconoce cada página con TODOS los modelos instalados y elige, palabra por palabra, la lectura
en la que más coinciden.

Lecturas (hipótesis) que se combinan:
  · Tesseract con la combinación de idiomas elegida (p. ej. spa+eng): da la estructura de líneas y párrafos.
  · Tesseract con cada modelo de idioma instalado por separado (spa, eng, spa_old…).
  · El OCR integrado en Windows (Windows.Media.Ocr) en el idioma que tenga instalado (es-MX, es-ES, en-US…).
Cada palabra se alinea por su posición en la página; gana la lectura con más peso (motor × confianza). Las palabras
en las que los motores no coincidieron quedan marcadas como «dudosas» para revisarlas.

El resultado (dict serializable) guarda líneas y palabras con su caja en píxeles; puede editarse como texto
(apply_edit) y se usa para la capa de texto invisible del PDF (add_text_layer) y para el .txt."""
from __future__ import annotations

import difflib
import json
import os
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np

_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
W_PRIMARY, W_MODEL, W_WINDOWS, W_RAPID = 1.5, 1.0, 1.3, 1.4
RAPID_LANGS = {"spa", "spa_old", "eng", "fra", "deu", "por", "ita", "cat", "lat"}  # alfabeto latino (PP-OCRv5)
W_DICT_ACCENT = 1.0  # al decidir tildes/diéresis: la variante que existe en el diccionario
W_DICT = 0.6  # ventaja de una lectura que es palabra del diccionario (sólo decide casi-empates)


def _in_dict(t):
    try:
        from . import spell
        return spell.available() and spell.in_dictionary(t)
    except Exception:  # noqa: BLE001
        return False


def _known(t):
    try:
        from . import spell
        return spell.available() and spell.known(t) and bool(spell.core(t))
    except Exception:  # noqa: BLE001
        return False

# anchos de Helvetica (1/1000 em) para los códigos 32–255: la capa de texto invisible ocupa lo mismo que la palabra
_HELV = [int(x) for x in (
    "278,278,355,556,556,889,667,191,333,333,389,584,278,333,278,278,556,556,556,556,556,556,556,556,556,556,278,278,"
    "584,584,584,556,1015,667,667,722,722,667,611,778,722,278,500,667,556,833,722,778,667,778,722,667,611,722,667,944,"
    "667,667,611,278,278,278,469,556,333,556,556,500,556,556,278,556,556,222,222,500,222,833,556,556,556,556,333,500,"
    "278,556,500,722,500,500,500,334,260,334,584,350,556,350,222,556,333,1000,556,556,333,1000,667,333,1000,350,611,"
    "350,350,222,222,333,333,350,556,1000,333,1000,500,333,944,350,500,667,278,333,556,556,556,556,260,556,333,737,"
    "370,556,584,333,737,333,400,584,333,333,333,556,537,278,333,333,365,556,834,834,834,611,667,667,667,667,667,667,"
    "1000,722,667,667,667,667,278,278,278,278,722,722,778,778,778,778,778,584,778,722,722,722,722,667,667,611,556,556,"
    "556,556,556,556,889,500,556,556,556,556,278,278,278,278,556,556,556,556,556,556,556,584,611,556,556,556,556,500,"
    "556,500").split(",")]


# ------------------------------------------------------------ motores --------
def _tess():
    from . import export
    return export.find_tesseract()


def _env():
    from . import export
    env = export._ocr_env()
    env["OMP_THREAD_LIMIT"] = "1"  # varias lecturas en paralelo: cada Tesseract con un hilo
    return env


def tesseract_models():
    """Modelos de idioma de Tesseract instalados (sin «osd»)."""
    from . import export
    t = _tess()
    return [l for l in export.tesseract_langs(t) if l != "osd"] if t else []


_WIN_LANGS = None
_PS_HEAD = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime]
"""


def _powershell(script, timeout=60):
    ps = shutil.which("powershell") or os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                                                     "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    with tempfile.TemporaryDirectory(prefix="scanstudio_winocr_") as d:
        f = os.path.join(d, "ocr.ps1")
        with open(f, "w", encoding="utf-8-sig") as fh:
            fh.write(script)
        r = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", f],
                           capture_output=True, timeout=timeout, creationflags=_NOWIN)
        return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def windows_languages():
    """Idiomas del OCR de Windows instalados (p. ej. ['es-MX', 'es-ES']); [] si no hay o no es Windows."""
    global _WIN_LANGS
    if _WIN_LANGS is None:
        _WIN_LANGS = []
        if os.name == "nt" and not os.environ.get("SCANSTUDIO_NO_WINOCR"):
            try:
                code, out, _err = _powershell(_PS_HEAD + "[Console]::OutputEncoding = [Text.Encoding]::UTF8\n"
                                              "[Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages | "
                                              "ForEach-Object { $_.LanguageTag }", 40)
                if code == 0:
                    _WIN_LANGS = [l.strip() for l in out.splitlines() if l.strip()]
            except Exception:  # noqa: BLE001
                _WIN_LANGS = []
    return list(_WIN_LANGS)


def windows_language_for(lang):
    """Idioma del OCR de Windows que corresponde a la combinación de Tesseract («spa+eng» → es-MX…)."""
    avail = windows_languages()
    want = {"spa": "es", "spa_old": "es", "eng": "en", "fra": "fr", "por": "pt", "ita": "it", "deu": "de"}
    for code in (lang or "spa").split("+"):
        pre = want.get(code)
        for tag in sorted(avail, key=lambda t: (t != "es-MX", t)):  # (preferencia: español de México)
            if pre and tag.lower().startswith(pre):
                return tag
    return None


def default_lang(models=None):
    """El español siempre es el idioma predeterminado."""
    models = tesseract_models() if models is None else models
    if {"spa", "eng"} <= set(models):
        return "spa+eng"
    return "spa" if "spa" in models else (models[0] if models else "")


def models_for(lang):
    """Lecturas que se harán: [(nombre, tipo, parámetro, peso)]. Se usan los modelos del idioma elegido (y los
    del español, siempre, más el inglés, frecuente en cualquier texto); francés/alemán, si se eligen."""
    models = tesseract_models()
    lang = lang if lang and all(l in models for l in lang.split("+")) else default_lang(models)
    chosen = set(lang.split("+")) if lang else set()
    out = []
    if lang:
        out.append((f"Tesseract {lang}", "tess", lang, W_PRIMARY))
    for m in models:
        if m == lang:
            continue
        if m in chosen or (m == "spa_old" and "spa" in chosen):
            out.append((f"Tesseract {m}", "tess", m, W_MODEL))
        elif m in ("spa", "eng"):  # (de otro idioma que el elegido: cuenta menos, no conoce sus acentos)
            out.append((f"Tesseract {m}", "tess", m, 0.6))
    if chosen & RAPID_LANGS and rapid_available():
        out.append(("PaddleOCR PP-OCRv5 latino", "rapid", "latin", W_RAPID))
    tag = windows_language_for(lang)
    if tag:
        out.append((f"Windows OCR {tag}", "win", tag, W_WINDOWS))
    return out


# ------------------------------------------------------------ RapidOCR (PaddleOCR PP-OCRv5 en ONNX)
_RAPID = None
_RAPID_OK = None
_RAPID_LOCK = __import__("threading").Lock()


def rapid_available():
    global _RAPID_OK
    if _RAPID_OK is None:
        if os.environ.get("SCANSTUDIO_NO_RAPIDOCR"):
            _RAPID_OK = False
        else:
            try:
                import importlib.util
                _RAPID_OK = bool(importlib.util.find_spec("rapidocr") and importlib.util.find_spec("onnxruntime"))
                if _RAPID_OK:
                    _RAPID_OK = os.path.isfile(os.path.join(_rapid_models(), "latin_PP-OCRv5_rec_mobile.onnx"))
            except Exception:  # noqa: BLE001
                _RAPID_OK = False
    return _RAPID_OK


def _rapid_models():
    import sys
    if getattr(sys, "frozen", False):  # (en el .exe: los modelos van dentro, junto al paquete)
        return os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(sys.executable)), "rapidocr", "models")
    import importlib.util
    spec = importlib.util.find_spec("rapidocr")
    return os.path.join(os.path.dirname(spec.origin), "models")


def _rapid():
    global _RAPID
    if _RAPID is None:
        import logging
        from rapidocr import LangDet, LangRec, ModelType, OCRVersion, RapidOCR
        logging.getLogger("RapidOCR").setLevel(logging.ERROR)
        _RAPID = RapidOCR(params={
            "Det.ocr_version": OCRVersion.PPOCRV5, "Det.lang_type": LangDet.CH, "Det.model_type": ModelType.MOBILE,
            "Rec.ocr_version": OCRVersion.PPOCRV5, "Rec.lang_type": LangRec.LATIN, "Rec.model_type": ModelType.MOBILE,
            "Global.log_level": "error", "Global.max_side_len": 4000, "Global.model_root_dir": _rapid_models()})
    return _RAPID


def _rapid_words(path, _param=None):
    """Palabras de PaddleOCR: cada fragmento de línea se reparte en palabras según sus letras."""
    img = cv2.imread(path, cv2.IMREAD_COLOR)
    with _RAPID_LOCK:
        r = _rapid()(img)
    if r is None or not r.txts:
        return []
    segs = []
    for quad, t, sc in zip(r.boxes, r.txts, r.scores):
        q = np.asarray(quad, float)
        x0, y0, x1, y1 = q[:, 0].min(), q[:, 1].min(), q[:, 0].max(), q[:, 1].max()
        segs.append((t, float(sc), [int(x0), int(y0), int(x1), int(y1)]))
    # líneas: fragmentos que se solapan en altura
    segs.sort(key=lambda s: (s[2][1] + s[2][3]) / 2)
    lines = []
    for sgm in segs:
        cy = (sgm[2][1] + sgm[2][3]) / 2
        for ln in lines:
            if ln["y0"] <= cy <= ln["y1"]:
                ln["s"].append(sgm)
                break
        else:
            lines.append({"y0": sgm[2][1], "y1": sgm[2][3], "s": [sgm]})
    words = []
    for li, ln in enumerate(sorted(lines, key=lambda l: l["y0"])):
        for t, sc, b in sorted(ln["s"], key=lambda s: s[2][0]):
            parts = t.split()
            n = max(1, len(t))
            pos = 0
            for wtxt in parts:
                k = t.find(wtxt, pos)
                a, z = k / n, (k + len(wtxt)) / n
                pos = k + len(wtxt)
                words.append({"t": wtxt, "b": [int(b[0] + a * (b[2] - b[0])), b[1], int(b[0] + z * (b[2] - b[0])), b[3]],
                              "c": 100.0 * sc, "ln": (9, 0, li)})
    return words


def description(lang=""):
    names = [n for n, *_ in models_for(lang)]
    return " + ".join(names) if names else "ningún modelo OCR instalado"


def _tesseract_words(path, lang, dpi):
    r = subprocess.run([_tess(), path, "stdout", "-l", lang, "--dpi", str(int(dpi)), "tsv"], capture_output=True,
                       timeout=600, creationflags=_NOWIN, env=_env())
    words = []
    for row in r.stdout.decode("utf-8", "replace").splitlines()[1:]:
        c = row.split("\t")
        if len(c) < 12 or c[0] != "5":
            continue
        t = c[11].strip()
        conf = float(c[10])
        if not t or conf < 0:
            continue
        x, y, w, h = (int(v) for v in c[6:10])
        words.append({"t": t, "b": [x, y, x + w, y + h], "c": conf,
                      "ln": (int(c[2]), int(c[3]), int(c[4]))})  # bloque, párrafo, línea
    return words


def _windows_words(paths, tag):
    """Palabras del OCR de Windows para varias imágenes en UNA llamada (PowerShell + WinRT)."""
    d = tempfile.mkdtemp(prefix="scanstudio_winocr_")
    try:
        job = os.path.join(d, "job.json")
        out = os.path.join(d, "out.json")
        with open(job, "w", encoding="utf-8") as fh:
            json.dump({"tag": tag, "paths": paths, "out": out}, fh)
        script = _PS_HEAD + r"""
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Wait-Op($op, [Type]$t) { $k = $asTask.MakeGenericMethod($t).Invoke($null, @($op)); $null = $k.Wait(-1); $k.Result }
$job = Get-Content -Raw -Encoding UTF8 '""" + job.replace("'", "''") + r"""' | ConvertFrom-Json
$eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new($job.tag))
$all = @()
foreach ($p in $job.paths) {
    $f = Wait-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync($p)) ([Windows.Storage.StorageFile])
    $s = Wait-Op ($f.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    $dec = Wait-Op ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($s)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bmp = Wait-Op ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $r = Wait-Op ($eng.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
    $words = @()
    $n = 0
    foreach ($l in $r.Lines) {
        $n++
        foreach ($w in $l.Words) {
            $b = $w.BoundingRect
            $words += ,@($w.Text, [int]$b.X, [int]$b.Y, [int]($b.X + $b.Width), [int]($b.Y + $b.Height), $n)
        }
    }
    $all += ,@($words)
    $s.Dispose()
}
[IO.File]::WriteAllText($job.out, (ConvertTo-Json -InputObject $all -Depth 6 -Compress), (New-Object Text.UTF8Encoding $false))
"""
        code, _o, err = _powershell(script, 120 + 60 * len(paths))
        if code != 0 or not os.path.exists(out):
            raise RuntimeError("OCR de Windows: " + (err.strip().splitlines() or ["falló"])[-1][:200])
        with open(out, encoding="utf-8") as fh:
            data = json.load(fh)
        if len(paths) == 1 and data and (not data[0] or not isinstance(data[0][0], list)):
            data = [data]  # (ConvertTo-Json aplana una lista de un solo elemento)
        res = []
        for page in data:
            ws = []
            for w in page or []:
                if isinstance(w, list) and len(w) >= 6 and str(w[0]).strip():
                    ws.append({"t": str(w[0]).strip(), "b": [int(w[1]), int(w[2]), int(w[3]), int(w[4])],
                               "c": 85.0, "ln": (0, 0, int(w[5]))})
            res.append(ws)
        return res
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ------------------------------------------------------------ combinación ------
def _area(b):
    return max(0, b[2] - b[0]) * max(0, b[3] - b[1])


def _inter(a, b):
    return _area([max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])])


def _union(boxes):
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def _base(t):
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFD", t) if unicodedata.category(c) != "Mn")


DIACRITICS = {"spa": "áéíóúüñ", "spa_old": "áéíóúüñçàèìòùâêîôû", "eng": "", "fra": "àâæçéèêëîïôœùûüÿ",
              "deu": "äöüß", "por": "áâãàçéêíóôõú", "ita": "àèéìíòóùú", "cat": "àçèéíïòóúü"}
_WIN_CODE = {"es": "spa", "fr": "fra", "de": "deu", "en": "eng", "pt": "por", "it": "ita", "ca": "cat"}


def _charset(name):
    """Letras con tilde/diéresis que sabe escribir el modelo de una lectura (None = todas)."""
    if name.startswith("PaddleOCR"):
        return None
    if name.startswith("Windows"):
        tag = name.rsplit(" ", 1)[-1]
        return set(DIACRITICS.get(_WIN_CODE.get(tag[:2].lower(), ""), ""))
    out = set()
    for l in name.split(" ", 1)[-1].split("+"):
        out |= set(DIACRITICS.get(l, ""))
    return out


def _marks(t):
    return {c for c in t.lower() if c.isalpha() and _strip_accents_char(c) != c} | ({"ß"} & set(t))


def _strip_accents_char(c):
    import unicodedata
    return "".join(x for x in unicodedata.normalize("NFD", c) if unicodedata.category(x) != "Mn")


def _accent_weight(name, needed=frozenset()):
    """Cuánto decide un modelo si una palabra lleva tilde/diéresis: sólo si sabe escribir TODAS las variantes en
    juego (el modelo de español no conoce «à» ni «ä»: ahí no decide). Una combinación con inglés («spa+eng»)
    cuenta la mitad (tiende a quitar tildes)."""
    cs = _charset(name)
    if cs is not None and not set(needed) <= cs:
        return 0.0
    if name.startswith("Tesseract") and "+" in name and "eng" in name.split(" ", 1)[-1].split("+"):
        return 0.5
    if cs is not None and not cs:
        return 0.0  # (inglés: no sabe de tildes)
    return 1.0


def _quality(w):
    return min(1.0, max(0.3, w["c"] / 100.0))


def _alnum(t):
    return sum(ch.isalnum() for ch in t)


def _is_noise(w, med_h):
    """¿Es una mancha o un adorno leído como texto? Lo es lo corto (1-2 letras o sólo signos) que casi ningún
    modelo vio, y lo corto mucho más alto que las letras de la página (una mancha grande, una raya del marco)."""
    n, of = w.get("n", 1), w.get("of", 1)
    t = w["t"].strip()
    a = _alnum(t)
    if not t:
        return True
    if of >= 3:
        if a == 0 and n * 2 < of + 1:  # sólo signos («|», «>», «-») que no vio la mayoría
            return True
        if a <= 2 and n == 1:  # «p», «vs»: una sola lectura de entre varias
            return True
    h = w["b"][3] - w["b"][1]
    if med_h and a <= 2 and h > 2.5 * med_h and (of < 3 or n * 2 < of + 1):
        return True  # una «letra» mucho más alta que el texto de la página: una mancha
    return False


def combine(hyps, size):
    """hyps: [(nombre, peso, palabras)] (la primera da la estructura). Devuelve el resultado combinado."""
    if not hyps:
        return {"size": list(size), "lines": [], "engines": []}
    # la estructura (líneas, párrafos) la da la lectura que más texto fiable encontró
    hyps = sorted(hyps, key=lambda h: -h[1] * sum(_quality(w) for w in h[2]))
    # (Tesseract sabe de párrafos: da la estructura si encontró casi tanto texto como la mejor lectura)
    tess = [h for h in hyps if h[0].startswith("Tesseract")]
    if tess and hyps[0] not in tess and len(tess[0][2]) >= 0.8 * len(hyps[0][2]):
        hyps.remove(tess[0])
        hyps.insert(0, tess[0])
    pname, pw, prim = hyps[0]
    groups = [{"b": list(w["b"]), "ln": w["ln"], "cands": {w["t"]: pw * _quality(w)}, "who": {w["t"]: [pname]},
               "seen": [pname], "conf": w["c"], "q": {(pname, w["t"]): _quality(w)}} for w in prim]
    leftovers = []
    for name, weight, words in hyps[1:]:
        hit = {}
        for w in words:
            best, best_ov = None, 0.0
            for gi, g in enumerate(groups):
                ov = _inter(w["b"], g["b"])
                if not ov:
                    continue
                iou = ov / max(1, _area(w["b"]) + _area(g["b"]) - ov)
                part = ov / max(1, _area(w["b"]))  # (una palabra partida en dos: cada trozo cae dentro)
                if (iou > 0.3 or (part > 0.8 and _area(w["b"]) > 0.25 * _area(g["b"]))) and iou > best_ov:
                    best, best_ov = gi, iou
            if best is None:
                leftovers.append((name, weight, w))
            else:
                hit.setdefault(best, []).append(w)
        for gi, ws in hit.items():
            ws.sort(key=lambda w: w["b"][0])
            t = " ".join(w["t"] for w in ws)
            g = groups[gi]
            g["cands"][t] = g["cands"].get(t, 0.0) + weight * min(_quality(w) for w in ws)
            g["who"].setdefault(t, []).append(name)
            g["seen"].append(name)
            g["q"][(name, t)] = min(_quality(w) for w in ws)
    # palabras que la lectura principal no vio: entran si al menos 2 lecturas coinciden
    extra = []
    for name, weight, w in leftovers:
        for e in extra:
            if e["t"] == w["t"] and _inter(e["b"], w["b"]) / max(1, min(_area(e["b"]), _area(w["b"]))) > 0.5:
                if name not in e["who"]:
                    e["who"].append(name)
                    e["score"] += weight * _quality(w)
                break
        else:
            extra.append({"t": w["t"], "b": list(w["b"]), "who": [name], "score": weight * _quality(w)})
    weight = {h[0]: h[1] for h in hyps}
    words = []
    for g in groups:
        # las lecturas que sólo difieren en acentos votan juntas; la forma (con o sin tilde) la deciden los
        # modelos del idioma elegido (el de inglés no conoce las tildes del español)
        classes = {}
        for t, sc in g["cands"].items():
            classes.setdefault(_base(t), []).append(t)
        # (casi empate entre lecturas: gana la que es una palabra del diccionario)
        best = max(classes.values(), key=lambda ts: sum(g["cands"][t] for t in ts) +
                   (W_DICT if len(classes) > 1 and any(_known(t) for t in ts) else 0.0))
        needed = set().union(*[_marks(t) for t in best]) if len(best) > 1 else set()
        native = {t: sum(_accent_weight(n, needed) * g["q"].get((n, t), 0.85) for n in g["who"][t]) for t in best}
        if len(best) > 1:  # (la variante que es palabra de algún diccionario instalado: es, fr, de, en…)
            known = {t: _in_dict(t) for t in best}
            if any(known.values()) and not all(known.values()):
                for t in best:
                    native[t] += W_DICT_ACCENT if known[t] else 0.0
        t = max(best, key=lambda t: (native[t], g["cands"][t]))
        support = sum(len(g["who"][x]) for x in best)
        seen = sum(weight[n] for n in set(g["seen"]))
        share = sum(weight[n] for n in g["who"][t]) / max(1e-6, seen)
        wd = {"t": t, "b": g["b"], "ln": g["ln"], "n": support, "of": len(hyps),
              "doubt": bool(len(hyps) > 1 and (share < 0.7 or support == 1))}
        alt = [{"t": x, "by": g["who"][x]} for x in sorted(g["cands"], key=lambda x: -g["cands"][x]) if x != t]
        if alt:
            wd["alt"] = alt  # las otras lecturas: sugerencias al revisar (como el corrector de Word)
        words.append(wd)
    lines = {}
    for w in words:
        lines.setdefault(tuple(w.pop("ln")), []).append(w)
    out_lines = []
    last_par = None
    for key in sorted(lines, key=lambda k: (k[0], k[1], k[2])):
        ws = sorted(lines[key], key=lambda w: w["b"][0])
        out_lines.append({"b": _union([w["b"] for w in ws]), "words": ws, "par": key[:2] != last_par})
        last_par = key[:2]
    for e in extra:
        if len(e["who"]) < 2:
            continue
        cx, cy0 = (e["b"][0] + e["b"][2]) / 2, (e["b"][1] + e["b"][3]) / 2
        if any((g["b"][0] <= cx <= g["b"][2] and g["b"][1] <= cy0 <= g["b"][3]) or
               _inter(g["b"], e["b"]) > 0.3 * _area(e["b"]) for g in groups):
            continue  # cae sobre una palabra ya leída (cajas de distinto ajuste): no es una palabra nueva
        w = {"t": e["t"], "b": e["b"], "n": len(e["who"]), "of": len(hyps), "doubt": True}
        cy = (e["b"][1] + e["b"][3]) / 2
        target = next((ln for ln in out_lines if ln["b"][1] <= cy <= ln["b"][3]), None)
        if target is None:
            target = {"b": list(e["b"]), "words": [], "par": True, "_new": True}
            out_lines.append(target)
        target["words"].append(w)
        target["words"].sort(key=lambda x: x["b"][0])
        target["b"] = _union([x["b"] for x in target["words"]])
    # una línea que sólo vieron las otras lecturas (p. ej. el autor en una portada) va en su sitio, no al final
    new = [ln for ln in out_lines if ln.pop("_new", False)]
    if new and prim:
        out_lines = [ln for ln in out_lines if ln not in new]
        for ln in sorted(new, key=lambda x: (x["b"][1] + x["b"][3]) / 2):
            cy = (ln["b"][1] + ln["b"][3]) / 2
            at = next((i for i, o in enumerate(out_lines) if (o["b"][1] + o["b"][3]) / 2 > cy
                       and o["b"][0] < ln["b"][2] and ln["b"][0] < o["b"][2]), None)
            out_lines.insert(len(out_lines) if at is None else at, ln)
    # manchas, puntos, rayas y adornos que un modelo tomó por letras (papel viejo): fuera
    hs = sorted(w["b"][3] - w["b"][1] for ln in out_lines for w in ln["words"] if _alnum(w["t"]) >= 3)
    med_h = hs[len(hs) // 2] if hs else 0
    for ln in out_lines:
        ln["words"] = [w for w in ln["words"] if not _is_noise(w, med_h)]
        if ln["words"]:
            ln["b"] = _union([w["b"] for w in ln["words"]])
    if any(not ln["words"] for ln in out_lines):
        out_lines = [ln for ln in out_lines if ln["words"]]
    if not prim:  # sin estructura de la lectura principal: de arriba abajo
        out_lines.sort(key=lambda ln: (ln["b"][1] + ln["b"][3]) / 2)
    return {"size": list(size), "lines": out_lines, "engines": [h[0] for h in hyps], "edited": False}


def recognize_many(images, lang="", progress=None):
    """images: [(imagen o ruta, ppp)]. Devuelve un resultado combinado por imagen."""
    models = models_for(lang)
    if not models:
        raise RuntimeError("No hay ningún modelo OCR instalado (Tesseract u OCR de Windows).")
    d = tempfile.mkdtemp(prefix="scanstudio_ocr_")
    try:
        paths, sizes, dpis = [], [], []
        for i, (img, dpi) in enumerate(images):
            if isinstance(img, (bytes, bytearray)):
                img = cv2.imdecode(np.frombuffer(img, np.uint8), cv2.IMREAD_UNCHANGED)
            elif isinstance(img, str):
                img = cv2.imread(img, cv2.IMREAD_UNCHANGED)
            from .processing import to_uint8
            a = to_uint8(img)
            if a.ndim == 3 and a.shape[2] == 4:
                a = a[..., :3]
            p = os.path.join(d, f"p{i:04d}.png")
            cv2.imwrite(p, a, [cv2.IMWRITE_PNG_COMPRESSION, 1])
            paths.append(p)
            # Tesseract lee una copia en gris apenas suavizada: el grano del papel/ruido de color le hace perder
            # páginas enteras (0 % → 96-99 % en las pruebas) y en páginas limpias no cambia nada
            g = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY) if a.ndim == 3 else a
            g = cv2.GaussianBlur(g, (0, 0), max(0.6, int(dpi or 300) / 300.0))
            cv2.imwrite(p[:-4] + "_t.png", g, [cv2.IMWRITE_PNG_COMPRESSION, 1])
            sizes.append((a.shape[1], a.shape[0]))
            dpis.append(int(dpi or 300))
        per = [[None] * len(models) for _ in paths]
        jobs = []
        with ThreadPoolExecutor(max_workers=max(1, min(4, (os.cpu_count() or 2)))) as pool:
            for mi, (name, kind, param, _w) in enumerate(models):
                if kind == "win":
                    jobs.append((pool.submit(_windows_words, paths, param), None, mi))
                elif kind == "rapid":
                    for pi, p in enumerate(paths):
                        jobs.append((pool.submit(_rapid_words, p, param), pi, mi))
                else:
                    for pi, p in enumerate(paths):
                        jobs.append((pool.submit(_tesseract_words, p[:-4] + "_t.png", param, dpis[pi]), pi, mi))
            done = 0
            for fut, pi, mi in jobs:
                try:
                    r = fut.result()
                except Exception as e:  # noqa: BLE001  (un modelo que falla no impide el resto)
                    from .proc import log
                    log(f"OCR combinado: {models[mi][0]} falló: {e}")
                    r = None
                if pi is None:
                    for k in range(len(paths)):
                        per[k][mi] = r[k] if r and k < len(r) else None
                else:
                    per[pi][mi] = r
                done += 1
                if progress:
                    progress(f"Reconociendo texto con {len(models)} modelos ({done}/{len(jobs)})…",
                             done / max(1, len(jobs)))
        out = []
        for k in range(len(paths)):
            hyps = [(models[mi][0], models[mi][3], per[k][mi]) for mi in range(len(models)) if per[k][mi] is not None]
            res = combine(hyps, sizes[k])
            res["dpi"] = dpis[k]
            out.append(res)
        return out
    finally:
        shutil.rmtree(d, ignore_errors=True)


def recognize(img, dpi, lang="", progress=None):
    return recognize_many([(img, dpi)], lang, progress)[0]


# ------------------------------------------------------------ texto y edición --
def text(res):
    if not res:
        return ""
    out = []
    for i, ln in enumerate(res.get("lines", [])):
        if i and ln.get("par"):
            out.append("")
        out.append(ln.get("text") if ln.get("text") is not None else " ".join(w["t"] for w in ln["words"]))
    return "\n".join(out)


# ---------------------------------------------------------- palabras partidas con guion a final de línea
HYPHENS = "-\u2010\u2011\u00ad\u00ac"  # guion, guion unicode, no separable, guion suave, «¬» (el OCR lo confunde)
_HY = None


def _hy_rx():
    """Fin de línea «pala-» + (líneas en blanco: el OCR pudo partir el párrafo ahí) + «bra» (+ puntuación)."""
    global _HY
    if _HY is None:
        import re
        _HY = re.compile(r"([^\W\d_]+)[%s][ \t]*\n((?:[ \t]*\n)*)[ \t]*([^\W\d_]+)([^\w\s]*)[ \t]*"
                         % HYPHENS, re.UNICODE)
    return _HY


def _continues(left, right):
    """¿«right» es la continuación de la palabra partida «left-»? (minúscula, o todo en mayúsculas)"""
    return right[:1].islower() or (left.isupper() and right.isupper())


def join_hyphen(left, right):
    """«Man» + «cha» → «Mancha»; si cada parte es una palabra y unida no lo es (compuesto: «franco» + «alemán»),
    se conserva el guion («franco-alemán»). Siempre en una sola pieza."""
    try:
        from . import spell
        if spell.available() and not spell.known(left + right) and spell.known(left) and spell.known(right) \
                and len(left) > 2 and len(right) > 2:
            return left + "-" + right
    except Exception:  # noqa: BLE001
        pass
    return left + right


def dehyphenate(txt):
    """Texto para copiar / .txt / .md: une las palabras partidas a final de línea (la palabra completa, con su
    puntuación, queda al final de la primera línea, sin el guion), también si la palabra continúa en el párrafo
    siguiente: entonces los dos trozos son el mismo párrafo y se vuelven a unir."""
    def fix(m):
        left, blank, right, punct = m.group(1), m.group(2), m.group(3), m.group(4)
        if not _continues(left, right):
            return m.group(0)
        return join_hyphen(left, right) + punct + "\n"
    out = _hy_rx().sub(fix, txt or "")
    import re
    return re.sub(r"\n(?=\n*$)", "", out) if not (txt or "").endswith("\n") else out


def reading_text(res):
    """El texto de la página listo para leer o copiar (palabras partidas con guion ya unidas)."""
    return _strip_empty_lines(dehyphenate(text(res)))


def _strip_empty_lines(t):
    import re
    return re.sub(r"(?m)^[ \t]+$", "", t)


def line_text(ln):
    return ln.get("text") if ln.get("text") is not None else " ".join(w["t"] for w in ln["words"])


def stats(res):
    words = [w for ln in (res or {}).get("lines", []) for w in ln["words"]]
    return {"words": len(words), "doubt": sum(1 for w in words if w.get("doubt")),
            "engines": (res or {}).get("engines", [])}


def apply_edit(res, new_text):
    """Aplica el texto editado: cada línea conserva su posición en la página (para la capa de texto del PDF).
    Si una línea conserva el número de palabras, cada palabra conserva su caja."""
    res = json.loads(json.dumps(res))
    old = res.get("lines", [])
    new, pars, blank = [], [], True
    for raw in new_text.replace("\r\n", "\n").split("\n"):
        s = " ".join(raw.split())
        if not s:
            blank = True
            continue
        new.append(s)
        pars.append(blank)
        blank = False
    sm = difflib.SequenceMatcher(None, [line_text(l) for l in old], new, autojunk=False)
    out = []
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            for i, j in zip(range(i1, i2), range(j1, j2)):
                out.append(dict(old[i], par=pars[j]))
        elif op == "delete":
            continue
        elif op in ("replace", "insert"):
            src = old[i1:i2]
            if not src:  # líneas nuevas: junto a la anterior (o a la siguiente)
                if out:
                    prev = out[-1]
                    prev["text"] = line_text(prev) + " " + " ".join(new[j1:j2])
                    prev["words"] = [dict(w, doubt=False) for w in prev["words"]]
                elif i1 < len(old):
                    nxt = dict(old[i1])
                    nxt["text"] = " ".join(new[j1:j2]) + " " + line_text(nxt)
                    out.append(dict(nxt, par=pars[j1]))
                    old[i1] = None
                continue
            k = len(src)
            chunks = [new[j1 + (n * (j2 - j1)) // k: j1 + ((n + 1) * (j2 - j1)) // k] for n in range(k)]
            for n, (ln, ch) in enumerate(zip(src, chunks)):
                if not ch:
                    continue
                t = " ".join(ch)
                parts = t.split(" ")
                if len(parts) == len(ln["words"]):
                    words = [dict(w, t=p, doubt=False) if p != w["t"] else dict(w)
                             for w, p in zip(ln["words"], parts)]
                    for w0, p in zip(words, parts):
                        if p != (w0.get("t")):
                            w0.pop("alt", None)
                    out.append(dict(ln, words=words, text=None, par=pars[j1 + (n * (j2 - j1)) // k]))
                else:
                    out.append(dict(ln, text=t, words=[dict(w, doubt=False) for w in ln["words"]],
                                    par=pars[j1 + (n * (j2 - j1)) // k]))
    res["lines"] = [l for l in out if l is not None]
    res["edited"] = True
    return res


def scaled(res, size):
    """El resultado para una imagen de otro tamaño (p. ej. la página se recortó o reescaló tras editar)."""
    if not res or list(size) == list(res.get("size", [])):
        return res
    sx = size[0] / max(1, res["size"][0])
    sy = size[1] / max(1, res["size"][1])
    res = json.loads(json.dumps(res))

    def sb(b):
        return [int(b[0] * sx), int(b[1] * sy), int(b[2] * sx), int(b[3] * sy)]
    for ln in res["lines"]:
        ln["b"] = sb(ln["b"])
        for w in ln["words"]:
            w["b"] = sb(w["b"])
    res["size"] = list(size)
    return res


# ------------------------------------------------------------ PDF ---------------
def _enc(s):
    b = s.replace("ſ", "s").encode("cp1252", "replace")
    return b


def _width(b):
    return sum(_HELV[c - 32] if 32 <= c <= 255 else 556 for c in b) / 1000.0


def _pdf_str(b):
    return b"(" + b.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)") + b")"


def _runs(res):
    """(texto, caja) de cada trozo de la capa de texto: palabra a palabra o la línea entera si se editó.
    Una palabra partida con guion a final de línea se pone COMPLETA sobre su primera parte (y la segunda no se
    repite): al copiar o buscar en el PDF sale «Mancha», no «Man-» + «cha»."""
    import re
    lines = []
    for ln in res.get("lines", []):
        lines.append([[ln["text"], ln["b"]]] if ln.get("text") is not None else
                     [[w["t"], w["b"]] for w in ln["words"]])
    hy = re.compile(r"([^\W\d_]+)[%s]$" % HYPHENS)
    head = re.compile(r"^([^\W\d_]+)([^\w\s]*)\s*(.*)$", re.S)
    for i in range(len(lines) - 1):
        if not lines[i] or not lines[i + 1]:
            continue
        last, first = lines[i][-1], lines[i + 1][0]
        m1 = hy.search(last[0])
        m2 = head.match(first[0])
        if not (m1 and m2 and _continues(m1.group(1), m2.group(1))):
            continue  # (también si la palabra sigue en el párrafo siguiente: las líneas van seguidas)
        last[0] = last[0][:m1.start()] + join_hyphen(m1.group(1), m2.group(1)) + m2.group(2)
        first[0] = m2.group(3)
    for ln in lines:
        for t, b in ln:
            if t.strip():
                yield t, b


def text_layer(res, page_w, page_h):
    """Contenido PDF (bytes) con el texto invisible (modo 3) sobre una página de page_w × page_h puntos."""
    iw, ih = res["size"]
    sx, sy = page_w / max(1, iw), page_h / max(1, ih)
    ops = [b"BT", b"3 Tr"]
    for t, b in _runs(res):
        data = _enc(t + " ")
        h = max(1.0, (b[3] - b[1]) * sy)
        size = h * 0.85
        natural = _width(data) * size
        target = max(1.0, (b[2] - b[0]) * sx)
        tz = 100.0 * target / max(0.01, natural - _width(b" ") * size + 0.001) if natural else 100.0
        x, y = b[0] * sx, page_h - b[3] * sy + h * 0.2
        ops.append(b"/FOcr %.2f Tf %.2f Tz 1 0 0 1 %.2f %.2f Tm " % (size, max(1.0, min(tz, 1000.0)), x, y)
                   + _pdf_str(data) + b" Tj")
    ops.append(b"ET")
    return b"\n".join(ops)


MARK = b"%ScanStudio-OCR\n"


def _page_image_size(page):
    try:
        for _n, x in page.images.items():
            return int(x.Width), int(x.Height)
    except Exception:  # noqa: BLE001
        pass
    return None


def _set_layer(pdf, page, res, font):
    """Quita la capa de texto anterior de ScanStudio (si la hay) y pone la de `res`."""
    import pikepdf
    contents = page.obj.get("/Contents")
    if isinstance(contents, pikepdf.Array):
        keep = [c for c in contents if not bytes(c.read_bytes()).startswith(MARK)]
        page.obj["/Contents"] = pikepdf.Array(keep)
    if not res or not res.get("lines"):
        return
    size = _page_image_size(page)
    if size:
        res = scaled(res, size)  # (el texto se editó y luego la página se guardó a otro tamaño)
    mb = [float(v) for v in page.mediabox]
    w, h = mb[2] - mb[0], mb[3] - mb[1]
    res_ = page.obj.get("/Resources")
    if res_ is None:
        page.obj["/Resources"] = res_ = pikepdf.Dictionary()
    fonts = res_.get("/Font")
    if fonts is None:
        res_["/Font"] = fonts = pikepdf.Dictionary()
    fonts["/FOcr"] = font
    layer = MARK + b"q 1 0 0 1 %.4f %.4f cm\n" % (mb[0], mb[1]) + text_layer(res, w, h) + b"\nQ"
    page.contents_add(pikepdf.Stream(pdf, layer), prepend=False)


def _font(pdf):
    import pikepdf
    return pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1,
                                                BaseFont=pikepdf.Name.Helvetica,
                                                Encoding=pikepdf.Name.WinAnsiEncoding))


def add_text_layer(pdf_path, results):
    """Añade a cada página del PDF (imágenes ya colocadas) su capa de texto invisible."""
    import pikepdf
    with pikepdf.open(pdf_path, allow_overwriting_input=True) as pdf:
        font = _font(pdf)
        for page, res in zip(pdf.pages, results):
            _set_layer(pdf, page, res, font)
        pdf.save(pdf_path)
    return pdf_path


def update_pdf_page(pdf_path, index, res):
    """Cambia el texto (capa invisible) de una página de un PDF ya guardado por ScanStudio, y su .txt si lo hay."""
    import pikepdf
    with pikepdf.open(pdf_path, allow_overwriting_input=True) as pdf:
        if index >= len(pdf.pages):
            return False
        _set_layer(pdf, pdf.pages[index], res, _font(pdf))
        pdf.save(pdf_path)
    txt = os.path.splitext(pdf_path)[0] + ".txt"
    if os.path.isfile(txt):
        with open(txt, encoding="utf-8") as fh:
            parts = fh.read().split("\n\f")
        while len(parts) <= index:
            parts.append("")
        parts[index] = reading_text(res)
        with open(txt, "w", encoding="utf-8") as fh:
            fh.write("\n\f".join(parts))
    md = os.path.splitext(pdf_path)[0] + ".md"
    if os.path.isfile(md):
        _update_markdown(md, index + 1, reading_text(res))
    return True


def _update_markdown(md, k, page_text):
    """Reemplaza el texto de la página k en el .md de la unión (entre su inicio y su fin marcados)."""
    import re
    from .export import _md_paragraphs
    with open(md, encoding="utf-8") as fh:
        doc = fh.read()
    rx = re.compile(r"(<!-- INICIO DE PÁGINA %d -->\n## [^\n]*\n\n)(.*?)(\*— Fin de la página %d —\*)" % (k, k),
                    re.S)
    paras = _md_paragraphs(page_text)
    body = "".join(p + "\n\n" for p in paras) if paras else "*(página sin texto reconocido)*\n\n"
    new, n = rx.subn(lambda m: m.group(1) + body + m.group(3), doc, count=1)
    if n:
        with open(md, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(new)


def save_pdf(path, pages, quality=88, progress=None, lang="", sidecar=False, meta=None, results=None):
    """PDF con capa de texto del OCR combinado. pages: (imagen, ppp) o bytes de página (export.page_bytes).
    results: lista (se completa) con el resultado ya hecho/editado de cada página, o None para reconocerlas."""
    from . import export
    if results is None:
        results = [None] * len(pages)
    while len(results) < len(pages):
        results.append(None)
    todo = [i for i, r in enumerate(results) if not r]
    if todo:
        imgs = []
        for i in todo:
            p = pages[i]
            if isinstance(p, tuple):
                imgs.append((p[0], p[1]))
            else:
                data = bytes(p)
                img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_UNCHANGED)
                imgs.append((img, _dpi_of(data) or 300))
        got = recognize_many(imgs, lang, progress)
        for i, r in zip(todo, got):
            results[i] = r
    if progress:
        progress("Creando el PDF con la capa de texto…", 0.95)
    export.save_pdf(path, pages, quality, meta=meta)
    add_text_layer(path, results)
    if sidecar:
        with open(os.path.splitext(path)[0] + ".txt", "w", encoding="utf-8") as fh:
            fh.write("\n\f".join(reading_text(r) for r in results))
    return path


def _dpi_of(data):
    """ppp de un JPEG (JFIF) en bytes; None si no se sabe."""
    try:
        if data[:2] == b"\xff\xd8" and data[6:10] == b"JFIF" and data[13] == 1:
            return int.from_bytes(data[14:16], "big")
    except Exception:  # noqa: BLE001
        pass
    return None
