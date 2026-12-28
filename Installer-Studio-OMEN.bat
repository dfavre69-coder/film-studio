<# : batch
@echo off
rem ======================================================================
rem  Installer-Studio-OMEN.bat - service "omen-studio" (d8forge)
rem
rem  Film Studio a la demande pour les agents et les autres machines :
rem  - un film a partir d'une idee (decoupage par Claude, images, voix,
rem    videos LTX-2.5, montage), ou a partir d'un dossier de film existant
rem  - une image (ChatGPT avec l'abonnement, ComfyUI en secours)
rem  - le resultat est enregistre sur la machine qui l'a commande
rem  - ComfyUI demarre et s'arrete tout seul ; Qwen4 s'efface pendant ce temps
rem  - tourne avec votre compte Windows (Claude Code, Codex, ComfyUI et les
rem    reglages de Film Studio y sont deja configures)
rem  - joignable seulement depuis Tailscale, avec cle d'API (geree par le VPS)
rem
rem  Prerequis : Film Studio installe (install.bat) dans C:\github\film-studio-main
rem  Peut etre relance sans risque (mise a jour du service).
rem ======================================================================
net session >nul 2>&1 || (
  echo Demande des droits administrateur...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
powershell -NoProfile -ExecutionPolicy Bypass -Command "$f='%~f0'; iex ([IO.File]::ReadAllText($f))"
echo.
pause
exit /b
#>

$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'

# ----------------------------- Parametres ------------------------------
$FsDefaut = 'C:\github\film-studio-main'
$Dir      = 'C:\d8forge\omen-studio'
$Port     = 8191
$TaskName = 'd8forge studio OMEN'
# -----------------------------------------------------------------------

$Serveur = @'
"""omen-studio - Film Studio a la demande pour les agents d8forge (films et images).

Tourne sur l'OMEN, avec le compte Windows de l'utilisateur (Claude Code, Codex et ComfyUI y sont
configures), dans l'environnement Python de Film Studio. Une seule production a la fois (une seule
machine a cartes graphiques) ; les images passent avant le film suivant.

  GET  /sante                                  sans cle : le service repond
  POST /films          {"pitch": ..., ...}     commande un film (decoupage par Claude, puis production)
  POST /films/projet?titre=...                 corps = zip d'un dossier de film (film.json) : produit ce qui manque
  POST /images         {"prompt": ..., ...}    commande une image (ComfyUI, ChatGPT en secours)
  GET  /films | /images [?machine=ID]          travaux de l'appelant (ou de toute sa machine)
  GET  /styles                                 styles de Film Studio ("style" : un nom, ex. "realiste", ou un texte)
  GET  /films/<id>                             etat, etape, journal, fichiers produits
  GET  /films/<id>/fichiers/<nom>              telecharge un fichier produit (le film, ses sous-titres...)
  POST /films/<id>/recupere                    l'appelant a bien recu les fichiers (menage dans 7 jours)
  POST /films/<id>/arreter                     arrete le travail
  DELETE /films/<id>                           efface le travail et ses fichiers

Cles : celles du service omen-studio, recues du VPS dans cles\\cles.json (synchro chaque minute).
Le travail appartient a la cle qui l'a commande, et a toute la machine qui l'a commande.
"""
import argparse
import hmac
import ipaddress
import json
import logging
import logging.handlers
import os
import re
import shutil
import sys
import threading
import time
import traceback
import uuid
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

VERSION = "1.0"
SERVICE = "omen-studio"
RESEAUX = [ipaddress.ip_network(n) for n in ("100.64.0.0/10", "fd7a:115c:a1e0::/48", "127.0.0.0/8", "::1/128")]
EN_COURS = ("decoupage", "production", "image")
FINIS = ("termine", "echec", "arrete")
TAILLE_MAX_ZIP = 8 * 2**30
log = logging.getLogger("studio")


def maintenant():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def ecrire_json(chemin, donnees):
    chemin = Path(chemin)
    tmp = chemin.with_suffix(".tmp")
    tmp.write_text(json.dumps(donnees, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(chemin)


def lire_json(chemin, defaut=None):
    try:
        return json.loads(Path(chemin).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return defaut


def nom_fichier(texte, defaut="film"):
    t = re.sub(r"[^A-Za-z0-9._ -]+", "", (texte or "").replace("/", " ").replace("\\", " ")).strip(" .")
    return (t[:60].strip() or defaut)


# ---------------------------------------------------------------------------
# Cles acceptees (synchronisees depuis le VPS)
# ---------------------------------------------------------------------------
class Cles:
    def __init__(self, fichier):
        self.fichier = Path(fichier)
        self.mtime = None
        self.cles = []

    def nom(self, jeton):
        if not jeton:
            return None
        try:
            m = self.fichier.stat().st_mtime
        except OSError:
            return None
        if m != self.mtime:
            liste = lire_json(self.fichier, [])
            if isinstance(liste, dict):
                liste = [liste]
            self.cles = [(str(k.get("cle", "")), str(k.get("nom", ""))) for k in liste or [] if isinstance(k, dict)]
            self.mtime = m
        trouve = None
        for cle, nom in self.cles:
            if len(cle) >= 20 and hmac.compare_digest(cle.encode(), jeton.encode()):
                trouve = nom
        return trouve


# ---------------------------------------------------------------------------
# Cartes graphiques : reservation aupres de l'arbitre de l'OMEN (Qwen4 s'efface)
# ---------------------------------------------------------------------------
class Cartes:
    def __init__(self, lib):
        self.lib = lib
        self.rid = None
        self.cle = None
        self.url = "http://127.0.0.1:8079"

    def _d8(self):
        if self.lib and self.lib not in sys.path:
            sys.path.insert(0, self.lib)
        import d8forge_client as d8  # noqa: E402
        return d8

    def prendre(self, dire=None):
        if self.rid:
            return
        try:
            d8 = self._d8()
            _, cle = d8.acces("omen-ia", client="omen-studio")
        except Exception as e:  # noqa: BLE001
            log.info("Reservation des cartes impossible (%s) : l'arbitre liberera les cartes en voyant ComfyUI.", e)
            return
        debut = time.time()
        while True:
            try:
                r = d8._post(self.url + "/reserver", {"par": SERVICE, "duree_max": 12 * 3600}, cle, timeout=15)
                self.rid, self.cle = r.get("id"), cle
                break
            except Exception as e:  # noqa: BLE001
                code = getattr(e, "code", None)
                if code == 401 and time.time() - debut < 180:  # cle neuve pas encore arrivee chez omen-ia
                    time.sleep(15)
                    continue
                log.info("Arbitre injoignable ou refus (%s) : production sans reservation.", e)
                return
        if dire:
            dire("Cartes graphiques reservees : Qwen4 s'efface pendant la production.")
        fin = time.time() + 120
        while time.time() < fin:
            try:
                if d8._get(self.url + "/etat", cle, timeout=10).get("etat") == "occupe":
                    break
            except Exception:  # noqa: BLE001
                break
            time.sleep(3)

    def rendre(self):
        if not self.rid:
            return
        rid, self.rid = self.rid, None
        try:
            self._d8()._post(self.url + "/liberer", {"id": rid}, self.cle, timeout=15)
        except Exception as e:  # noqa: BLE001
            log.info("Liberation des cartes : %s (la reservation expirera seule)", e)


def empecher_veille(actif):
    """Pendant une production, Windows ne met pas l'OMEN en veille."""
    if os.name != "nt":
        return
    try:
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if actif else 0))
    except Exception:  # noqa: BLE001
        pass


class Arret(Exception):
    pass


# ---------------------------------------------------------------------------
# Le moteur : le code de Film Studio
# ---------------------------------------------------------------------------
def _cat(nom):
    try:
        from filmstudio import styles
        return next(c for c, n, _ in styles.STYLES if n == nom)
    except Exception:  # noqa: BLE001
        return ""


class MoteurFilmStudio:
    """Fait le travail avec les modules de Film Studio (memes reglages que l'application)."""

    def __init__(self, racine):
        self.racine = str(racine)
        if self.racine not in sys.path:
            sys.path.insert(0, self.racine)

    @staticmethod
    def _est_arret(e):
        return type(e).__name__ == "Arrete"

    def _reglages(self, demande):
        from filmstudio.config import MOTEURS_IMAGES, MOTEURS_SCENARIO, Reglages
        r = Reglages.charger()
        changements = {}
        mi, ms = demande.get("moteur_images"), demande.get("moteur_scenario")
        if mi in MOTEURS_IMAGES and mi != "manuel":
            changements["moteur_images"] = mi
        if ms in MOTEURS_SCENARIO and ms != "manuel":
            changements["moteur_scenario"] = ms
        if r.moteur_scenario == "manuel" and "moteur_scenario" not in changements:
            changements["moteur_scenario"] = "claude"   # personne pour copier-coller : Claude ecrit
        if "moteur_images" not in changements:
            changements["moteur_images"] = "comfyui"   # ComfyUI par defaut : plus rapide, sans quota
        if changements["moteur_images"] == "comfyui":
            from filmstudio import comfy
            installes = comfy.lister_workflows("image")
            if not installes:
                changements["moteur_images"] = "chatgpt"   # pas de workflow d'images : ChatGPT dessine
            elif r.comfy_workflow_image not in installes:
                changements["comfy_workflow_image"] = next(
                    (w for w in ("Z-Image_Turbo", "FLUX.2_Klein_4B") if w in installes), installes[0])
        return r.copie(**changements)

    def styles(self):
        from filmstudio import styles
        return [{"categorie": c, "nom": n, "description": d} for c, n, d in styles.STYLES]

    def style(self, texte):
        """Nom d'un style de Film Studio (sans tenir compte des accents ni des majuscules, mots partiels
        acceptes : "realiste" -> "Cinema realiste"), sinon description libre. Renvoie (description, nom)."""
        import difflib
        import unicodedata
        from filmstudio import styles
        texte = str(texte or "").strip()
        if not texte:
            return "", ""

        def norm(t):
            t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower()
            return " ".join(re.sub(r"[^a-z0-9]+", " ", t).split())
        q = norm(texte)
        liste = [(norm(n), n, d) for _, n, d in styles.STYLES]
        for cn, n, d in liste:
            if q == cn or q == norm(f"{_cat(n)} {n}"):
                return d, n
        mots = q.split()
        candidats = [(n, d) for cn, n, d in liste if mots and all(m in cn.split() or any(w.startswith(m) for w in cn.split())
                                                                for m in mots)]
        if len(candidats) == 1 and len(q) <= 40:
            return candidats[0][1], candidats[0][0]
        proche = difflib.get_close_matches(q, [cn for cn, _, _ in liste], n=1, cutoff=0.8)
        if proche:
            n, d = next((n, d) for cn, n, d in liste if cn == proche[0])
            return d, n
        return texte[:600], ""

    def decouper(self, demande, dossier_film, dire, arret):
        """Ecrit le decoupage (Claude ou Ollama) et enregistre le film dans dossier_film."""
        from filmstudio import ia
        from filmstudio.projet import Film
        r = self._reglages(demande)
        film = Film(titre=(demande.get("titre") or "Film").strip()[:80], pitch=demande["pitch"].strip())
        if demande.get("langue"):
            film.langue = str(demande["langue"])[:30]
        if demande.get("style"):
            film.style, nom_style = self.style(demande["style"])
            dire(f"Style : {nom_style}" if nom_style else "Style personnalise : " + film.style[:120])
        short = bool(demande.get("short"))
        if short:
            film.regler_short(True)
        elif demande.get("format") in ("16:9", "9:16", "1:1"):
            film.regler_format(demande["format"])
        if demande.get("sous_titres") is not None:
            film.sous_titres_incrustes = bool(demande["sous_titres"])
        nb_plans = int(demande.get("nb_plans") or (10 if short else r.nb_plans or 6))
        duree_plan = float(demande.get("duree_plan") or (4 if short else r.duree_plan or 6))
        nb_plans, duree_plan = max(1, min(nb_plans, 200)), max(2.0, min(duree_plan, r.duree_max_plan))
        dire(f"Ecriture du decoupage ({nb_plans} plans de {duree_plan:g} s, {r.moteur_scenario})...")
        try:
            texte = ia.ecrire_decoupage(film, film.pitch, nb_plans, duree_plan, r.duree_max_plan, r, dire, arret)
            nouveau, remarques = ia.film_depuis_ia(texte, film, duree_plan, r.duree_max_plan)
        except Exception as e:  # noqa: BLE001
            if self._est_arret(e):
                raise Arret() from None
            raise
        nouveau.enregistrer(dossier_film)
        dire(f"Decoupage pret : {len(nouveau.personnages)} personnage(s), {len(nouveau.lieux)} lieu(x), "
             f"{len(nouveau.plans)} plans.")
        for x in remarques or []:
            dire("A noter : " + str(x))
        return nouveau.titre

    def produire(self, demande, dossier_film, dire, arret):
        """Produit tout ce qui manque puis monte le film. Renvoie (fichiers a remettre, bilan)."""
        from filmstudio import comfy_local
        from filmstudio.production import Production
        from filmstudio.projet import Film
        r = self._reglages(demande)
        film = Film.ouvrir(dossier_film)
        prod = Production(film, r, etat=dire, arret=arret)
        try:
            chemin, b = prod.tout(exporter=True)
        except Exception as e:  # noqa: BLE001
            if self._est_arret(e):
                raise Arret() from None
            raise
        finally:
            try:
                comfy_local.GESTIONNAIRE.arreter(tout=True)
            except Exception:  # noqa: BLE001
                pass
        fichiers = []
        if chemin and Path(chemin).is_file():
            chemin = Path(chemin)
            for f in (chemin, chemin.with_suffix(".srt"), chemin.with_name(chemin.stem + "_publication.txt")):
                if f.is_file():
                    fichiers.append(f)
        return fichiers, {"faits": list(b.faits), "problemes": list(b.problemes)}

    def image(self, demande, dossier, dire, arret):
        """Dessine une image ; essaie les moteurs dans l'ordre demande. Renvoie le fichier PNG."""
        from filmstudio import comfy, comfy_local, forfait
        from filmstudio.production import Production
        from filmstudio.projet import Film
        r = self._reglages({"moteur_images": "chatgpt"})   # moteur choisi plus bas, image par image
        largeur = max(256, min(int(demande.get("largeur") or 1024), 2048))
        hauteur = max(256, min(int(demande.get("hauteur") or 1024), 2048))
        prompt = demande["prompt"].strip()
        style, nom_style = self.style(demande.get("style"))
        if style:
            dire(f"Style : {nom_style or 'personnalise'}")
        modele = demande.get("modele") if demande.get("modele") in comfy_local.MODELES_IMAGES else "zimage"
        ordre = demande.get("preference") or ["comfyui", "chatgpt"]
        if isinstance(ordre, str):
            ordre = [ordre] if ordre != "auto" else ["comfyui", "chatgpt"]
        ordre = [m for m in ordre if m in ("chatgpt", "comfyui")] or ["comfyui"]
        film = Film(titre="image", style="")
        film.largeur, film.hauteur = comfy.arrondir(largeur, 16), comfy.arrondir(hauteur, 16)
        film.dossier = Path(dossier)
        format_txt = f"{film.largeur} x {film.hauteur} pixels"
        prompt_local = f"{prompt}. {style}" if style else prompt
        prompt_chatgpt = (f"$imagegen {prompt}\n" + (f"Style : {style}\n" if style else "") + f"Format : {format_txt}.\n"
                          "Enregistre l'image en PNG dans le dossier courant sous le nom \"image.png\". "
                          "Ne fais rien d'autre.")
        erreurs = []
        for moteur in ordre:
            if moteur == "comfyui":
                nom_wf = comfy_local.MODELES_OFFICIELS[modele].nom_workflow
                if nom_wf not in comfy.lister_workflows("image"):
                    erreurs.append(f"ComfyUI : workflow {nom_wf} absent (installer-workflow --modele images)")
                    continue
                r2 = r.copie(moteur_images="comfyui", comfy_workflow_image=nom_wf)
            else:
                r2 = r.copie(moteur_images="chatgpt")
            prod = Production(film, r2, etat=dire, arret=arret)
            dire(f"Image : {moteur}" + (f" ({modele})" if moteur == "comfyui" else "") + "...")
            try:
                f = prod._dessiner("image", Path(dossier), "Image", prompt_chatgpt, prompt_local, [], "film")
                return Path(f), moteur
            except Exception as e:  # noqa: BLE001
                if self._est_arret(e):
                    raise Arret() from None
                erreurs.append(f"{moteur} : {str(e).splitlines()[0][:300] if str(e) else type(e).__name__}")
                dire("Echec : " + erreurs[-1])
                if not isinstance(e, (forfait.ErreurForfait, comfy.ErreurComfy, comfy_local.ErreurComfyLocal)):
                    log.warning("Image %s : %s", moteur, traceback.format_exc())
        raise RuntimeError("Aucun moteur n'a pu dessiner l'image : " + " ; ".join(erreurs))

    def comfy_actif(self):
        try:
            from filmstudio import comfy_local
            return comfy_local.GESTIONNAIRE.actif
        except Exception:  # noqa: BLE001
            return False

    def arreter_comfy(self):
        try:
            from filmstudio import comfy_local
            comfy_local.GESTIONNAIRE.arreter(tout=True)
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------------------
# Les travaux et leur file
# ---------------------------------------------------------------------------
class Studio:
    def __init__(self, dossier, moteur, cartes=None, garder_recuperes=7, garder=30, inactivite_comfy=300):
        self.dossier = Path(dossier)
        self.travaux_dir = self.dossier / "travaux"
        self.travaux_dir.mkdir(parents=True, exist_ok=True)
        self.moteur = moteur
        self.cartes = cartes
        self.garder_recuperes, self.garder = garder_recuperes, garder
        self.inactivite_comfy = inactivite_comfy
        self.verrou = threading.RLock()
        self.reveil = threading.Event()
        self.arrets = {}
        self.courant = None
        self.derniere_image = 0.0
        self.t = {}
        for d in self.travaux_dir.iterdir():
            t = lire_json(d / "travail.json")
            if not isinstance(t, dict) or not t.get("id"):
                continue
            if t.get("statut") in EN_COURS:
                t["statut"] = "attente"
                t["etape"] = "Reprise apres redemarrage du service"
            elif t.get("statut") == "reception":
                t["statut"], t["erreur"], t["fin"] = "echec", "envoi du projet interrompu", maintenant()
            self.t[t["id"]] = t
            self._sauver(t)

    # -- fichiers -----------------------------------------------------------------
    def dossier_travail(self, tid):
        return self.travaux_dir / tid

    def _sauver(self, t):
        with self.verrou:
            ecrire_json(self.dossier_travail(t["id"]) / "travail.json", t)

    def journal(self, t, texte):
        texte = str(texte).strip()
        if not texte:
            return
        with self.verrou:
            t["etape"] = texte[:300]
            t["maj"] = maintenant()
            with open(self.dossier_travail(t["id"]) / "journal.txt", "a", encoding="utf-8") as f:
                f.write(f"[{t['maj']}] {texte}\n")
            self._sauver(t)

    def lignes_journal(self, tid, n=25):
        try:
            lignes = (self.dossier_travail(tid) / "journal.txt").read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        # les compteurs (ComfyUI calcule... 3 min 12 s) se repetent : on garde l'essentiel
        utiles = []
        for l in lignes:
            if utiles and re.sub(r"\d+", "#", l[22:]) == re.sub(r"\d+", "#", utiles[-1][22:]):
                utiles[-1] = l
            else:
                utiles.append(l)
        return utiles[-n:]

    # -- commandes ------------------------------------------------------------------
    def creer(self, genre, demande, proprietaire, machine="", destination="", statut="attente"):
        tid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        t = {"id": tid, "genre": genre, "statut": statut, "etape": "En file d'attente",
             "proprietaire": proprietaire, "machine": str(machine or "")[:40], "destination": str(destination or "")[:400],
             "titre": (demande.get("titre") or demande.get("pitch") or demande.get("prompt") or genre)[:80],
             "demande": demande, "cree": maintenant(), "debut": "", "fin": "", "fichiers": [], "bilan": {},
             "erreur": "", "recupere": False}
        self.dossier_travail(tid).mkdir(parents=True, exist_ok=True)
        with self.verrou:
            self.t[tid] = t
            self._sauver(t)
        self.journal(t, "Commande recue de " + proprietaire)
        self.reveil.set()
        return t

    def autorise(self, t, nom):
        if not t or not nom:
            return False
        if t.get("proprietaire") == nom:
            return True
        m = t.get("machine") or ""
        return bool(m) and nom.startswith(m + "-") and (t.get("proprietaire") or "").startswith(m + "-")

    def position(self, t):
        if t.get("statut") != "attente":
            return 0
        file = self.file()
        return file.index(t["id"]) + 1 if t["id"] in file else 0

    def file(self):
        with self.verrou:
            att = [t for t in self.t.values() if t.get("statut") == "attente"]
        # les images passent avant les films (elles sont courtes)
        att.sort(key=lambda t: (0 if t["genre"] == "image" else 1, t["cree"], t["id"]))
        return [t["id"] for t in att]

    def vue(self, t, journal=True):
        v = {k: t.get(k) for k in ("id", "genre", "statut", "etape", "titre", "cree", "debut", "fin", "fichiers",
                                   "bilan", "erreur", "recupere", "destination", "machine")}
        v["position"] = self.position(t)
        if journal:
            v["journal"] = self.lignes_journal(t["id"])
        return v

    def arreter(self, t):
        with self.verrou:
            if t["statut"] == "attente":
                t["statut"], t["fin"] = "arrete", maintenant()
                self._sauver(t)
                self.journal(t, "Arrete avant de commencer")
                return
            ev = self.arrets.get(t["id"])
        if ev:
            ev.set()
            self.journal(t, "Arret demande...")

    def effacer(self, t):
        if t["statut"] in EN_COURS:
            raise ValueError("travail en cours : l'arreter d'abord")
        with self.verrou:
            self.t.pop(t["id"], None)
        shutil.rmtree(self.dossier_travail(t["id"]), ignore_errors=True)

    # -- execution ----------------------------------------------------------------------
    def _suivant(self):
        file = self.file()
        return self.t.get(file[0]) if file else None

    def boucle(self):
        while True:
            t = self._suivant()
            if t is None:
                self._repos()
                self.reveil.wait(30)
                self.reveil.clear()
                continue
            try:
                self.executer(t)
            except Exception:  # noqa: BLE001
                log.error("Erreur inattendue : %s", traceback.format_exc())

    def _repos(self):
        """Sans travail : ComfyUI (garde pour les images suivantes) est arrete apres quelques minutes."""
        if self.moteur.comfy_actif() and time.time() - self.derniere_image > self.inactivite_comfy:
            log.info("ComfyUI inutilise depuis %s s : arret", self.inactivite_comfy)
            self.moteur.arreter_comfy()
        if not self.moteur.comfy_actif() and self.cartes:
            self.cartes.rendre()
        self.purger()

    def executer(self, t):
        arret = threading.Event()
        with self.verrou:
            self.arrets[t["id"]] = arret
            self.courant = t["id"]
            t["debut"] = t["debut"] or maintenant()
            t["erreur"] = ""
        d = self.dossier_travail(t["id"])

        def dire(texte):
            self.journal(t, texte)

        empecher_veille(True)
        try:
            if t["genre"] == "image":
                t["statut"] = "image"
                self._sauver(t)
                sortie = d / "resultat"
                sortie.mkdir(exist_ok=True)
                self._avant_gpu(t, dire, image=True)
                f, moteur = self.moteur.image(t["demande"], sortie, dire, arret)
                self.derniere_image = time.time()
                final = sortie / (nom_fichier(t["demande"].get("nom"), "image") + ".png")
                if Path(f) != final:
                    shutil.move(str(f), final)
                t["fichiers"] = [final.name]
                t["bilan"] = {"faits": [f"Image dessinee par {moteur}"], "problemes": []}
                t["statut"] = "termine"
            else:
                film_dir = d / "film"
                if not (film_dir / "film.json").exists():
                    t["statut"] = "decoupage"
                    self._sauver(t)
                    titre = self.moteur.decouper(t["demande"], film_dir, dire, arret)
                    t["titre"] = titre or t["titre"]
                t["statut"] = "production"
                self._sauver(t)
                self._avant_gpu(t, dire)
                dire("Production : images, voix, videos puis montage...")
                fichiers, bilan = self.moteur.produire(t["demande"], film_dir, dire, arret)
                sortie = d / "resultat"
                sortie.mkdir(exist_ok=True)
                noms = []
                for f in fichiers:
                    cible = sortie / Path(f).name
                    shutil.copyfile(f, cible)
                    noms.append(cible.name)
                t["fichiers"], t["bilan"] = noms, bilan
                video = [n for n in noms if n.lower().endswith(".mp4")]
                if video:
                    t["statut"] = "termine"
                else:
                    t["statut"] = "echec"
                    t["erreur"] = "Aucun film n'a pu etre monte. " + " ; ".join(bilan.get("problemes") or [])[:1500]
            t["fin"] = maintenant()
            self.journal(t, "Termine : " + ", ".join(t["fichiers"]) if t["statut"] == "termine" else
                         "Echec : " + t["erreur"])
        except Arret:
            t["statut"], t["fin"] = "arrete", maintenant()
            self.journal(t, "Arrete.")
        except Exception as e:  # noqa: BLE001
            t["statut"], t["fin"] = "echec", maintenant()
            t["erreur"] = (str(e) or type(e).__name__)[:2000]
            log.warning("Travail %s en echec : %s", t["id"], traceback.format_exc())
            self.journal(t, "Echec : " + t["erreur"].splitlines()[0])
        finally:
            empecher_veille(False)
            with self.verrou:
                self.arrets.pop(t["id"], None)
                self.courant = None
                self._sauver(t)
            if t["genre"] != "image" and self.cartes:
                self.cartes.rendre()

    def _avant_gpu(self, t, dire, image=False):
        if not self.cartes:
            return
        if image:
            pref = t["demande"].get("preference") or ["comfyui", "chatgpt"]
            if isinstance(pref, str):
                pref = [pref]
            if pref and pref[0] == "chatgpt" and "comfyui" not in pref:
                return
            if pref and pref[0] == "chatgpt":
                return  # ChatGPT n'utilise pas les cartes ; ComfyUI ne servira qu'en secours
        self.cartes.prendre(dire)

    # -- menage ---------------------------------------------------------------------------
    def purger(self):
        limite_r = time.time() - self.garder_recuperes * 86400
        limite = time.time() - self.garder * 86400
        for t in list(self.t.values()):
            if t.get("statut") not in FINIS or not t.get("fin"):
                continue
            try:
                fin = time.mktime(time.strptime(t["fin"], "%Y-%m-%d %H:%M:%S"))
            except ValueError:
                continue
            if (t.get("recupere") and fin < limite_r) or fin < limite:
                log.info("Menage : travail %s efface", t["id"])
                self.effacer(t)


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
def extraire_zip(source, cible):
    """Extrait un zip sans jamais ecrire hors du dossier cible ; renvoie le dossier qui contient film.json."""
    cible = Path(cible).resolve()
    with zipfile.ZipFile(source) as z:
        total = sum(i.file_size for i in z.infolist())
        if total > TAILLE_MAX_ZIP:
            raise ValueError("projet trop gros")
        for i in z.infolist():
            nom = i.filename.replace("\\", "/")
            if nom.startswith("/") or ".." in Path(nom).parts or ":" in nom:
                raise ValueError(f"chemin refuse dans le zip : {i.filename}")
            dest = (cible / nom).resolve()
            if cible != dest and cible not in dest.parents:
                raise ValueError(f"chemin refuse dans le zip : {i.filename}")
            if i.is_dir():
                dest.mkdir(parents=True, exist_ok=True)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            with z.open(i) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out, 1 << 20)
    if (cible / "film.json").is_file():
        return cible
    trouves = [p.parent for p in cible.rglob("film.json")]
    if len(trouves) != 1:
        raise ValueError("le zip doit contenir un seul film.json")
    return trouves[0]


class Gestion(BaseHTTPRequestHandler):
    studio = None
    cles = None
    server_version = "omen-studio/" + VERSION
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        log.debug("%s %s", self.client_address[0], fmt % args)

    # -- reponses -------------------------------------------------------------------
    def _json(self, code, donnees):
        corps = json.dumps(donnees, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(corps)))
        self.end_headers()
        self.wfile.write(corps)

    def _autorise_reseau(self):
        try:
            ip = ipaddress.ip_address(self.client_address[0].split("%")[0])
        except ValueError:
            return False
        if getattr(ip, "ipv4_mapped", None):
            ip = ip.ipv4_mapped
        return any(ip in n for n in RESEAUX)

    def _nom(self):
        auth = self.headers.get("Authorization", "")
        jeton = auth[7:].strip() if auth.startswith("Bearer ") else self.headers.get("X-Api-Key", "").strip()
        return self.cles.nom(jeton)

    def _corps(self, maxi=2 * 2**20):
        n = int(self.headers.get("Content-Length") or 0)
        if n > maxi:
            raise ValueError("corps trop gros")
        return self.rfile.read(n) if n else b""

    def _travail(self, nom, tid):
        t = self.studio.t.get(tid)
        if not t or not self.studio.autorise(t, nom):
            self._json(404, {"erreur": "travail inconnu"})
            return None
        return t

    # -- aiguillage ----------------------------------------------------------------------
    def _traiter(self, methode):
        if not self._autorise_reseau():
            return self._json(403, {"erreur": "reseau refuse"})
        u = urlparse(self.path)
        parts = [unquote(p) for p in u.path.strip("/").split("/") if p]
        q = {k: v[-1] for k, v in parse_qs(u.query).items()}
        if parts == ["sante"] and methode == "GET":
            return self._json(200, {"ok": True, "service": SERVICE, "version": VERSION,
                                    "en_file": len(self.studio.file()), "en_cours": bool(self.studio.courant)})
        nom = self._nom()
        if not nom:
            return self._json(401, {"erreur": "cle refusee"})
        if parts == ["styles"] and methode == "GET":
            try:
                return self._json(200, {"styles": self.studio.moteur.styles()})
            except Exception as e:  # noqa: BLE001
                return self._json(500, {"erreur": f"styles indisponibles : {e}"})
        if not parts or parts[0] not in ("films", "images"):
            return self._json(404, {"erreur": "chemin inconnu"})
        genre = "film" if parts[0] == "films" else "image"
        try:
            if len(parts) == 1 and methode == "GET":
                machine = q.get("machine", "")
                liste = [self.studio.vue(t, journal=False) for t in sorted(self.studio.t.values(), key=lambda t: t["cree"])
                         if t["genre"] == genre and (t["proprietaire"] == nom or (
                             machine and t.get("machine") == machine and nom.startswith(machine + "-")
                             and self.studio.autorise(t, nom)))]
                return self._json(200, {"travaux": liste})
            if len(parts) == 1 and methode == "POST":
                return self._commander(genre, nom)
            if genre == "film" and parts[1:] == ["projet"] and methode == "POST":
                return self._commander_projet(nom, q)
            t = self._travail(nom, parts[1])
            if t is None:
                return
            if len(parts) == 2 and methode == "GET":
                return self._json(200, self.studio.vue(t))
            if len(parts) == 2 and methode == "DELETE":
                self.studio.effacer(t)
                return self._json(200, {"ok": True})
            if len(parts) == 3 and methode == "POST" and parts[2] == "arreter":
                self.studio.arreter(t)
                return self._json(200, {"ok": True})
            if len(parts) == 3 and methode == "POST" and parts[2] == "recupere":
                t["recupere"] = True
                self.studio._sauver(t)
                self.studio.journal(t, f"Fichiers recuperes par {nom}")
                return self._json(200, {"ok": True})
            if len(parts) == 4 and methode == "GET" and parts[2] == "fichiers":
                return self._envoyer_fichier(t, parts[3])
        except ValueError as e:
            return self._json(400, {"erreur": str(e)})
        return self._json(404, {"erreur": "chemin inconnu"})

    def _commander(self, genre, nom):
        try:
            demande = json.loads(self._corps().decode("utf-8") or "{}")
        except ValueError:
            return self._json(400, {"erreur": "JSON illisible"})
        if not isinstance(demande, dict):
            return self._json(400, {"erreur": "objet JSON attendu"})
        cle_texte = "pitch" if genre == "film" else "prompt"
        if not str(demande.get(cle_texte) or "").strip():
            return self._json(400, {"erreur": f"'{cle_texte}' manquant"})
        machine, destination = demande.pop("machine", ""), demande.pop("destination", "")
        t = self.studio.creer(genre, demande, nom, machine, destination)
        return self._json(200, {"id": t["id"], "position": self.studio.position(t)})

    def _commander_projet(self, nom, q):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > TAILLE_MAX_ZIP:
            return self._json(400, {"erreur": "zip du projet attendu (taille invalide)"})
        demande = {k: q[k] for k in ("titre", "moteur_images", "moteur_scenario") if q.get(k)}
        demande["pitch"] = "(projet envoye)"
        t = self.studio.creer("film", demande, nom, q.get("machine", ""), q.get("destination", ""), statut="reception")
        d = self.studio.dossier_travail(t["id"])
        zf = d / "projet.zip"
        try:
            with open(zf, "wb") as out:
                reste = n
                while reste:
                    bloc = self.rfile.read(min(reste, 1 << 20))
                    if not bloc:
                        raise ValueError("envoi interrompu")
                    out.write(bloc)
                    reste -= len(bloc)
            # statut "reception" : le travail ne demarre pas tant que le projet n'est pas en place
            racine = extraire_zip(zf, d / "recu")
            shutil.move(str(racine), str(d / "film"))
            shutil.rmtree(d / "recu", ignore_errors=True)
            film = lire_json(d / "film" / "film.json", {}) or {}
            with self.studio.verrou:
                t["titre"] = (q.get("titre") or film.get("titre") or t["titre"])[:80]
                t["statut"] = "attente"
                self.studio._sauver(t)
            self.studio.reveil.set()
        except (ValueError, zipfile.BadZipFile, OSError) as e:
            with self.studio.verrou:
                t["statut"], t["erreur"], t["fin"] = "echec", f"projet refuse : {e}", maintenant()
                self.studio._sauver(t)
            return self._json(400, {"erreur": f"projet refuse : {e}", "id": t["id"]})
        finally:
            zf.unlink(missing_ok=True)
        return self._json(200, {"id": t["id"], "position": self.studio.position(t)})

    def _envoyer_fichier(self, t, nom):
        if nom not in (t.get("fichiers") or []):
            return self._json(404, {"erreur": "fichier inconnu"})
        f = self.studio.dossier_travail(t["id"]) / "resultat" / nom
        if not f.is_file():
            return self._json(404, {"erreur": "fichier disparu"})
        taille = f.stat().st_size
        self.send_response(200)
        types = {".mp4": "video/mp4", ".png": "image/png", ".srt": "text/plain; charset=utf-8",
                 ".txt": "text/plain; charset=utf-8"}
        self.send_header("Content-Type", types.get(f.suffix.lower(), "application/octet-stream"))
        self.send_header("Content-Length", str(taille))
        self.end_headers()
        with open(f, "rb") as src:
            shutil.copyfileobj(src, self.wfile, 1 << 20)

    def do_GET(self):
        self._traiter("GET")

    def do_POST(self):
        self._traiter("POST")

    def do_DELETE(self):
        self._traiter("DELETE")


def demarrer(dossier, moteur, port, cartes=None, hote="0.0.0.0", **options):
    studio = Studio(dossier, moteur, cartes, **options)
    Gestion.studio = studio
    Gestion.cles = Cles(Path(dossier) / "cles" / "cles.json")
    serveur = ThreadingHTTPServer((hote, port), Gestion)
    serveur.daemon_threads = True
    threading.Thread(target=studio.boucle, daemon=True, name="file").start()
    return serveur, studio


def main():
    ap = argparse.ArgumentParser(description="omen-studio : Film Studio a la demande")
    ap.add_argument("--dossier", default=str(Path(__file__).resolve().parent))
    a = ap.parse_args()
    dossier = Path(a.dossier)
    conf = lire_json(dossier / "config.json", {}) or {}
    (dossier / "logs").mkdir(parents=True, exist_ok=True)
    h = logging.handlers.RotatingFileHandler(dossier / "logs" / "studio.log", maxBytes=2 * 2**20, backupCount=3,
                                             encoding="utf-8")
    h.setFormatter(logging.Formatter("[%(asctime)s] %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S"))
    console = logging.StreamHandler()
    console.setLevel(logging.WARNING)
    logging.basicConfig(level=logging.INFO, handlers=[h, console])
    racine = conf.get("filmstudio") or r"C:\github\film-studio-main"
    if not (Path(racine) / "filmstudio" / "__init__.py").is_file():
        log.error("Film Studio introuvable dans %s (config.json)", racine)
        sys.exit(2)
    port = int(conf.get("port") or 8191)
    serveur, studio = demarrer(dossier, MoteurFilmStudio(racine), port,
                               Cartes(conf.get("lib") or r"C:\ProgramData\d8forge\lib"),
                               garder_recuperes=int(conf.get("garder_recuperes_jours") or 7),
                               garder=int(conf.get("garder_jours") or 30),
                               inactivite_comfy=int(conf.get("comfy_inactivite_s") or 300))
    log.info("omen-studio %s pret sur le port %s (Film Studio : %s, %s travail(aux) connu(s))", VERSION, port,
             racine, len(studio.t))
    serveur.serve_forever()


if __name__ == "__main__":
    main()
'@

function Say($t, $c = 'Gray') { Write-Host $t -ForegroundColor $c }
function Step($t) { Write-Host ''; Write-Host "=== $t ===" -ForegroundColor Cyan }

$Me = [Security.Principal.WindowsIdentity]::GetCurrent().Name
New-Item -ItemType Directory -Force -Path $Dir, (Join-Path $Dir 'logs'), (Join-Path $Dir 'travaux'), (Join-Path $Dir 'cles') | Out-Null
Start-Transcript -Path (Join-Path $Dir 'logs\installation.log') -Append | Out-Null

# ======================================================================
Step '1. Film Studio'
$Fs = $FsDefaut
while (-not (Test-Path (Join-Path $Fs 'filmstudio\__init__.py'))) {
  Say "Film Studio introuvable dans $Fs." Yellow
  $Fs = (Read-Host 'Dossier de Film Studio (celui qui contient install.bat), Entree seule pour abandonner').Trim('" ')
  if (-not $Fs) { Say 'Installation abandonnee.' Red; Stop-Transcript | Out-Null; return }
}
$Py = Join-Path $Fs '.venv\Scripts\python.exe'
if (-not (Test-Path $Py)) { Say "Environnement Python de Film Studio absent : lancez d'abord $Fs\install.bat." Red; Stop-Transcript | Out-Null; return }
Say "Film Studio : $Fs" Green

Push-Location $Fs
function Verif($argv) { & $Py -m filmstudio @argv 2>&1 | Out-Null; return ($LASTEXITCODE -eq 0) }
if (Verif @('installer-comfy', '--verifier')) { Say 'ComfyUI : installe.' Green }
else { Say 'ComfyUI : pas installe. Les films et les images locales en ont besoin : relancez install.bat de Film Studio.' Yellow }
if (Verif @('installer-workflow', '--verifier')) { Say 'Workflow video LTX-2.5 : pret.' Green }
else { Say 'Workflow video LTX-2.5 : absent (install.bat de Film Studio le prepare).' Yellow }
if (Verif @('installer-workflow', '--modele', 'images', '--verifier')) { Say 'Images locales (Z-Image Turbo, FLUX.2 Klein) : pretes.' Green }
else { Say 'Images locales : absentes. ChatGPT dessinera seul, sans secours local.' Yellow }
Pop-Location

# ======================================================================
Step '2. Compte Windows du studio'
Say "Le studio tourne avec un compte Windows ou Claude Code, Codex et Film Studio sont configures."
$rep = (Read-Host "Compte du studio (Entree = $Me, ou le nom d'un compte local, ex. denis)").Trim()
$Compte = $Me
if ($rep) {
  $nomC = ($rep -split '\\')[-1]
  if (-not (Get-LocalUser -Name $nomC -ErrorAction SilentlyContinue)) {
    Say "Pas de compte local $nomC sur ce PC : creez-le avec Creer-Compte-Local.bat, puis relancez." Red
    Stop-Transcript | Out-Null; return
  }
  $Compte = "$env:COMPUTERNAME\$nomC"
}
$Autre = ($Compte -ne $Me)
if ($Autre) {
  $sid = (New-Object Security.Principal.NTAccount($Compte)).Translate([Security.Principal.SecurityIdentifier]).Value
  $profil = (Get-CimInstance Win32_UserProfile -ErrorAction SilentlyContinue | Where-Object { $_.SID -eq $sid }).LocalPath
  if (-not $profil) {
    Say "Le profil de $Compte n'existe pas encore : ouvrez une session une fois avec ce compte, puis relancez." Red
    Stop-Transcript | Out-Null; return
  }
  # Reglages de Film Studio (moteurs, voix, workflows ComfyUI) recopies depuis votre compte
  $src = Join-Path $env:APPDATA 'FilmStudio'
  $dst = Join-Path $profil 'AppData\Roaming\FilmStudio'
  if (Test-Path (Join-Path $src 'config.json')) {
    $copier = $true
    if (Test-Path (Join-Path $dst 'config.json')) { $copier = ((Read-Host "$Compte a deja des reglages de Film Studio. Les remplacer par les votres ? [o/N]") -match '^[oOyY]') }
    if ($copier) {
      & robocopy $src $dst /E /XF comfyui.log /NFL /NDL /NJH /NJS /NP | Out-Null
      & icacls $dst /grant "$($Compte):(OI)(CI)F" /T /Q | Out-Null
      Say "Reglages de Film Studio recopies dans le profil de $Compte." Green
    }
    # ComfyUI : le meme dossier pour les deux comptes (sinon Film Studio le chercherait dans le profil de $Compte)
    try {
      $cd = Get-Content (Join-Path $dst 'config.json') -Raw | ConvertFrom-Json
      $comfyDir = "$($cd.comfy_dossier)"
      if (-not $comfyDir) {
        $comfyDir = if (Test-Path 'D:\') { 'D:\ai\ComfyUI' } else { Join-Path $env:USERPROFILE 'ComfyUI' }
        $cd.comfy_dossier = $comfyDir
        [IO.File]::WriteAllText((Join-Path $dst 'config.json'), ($cd | ConvertTo-Json -Depth 5), (New-Object Text.UTF8Encoding $false))
      }
      if (Test-Path $comfyDir) {
        & icacls $comfyDir /grant "$($Compte):(OI)(CI)M" /Q | Out-Null
        Say "ComfyUI partage avec $Compte : $comfyDir" Green
      }
    } catch { Say "Dossier de ComfyUI non regle pour $Compte : $($_.Exception.Message)" Yellow }
    # Fichiers de votre profil cites par ces reglages (Python de Qwen3-TTS, voix a cloner) : lecture pour le studio
    try {
      $cfg = Get-Content (Join-Path $src 'config.json') -Raw | ConvertFrom-Json
      foreach ($pr in $cfg.PSObject.Properties) {
        $v = "$($pr.Value)"
        if ($pr.Name -eq 'comfy_dossier') { continue }
        if ($v -and $v.StartsWith($env:USERPROFILE, [StringComparison]::OrdinalIgnoreCase) -and (Test-Path $v)) {
          $cible = if ($pr.Name -eq 'tts_python') { Split-Path (Split-Path (Split-Path $v)) } elseif (Test-Path $v -PathType Leaf) { Split-Path $v } else { $v }
          & icacls $cible /grant "$($Compte):(OI)(CI)RX" /Q | Out-Null
          Say "  lecture accordee a $Compte : $cible"
        }
      }
    } catch {}
  }
  if (Test-Path 'C:\ProgramData\d8forge') { & icacls 'C:\ProgramData\d8forge' /grant "$($Compte):(OI)(CI)RX" /Q | Out-Null }
  Say "Compte du studio : $Compte" Green
  Say "A faire une fois dans la session de $Compte (si ce n'est pas deja fait) : 'claude' (connexion, puis /exit) et 'codex login'." Yellow
  Say 'Les modeles de la synthese vocale seront retelecharges une fois dans son profil, au premier film.' Yellow
} else {
  Push-Location $Fs
foreach ($outil in 'claude', 'codex') {
    $sortie = & $Py -m filmstudio verifier-ia --outil $outil --sans-essai 2>&1 | Out-String
    if ($LASTEXITCODE -eq 0) { Say ("{0} : {1}" -f $outil, $sortie.Trim()) Green }
    else { Say ("{0} : pas pret ({1}). Le studio s'en passera si possible." -f $outil, $sortie.Trim()) Yellow }
  }
  Pop-Location
  Say "Compte du studio : $Compte" Green
}

# ======================================================================
Step '3. Service'
# Arret de l'ancienne version
Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
  Where-Object { $_.CommandLine -like '*serveur_studio.py*' } |
  ForEach-Object { & taskkill /PID $_.ProcessId /T /F 2>&1 | Out-Null }
Start-Sleep 2

[IO.File]::WriteAllText((Join-Path $Dir 'serveur_studio.py'), ($Serveur -replace "`r?`n", "`r`n"), [Text.Encoding]::ASCII)
$conf = @{ filmstudio = $Fs; port = $Port; lib = 'C:\ProgramData\d8forge\lib'; garder_recuperes_jours = 7; garder_jours = 30; comfy_inactivite_s = 300 }
$confF = Join-Path $Dir 'config.json'
if (Test-Path $confF) {
  try { $old = Get-Content $confF -Raw | ConvertFrom-Json; foreach ($k in 'garder_recuperes_jours', 'garder_jours', 'comfy_inactivite_s') { if ($old.$k) { $conf[$k] = $old.$k } } } catch {}
}
$conf | ConvertTo-Json | Set-Content $confF -Encoding ASCII
$lanceur = @"
@echo off
rem Lance le serveur omen-studio et le relance s'il s'arrete
cd /d "%~dp0"
:boucle
if exist logs\sortie.log for %%A in (logs\sortie.log) do if %%~zA GTR 5000000 del logs\sortie.log
"$Py" -u serveur_studio.py --dossier "%~dp0." >> logs\sortie.log 2>&1
timeout /t 10 /nobreak >nul
goto boucle
"@
[IO.File]::WriteAllText((Join-Path $Dir 'lanceur.cmd'), ($lanceur -replace "`r?`n", "`r`n"), [Text.Encoding]::ASCII)
# Le compte du service ecrit dans son dossier (travaux, journaux)
& icacls $Dir /grant "$($Compte):(OI)(CI)M" | Out-Null
Say "Dossier du service : $Dir" Green

Get-NetFirewallRule -DisplayName 'd8forge studio OMEN*' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
New-NetFirewallRule -DisplayName 'd8forge studio OMEN (Tailscale)' -Direction Inbound -Protocol TCP -LocalPort $Port `
  -RemoteAddress '100.64.0.0/10' -Action Allow -Profile Any | Out-Null
Say "Pare-feu : port $Port ouvert seulement depuis le reseau Tailscale." Green

# ======================================================================
Step '4. Demarrage automatique'
Say "Le studio tourne avec le compte $Compte. Deux possibilites :"
Say '  1. Au demarrage de l''OMEN, meme sans ouvrir de session (recommande : marche apres un reveil a distance).'
Say '     Windows demande une fois votre mot de passe et le garde lui-meme ; il n''est ecrit nulle part ailleurs.'
Say '     Compte Microsoft : c''est le mot de passe du compte Microsoft, pas le code PIN.'
Say '  2. A l''ouverture de votre session seulement (aucun mot de passe a donner).'
$choix = Read-Host 'Votre choix [1/2] (Entree = 1)'
$action   = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument "/c `"$Dir\lanceur.cmd`"" -WorkingDirectory $Dir
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
              -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
              -MultipleInstances IgnoreNew -Priority 4
$ok = $false
if ($choix -ne '2') {
  for ($essai = 1; $essai -le 3 -and -not $ok; $essai++) {
    $sec = Read-Host "Mot de passe Windows de $Compte" -AsSecureString
    $mdp = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec))
    try {
      Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger (New-ScheduledTaskTrigger -AtStartup) `
        -User $Compte -Password $mdp -RunLevel Limited -Settings $settings -Force -ErrorAction Stop | Out-Null
      $ok = $true
      Say "Tache '$TaskName' : demarrage avec Windows, compte $Compte." Green
    } catch { Say "Refuse par Windows (mot de passe incorrect ?) : $($_.Exception.Message)" Yellow }
    finally { $mdp = $null }
  }
  if (-not $ok) { Say 'Passage au demarrage a l''ouverture de session.' Yellow }
}
if (-not $ok) {
  $principal = New-ScheduledTaskPrincipal -UserId $Compte -LogonType Interactive -RunLevel Limited
  Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $Compte) `
    -Principal $principal -Settings $settings -Force | Out-Null
  Say "Tache '$TaskName' : demarrage a l'ouverture de session de $Compte." Green
}

# ======================================================================
Step '5. Fiche du service'
$ts = $null
try { $ts = (cmd /c 'tailscale status --json 2>nul' | Out-String | ConvertFrom-Json) } catch {}
$tsName = if ($ts -and $ts.Self) { ($ts.Self.DNSName -split '\.')[0] } else { $env:COMPUTERNAME.ToLower() }
$fiches = 'C:\ProgramData\d8forge\services'
New-Item -ItemType Directory -Force -Path $fiches | Out-Null
$Mac = ''
try { $Mac = "$((Get-Content (Join-Path $fiches 'omen-ia.json') -Raw | ConvertFrom-Json).mac)" } catch {}
@{ id = 'omen-studio'; label = 'Studio de l''OMEN (films, images)'; url = "http://$($tsName):$Port"; mac = $Mac;
   dossier = $Dir; test = 'studio'; type = 'studio'; compte = $Compte } |
  ConvertTo-Json | Set-Content (Join-Path $fiches 'omen-studio.json') -Encoding ASCII
Say "Fiche : $fiches\omen-studio.json (adresse http://$($tsName):$Port)" Green
if (-not $Mac) { Say 'Pas d''adresse de reveil (installez d''abord omen-ia, ou ajoutez "mac" dans la fiche).' Yellow }

# ======================================================================
Step '6. Test'
Start-ScheduledTask -TaskName $TaskName
$pret = $false
for ($i = 0; $i -lt 30 -and -not $pret; $i++) {
  Start-Sleep 2
  try { $r = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/sante" -TimeoutSec 3; $pret = $r.ok } catch {}
}
if ($pret) { Say "Le studio repond (version $($r.version))." Green }
else { Say "Le studio ne repond pas encore : voir $Dir\logs\studio.log et logs\sortie.log" Red }

Step 'Termine'
Say 'Il reste a declarer le service au VPS :'
Say '  1. sur l''OMEN, relancez Connecter-Machine-D8.bat et repondez O (garder l''identite) ;'
Say '  2. sur les autres machines, relancez-le aussi (nouvelle bibliotheque, recuperation des films).'
Say 'Ensuite, depuis n''importe quelle machine :'
Say '  Import-Module d8forge'
Say '  New-D8Film -Pitch ''Une luciole qui a peur du noir'' -Short'
Say '  New-D8Image -Prompt ''Un forgeron dans la neige, la nuit'''
Stop-Transcript | Out-Null
