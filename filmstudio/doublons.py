"""Contrôle automatique des images générées (fiches de référence et premières images des plans) : un même
personnage présent DEUX fois, défaut fréquent des modèles d'image (ChatGPT comme ComfyUI), surtout sur les
plans larges et quand plusieurs images de référence sont jointes.

Détection des visages : YuNet ; comparaison des visages : SFace (modèles OpenCV Zoo, ~39 Mo, téléchargés une fois).
Sans OpenCV ou sans modèles, le contrôle est simplement sauté (jamais bloquant)."""
import os
import threading
import urllib.request

from .config import dossier_config

DIR = str(dossier_config() / "modeles" / "visages")
MODELS = {
    "yunet.onnx": "models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
    "sface.onnx": "models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
}
HOSTS = ("https://media.githubusercontent.com/media/opencv/opencv_zoo/main/",
         "https://github.com/opencv/opencv_zoo/raw/main/")
SAME = 0.42           # similarité cosinus SFace au-delà de laquelle deux visages sont la même personne (seuil officiel 0,363)
DOUTE = 0.22         # visages un peu semblables : on demande à Claude de regarder l'image
MIN_FACE = 0.045      # visages plus petits que 4,5 % de la hauteur ignorés (foules lointaines)
_lock = threading.Lock()
_st = {"det": None, "rec": None, "failed": False}


def _download():
    os.makedirs(DIR, exist_ok=True)
    for name, path in MODELS.items():
        dest = os.path.join(DIR, name)
        if os.path.exists(dest) and os.path.getsize(dest) > 100000:
            continue
        for host in HOSTS:
            try:
                with urllib.request.urlopen(host + path, timeout=120) as r:
                    contenu = r.read()
                if len(contenu) > 100000:
                    with open(dest + ".tmp", "wb") as f:
                        f.write(contenu)
                    os.replace(dest + ".tmp", dest)
                    break
            except Exception:
                continue
        else:
            raise RuntimeError(f"téléchargement de {name} impossible")


def _load():
    with _lock:
        if _st["rec"] is not None or _st["failed"]:
            return _st["rec"] is not None
        try:
            try:
                import cv2  # noqa: F401
            except ImportError:      # mise à jour par simple dézippage : installé ici, une fois
                import subprocess
                import sys
                subprocess.run([sys.executable, "-m", "pip", "install", "-q", "opencv-python-headless>=4.9", "numpy"],
                               capture_output=True, timeout=900,
                               creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
                import cv2  # noqa: F401
            _download()
            _st["det"] = cv2.FaceDetectorYN.create(os.path.join(DIR, "yunet.onnx"), "", (320, 320), 0.8, 0.3, 5000)
            _st["rec"] = cv2.FaceRecognizerSF.create(os.path.join(DIR, "sface.onnx"), "")
        except Exception:
            _st["failed"] = True
        return _st["rec"] is not None


def available():
    return _load()


def _read(path):
    import cv2
    import numpy as np
    data = np.fromfile(path, dtype=np.uint8)          # chemins accentués sous Windows
    return cv2.imdecode(data, cv2.IMREAD_COLOR)


def faces(path):
    """Visages assez grands de l'image : liste de (boîte, empreinte)."""
    if not _load():
        return []
    img = _read(path)
    if img is None:
        return []
    h, w = img.shape[:2]
    scale = min(1.0, 1280 / max(h, w))
    if scale < 1:
        import cv2
        img = cv2.resize(img, (int(w * scale), int(h * scale)))
        h, w = img.shape[:2]
    det = _st["det"]
    det.setInputSize((w, h))
    _, found = det.detect(img)
    out = []
    for f in (found if found is not None else []):
        if f[3] < MIN_FACE * h:
            continue
        aligned = _st["rec"].alignCrop(img, f)
        out.append((f[:4].tolist(), _st["rec"].feature(aligned)))
    return out


def _sim(a, b):
    import cv2
    return float(_st["rec"].match(a, b, cv2.FaceRecognizerSF_FR_COSINE))


def doublon(chemin, references=(), attendus=None, juge=None):
    """Raison en clair si un même personnage apparaît deux fois, sinon None.
    references : fiches des personnages du plan (chacun ne doit apparaître qu'une fois).
    attendus : nombre de personnages prévus dans l'image.
    juge : fonction(chemin) -> raison ou None, qui REGARDE l'image (Claude). Appelée seulement dans les cas que
    la comparaison des visages ne tranche pas : un visage de profil ou baissé ressemble peu au même visage de
    face, alors que la coiffure et les vêtements identiques trahissent le doublon."""
    try:
        fs = faces(str(chemin))
        if len(fs) < 2:
            return None
        for ref in references or ():
            rf = faces(str(ref))
            if not rf:
                continue
            r = max(rf, key=lambda x: x[0][2] * x[0][3])[1]
            n = sum(1 for _, feat in fs if _sim(r, feat) >= SAME)
            if n >= 2:
                return f"un personnage apparaît {n} fois"
        trop = attendus is not None and len(fs) > max(1, attendus)
        proche = 0.0
        for i in range(len(fs)):
            for j in range(i + 1, len(fs)):
                sim = _sim(fs[i][1], fs[j][1])
                proche = max(proche, sim)
                if sim >= SAME and (attendus is None or trop):
                    return "deux visages identiques (même personnage en double)"
        if juge and (trop or proche >= DOUTE or attendus is None):
            return juge(chemin)
    except Exception:
        return None
    return None


CONSIGNE_EN = ("Each character appears only once in the image: no duplicate, no twin, no clone, no mirror "
               "reflection of the same character. ")
CONSIGNE_FR = ("IMPORTANT : chaque personnage n'apparaît qu'UNE seule fois dans l'image (pas de double, pas de "
               "jumeau, pas de reflet du même personnage).")
