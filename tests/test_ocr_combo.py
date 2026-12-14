"""OCR combinado (todos los modelos), texto revisable por página, capa de texto del PDF y Markdown de la unión.
python -m tests.test_ocr_combo"""
import os
import sys
import tempfile
import time

sys.coinit_flags = 2
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["SCANSTUDIO_SETTINGS"] = "ScanStudioV39_pruebas_ocr"

import tests  # noqa: E402,F401
import cv2  # noqa: E402
import numpy as np  # noqa: E402
from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from scanstudio import export, ocr_combo  # noqa: E402
from scanstudio.gui import main_window as mw  # noqa: E402

QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
QMessageBox.information = staticmethod(lambda *a, **k: QMessageBox.Ok)
QMessageBox.exec = lambda self: 0
FAILS = 0
LINES = ["EL HIDALGO DON QUIJOTE", "En un lugar de la Mancha de cuyo", "nombre no quiero acordarme no ha",
         "mucho tiempo que vivia un hidalgo"]


def check(c, msg):
    global FAILS
    print(("OK   " if c else "FAIL ") + msg)
    FAILS += 0 if c else 1


def wait(app, cond, t=180):
    t0 = time.time()
    while not cond():
        app.processEvents()
        time.sleep(0.03)
        if time.time() - t0 > t:
            raise TimeoutError


def text_page(lines, seed=0):
    a = np.full((1400, 1700, 3), (228, 238, 244), np.uint8)
    for k, t in enumerate(lines):
        cv2.putText(a, t, (90, 180 + k * 110), cv2.FONT_HERSHEY_DUPLEX, 1.9, (30, 30, 35), 3, cv2.LINE_AA)
    rng = np.random.default_rng(seed)
    return np.clip(a.astype(np.int16) + rng.normal(0, 14, a.shape), 0, 255).astype(np.uint8)


def words(t):
    return t.replace("\n", " ").split()


def main():
    models = ocr_combo.models_for("spa+eng")
    check(len(models) >= 2, f"modelos combinados: {[m[0] for m in models]}")
    check(export.ocr_engines()[0][0] == "combinado", "«Combinado» es el primer motor (predeterminado)")
    langs = export.ocr_languages()
    check(langs[0] == "spa+eng" and ocr_combo.default_lang() == "spa+eng", f"el español es el predeterminado ({langs[:3]})")
    for code in ("fra", "deu"):
        if code in ocr_combo.tesseract_models():
            check(code in langs and f"spa+{code}" in langs, f"idioma {code} instalado y disponible")
    if ocr_combo.rapid_available():
        check(any(m[1] == "rapid" for m in models), "PaddleOCR PP-OCRv5 forma parte de la combinación")
        rw = ocr_combo.recognize(text_page(LINES), 300, "spa+eng")
        check("PaddleOCR PP-OCRv5 latino" in rw["engines"], f"lecturas combinadas: {rw['engines']}")
    # tildes/diéresis: decide quien sabe escribirlas, más el diccionario (à francés, ä alemán, í español)
    aw = {"t": "x", "b": [10, 10, 60, 40], "c": 95, "ln": (1, 1, 1)}
    fr = [("Tesseract spa+eng", 1.5, [dict(aw, t="á")]), ("Tesseract spa", 1.0, [dict(aw, t="á")]),
          ("Tesseract fra", 1.0, [dict(aw, t="à")]), ("PaddleOCR PP-OCRv5 latino", 1.4, [dict(aw, t="à")])]
    check(ocr_combo.text(ocr_combo.combine(fr, (100, 60))) == "à", "francés: «à» (no la «á» del modelo de español)")

    # --- combinación: una lectura que falla no arrastra el resultado
    a = {"t": "Mancha", "b": [10, 10, 100, 40], "c": 95, "ln": (1, 1, 1)}
    hyps = [("Tesseract spa+eng", 1.5, [dict(a, t="Mancba", c=60)]), ("Tesseract spa", 1.0, [a]),
            ("Windows OCR es-MX", 1.3, [dict(a, b=[11, 9, 101, 41])])]
    r = ocr_combo.combine(hyps, (200, 100))
    check(ocr_combo.text(r) == "Mancha", f"votación: gana la lectura en que coinciden ({ocr_combo.text(r)!r})")
    r = ocr_combo.combine([("Tesseract spa+eng", 1.5, []), ("Windows OCR es-MX", 1.3, [a, dict(a, t="de", b=[110, 10, 140, 40])])],
                          (200, 100))
    check(ocr_combo.text(r) == "Mancha de", "si un motor no lee nada, el resultado sale de los demás")
    acc = [("Tesseract spa+eng", 1.5, [dict(a, t="rocin")]), ("Tesseract eng", 1.0, [dict(a, t="rocin")]),
           ("Tesseract spa", 1.0, [dict(a, t="rocín")]), ("Windows OCR es-MX", 1.3, [dict(a, t="rocín")])]
    check(ocr_combo.text(ocr_combo.combine(acc, (200, 100))) == "rocín",
          "las tildes las deciden los modelos que conocen el español")

    # --- edición: conserva posiciones (capa de texto) y párrafos
    res = ocr_combo.recognize(text_page(LINES), 300, "spa+eng")
    got = ocr_combo.text(res)
    hit = sum(1 for w in words(" ".join(LINES)) if w in words(got)) / len(words(" ".join(LINES)))
    check(hit > 0.8, f"página reconocida ({hit:.0%} de las palabras): {got[:60]!r}…")
    ed = ocr_combo.apply_edit(res, got.replace("Mancha", "MANCHA") + "\nlinea nueva")
    check("MANCHA" in ocr_combo.text(ed) and "linea nueva" in ocr_combo.text(ed) and ed["edited"],
          "editar el texto: se conservan los cambios")
    check(all(ln["b"] for ln in ed["lines"]), "cada línea editada conserva su lugar en la página")

    # --- palabras partidas con guion a final de línea: siempre completas
    for src, want in (("la Man-\ncha, de", "la Mancha,\nde"), ("CIEN-\nCIA.", "CIENCIA."),
                      ("franco-\nalemán", "franco-alemán"), ("dijo-\nY se fue", "dijo-\nY se fue"),
                      ("el hidal-\n\ngo seguía\n\nOtro", "el hidalgo\nseguía\n\nOtro"),
                      ("Pa¬\nlabra", "Palabra")):
        check(ocr_combo.dehyphenate(src) == want, f"guion de corte: {src!r} → {ocr_combo.dehyphenate(src)!r}")
    ln = lambda ws, y, par=False: {"b": [0, y, 900, y + 40], "par": par, "words": [  # noqa: E731
        {"t": t, "b": [i * 150, y, i * 150 + 140, y + 40]} for i, t in enumerate(ws)]}
    hy_res = {"size": [1000, 400], "lines": [ln(["En", "la", "Man-"], 10, True), ln(["cha,", "de", "cuyo"], 60, True)]}
    tmp = os.path.join(tempfile.mkdtemp(), "g.pdf")
    export.save_pdf(tmp, [(np.full((400, 1000, 3), 255, np.uint8), 300)])
    ocr_combo.add_text_layer(tmp, [hy_res])
    lay = export.pdf_page_texts(tmp)[0]
    check("Mancha," in lay and "Man-" not in lay and lay.count("cha") == 1,
          f"PDF: al copiar sale la palabra completa ({lay.split()})")
    check(ocr_combo.reading_text(hy_res) == "En la Mancha,\nde cuyo", "texto para .txt/.md: palabra completa (aunque "
          "la continuación esté en el párrafo siguiente)")
    md_p = os.path.join(tempfile.mkdtemp(), "u.md")
    export.write_markdown(md_p, ["un hidal-", "go de los de lan-\nza en astillero"])
    mdx = open(md_p, encoding="utf-8").read()
    check("un hidalgo" in mdx and "lanza en" in mdx and "go de" not in mdx, ".md: palabra partida entre páginas")

    # --- en la app: unión final con OCR → distintivo, botón, diálogo, edición y .md
    QSettings("ScanStudio", os.environ["SCANSTUDIO_SETTINGS"]).clear()
    app = QApplication(sys.argv)
    out = tempfile.mkdtemp(prefix="ocr_union_")
    w = mw.MainWindow()
    w.show()
    w.settings.setValue("guardar/pedir_datos", False)
    w.folder_edit.setText(out)
    wait(app, lambda: w.ocr_engine_cb.count() > 0, 60)
    w.ocr_chk.setChecked(True)
    check(w.ocr_engine_cb.currentData() == "combinado" and w.ocr_md_chk.isChecked(),
          "por defecto: OCR combinado y Markdown al unir")
    pages = w._new_pages([text_page(LINES, 1), text_page(LINES[::-1], 2)], 300, "color", dict(w.adjust.get()))
    check(not w.ocr_btn.isVisible(), "sin OCR todavía: no hay botón de texto")
    done = {}
    w._export_pdf(pages, after=lambda: done.setdefault("ok", True))
    wait(app, lambda: done.get("ok"))
    pdf = [f for f in os.listdir(out) if f.endswith(".pdf")]
    md = [f for f in os.listdir(out) if f.endswith(".md")]
    check(len(pdf) == 1 and len(md) == 1, f"unión final: PDF + Markdown ({pdf + md})")
    check(all(getattr(p, "ocr", None) for p in pages) and w.ocr_btn.isVisible()
          and "2/2" in w.ocr_btn.text(), f"cada página guarda su texto; botón «{w.ocr_btn.text()}»")
    text = open(os.path.join(out, md[0]), encoding="utf-8").read()
    marks = [text.count(f"<!-- INICIO DE PÁGINA {k} -->") + text.count(f"<!-- FIN DE PÁGINA {k} -->")
             for k in (1, 2)]
    check(marks == [2, 2] and text.index("PÁGINA 1 -->") < text.index("INICIO DE PÁGINA 2"),
          "el .md marca el inicio y el fin de cada página, en orden")
    check("Mancha" in text, "el .md contiene el texto reconocido")
    # el distintivo de la miniatura abre el texto de esa página
    it = w._item_for(pages[1])
    r = w.batch.visualItemRect(it)
    hit = None
    for x in range(r.left(), r.right(), 3):
        for y in range(r.top(), r.top() + 60, 3):
            from PySide6.QtCore import QPoint
            if w._ocr_badge_hit(QPoint(x, y)) is pages[1]:
                hit = (x, y)
                break
        if hit:
            break
    check(hit is not None and w._ocr_badge_hit(r.center()) is None,
          "clic en el distintivo «T» (y sólo ahí) abre el texto de la página")

    # diálogo: ver, editar y guardar → PDF y .md actualizados
    from scanstudio.gui.ocr_dialog import OcrDialog
    dlg = OcrDialog(w, w._pages(), 0)
    check("Mancha" in dlg.edit.toPlainText() and dlg.words, "el diálogo muestra el texto de la página 1")
    dlg.edit.setPlainText(dlg.edit.toPlainText().replace("Mancha", "Mancha CORREGIDO"))
    check(dlg._dirty, "edición pendiente detectada")
    dlg._save()
    t1 = export.pdf_page_texts(os.path.join(out, pdf[0]))
    check("CORREGIDO" in t1[0] and "CORREGIDO" not in t1[1], "«Guardar cambios» actualiza esa página del PDF")
    mdt = open(os.path.join(out, md[0]), encoding="utf-8").read()
    p1 = mdt[mdt.index("INICIO DE PÁGINA 1"):mdt.index("FIN DE PÁGINA 1")]
    check("CORREGIDO" in p1 and "CORREGIDO" not in mdt[mdt.index("INICIO DE PÁGINA 2"):] and
          mdt.count("INICIO DE PÁGINA") == 2, "…y también su sección en el .md (las demás páginas intactas)")
    check(pages[0].ocr.get("edited") and w._ocr_valid(pages[0]) is pages[0].ocr, "la página queda como revisada")
    c = dlg.edit.textCursor()
    c.setPosition(dlg.edit.toPlainText().index("CORREGIDO") - 3)
    dlg.edit.setTextCursor(c)
    check(dlg.canvas.current is not None, "al moverse por el texto se marca la palabra en la página")
    # sugerencias como el corrector de Word: otras lecturas del OCR + diccionario
    from scanstudio import spell
    box = [10, 10, 100, 40]
    hy = [("Tesseract spa+eng", 1.5, [{"t": "Mancba,", "b": box, "c": 96, "ln": (1, 1, 1)},
                                      {"t": "tiestas", "b": [120, 10, 220, 40], "c": 90, "ln": (1, 1, 1)},
                                      {"t": "hidalgo", "b": [240, 10, 330, 40], "c": 95, "ln": (1, 1, 1)}]),
          ("Windows OCR es-MX", 1.3, [{"t": "Mancha,", "b": box, "c": 85, "ln": (0, 0, 1)}]),
          ("Tesseract eng", 0.6, [{"t": "Manclia,", "b": box, "c": 50, "ln": (1, 1, 1)}])]
    syn = ocr_combo.combine(hy, (400, 60))
    w0 = syn["lines"][0]["words"][0]
    check(w0["t"] == "Mancha," and {x["t"] for x in w0.get("alt", [])} == {"Mancba,", "Manclia,"},
          f"casi empate: decide el diccionario; las otras lecturas quedan como sugerencias ({w0.get('alt')})")
    pages[1].ocr = syn
    pages[1].ocr_sig = w._ocr_sig(pages[1])
    dlg._go(1)
    info = dlg._suggestions_at(2)
    check(info and [t for t, _ in info["ocr"]][:1] == ["Mancba,"] and "Tesseract spa+eng" in info["ocr"][0][1],
          f"al seleccionar la palabra: otras lecturas con su modelo ({info and info['ocr']})")
    tip = dlg._tooltip_html(info)
    check("Otras lecturas del OCR" in tip and "Mancba," in tip, "al pasar el ratón: globo con las opciones")
    acts = [x.data() for x in dlg._menu_for(info).actions() if x.data()]
    check(acts[:2] == ["Mancba,", "Manclia,"], f"clic derecho: menú con las sugerencias ({acts})")
    c = dlg.edit.textCursor()
    c.setPosition(2)
    dlg.edit.setTextCursor(c)
    check(dlg.sugg_bar.isVisibleTo(dlg) and any(x.text() == "Mancba," for x in
                                                  dlg.sugg_bar.findChildren(type(dlg.save_btn))),
          "con el cursor en la palabra: barra de sugerencias")
    dlg._replace(info, "Mancba,")
    check(dlg.edit.toPlainText().startswith("Mancba,") and dlg.words[0][0].selectedText() == "Mancba,",
          "elegir una sugerencia la reemplaza (y sigue ligada a su lugar en la página)")
    info2 = dlg._suggestions_at(2)
    check(info2 and "Mancha," in [t for t, _ in info2["ocr"]] and not info2["known"],
          "la lectura elegida queda como opción; la nueva no está en el diccionario")
    check("Mancha," in spell.suggest("Mancba,") and "Diccionario" in
          [x.text() for x in dlg._menu_for(info2).actions() if x.isSeparator()],
          "propuestas del diccionario (sección «Diccionario» en el menú)")
    dlg._replace(info2, "Mancha,")
    n = dlg._auto_fix()
    check(n >= 1 and "fiestas" in dlg.edit.toPlainText(), f"«Corregir automáticamente»: tiestas → fiestas ({n})")
    dlg.edit.undo()
    check("tiestas" in dlg.edit.toPlainText(), "la corrección automática se deshace con Ctrl+Z")
    spell.add_user_word("tiestas")
    check(spell.known("tiestas") and dlg._suggestions_at(dlg.edit.toPlainText().index("tiestas") + 1) is None,
          "«Agregar al diccionario»: deja de marcarse")
    dlg._dirty = False
    dlg._go(0)
    dlg._go(1)
    check(dlg.i == 1 and "Mancha" in dlg.edit.toPlainText(), "navegar entre páginas")
    dlg.edit.setPlainText("la Man-\ncha, de")
    dlg.edit.selectAll()
    check(dlg.edit.createMimeDataFromSelection().text() == "la Mancha,\nde", "Ctrl+C en el texto: palabra completa")
    dlg.copy_btn.click()
    check(QApplication.clipboard().text() == "la Mancha,\nde", "«Copiar texto»: palabra completa")
    dlg._dirty = False
    dlg.close()
    # nueva unión: usa lo revisado (sin volver a reconocer) y lo lleva al .md
    calls = []
    orig = ocr_combo.recognize_many
    ocr_combo.recognize_many = lambda *a, **k: (calls.append(1), orig(*a, **k))[1]
    done.clear()
    w._export_pdf(pages, after=lambda: done.setdefault("ok", True))
    wait(app, lambda: done.get("ok"))
    ocr_combo.recognize_many = orig
    mds = sorted((f for f in os.listdir(out) if f.endswith(".md")), key=lambda f: os.path.getmtime(os.path.join(out, f)))
    text2 = open(os.path.join(out, mds[-1]), encoding="utf-8").read()
    check(not calls and "CORREGIDO" in text2, "la nueva unión usa el texto revisado (no se reconoce de nuevo)")
    for p in w._pages():
        p.saved_path = p.saved_path or "x"
    w.close()
    print("\nFALLOS:", FAILS)
    return FAILS


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
