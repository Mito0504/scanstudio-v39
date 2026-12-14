"""Pruebas de ScanStudio. Usan una configuración APARTE: nunca tocan la carpeta de salida ni las preferencias del
programa real del usuario."""
import os

os.environ.setdefault("SCANSTUDIO_SETTINGS", "ScanStudioV39_pruebas")
# las pruebas de la ventana no dependen del escáner real (que puede estar ocupado o desconectado)
os.environ.setdefault("SCANSTUDIO_SIMULATOR_ONLY", "1")
# ni el escaneo pendiente de reanudar del usuario
os.environ.setdefault("SCANSTUDIO_RESUME_DIR", os.path.join(__import__("tempfile").gettempdir(),
                                                            "scanstudio_pruebas_reanudar"))
# ni el registro de documentos ya procesados del usuario (uno nuevo y vacío en cada ejecución)
os.environ.setdefault("SCANSTUDIO_PROCESSED_DIR", __import__("tempfile").mkdtemp(prefix="scanstudio_procesados_"))
# ni el registro de caducidad de temporales
os.environ.setdefault("SCANSTUDIO_TEMPLEDGER_DIR", __import__("tempfile").mkdtemp(prefix="scanstudio_ledger_"))
# ni la carpeta de tomas del escaneo por partes
os.environ.setdefault("SCANSTUDIO_TILES_DIR", __import__("tempfile").mkdtemp(prefix="scanstudio_tomas_"))
