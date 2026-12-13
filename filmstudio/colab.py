"""Rendu sur Google Colab : ComfyUI tourne sur une carte graphique de Google, Film Studio reste sur votre PC.

Ce que fait Film Studio, tout seul, quand un rendu en a besoin :
  1. Vérifie WSL (Ubuntu), le Google Colab CLI officiel et la connexion à votre compte Google
     (installe uv, le CLI et une clé SSH s'il le faut).
  2. Réserve une machine Colab en essayant les cartes dans l'ordre choisi (A100 d'abord, puis L4…).
  3. Y installe ComfyUI et télécharge les modèles de vos workflows (serveurs de Google : quelques minutes).
  4. Démarre ComfyUI sur la machine et ouvre un tunnel SSH : le ComfyUI distant répond sur
     http://127.0.0.1:<port> de votre PC, et tout le reste de Film Studio fonctionne comme en local.
  5. Libère la machine après quelques minutes sans rendu et en quittant Film Studio (les unités de calcul
     ne sont consommées que pendant que la machine est réservée).

Le CLI officiel ne fonctionne que sous Linux : sous Windows, tout passe par WSL. Les commandes sont
envoyées à « bash -s » par l'entrée standard (jamais sur la ligne de commande : pas de problème de guillemets).
"""
from __future__ import annotations

import atexit
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

from .comfy_local import Arrete, ErreurComfyLocal, repond
from .config import Reglages, dossier_config

SESSION = "filmstudio"          # nom de la session Colab (retrouvée après un plantage)
PORT_DISTANT = 8188             # port de ComfyUI sur la machine Colab
GPUS = ("A100", "H100", "L4", "G4", "T4")
ORDRES = {
    "auto": ["A100", "L4"],
    "auto_t4": ["A100", "L4", "T4"],
    "A100": ["A100"],
    "H100": ["H100"],
    "L4": ["L4"],
    "T4": ["T4"],
}
LIBELLES_ORDRE = {
    "auto": "A100 si disponible, sinon L4 (conseillé)",
    "auto_t4": "A100, sinon L4, sinon T4",
    "A100": "A100 uniquement",
    "H100": "H100 uniquement",
    "L4": "L4 uniquement",
    "T4": "T4 uniquement (images seulement : trop juste pour LTX-2.5)",
}
EXTENSIONS_MODELES = (".safetensors", ".ckpt", ".pt", ".pth", ".gguf", ".bin", ".sft")
_SANS_FENETRE = {"creationflags": 0x08000000} if sys.platform == "win32" else {}
_PATH = 'export PATH="$HOME/.local/bin:$HOME/google-cloud-sdk/bin:$PATH"\n'
_FICHIER_AUTH = "$HOME/.config/colab-auto/auth"   # partagé avec Tester_Colab_GPU.bat


class ErreurColab(ErreurComfyLocal):
    pass


# ---------------------------------------------------------------------------
# Exécuter un script bash (dans WSL sous Windows)
# ---------------------------------------------------------------------------
def _argv(distro: str) -> list[str]:
    if sys.platform == "win32":
        return ["wsl", "-d", distro, "--", "bash", "-s"] if distro else ["wsl", "--", "bash", "-s"]
    return ["bash", "-s"]


def _bash(script: str, distro: str, delai: float | None = 120,
          ligne: Callable[[str], None] | None = None, arret: threading.Event | None = None) -> tuple[int, str]:
    """Lance `script` avec bash ; renvoie (code, sortie). `ligne` reçoit chaque ligne au fil de l'eau."""
    proc = subprocess.Popen(_argv(distro), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, **_SANS_FENETRE)
    proc.stdin.write((_PATH + script.replace("\r\n", "\n") + "\n").encode("utf-8"))
    proc.stdin.close()
    lignes: list[str] = []

    def lire():
        for brut in iter(proc.stdout.readline, b""):
            texte = brut.decode("utf-8", "replace").rstrip("\r\n")
            lignes.append(texte)
            if ligne:
                ligne(texte)
    lecteur = threading.Thread(target=lire, daemon=True)
    lecteur.start()
    debut = time.monotonic()
    while proc.poll() is None:
        if arret is not None and arret.is_set():
            proc.kill()
            raise Arrete()
        if delai is not None and time.monotonic() - debut > delai:
            proc.kill()
            lecteur.join(2)
            return 124, "\n".join(lignes)
        time.sleep(0.2)
    lecteur.join(5)
    return proc.returncode, "\n".join(lignes)


def _derniere(sortie: str, n: int = 4) -> str:
    utiles = [l.strip() for l in sortie.splitlines() if l.strip()]
    return "\n".join(utiles[-n:])


def _q(texte: str) -> str:
    """Valeur entre apostrophes pour bash."""
    return "'" + str(texte).replace("'", "'\"'\"'") + "'"


# ---------------------------------------------------------------------------
# Modèles à installer sur la machine Colab (ceux des workflows choisis)
# ---------------------------------------------------------------------------
def _fichier_catalogue() -> Path:
    return dossier_config() / "colab_catalogue.json"


def catalogue_modeles(actualiser: bool = False) -> dict[str, dict]:
    """Nom de fichier → {url, dossier} pour tous les modèles connus (LTX-2.5 et workflows officiels)."""
    from . import comfy_local
    chemin = _fichier_catalogue()
    if not actualiser:
        try:
            return json.loads(chemin.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    cat = {m.nom: {"url": m.url, "dossier": m.sous_dossier} for m in comfy_local.MODELES_LTX}
    for spec in comfy_local.MODELES_OFFICIELS.values():
        try:
            for m in comfy_local.modeles_du_template(comfy_local.telecharger_template(spec.template)):
                cat.setdefault(m.nom, {"url": m.url, "dossier": m.sous_dossier})
        except comfy_local.ErreurComfyLocal:
            continue
    try:
        chemin.parent.mkdir(parents=True, exist_ok=True)
        chemin.write_text(json.dumps(cat, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass
    return cat


def workflows_utiles(r: Reglages) -> list[str]:
    from . import comfy
    noms = []
    if r.comfy_workflow_video:
        noms.append(r.comfy_workflow_video)
    if r.moteur_images == "comfyui":
        if r.comfy_workflow_image:
            noms.append(r.comfy_workflow_image)
        if r.klein_fiches and "FLUX.2_Klein_4B" in comfy.lister_workflows("image"):
            noms.append("FLUX.2_Klein_4B")
    return list(dict.fromkeys(noms))


def fichiers_des_workflows(noms: list[str]) -> set[str]:
    from . import comfy
    fichiers = set()
    for nom in noms:
        try:
            graphe = comfy.charger_workflow(nom).graphe
        except Exception:
            continue
        for n in graphe.values():
            for v in (n.get("inputs") or {}).values():
                if isinstance(v, str) and v.lower().endswith(EXTENSIONS_MODELES):
                    fichiers.add(v)
    return fichiers


def modeles_necessaires(r: Reglages) -> tuple[list[dict], list[str]]:
    """(modèles à télécharger sur Colab, fichiers dont l'adresse est inconnue)."""
    fichiers = fichiers_des_workflows(workflows_utiles(r))
    cat = catalogue_modeles()
    if any(Path(f.replace("\\", "/")).name not in cat for f in fichiers):
        cat = catalogue_modeles(actualiser=True)
    modeles, inconnus = [], []
    for f in sorted(fichiers):
        nom = Path(f.replace("\\", "/")).name
        info = cat.get(nom)
        if info:
            # le workflow peut désigner un sous-dossier (« flux2/x.safetensors ») : même chemin sur Colab
            modeles.append({"nom": f.replace("\\", "/"), "url": info["url"], "dossier": info["dossier"]})
        else:
            inconnus.append(f)
    return modeles, inconnus


# ---------------------------------------------------------------------------
# Code lancé sur la machine Colab (colab exec) : ComfyUI, modèles, démarrage
# ---------------------------------------------------------------------------
_CODE_PREPARATION = r'''
import json, os, subprocess, sys, time, urllib.request
P = json.loads(__PARAMS__)
def dire(t): print("FS: " + t, flush=True)
RACINE = "/content/ComfyUI"
def repond():
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/system_stats" % P["port"], timeout=3) as r:
            return r.status == 200
    except Exception:
        return False
if not repond():
    if not os.path.isfile(RACINE + "/main.py"):
        dire("Installation de ComfyUI sur la machine Colab...")
        subprocess.run(["git", "clone", "--depth", "1", "https://github.com/comfyanonymous/ComfyUI", RACINE], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    if not os.path.exists(RACINE + "/.fs_deps"):
        dire("Installation des dependances de ComfyUI (1 a 3 minutes)...")
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", RACINE + "/requirements.txt"], check=True)
        open(RACINE + "/.fs_deps", "w").close()
a_faire = [m for m in P["modeles"] if not os.path.isfile(os.path.join(RACINE, "models", m["dossier"], m["nom"]))]
for n, m in enumerate(a_faire, 1):
    dest = os.path.join(RACINE, "models", m["dossier"], m["nom"])
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    cmd = ["curl", "-L", "--fail", "--retry", "5", "--retry-delay", "5", "-sS", "-C", "-", "-o", dest + ".part", m["url"]]
    if P["jeton"] and "huggingface.co" in m["url"]:
        cmd[1:1] = ["-H", "Authorization: Bearer " + P["jeton"]]   # curl ne le renvoie pas aux autres sites
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    while proc.poll() is None:
        try:
            taille = os.path.getsize(dest + ".part") / 2**30
        except OSError:
            taille = 0
        dire("Modele %d/%d : %s : %.1f Go" % (n, len(a_faire), m["nom"], taille))
        time.sleep(10)
    if proc.returncode != 0:
        erreur = proc.stdout.read().decode("utf-8", "replace").strip()[-300:]
        if "401" in erreur or "403" in erreur:
            print("FS_ACCES " + m["url"], flush=True)
        print("FS_ECHEC Telechargement impossible : %s (%s)" % (m["nom"], erreur), flush=True)
        sys.exit(1)
    os.replace(dest + ".part", dest)
    dire("Modele %d/%d pret : %s" % (n, len(a_faire), m["nom"]))
if not repond():
    dire("Demarrage de ComfyUI sur la carte graphique...")
    journal = open("/content/comfyui.log", "w")
    subprocess.Popen([sys.executable, "main.py", "--listen", "127.0.0.1", "--port", str(P["port"])] + P["options"],
                     cwd=RACINE, stdout=journal, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                     start_new_session=True)
    debut = time.time()
    while not repond():
        if time.time() - debut > 300:
            fin = open("/content/comfyui.log", encoding="utf-8", errors="replace").read().strip().splitlines()[-10:]
            print("FS_ECHEC ComfyUI n'a pas demarre sur Colab :\n" + "\n".join(fin), flush=True)
            sys.exit(1)
        time.sleep(2)
    dire("ComfyUI pret en %d s." % (time.time() - debut))
try:
    gpu = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
                         capture_output=True, text=True).stdout.strip()
except OSError:
    gpu = "carte inconnue"
print("FS_OK " + gpu, flush=True)
'''

_CODE_ARRET_COMFY = r'''
import subprocess
subprocess.run(["pkill", "-f", "main.py --listen 127.0.0.1"])
print("FS_OK", flush=True)
'''


# ---------------------------------------------------------------------------
# Le gestionnaire de la machine Colab
# ---------------------------------------------------------------------------
class Distant:
    def __init__(self):
        self._verrou = threading.RLock()
        self.tunnel: subprocess.Popen | None = None
        self.gpu: str = ""              # carte obtenue (« A100 », « L4 »…)
        self.description: str = ""      # « NVIDIA A100-SXM4-40GB, 40960 MiB »
        self.reservee = False           # session Colab réservée par Film Studio
        self.auth = ""
        self.distro = "Ubuntu"
        self.port = 8190
        self.inactivite = 10 * 60
        self.dernier_usage = 0.0
        self._veilleur: threading.Thread | None = None
        self._outils_ok = False

    # -- commandes ----------------------------------------------------------------
    def _colab(self, arguments: str) -> str:
        return f"colab --auth {self.auth} {arguments}" if self.auth else f"colab {arguments}"

    def _sh(self, script: str, delai: float | None = 120, ligne=None, arret=None) -> tuple[int, str]:
        return _bash(script, self.distro, delai, ligne, arret)

    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def _appliquer(self, r: Reglages) -> None:
        self.distro = r.colab_wsl or "Ubuntu"
        self.port = int(r.colab_port or 8190)
        self.inactivite = max(2, int(r.colab_inactivite_minutes or 10)) * 60

    # -- 1. outils et connexion ------------------------------------------------------
    def verifier_wsl(self) -> None:
        if sys.platform != "win32":
            return
        try:
            code, sortie = self._sh("true", delai=90)
        except FileNotFoundError:
            code, sortie = 1, "wsl introuvable"
        if code != 0:
            raise ErreurColab(f"WSL et Ubuntu (« {self.distro} ») sont nécessaires pour le rendu sur Colab : le CLI "
                              "officiel de Google ne fonctionne que sous Linux. Lancez « installer_colab.bat » "
                              "(dans le dossier de Film Studio) : il installe tout, puis relancez le rendu.\n"
                              + _derniere(sortie, 2))

    def preparer_outils(self, etat: Callable[[str], None] | None = None) -> None:
        """uv, Google Colab CLI et clé SSH (ed25519) dans Linux/WSL."""
        if self._outils_ok:
            return
        self.verifier_wsl()
        if etat:
            etat("Colab : vérification des outils (uv, Colab CLI, clé SSH)…")
        script = r'''
command -v curl >/dev/null || { echo "FS_MANQUE curl"; exit 3; }
command -v ssh >/dev/null || { echo "FS_MANQUE ssh"; exit 3; }
command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh >/dev/null 2>&1
export PATH="$HOME/.local/bin:$PATH"
command -v colab >/dev/null || uv tool install google-colab-cli || exit 4
mkdir -p "$HOME/.ssh" && chmod 700 "$HOME/.ssh"
[ -f "$HOME/.ssh/id_ed25519" ] || ssh-keygen -t ed25519 -N "" -q -f "$HOME/.ssh/id_ed25519" || exit 5
echo FS_OK
'''
        code, sortie = self._sh(script, delai=600)
        if "FS_OK" not in sortie:
            manque = re.search(r"FS_MANQUE (\w+)", sortie)
            if manque:
                raise ErreurColab(f"« {manque.group(1)} » manque dans Ubuntu (WSL). Ouvrez Ubuntu et tapez : "
                                  f"sudo apt update && sudo apt install -y curl openssh-client")
            raise ErreurColab("Installation du Google Colab CLI impossible :\n" + _derniere(sortie))
        self._outils_ok = True

    def trouver_connexion(self) -> bool:
        """Essaie la méthode mémorisée, puis ADC (gcloud), puis OAuth : sans rien demander."""
        code, sortie = self._sh(f'cat "{_FICHIER_AUTH}" 2>/dev/null', delai=30)
        memorisee = sortie.strip() if code == 0 and sortie.strip() in ("adc", "oauth2") else ""
        for auth in dict.fromkeys([memorisee, "adc", "oauth2"]):
            if not auth:
                continue
            code, sortie = self._sh(f"colab --auth {auth} usage </dev/null", delai=60)
            if code == 0 and "balance" in sortie.lower():
                self.auth = auth
                self._sh(f'mkdir -p "$(dirname {_FICHIER_AUTH})" && echo {auth} > "{_FICHIER_AUTH}"', delai=30)
                return True
        return False

    def solde(self) -> str:
        code, sortie = self._sh(self._colab("usage") + " </dev/null", delai=60)
        m = re.search(r"Current balance:\s*([0-9.]+)", sortie)
        return m.group(1) if m else ""

    # -- 2. la machine ------------------------------------------------------------------
    def _sessions(self) -> str:
        code, sortie = self._sh(self._colab("sessions") + " </dev/null", delai=90)
        return sortie

    def session_existante(self) -> str:
        """Carte de la session « filmstudio » encore réservée sur Colab (après un plantage), ou ""."""
        m = re.search(r"\[" + SESSION + r"\][^\n]*Hardware:\s*(\w+)", self._sessions())
        return m.group(1) if m else ""

    def _reserver(self, ordre: list[str], etat, arret) -> None:
        self._sh(self._colab(f"stop -s {SESSION}") + " </dev/null", delai=60)   # nettoie une ancienne trace
        refus = []
        for gpu in ordre:
            if arret is not None and arret.is_set():
                raise Arrete()
            if etat:
                etat(f"Colab : réservation d'une carte {gpu}…")
            options = " --high-mem" if gpu in ("A100", "T4") else ""
            code, sortie = self._sh(self._colab(f"new -s {SESSION} --gpu {gpu}{options}") + " </dev/null",
                                    delai=300, arret=arret)
            if code != 0 and options:   # forme « grande mémoire » refusée : essai en forme standard
                code, sortie = self._sh(self._colab(f"new -s {SESSION} --gpu {gpu}") + " </dev/null",
                                        delai=300, arret=arret)
            if code == 0 and "READY" in sortie.upper():
                self.gpu, self.reservee = gpu, True
                if etat:
                    etat(f"Colab : carte {gpu} obtenue.")
                return
            refus.append(f"{gpu} : {_derniere(sortie, 1) or 'refusée'}")
        raise ErreurColab("Colab ne répond pas avec une carte disponible pour l'instant ("
                          + " ; ".join(refus) + "). Les grosses cartes sont souvent prises ; nouvel essai plus tard.")

    def _preparer_machine(self, r: Reglages, etat, arret) -> None:
        from . import comfy_local
        modeles, inconnus = modeles_necessaires(r)
        if inconnus and etat:
            etat("Colab : adresse inconnue pour " + ", ".join(inconnus[:3]) + " (workflow importé à la main) : "
                 "ces fichiers ne seront pas sur Colab.")
        params = json.dumps({"port": PORT_DISTANT, "modeles": modeles, "jeton": comfy_local.jeton_hf(r),
                             "options": [x for x in (r.colab_options or "").split() if x]})
        code_py = _CODE_PREPARATION.replace("__PARAMS__", repr(params))
        script = ("f=$(mktemp /tmp/fs_colab_XXXXXX.py)\ncat > \"$f\" <<'FS_FIN_DU_CODE'\n" + code_py
                  + "\nFS_FIN_DU_CODE\n" + self._colab(f'exec -s {SESSION} --timeout 0 -f "$f"')
                  + ' </dev/null\ncode=$?\nrm -f "$f"\nexit $code\n')

        def ligne(t):
            if t.startswith("FS: ") and etat:
                etat("Colab : " + t[4:])
        code, sortie = self._sh(script, delai=3 * 3600, ligne=ligne, arret=arret)
        ok = re.search(r"FS_OK (.*)", sortie)
        if not ok:
            acces = re.search(r"FS_ACCES (\S+)", sortie)
            if acces:
                raise comfy_local.ErreurAcces(acces.group(1), 403, bool(comfy_local.jeton_hf(r)))
            echec = re.search(r"FS_ECHEC (.*)", sortie, re.S)
            raise ErreurColab("Préparation de la machine Colab impossible : "
                              + (echec.group(1).strip() if echec else _derniere(sortie, 6)))
        self.description = ok.group(1).strip()

    def _ouvrir_tunnel(self, etat, arret) -> None:
        self._fermer_tunnel()
        if etat:
            etat("Colab : ouverture du tunnel vers ComfyUI…")
        proxy = self._colab(f"ssh --proxy-mode -s {SESSION}")
        script = (f'exec ssh -n -N -o "ProxyCommand={proxy}" -o StrictHostKeyChecking=no '
                  "-o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ServerAliveInterval=20 "
                  "-o ServerAliveCountMax=3 -o ExitOnForwardFailure=yes "
                  f"-L 0.0.0.0:{self.port}:127.0.0.1:{PORT_DISTANT} root@colab-runtime\n")
        proc = subprocess.Popen(_argv(self.distro), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, **_SANS_FENETRE)
        proc.stdin.write((_PATH + script).encode("utf-8"))
        proc.stdin.close()
        self.tunnel = proc
        debut = time.monotonic()
        while not repond(self.url(), 3):
            if proc.poll() is not None:
                sortie = proc.stdout.read().decode("utf-8", "replace")
                self.tunnel = None
                raise ErreurColab("Le tunnel SSH vers Colab s'est fermé : " + (_derniere(sortie, 3) or "raison inconnue"))
            if arret is not None and arret.is_set():
                self._fermer_tunnel()
                raise Arrete()
            if time.monotonic() - debut > 90:
                self._fermer_tunnel()
                raise ErreurColab(f"Le tunnel vers Colab est ouvert, mais ComfyUI ne répond pas sur {self.url()} "
                                  "(redirection de port de WSL désactivée ?).")
            time.sleep(1)

    def _fermer_tunnel(self) -> None:
        proc, self.tunnel = self.tunnel, None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()

    # -- point d'entrée : ComfyUI distant prêt ---------------------------------------------
    def assurer(self, r: Reglages, etat: Callable[[str], None] | None = None,
                arret: threading.Event | None = None) -> bool:
        """ComfyUI prêt sur Colab et joignable sur self.url(). Renvoie True s'il a fallu le démarrer."""
        with self._verrou:
            self._appliquer(r)
            self.dernier_usage = time.monotonic()
            if self.tunnel is not None and self.tunnel.poll() is None and repond(self.url(), 5):
                return False
            debut = time.monotonic()
            self._fermer_tunnel()
            self.preparer_outils(etat)
            if not self.auth and not self.trouver_connexion():
                raise ErreurColab("Film Studio n'est pas connecté à votre compte Google Colab. Réglages → ComfyUI → "
                                  "Rendu sur Google Colab → « Se connecter… » (une seule fois).")
            ordre = ORDRES.get(r.colab_gpu, ORDRES["auto"])
            existante = self.session_existante()
            if existante and (existante in ordre or self.reservee):
                self.gpu, self.reservee = existante, True
                if etat:
                    etat(f"Colab : reprise de la machine {existante} déjà réservée.")
            else:
                if existante:
                    self._sh(self._colab(f"stop -s {SESSION}") + " </dev/null", delai=60)
                self._reserver(ordre, etat, arret)
            try:
                self._preparer_machine(r, etat, arret)
            except ErreurColab as e:
                if "not found" in str(e).lower() or "session" in str(e).lower():
                    # machine reprise par Google entre-temps : nouvelle réservation, une fois
                    self.reservee = False
                    self._reserver(ordre, etat, arret)
                    self._preparer_machine(r, etat, arret)
                else:
                    raise
            self._ouvrir_tunnel(etat, arret)
            self._surveiller()
            self.dernier_usage = time.monotonic()
            if etat:
                etat(f"ComfyUI prêt sur Colab ({self.description or self.gpu}) en {int(time.monotonic() - debut)} s.")
            return True

    @property
    def actif(self) -> bool:
        return self.reservee

    def rouvrir_tunnel(self) -> None:
        """Coupure du tunnel SSH : on le rouvre sans toucher à ComfyUI ni à la machine (le rendu en cours
        continue sur Colab)."""
        with self._verrou:
            if not self.reservee:
                return
            if self.tunnel is not None and self.tunnel.poll() is None and repond(self.url(), 5):
                return
            self._ouvrir_tunnel(None, None)

    def arreter_comfy(self) -> None:
        """Après un plantage de ComfyUI sur Colab : le relancer au prochain rendu (machine et modèles gardés)."""
        with self._verrou:
            self._fermer_tunnel()
            if not self.reservee:
                return
            script = ("f=$(mktemp /tmp/fs_colab_XXXXXX.py)\ncat > \"$f\" <<'FS_FIN_DU_CODE'\n" + _CODE_ARRET_COMFY
                      + "\nFS_FIN_DU_CODE\n" + self._colab(f'exec -s {SESSION} -f "$f"') + ' </dev/null\nrm -f "$f"\n')
            self._sh(script, delai=90)

    def arreter(self) -> None:
        """Libère la machine Colab : plus aucune unité consommée."""
        with self._verrou:
            self._fermer_tunnel()
            if self.reservee:
                self._sh(self._colab(f"stop -s {SESSION}") + " </dev/null", delai=90)
            self.reservee = False
            self.gpu = self.description = ""

    # -- libération automatique après inactivité -----------------------------------------
    def _occupe(self) -> bool:
        try:
            with urllib.request.urlopen(self.url() + "/queue", timeout=10) as rep:
                file = json.loads(rep.read().decode("utf-8"))
            return bool(file.get("queue_running") or file.get("queue_pending"))
        except (urllib.error.URLError, OSError, ValueError):
            return False

    def _surveiller(self) -> None:
        if self._veilleur is not None and self._veilleur.is_alive():
            return

        def veille():
            while True:
                time.sleep(30)
                if not self.reservee:
                    return
                if self._occupe():
                    self.dernier_usage = time.monotonic()
                    continue
                with self._verrou:   # pas pendant qu'un rendu prépare la machine
                    if self.reservee and time.monotonic() - self.dernier_usage > self.inactivite:
                        self.arreter()
                        return
        self._veilleur = threading.Thread(target=veille, daemon=True)
        self._veilleur.start()


DISTANT = Distant()


@atexit.register
def _a_la_sortie() -> None:
    if DISTANT.reservee:
        try:
            DISTANT.arreter()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Connexion interactive (console visible) et test
# ---------------------------------------------------------------------------
_SCRIPT_CONNEXION = r'''
echo "Connexion de Film Studio a Google Colab"
echo "Utilisez le MEME compte Google que votre abonnement Google AI (Gemini)."
echo
export BROWSER="${BROWSER:-explorer.exe}"
F="$HOME/.config/colab-auto/auth"; mkdir -p "$(dirname "$F")"
if colab --auth adc usage </dev/null >/dev/null 2>&1; then echo adc > "$F"; echo "Deja connecte (gcloud)."; colab --auth adc usage; exit 0; fi
if colab --auth oauth2 usage </dev/null >/dev/null 2>&1; then echo oauth2 > "$F"; echo "Deja connecte."; colab --auth oauth2 usage; exit 0; fi
echo "Une page de connexion Google va s'ouvrir : connectez-vous, puis collez ici le code affiche."
if colab --auth oauth2 usage && colab --auth oauth2 usage </dev/null >/dev/null 2>&1; then echo oauth2 > "$F"; exit 0; fi
echo; echo "Plan B : connexion avec Google Cloud CLI (gcloud)."
if ! command -v gcloud >/dev/null; then
  echo "Installation de gcloud (quelques minutes)..."
  curl -sSL https://sdk.cloud.google.com | bash -s -- --disable-prompts --install-dir="$HOME" >/dev/null || exit 1
  export PATH="$HOME/google-cloud-sdk/bin:$PATH"
fi
gcloud auth application-default login --scopes=openid,https://www.googleapis.com/auth/cloud-platform,https://www.googleapis.com/auth/userinfo.email,https://www.googleapis.com/auth/colaboratory || exit 1
colab --auth adc usage && echo adc > "$F"
'''


def connecter_interactif(r: Reglages) -> int:
    """Dans une console visible : installe les outils puis connecte le compte Google."""
    d = Distant()
    d._appliquer(r)
    try:
        d.preparer_outils(print)
    except ErreurColab as e:
        print(f"\n[ERREUR] {e}")
        return 1
    proc = subprocess.run(_argv(d.distro), input=(_PATH + _SCRIPT_CONNEXION).encode("utf-8"))
    if proc.returncode == 0:
        print("\nConnexion réussie : Film Studio peut rendre sur Google Colab.")
    else:
        print("\n[ERREUR] La connexion n'a pas abouti.")
    return proc.returncode


def etat_connexion(r: Reglages) -> str:
    """Texte court pour les réglages : connecté ? solde ?"""
    d = Distant()
    d._appliquer(r)
    d.preparer_outils()
    if not d.trouver_connexion():
        return "Non connecté : cliquez sur « Se connecter… »."
    solde = d.solde()
    return f"Connecté ({d.auth}) — solde : {solde or '?'} unités de calcul."
