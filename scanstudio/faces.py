"""Rostros en la galería (como «Personas» en Fotos de iOS).

Detección con YuNet y reconocimiento con SFace (OpenCV Zoo, Apache-2.0): cada rostro se convierte en un vector
de 128 números; los rostros cuyo vector se parece (similitud coseno) son la misma persona. Los que aún no tienen
nombre se agrupan solos; al nombrar un grupo, los rostros nuevos que se le parezcan se sugieren para esa persona.
Todo se calcula en el equipo: ninguna imagen sale de él."""
from __future__ import annotations

import json
import os
import sys
import threading

import cv2
import numpy as np

DET_MODEL = "face_detection_yunet_2023mar.onnx"
REC_MODEL = "face_recognition_sface_2021dec_int8.onnx"
SAME_PERSON = 0.42   # similitud coseno a partir de la cual se sugiere la misma persona (SFace: 0.363 publicado)
CLUSTER = 0.45       # para agrupar rostros sin nombre (algo más estricto)
MIN_FACE = 24        # píxeles (lado) en la imagen analizada
_LOCK = threading.Lock()
_NETS = {}


def _model(name):
    here = os.path.dirname(os.path.abspath(__file__))
    for d in (os.path.join(here, "models"), os.path.join(getattr(sys, "_MEIPASS", ""), "scanstudio", "models")):
        p = os.path.join(d, name)
        if os.path.isfile(p):
            return p
    return None


def available():
    return bool(_model(DET_MODEL) and _model(REC_MODEL) and hasattr(cv2, "FaceRecognizerSF"))


def _nets():
    if not _NETS:
        _NETS["det"] = cv2.FaceDetectorYN.create(_model(DET_MODEL), "", (320, 320), 0.8, 0.3, 500)
        _NETS["rec"] = cv2.FaceRecognizerSF.create(_model(REC_MODEL), "")
    return _NETS["det"], _NETS["rec"]


def detect(img, side=1600):
    """Rostros de la imagen: [(caja normalizada (x0, y0, x1, y1), vector 128, confianza)]."""
    from .imgio import downscale, to_uint8
    a = to_uint8(img)
    if a.ndim == 2:
        a = cv2.cvtColor(a, cv2.COLOR_GRAY2BGR)
    elif a.shape[2] == 4:
        a = np.ascontiguousarray(a[..., :3])
    a, _ = downscale(a, side)
    if min(a.shape[:2]) < 400:  # imagen pequeña: se agranda (YuNet no ve rostros de < ~20 px)
        f = 400 / min(a.shape[:2])
        a = cv2.resize(a, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC)
    h, w = a.shape[:2]
    with _LOCK:
        det, rec = _nets()
        det.setInputSize((w, h))
        _, faces = det.detect(a)
        out = []
        for f in faces if faces is not None else []:
            if min(f[2], f[3]) < MIN_FACE:
                continue
            crop = rec.alignCrop(a, f)
            emb = rec.feature(crop).flatten().astype(np.float32)
            emb /= (np.linalg.norm(emb) + 1e-9)
            x, y, bw, bh = [float(v) for v in f[:4]]
            box = (max(0.0, x / w), max(0.0, y / h), min(1.0, (x + bw) / w), min(1.0, (y + bh) / h))
            out.append((box, emb, float(f[14])))
    return out


# ------------------------------------------------------------------ en el catálogo
def _emb(blob):
    return np.frombuffer(blob, np.float32)


def scan_image(iid):
    """Busca los rostros de una imagen del catálogo, los guarda y sugiere de quién es cada uno."""
    from . import catalog as C
    r = C.image(iid)
    if r is None:
        return 0
    img = C._read(C._best_readable(r["files"]) or r["production"], 2400)
    found = detect(img) if img is not None else []
    with C._LOCK:
        c = C.db()
        c.execute("DELETE FROM faces WHERE image=? AND person IS NULL", (iid,))
        named = c.execute("SELECT box FROM faces WHERE image=?", (iid,)).fetchall()
        for box, emb, score in found:
            if any(C._iou(box, json.loads(n["box"])) > 0.4 for n in named):
                continue  # (ya estaba, con nombre)
            c.execute("INSERT INTO faces(image, box, emb, score) VALUES(?, ?, ?, ?)",
                      (iid, json.dumps(box), emb.tobytes(), score))
        c.execute("UPDATE images SET faces_done=1 WHERE id=?", (iid,))
    suggest()
    return len(found)


def pending_images(limit=None):
    from . import catalog as C
    sql = "SELECT id FROM images WHERE faces_done=0 ORDER BY id" + (f" LIMIT {int(limit)}" if limit else "")
    return [r["id"] for r in C.db().execute(sql)]


def scan_pending(progress=None):
    ids = pending_images()
    n = 0
    for k, iid in enumerate(ids):
        if progress:
            progress(f"Buscando rostros: imagen {k + 1} de {len(ids)}…", k / max(1, len(ids)))
        try:
            n += scan_image(iid)
        except Exception:  # noqa: BLE001  (una imagen ilegible no detiene el resto)
            from . import catalog as C
            with C._LOCK:
                C.db().execute("UPDATE images SET faces_done=1 WHERE id=?", (iid,))
    return n


def _person_centroids():
    from . import catalog as C
    rows = C.db().execute("SELECT person, emb FROM faces WHERE person IS NOT NULL").fetchall()
    groups = {}
    for r in rows:
        groups.setdefault(r["person"], []).append(_emb(r["emb"]))
    out = {}
    for pid, embs in groups.items():
        m = np.mean(embs, axis=0)
        out[pid] = (m / (np.linalg.norm(m) + 1e-9), np.array(embs))
    return out


def suggest():
    """Rostros sin nombre: sugiere la persona conocida más parecida (si se parece lo bastante)."""
    from . import catalog as C
    cents = _person_centroids()
    rows = C.db().execute("SELECT id, emb, rejected FROM faces WHERE person IS NULL").fetchall()
    with C._LOCK:
        for r in rows:
            e = _emb(r["emb"])
            rej = set(json.loads(r["rejected"] or "[]"))
            best, sim = None, SAME_PERSON
            for pid, (m, embs) in cents.items():
                if pid in rej:
                    continue
                s = max(float(m @ e), float(np.max(embs @ e)))
                if s >= sim:
                    best, sim = pid, s
            C.db().execute("UPDATE faces SET suggested=? WHERE id=?", (best, r["id"]))


def unnamed_groups(min_size=1):
    """Rostros sin nombre agrupados (los parecidos juntos): [[face_id, …], …], los grupos grandes primero."""
    from . import catalog as C
    rows = C.db().execute("SELECT id, emb FROM faces WHERE person IS NULL AND suggested IS NULL").fetchall()
    if not rows:
        return []
    ids = [r["id"] for r in rows]
    E = np.stack([_emb(r["emb"]) for r in rows])
    S = E @ E.T
    parent = list(range(len(ids)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i in range(len(ids)):
        for j in np.nonzero(S[i, i + 1:] >= CLUSTER)[0]:
            a, b = find(i), find(i + 1 + int(j))
            if a != b:
                parent[b] = a
    groups = {}
    for i in range(len(ids)):
        groups.setdefault(find(i), []).append(ids[i])
    return sorted((g for g in groups.values() if len(g) >= min_size), key=len, reverse=True)


def name_faces(face_ids, name):
    """Asigna los rostros a una persona (la crea si hace falta) y vuelve a sugerir los demás."""
    from . import catalog as C
    pid = C.person_id(name)
    with C._LOCK:
        for f in face_ids:
            C.db().execute("UPDATE faces SET person=?, suggested=NULL WHERE id=?", (pid, f))
    for r in C.db().execute(f"SELECT DISTINCT image FROM faces WHERE id IN ({','.join('?' * len(face_ids))})",
                            list(face_ids)).fetchall():
        _sync_people(r["image"])
    suggest()
    return pid


def confirm_suggestions(pid):
    """Acepta todas las sugerencias de una persona."""
    from . import catalog as C
    ids = [r["id"] for r in C.db().execute("SELECT id FROM faces WHERE suggested=?", (pid,))]
    if ids:
        name = C.db().execute("SELECT name FROM persons WHERE id=?", (pid,)).fetchone()["name"]
        name_faces(ids, name)
    return len(ids)


def reject_suggestion(face_id):
    """«No es esta persona»: no se vuelve a sugerir para ella."""
    from . import catalog as C
    r = C.db().execute("SELECT suggested, rejected FROM faces WHERE id=?", (face_id,)).fetchone()
    if r is None or r["suggested"] is None:
        return
    rej = set(json.loads(r["rejected"] or "[]")) | {r["suggested"]}
    with C._LOCK:
        C.db().execute("UPDATE faces SET suggested=NULL, rejected=? WHERE id=?", (json.dumps(sorted(rej)), face_id))
    suggest()


def unname_face(face_id):
    from . import catalog as C
    r = C.db().execute("SELECT image, person FROM faces WHERE id=?", (face_id,)).fetchone()
    if r is None:
        return
    rej = [r["person"]] if r["person"] else []
    with C._LOCK:
        C.db().execute("UPDATE faces SET person=NULL, rejected=? WHERE id=?", (json.dumps(rej), face_id))
    _sync_people(r["image"])
    suggest()


def _sync_people(iid):
    """El campo «Personas en la imagen» incluye a las personas reconocidas (sin borrar lo escrito a mano)."""
    from . import catalog as C
    r = C.image(iid)
    if r is None:
        return
    names = [x["name"] for x in C.db().execute(
        "SELECT DISTINCT p.name FROM faces f JOIN persons p ON p.id=f.person WHERE f.image=? ORDER BY p.name",
        (iid,))]
    have = [x.strip() for x in r["meta"].get("people", "").split(",") if x.strip()]
    merged = have + [n for n in names if n.lower() not in {h.lower() for h in have}]
    if merged != have:
        m = dict(r["meta"], people=", ".join(merged))
        C.update_image(iid, meta=dict(m, lat=r.get("lat") or "", lon=r.get("lon") or ""))
    else:
        C.reindex_image(iid)


def faces_of_person(pid):
    from . import catalog as C
    return [dict(r) for r in C.db().execute("SELECT * FROM faces WHERE person=? ORDER BY image", (pid,))]


def suggestions_for(pid):
    from . import catalog as C
    return [dict(r) for r in C.db().execute("SELECT * FROM faces WHERE suggested=? ORDER BY image", (pid,))]


def face(face_id):
    from . import catalog as C
    r = C.db().execute("SELECT * FROM faces WHERE id=?", (face_id,)).fetchone()
    return dict(r) if r else None


def face_crop(face_id, side=128):
    """Miniatura cuadrada del rostro (para los círculos de «Personas»)."""
    from . import catalog as C
    f = face(face_id)
    if f is None:
        return None
    img = C._thumb_img(f["image"])
    r = C.image(f["image"])
    if r is not None:  # la miniatura es pequeña: se usa la producción si el rostro sale diminuto
        x0, y0, x1, y1 = json.loads(f["box"])
        if img is None or (x1 - x0) * img.shape[1] < 60:
            big = C._read(r["production"] or C._best_readable(r["files"]), 1600)
            img = big if big is not None else img
    if img is None:
        return None
    h, w = img.shape[:2]
    x0, y0, x1, y1 = json.loads(f["box"])
    cx, cy = (x0 + x1) / 2 * w, (y0 + y1) / 2 * h
    s = max((x1 - x0) * w, (y1 - y0) * h) * 0.8
    a, b = int(max(0, cx - s)), int(max(0, cy - s))
    c = img[b:int(min(h, cy + s)), a:int(min(w, cx + s))]
    if c.size == 0:
        return None
    return cv2.resize(c, (side, side), interpolation=cv2.INTER_AREA)
