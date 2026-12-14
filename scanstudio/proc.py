"""Ejecución de programas externos (TWAIN auxiliar, OCRmyPDF, Tesseract) con cancelación cooperativa,
tiempo límite y lectura de la salida línea a línea sin riesgo de bloqueo por tuberías llenas."""
from __future__ import annotations

import collections
import subprocess
import threading
import time

CANCEL = threading.Event()   # la interfaz lo activa con «Cancelar»; cada tarea lo limpia al empezar
SAVE_CANCEL = threading.Event()  # los guardados en segundo plano: el «Cancelar» de un escaneo no los toca
_TLS = threading.local()
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def use_cancel(ev):
    """El hilo actual (y los procesos que lance) atienden a `ev` en vez de a CANCEL."""
    _TLS.cancel = ev


def cancel_event():
    return getattr(_TLS, "cancel", CANCEL)


class Cancelled(Exception):
    user_facing = True

    def __init__(self, msg="Operación cancelada."):
        super().__init__(msg)


class TimedOut(Exception):
    user_facing = True


LOG_PATH = None


def log(text: str):
    """Registro de errores en %LOCALAPPDATA%\\ScanStudio\\registro.txt (para diagnosticar fallos)."""
    import datetime
    import os
    global LOG_PATH
    try:
        if LOG_PATH is None:
            d = os.environ.get("SCANSTUDIO_LOG_DIR") or \
                os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "ScanStudio")
            os.makedirs(d, exist_ok=True)
            LOG_PATH = os.path.join(d, "registro.txt")
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 2_000_000:
            os.replace(LOG_PATH, LOG_PATH + ".anterior")
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {text.rstrip()}\n")
    except Exception:  # noqa: BLE001
        pass


def check_cancel():
    if cancel_event().is_set():
        raise Cancelled()


_CHILDREN = {}  # procesos auxiliares en curso -> su cancelación ordenada (o None)


def stop_children(grace=20.0):
    """Al cerrar la app: pide a los procesos auxiliares (escaneos) que se detengan de forma ordenada y, si no
    terminan, los cierra. Un proceso de escaneo huérfano deja el escáner bloqueado hasta apagarlo."""
    CANCEL.set()
    SAVE_CANCEL.set()
    for p, soft in list(_CHILDREN.items()):
        if p.poll() is None and soft:
            try:
                soft()
            except Exception:  # noqa: BLE001
                pass
    t0 = time.time()
    while time.time() - t0 < grace and any(p.poll() is None for p in list(_CHILDREN)):
        time.sleep(0.2)
    for p in list(_CHILDREN):
        if p.poll() is None:
            try:
                p.kill()
            except OSError:
                pass


def run_lines(cmd, on_line=None, timeout=None, env=None, cwd=None, soft_cancel=None, grace=45.0):
    """Ejecuta `cmd` uniendo stderr a stdout (una sola tubería: nunca se llena una mientras se lee la otra).
    Llama a on_line(línea) por cada línea. Cancela/mata el proceso si se pide o si supera `timeout`.
    Con `soft_cancel` (función) primero se le PIDE que se detenga y se espera `grace` s antes de matarlo:
    matar un escaneo a mitad deja el escáner bloqueado hasta apagarlo.
    Devuelve (código, últimas_líneas)."""
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         text=True, encoding="utf-8", errors="replace", creationflags=_NOWIN, env=env, cwd=cwd)
    _CHILDREN[p] = soft_cancel
    tail = collections.deque(maxlen=40)
    state = {"why": None}
    ev = cancel_event()  # (el de quien lanzó el proceso: escaneo o guardado en segundo plano)

    def watchdog():
        t0 = time.time()
        while p.poll() is None:
            if ev.is_set():
                state["why"] = "cancel"
            elif timeout and time.time() - t0 > timeout:
                state["why"] = "timeout"
            if state["why"]:
                if soft_cancel:
                    try:
                        soft_cancel()
                    except Exception:  # noqa: BLE001
                        pass
                    t1 = time.time()
                    while p.poll() is None and time.time() - t1 < grace:
                        time.sleep(0.2)
                    if p.poll() is not None:
                        return
                try:
                    p.kill()
                except OSError:
                    pass
                return
            time.sleep(0.2)

    wd = threading.Thread(target=watchdog, daemon=True)
    wd.start()
    try:
        for line in p.stdout:
            line = line.rstrip("\r\n")
            tail.append(line)
            if on_line:
                on_line(line)
        p.wait()
    finally:
        if p.poll() is None:  # ante cualquier excepción, nunca dejar el proceso vivo
            try:
                p.kill()
            except OSError:
                pass
        wd.join(timeout=2)
        _CHILDREN.pop(p, None)
    if state["why"] == "cancel":
        raise Cancelled()
    if state["why"] == "timeout":
        raise TimedOut(f"El proceso externo no terminó en {int(timeout)} s y se canceló.")
    return p.returncode, list(tail)
