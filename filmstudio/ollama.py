"""Client minimal pour Ollama (modèles d'IA locaux), sans dépendance externe."""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable

from .config import Reglages


class ErreurOllama(RuntimeError):
    pass


class Arrete(Exception):
    pass


def _url(base: str, chemin: str) -> str:
    return base.rstrip("/") + chemin


def lister_modeles(url: str, delai: float = 5) -> list[str]:
    """Noms des modèles installés dans Ollama."""
    try:
        with urllib.request.urlopen(_url(url, "/api/tags"), timeout=delai) as r:
            donnees = json.loads(r.read().decode("utf-8"))
    except urllib.error.URLError as e:
        raise ErreurOllama(f"Ollama ne répond pas à {url} ({e.reason}). Est-il lancé ?") from e
    except (OSError, ValueError) as e:
        raise ErreurOllama(f"Réponse inattendue d'Ollama : {e}") from e
    return sorted(m.get("name", "") for m in donnees.get("models", []) if m.get("name"))


# ---------------------------------------------------------------------------
# Choix automatique du modèle selon la carte graphique, et téléchargement si besoin
# ---------------------------------------------------------------------------
# (mémoire vidéo minimale en Mo, modèle) : du plus capable au plus léger. Pour un découpage (long JSON créatif
# en français), le meilleur modèle qui TIENT dans la carte : un modèle qui déborde en mémoire vive devient très lent.
CATALOGUE = [
    (19000, "qwen3.8:27b"),     # ~18 Go : excellent en français et en JSON long (cartes de 20 Go et plus)
    (11000, "gemma4:12b"),      # ~10 Go : très bon compromis (cartes de 12 à 16 Go)
    (6000, "gemma4:e4b"),       # ~5 Go : cartes de 8 Go
    (0, "gemma4:e2b"),          # sans carte graphique ou très petite carte
]


def vram_mo() -> int | None:
    """Mémoire de la carte graphique NVIDIA (Mo), ou None."""
    import shutil
    import subprocess
    if not shutil.which("nvidia-smi"):
        return None
    try:
        sortie = subprocess.run(["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                                capture_output=True, text=True, timeout=10,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        return int(float(sortie.strip().splitlines()[0]))
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


def modele_optimal(vram: int | None) -> str:
    for mini, nom in CATALOGUE:
        if (vram or 0) >= mini:
            return nom
    return CATALOGUE[-1][1]


def _demarrer_ollama(url: str) -> bool:
    """Lance « ollama serve » s'il est installé mais arrêté."""
    import shutil
    import subprocess
    exe = shutil.which("ollama")
    if not exe:
        for p in (r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe", r"%ProgramFiles%\Ollama\ollama.exe"):
            import os
            p = os.path.expandvars(p)
            if os.path.exists(p):
                exe = p
                break
    if not exe:
        return False
    subprocess.Popen([exe, "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    for _ in range(30):
        time.sleep(1)
        try:
            lister_modeles(url, 2)
            return True
        except ErreurOllama:
            continue
    return False


def telecharger(url: str, modele: str, progression: Callable[[str], None] | None = None,
                arret: threading.Event | None = None) -> None:
    """« ollama pull » par l'API, avec l'avancement en Go."""
    requete = urllib.request.Request(_url(url, "/api/pull"), data=json.dumps({"model": modele, "stream": True}).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
    try:
        reponse = urllib.request.urlopen(requete, timeout=3600)
    except urllib.error.URLError as e:
        raise ErreurOllama(f"Téléchargement de {modele} impossible : {e}") from e
    with reponse:
        for ligne in reponse:
            if arret is not None and arret.is_set():
                raise Arrete()
            try:
                d = json.loads(ligne.decode("utf-8"))
            except ValueError:
                continue
            if d.get("error"):
                raise ErreurOllama(f"Téléchargement de {modele} : {d['error']}")
            if progression and d.get("total"):
                fait, total = d.get("completed") or 0, d["total"]
                progression(f"Téléchargement du modèle {modele} : {fait / 1e9:.1f} / {total / 1e9:.1f} Go "
                            f"({100 * fait / total:.0f} %)")
            if d.get("status") == "success":
                return


# Modèles cloud essayés dans l'ordre si le premier est refusé (offre, quota, retrait du catalogue)
CLOUD_SECOURS = ["qwen3.5:cloud", "gpt-oss:120b-cloud"]


def est_cloud(modele: str) -> bool:
    return modele.endswith("cloud")


class ErreurCloud(ErreurOllama):
    """Modèle cloud indisponible : pas connecté à ollama.com, quota atteint, offre payante…"""


def ouvrir_connexion() -> bool:
    """Ouvre « ollama signin » dans une fenêtre, pour se connecter à son compte ollama.com."""
    import shutil
    import subprocess
    exe = shutil.which("ollama")
    if not exe:
        return False
    try:
        subprocess.Popen(["cmd", "/c", "start", "Connexion Ollama", "cmd", "/k", exe, "signin"]
                         if __import__("os").name == "nt" else [exe, "signin"])
        return True
    except OSError:
        return False


def preparer(reglages: Reglages, etat: Callable[[str], None] | None = None,
             arret: threading.Event | None = None, cloud: bool | None = None, modele_cloud: str = "") -> str:
    """Modèle à utiliser : celui des réglages, ou (choix automatique) le meilleur pour cette carte graphique,
    téléchargé s'il manque. Lance Ollama s'il est installé mais arrêté."""
    try:
        installes = lister_modeles(reglages.ollama_url)
    except ErreurOllama:
        if etat:
            etat("Démarrage d'Ollama…")
        if not _demarrer_ollama(reglages.ollama_url):
            raise ErreurOllama("Ollama n'est pas lancé, ou pas installé. Installez-le depuis ollama.com "
                               "(ou : winget install Ollama.Ollama), puis réessayez.") from None
        installes = lister_modeles(reglages.ollama_url)
    if not reglages.ollama_auto and reglages.ollama_modele:
        return reglages.ollama_modele
    if reglages.ollama_cloud if cloud is None else cloud:
        modele = modele_cloud or reglages.ollama_modele_cloud or "deepseek-v4-flash:cloud"
        if modele not in installes:          # pour un modèle cloud, « pull » n'enregistre qu'un nom (0 octet)
            try:
                telecharger(reglages.ollama_url, modele, None, arret)
            except ErreurOllama as e:
                raise ErreurCloud(str(e)) from e
        return modele
    modele = modele_optimal(vram_mo())
    base = {m.split(":latest")[0] for m in installes} | set(installes)
    if modele not in base:
        if etat:
            etat(f"Téléchargement du modèle {modele} (une seule fois)…")
        telecharger(reglages.ollama_url, modele, etat, arret)
    return modele


@dataclass
class Statistiques:
    caracteres: int = 0
    jetons: int = 0
    secondes: float = 0.0
    reflexion: bool = False   # le modèle est en train de « réfléchir » (balises <think>)

    @property
    def jetons_par_seconde(self) -> float:
        return self.jetons / self.secondes if self.secondes > 0 else 0.0


def retirer_reflexion(texte: str) -> str:
    texte = re.sub(r"<think>.*?</think>", "", texte, flags=re.S)
    if "<think>" in texte:  # balise non refermée
        texte = texte.split("<think>")[0]
    return texte.strip()


def generer(prompt: str, reglages: Reglages, progression: Callable[[str, Statistiques], None] | None = None,
            arret: threading.Event | None = None, format_json: bool = True) -> str:
    """Envoie le prompt au modèle choisi et renvoie sa réponse complète (en continu via `progression`)."""
    if not reglages.ollama_modele:
        raise ErreurOllama("Aucun modèle Ollama choisi (Réglages IA et voix).")
    contenu = prompt + ("\n\n/no_think" if reglages.ollama_sans_reflexion else "")
    corps = {
        "model": reglages.ollama_modele,
        "messages": [{"role": "user", "content": contenu}],
        "stream": True,
        "options": {"num_ctx": int(reglages.ollama_contexte), "temperature": float(reglages.ollama_temperature)},
    }
    if format_json and not est_cloud(reglages.ollama_modele):   # les modèles cloud n'acceptent pas « format »
        corps["format"] = "json"
    if reglages.ollama_sans_reflexion:
        corps["think"] = False
    if reglages.ollama_liberer_vram:
        corps["keep_alive"] = 0

    try:
        return _envoyer(corps, reglages.ollama_url, progression, arret)
    except ErreurOllama as e:
        m = str(e).lower()
        if est_cloud(reglages.ollama_modele) and any(k in m for k in ("unauthorized", "401", "signin", "sign in",
                                                                        "403", "forbidden", "subscription", "limit",
                                                                        "quota", "429", "not found")):
            raise ErreurCloud(str(e)) from e
        # Anciennes versions d'Ollama ou modèle sans mode « réflexion » : on retente sans ces options
        message = str(e).lower()
        if "think" in message and "think" in corps:
            corps.pop("think")
            return _envoyer(corps, reglages.ollama_url, progression, arret)
        if "format" in message and "format" in corps:
            corps.pop("format")
            return _envoyer(corps, reglages.ollama_url, progression, arret)
        raise


def _envoyer(corps: dict, url: str, progression, arret) -> str:
    requete = urllib.request.Request(_url(url, "/api/chat"), data=json.dumps(corps).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")
    stats = Statistiques()
    debut = time.time()
    morceaux: list[str] = []
    try:
        reponse = urllib.request.urlopen(requete, timeout=600)
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")
        try:
            detail = json.loads(detail).get("error", detail)
        except ValueError:
            pass
        raise ErreurOllama(f"Ollama a refusé la requête : {detail}") from e
    except urllib.error.URLError as e:
        raise ErreurOllama(f"Ollama ne répond pas à {url} ({e.reason}). Est-il lancé ?") from e
    with reponse:
        for ligne in reponse:
            if arret is not None and arret.is_set():
                raise Arrete()
            ligne = ligne.strip()
            if not ligne:
                continue
            try:
                d = json.loads(ligne.decode("utf-8"))
            except ValueError:
                continue
            if d.get("error"):
                raise ErreurOllama(str(d["error"]))
            message = d.get("message") or {}
            texte = message.get("content") or ""
            stats.reflexion = bool(message.get("thinking"))
            if texte:
                morceaux.append(texte)
                stats.caracteres += len(texte)
            stats.jetons += 1 if (texte or message.get("thinking")) else 0
            if d.get("done"):
                if d.get("eval_count"):
                    stats.jetons = int(d["eval_count"])
                if d.get("eval_duration"):
                    stats.secondes = d["eval_duration"] / 1e9
            else:
                stats.secondes = time.time() - debut
            if progression:
                progression("".join(morceaux), stats)
            if d.get("done"):
                break
    return retirer_reflexion("".join(morceaux))
