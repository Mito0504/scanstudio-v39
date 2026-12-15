"""Pruebas de ScanStudio. Usan una configuración APARTE: nunca tocan la carpeta de salida ni las preferencias del
programa real del usuario."""
import os

os.environ.setdefault("SCANSTUDIO_SETTINGS", "ScanStudioV39_pruebas")
# las pruebas de la ventana no dependen del escáner real (que puede estar ocupado o desconectado)
os.environ.setdefault("SCANSTUDIO_SIMULATOR_ONLY", "1")
# las pruebas empiezan en el espacio de trabajo (el menú principal tiene su propia prueba)
os.environ.setdefault("SCANSTUDIO_NO_HOME", "1")
# ni el escaneo pendiente de reanudar del usuario
os.environ.setdefault("SCANSTUDIO_RESUME_DIR", os.path.join(__import__("tempfile").gettempdir(),
                                                            "scanstudio_pruebas_reanudar"))
# ni el registro de documentos ya procesados del usuario (uno nuevo y vacío en cada ejecución)
os.environ.setdefault("SCANSTUDIO_PROCESSED_DIR", __import__("tempfile").mkdtemp(prefix="scanstudio_procesados_"))
# ni el registro de caducidad de temporales
os.environ.setdefault("SCANSTUDIO_TEMPLEDGER_DIR", __import__("tempfile").mkdtemp(prefix="scanstudio_ledger_"))
# ni la carpeta de tomas del escaneo por partes
os.environ.setdefault("SCANSTUDIO_TILES_DIR", __import__("tempfile").mkdtemp(prefix="scanstudio_tomas_"))
# ni el diccionario (palabras añadidas por el usuario) del corrector del OCR
os.environ.setdefault("SCANSTUDIO_DICT_DIR", __import__("tempfile").mkdtemp(prefix="scanstudio_dic_"))
# ni la serie (libro) sin terminar del usuario
os.environ.setdefault("SCANSTUDIO_SERIES_DIR", __import__("tempfile").mkdtemp(prefix="scanstudio_serie_"))
# ni el registro de diagnóstico (registro.txt)
os.environ.setdefault("SCANSTUDIO_LOG_DIR", __import__("tempfile").mkdtemp(prefix="scanstudio_registro_"))
# ni la biblioteca y galería del usuario (base de datos y carpeta de la galería)
os.environ.setdefault("SCANSTUDIO_CATALOG_DIR", __import__("tempfile").mkdtemp(prefix="scanstudio_catalogo_"))
os.environ.setdefault("SCANSTUDIO_GALLERY_DIR", __import__("tempfile").mkdtemp(prefix="scanstudio_galeria_"))


def _auto_accept_save_dialog():
    """La ventana «Guardar» (metadatos / sobrescribir o guardar como nuevo) es modal: en las pruebas se acepta
    sola con lo que trae por defecto. test_save_flow la sustituye para probarla de verdad."""
    try:
        from PySide6.QtWidgets import QDialog
        from scanstudio.gui import save_dialog
    except Exception:  # noqa: BLE001 - pruebas sin interfaz
        return
    save_dialog.SaveDialog.exec = lambda self: QDialog.Accepted
    # «Datos del libro» al empezar un libro: «Sin datos» (test_book_info la prueba de verdad)
    from scanstudio.gui import book_dialog
    book_dialog.BookInfoDialog.exec = lambda self: QDialog.Rejected
    # (y sin la portada aparte a 1200 ppp: test_book_cover la prueba de verdad)
    book_dialog.BookInfoDialog.cover = lambda self: False
    # «Imágenes encontradas en las páginas»: «Ahora no» (test_figures la prueba de verdad)
    from scanstudio.gui import figures_dialog
    figures_dialog.FiguresDialog.exec = lambda self: QDialog.Rejected


_auto_accept_save_dialog()
