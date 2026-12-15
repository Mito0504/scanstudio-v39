"""Biblioteca y Galería: códigos únicos, carpetas (también en el disco), importación con subcarpetas y detección de
repetidas, versiones (la principal = la de mejor calidad), búsqueda (texto, código, categoría de la persona),
medio, lugares, años, personas (agrupar, nombrar, sugerir) y la ventana al estilo de Fotos.
python -m tests.test_library"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tests  # noqa: E402,F401
import cv2  # noqa: E402
import numpy as np  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from scanstudio import catalog as C  # noqa: E402
from scanstudio import export  # noqa: E402
from scanstudio import faces as F  # noqa: E402
from tests.test_book_series import check  # noqa: E402
from tests.test_figures import photo  # noqa: E402
import tests.test_book_series as tbs  # noqa: E402


def main():
    app = QApplication(sys.argv)
    src = tempfile.mkdtemp(prefix="importar_")
    os.makedirs(os.path.join(src, "Viaje", "Lima"))
    os.makedirs(os.path.join(src, "Viaje", "JXL"))
    a, b = photo(500, 700, 1), photo(500, 700, 2)
    export.save_image(os.path.join(src, "Viaje", "Lima", "plaza.png"), a, 300, "png",
                      meta={"title": "Plaza", "people": "Ana, Luis", "date": "1950", "place": "Perú, Lima"})
    cv2.imwrite(os.path.join(src, "Viaje", "catedral.jpg"), b)
    cv2.imwrite(os.path.join(src, "Viaje", "copia_plaza.jpg"), cv2.resize(a, (350, 250)))
    export.save_image(os.path.join(src, "Viaje", "JXL", "foto_master.jxl"), photo(500, 700, 3), 300, "jxl")
    cv2.imwrite(os.path.join(src, "Viaje", "foto_produccion.png"), cv2.resize(photo(500, 700, 3), (350, 250)))
    with open(os.path.join(src, "Viaje", "notas.txt"), "w") as fh:
        fh.write("x")

    res = C.import_files([os.path.join(src, "Viaje")], categories=["Ciudades"], meta={"medium": "Fotografía"})
    check(len(res["added"]) == 4 and not res["errors"], f"importadas 4 imágenes (master + producción juntos): "
                                                        f"{len(res['added'])}")
    names = sorted(os.path.relpath(os.path.join(d, f), C.root()) for d, _, fs in os.walk(C.root()) for f in fs)
    check(os.path.join("Viaje", "Lima", "plaza.png") in names, "las subcarpetas se conservan, también en el disco")
    check(os.path.isfile(os.path.join(src, "Viaje", "catedral.jpg")), "los originales no se tocan (se copian)")
    check(len(res["same"]) >= 1, "la copia reducida se reconoce como otra versión y se enlaza")
    plaza = C.search_images("luis")
    check(len(plaza) == 1 and plaza[0]["meta"].get("place") == "Perú, Lima", "se leen los datos que trae el archivo")
    grp = C.group_of(plaza[0]["id"])
    check(len(grp) == 2 and grp[0]["width"] == 700, "la principal del grupo es la de mejor calidad")
    again = C.import_files([os.path.join(src, "Viaje")])
    check(not again["added"] and again["skipped"] == 4, "importar otra vez: no se duplica nada")
    code = plaza[0]["code"]
    check(code.startswith("IMG-") and [r["id"] for r in C.search_images(code.lower())] == [plaza[0]["id"]],
          f"búsqueda por el código único ({code})")
    check(len(C.search_images(medium="Fotografía")) == 3, "filtro por medio (sólo las principales)")
    check("1950" in C.years() and C.places().get("Perú, Lima") == 1, "años y lugares")

    fid = plaza[0]["folder"]
    C.rename_folder(fid, "Lima centro")
    r = C.image(plaza[0]["id"])
    check(all(os.path.isfile(f) for f in r["files"]) and "Lima centro" in r["files"][0],
          "renombrar una carpeta la renombra en el disco y sigue encontrando sus archivos")
    C.update_image(r["id"], meta=dict(r["meta"], engraver="J. Grabador", medium="Grabado", lat="9.93",
                                      lon="-84.08"))
    r = C.image(r["id"])
    from PIL import Image
    xmp = Image.open(r["files"][0]).info.get("XML:com.adobe.xmp") or ""
    check(r["lat"] == 9.93 and "J. Grabador" in xmp and "Grabado" in xmp and code in xmp,
          "los datos (grabador, medio, coordenadas, código) quedan también dentro del archivo")

    # personas: rostros con vectores simulados (sin fotos reales con rostros)
    rng = np.random.default_rng(0)
    A, B = rng.normal(size=128), rng.normal(size=128)

    def v(base):
        e = base + rng.normal(scale=0.5, size=128)
        return (e / np.linalg.norm(e)).astype(np.float32)
    ids = []
    for k, bases in enumerate([[A], [A, B], [B], [A], [B]]):
        p = os.path.join(C.root(), f"p{k}.png")
        cv2.imwrite(p, photo(300, 400, 20 + k))
        iid = C.add_image([p], {"title": f"foto {k}"}, link_matches=False)
        ids.append(iid)
        real = F.detect
        F.detect = lambda img, bases=bases: [((0.1 * j, 0.1, 0.1 * j + 0.08, 0.2), v(x), 0.9)
                                             for j, x in enumerate(bases)]
        F.scan_image(iid)
        F.detect = real
    g = F.unnamed_groups()
    check([len(x) for x in g] == [3, 3], f"rostros parecidos agrupados ({[len(x) for x in g]})")
    pa = F.name_faces(g[0][:1], "Ricardo Jiménez")
    check(len(F.suggestions_for(pa)) == 2, "al nombrar un rostro se sugieren los demás de la misma persona")
    F.confirm_suggestions(pa)
    C.set_person_categories(pa, ["Presidentes"])
    check(len(C.search_images(person=pa)) == 3 and len(C.search_images("presidentes")) == 3
          and len(C.search_images(category="Presidentes")) == 3,
          "galería por persona y por la categoría de la persona")
    check("Ricardo Jiménez" in C.image(ids[0])["meta"].get("people", ""), "«Personas en la imagen» se completa sola")

    # libro: sus imágenes y la propagación de datos
    pdf = os.path.join(src, "libro.pdf")
    export.save_pdf(pdf, [export.page_bytes(a, 300, 85)], 85)
    p2 = os.path.join(C.root(), "fig.png")
    cv2.imwrite(p2, b[:250])
    C.add_image([p2], {"title": "Viejo, pág. 3, imagen 1", "source": "«Viejo», pág. 3", "book_title": "Viejo",
                       "book_page": "3"})
    bid = C.add_book(pdf, {"title": "Viejo", "author": "Ana"}, "10 × 15 cm", 1, cover=a)
    check(C.book(bid)["images"] == 1 and C.book(bid)["code"] == "LIB-0001", "el libro y su imagen, unidos")
    C.update_book(bid, {"title": "Nuevo", "author": "Ana Pérez"})
    check(C.book_images(bid)[0]["meta"]["source"].startswith("«Nuevo» — Ana Pérez"),
          "datos del libro corregidos → actualizados en sus imágenes")

    # propiedad, estado, URL y línea de custodia
    iid = ids[0]
    C.update_image(iid, meta=dict(C.image(iid)["meta"], url="https://ejemplo.org/foto.jpg"))
    C.add_custody("img", iid, "Ingreso / adquisición", "1998-05-01", "Familia Pérez", "Museo Nacional",
                  "Bodega 3, estante B", "museo@ejemplo.org")
    C.add_custody("img", iid, "Préstamo (sale)", "2024-02-10", "Museo Nacional", "Biblioteca Municipal")
    m = C.image(iid)["meta"]
    check(m.get("status") == "En préstamo" and m.get("owner") == "Museo Nacional"
          and m.get("holder_location") == "Biblioteca Municipal" and m.get("contact") == "museo@ejemplo.org",
          f"la custodia deja al día estado, propietario, ubicación y contacto ({m.get('status')}, {m.get('owner')})")
    check([c["event"] for c in C.custody_of("img", iid)] == ["Ingreso / adquisición", "Préstamo (sale)"],
          "línea de custodia en orden")
    check(len(C.search_images(status="En préstamo")) == 1 and len(C.search_images("biblioteca municipal")) == 1,
          "filtro por estado y búsqueda por quién lo tiene")
    from PIL import Image
    xmp = Image.open(C.image(iid)["files"][0]).info.get("XML:com.adobe.xmp") or ""
    check("ejemplo.org" in xmp and "Préstamo" in xmp, "URL y custodia también dentro del archivo")

    # la ventana
    from scanstudio.gui.library_window import LibraryWindow
    w = LibraryWindow(None, "gallery")
    w.show()
    app.processEvents()
    check(w.grid_page.grid.count() == len(C.search_images()), "Fotos: la cuadrícula muestra todas las principales")
    w.open_person(pa)
    check(w.grid_page.grid.count() == 3 and w.back_btn.isVisible(), "página de la persona, con «‹ atrás»")
    w.navigate({"kind": "albums", "title": "Medios", "what": "mediums"})
    check(w.albums_page.list.count() >= 2, "Medios como álbumes")
    w.navigate({"kind": "people", "title": "Personas"})
    check(w.people_page.people.count() == 1, "Personas en círculos")
    w.open_book(bid)
    check(w.book_page.b_img.isEnabled(), "el libro: «Ver imágenes»")
    w.open_image(ids[1], ids)
    w.detail_page.next()
    check(w.detail_page.counter.text() == "3 de 5", "vista de detalle: pasar a la siguiente")
    w.search.setText("ricardo")
    w._do_search()
    check(w.grid_page.grid.count() == 3 and w.grid_page.chips.count() >= 1, "buscar un nombre: fotos y la persona")
    w.open_image(iid, ids)
    me = w.detail_page.meta
    check(me.edits["status"].currentText() == "En préstamo" and "Préstamo" in me.custody.list.item(0).text(),
          "panel ⓘ: estado y línea de custodia (lo más reciente arriba)")
    w.navigate({"kind": "albums", "title": "Estado y custodia", "what": "statuses"})
    check(w.albums_page.list.count() == 1, "«Estado y custodia» como álbumes")
    w.close()

    # exportar todo en 7z
    import py7zr
    out7 = os.path.join(tempfile.mkdtemp(prefix="exp7z_"), "todo.7z")
    res = C.export_7z(out7)
    with py7zr.SevenZipFile(out7) as z:
        names = z.getnames()
        z.extractall(os.path.dirname(out7))
    import json
    with open(os.path.join(os.path.dirname(out7), "catalogo.json"), encoding="utf-8") as fh:
        cat = json.load(fh)
    check(res["images"] == len(C.search_images(only_primary=False, limit=100000)) and res["books"] == 1
          and any(n.startswith("Galería/Viaje/") for n in names) and any(n.startswith("Libros/") for n in names)
          and {"catalogo.csv", "catalogo.db", "LEEME.txt"} <= set(names),
          f"7z: imágenes en sus carpetas, libros y catálogo ({res['files']} archivos)")
    ent = [x for x in cat["imagenes"] if x["codigo"] == C.image(iid)["code"]][0]
    check(len(ent["custodia"]) == 2 and ent["datos"].get("url"), "el catálogo del 7z lleva los datos y la custodia")
    C.close()
    print("\nFALLOS:", tbs.FAILS)
    return tbs.FAILS


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
