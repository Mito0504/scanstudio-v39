"""Registro de documentos ya procesados (importados Y guardados), para volver a cargar la misma carpeta
saltándose lo ya hecho.

Cada página de cada archivo se identifica por nombre + tamaño + fecha de modificación del archivo (no por la ruta):
así sigue reconociéndose aunque la carpeta se mueva o se renombre, y si el archivo cambia se vuelve a procesar.

Se guarda en %LOCALAPPDATA%\\ScanStudio:
  procesados.json  — lo que usa el programa
  procesados.csv   — el mismo registro, legible (Excel): fecha; archivo; página; guardado como
"""
from __future__ import annotations

import csv
import datetime as _dt
import json
import os
import threading

_LOCK = threading.Lock()


def data_dir() -> str:
    d = os.environ.get("SCANSTUDIO_PROCESSED_DIR") or os.path.join(
        os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "ScanStudio")
    os.makedirs(d, exist_ok=True)
    return d


def json_path() -> str:
    return os.path.join(data_dir(), "procesados.json")


def csv_path() -> str:
    return os.path.join(data_dir(), "procesados.csv")


def file_key(path: str):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return f"{os.path.basename(path).lower()}|{st.st_size}|{int(st.st_mtime)}"


class Registry:
    def __init__(self):
        self._data = None

    def _load(self):
        if self._data is None:
            try:
                with open(json_path(), encoding="utf-8") as fh:
                    self._data = json.load(fh)
            except (OSError, ValueError):
                self._data = {}
        return self._data

    def _save(self):
        tmp = json_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self._data, fh, ensure_ascii=False, indent=0)
        os.replace(tmp, json_path())

    def is_done(self, path: str, page: int = 0) -> bool:
        k = file_key(path)
        with _LOCK:
            e = self._load().get(k) if k else None
        return bool(e) and page in e.get("pages", [])

    def mark(self, path: str, page: int, total: int, saved=()):
        self.mark_many([(path, page, total, saved)])

    def mark_many(self, items):
        """items: [(ruta, página, total de páginas, [archivos guardados])]."""
        now = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        rows = []
        with _LOCK:
            d = self._load()
            for path, page, total, saved in items:
                k = file_key(path)
                if not k:
                    continue
                e = d.setdefault(k, {"pages": [], "total": total})
                if page not in e["pages"]:
                    e["pages"].append(page)
                    e["pages"].sort()
                e["total"], e["path"], e["when"] = total, path, now
                rows.append([now, path, page + 1, total, " | ".join(saved)])
            if not rows:
                return
            self._save()
            new = not os.path.exists(csv_path())
            with open(csv_path(), "a", encoding="utf-8-sig" if new else "utf-8", newline="") as fh:
                w = csv.writer(fh, delimiter=";")
                if new:
                    w.writerow(["fecha", "archivo original", "página", "de", "guardado como"])
                w.writerows(rows)

    def count(self) -> int:
        with _LOCK:
            return sum(len(e.get("pages", [])) for e in self._load().values())

    def forget(self):
        with _LOCK:
            self._data = {}
            self._save()


REGISTRY = Registry()
