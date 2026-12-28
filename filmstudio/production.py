"""Fabrication du film, étape par étape : références → premières images → voix → vidéos → montage.

Chaque étape peut être lancée seule (depuis l'interface ou la ligne de commande) et ne refait que ce
qui manque, sauf demande contraire. Le film est enregistré après chaque élément produit : on peut
arrêter à tout moment et reprendre plus tard.
"""
from __future__ import annotations

import json
import math
import random
import re
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import comfy, comfy_local, doublons, forfait, tts, video, voix
from .config import Reglages
from .projet import Film, Plan, Prise, identifiant

ORIENTATION = {"16:9": "paysage 16:9 (1536 × 1024 pixels)", "9:16": "portrait 9:16 (1024 × 1536 pixels)",
               "1:1": "carré (1024 × 1024 pixels)"}


# Attente avant une reprise automatique, en secondes
DELAI_IMAGES_MANQUANTES = 60   # nouvel essai des images manquantes (secondes)
DELAIS_REPRISE = {"comfy": 30, "voix": 30}
DELAI_COLAB_OCCUPE = 600         # aucune carte libre sur Colab : nouvel essai dans 10 minutes
REPRISES_SANS_PROGRES = 6        # au-delà, l'incident n'est sans doute pas passager : on s'arrête
ATTENTE_MAX_SANS_PROGRES = 600   # passes sans progrès : attente doublée à chaque fois, 10 minutes au plus
HEURES_MAX_REPRISE = 12          # on n'attend pas un quota au-delà


# Erreurs de Colab qui demandent votre intervention (réessayer ne servirait à rien)
REGLAGES_COLAB = ("pas connecté à votre compte", "wsl et ubuntu", "installer_colab", "manque dans ubuntu",
                  "hugging face")


def incident_comfy(message: str) -> bool:
    """ComfyUI injoignable, planté, trop lent ou à court de mémoire, ou Google Colab qui flanche (machine
    reprise, préparation interrompue, tunnel fermé) : un redémarrage ou un nouvel essai peut suffire."""
    m = message.lower()
    if any(x in m for x in REGLAGES_COLAB):
        return False
    return any(x in m for x in ("ne répond pas", "s'est arrêté", "n'a pas démarré", "trop long", "out of memory",
                                "outofmemory", "allocat", "cuda error", "connection", "tunnel", "carte disponible",
                                "colab", "timed out", "timeout", "reset by peer", "broken pipe"))


def coupure(message: str) -> bool:
    """Simple coupure de connexion (ComfyUI lui-même n'a pas planté)."""
    m = message.lower()
    return any(x in m for x in ("ne répond pas", "connection", "tunnel", "timed out", "reset by peer",
                                "broken pipe"))


def delai_incident(message: str) -> int:
    """Attente avant de réessayer : aucune carte libre sur Google Colab → 10 minutes (sans limite d'essais,
    comme pour un quota) ; sinon un simple redémarrage de ComfyUI."""
    return DELAI_COLAB_OCCUPE if "carte disponible" in message.lower() else DELAIS_REPRISE["comfy"]


class ErreurProduction(RuntimeError):
    pass


class Arrete(Exception):
    pass


@dataclass
class Bilan:
    faits: list[str] = field(default_factory=list)
    problemes: list[str] = field(default_factory=list)
    reprise: float = 0       # incident passager : relancer dans ce nombre de secondes (0 = rien à reprendre)

    def ajouter(self, autre: "Bilan") -> "Bilan":
        self.faits += autre.faits
        self.problemes += autre.problemes
        self.reprise = max(self.reprise, autre.reprise)
        return self

    def texte(self) -> str:
        lignes = list(self.faits)
        if self.problemes:
            lignes += ["", "À revoir :"] + [f"• {p}" for p in self.problemes]
        return "\n".join(lignes) or "Rien à faire : tout est déjà prêt."


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------
def _personnages_du_plan(film: Film, plan: Plan):
    return [p for p in (film.personnage(i) for i in plan.personnages) if p is not None]


def mise_en_place(film: Film, plan: Plan) -> str:
    """Nombre exact de personnages visibles et place de chacun : la première défense contre les doublons."""
    if plan.personnes:
        return plan.personnes
    persos = _personnages_du_plan(film, plan)
    if not persos:
        return ""                 # d'éventuels figurants décrits dans l'image : ne pas la contredire
    noms = ", ".join(p.nom for p in persos)
    return (f"exactly {len(persos)} {'character' if len(persos) == 1 else 'characters'} in the frame: {noms}, "
            f"each appearing only once")


def prompt_reference_personnage(film: Film, perso) -> str:
    return (
        "$imagegen Dessine la fiche de référence d'un personnage de film d'animation.\n"
        f"Personnage : {perso.nom} — {perso.apparence or perso.description}\n"
        f"Style : {film.style}\n"
        "Cadrage : le personnage en entier, vu de trois-quarts face, pose neutre, expression calme, "
        "sur un fond uni gris clair, éclairage doux et uniforme. Un seul personnage. "
        "Aucun texte, aucune légende, aucun cadre.\n"
        "Format : carré (1024 × 1024 pixels).\n"
        f"Enregistre l'image en PNG dans le dossier courant sous le nom « perso_{perso.id}.png ». "
        "Ne fais rien d'autre."
    )


def prompt_reference_lieu(film: Film, lieu) -> str:
    return (
        "$imagegen Dessine le décor de référence d'un film d'animation, sans aucun personnage.\n"
        f"Lieu : {lieu.nom} — {lieu.apparence or lieu.description}\n"
        f"Style : {film.style}\n"
        "Cadrage : plan d'ensemble qui montre bien le lieu, sa lumière et ses couleurs. Aucun texte.\n"
        f"Format : {ORIENTATION.get(film.format, ORIENTATION['16:9'])}.\n"
        f"Enregistre l'image en PNG dans le dossier courant sous le nom « lieu_{lieu.id}.png ». "
        "Ne fais rien d'autre."
    )


def prompt_image_plan(film: Film, i: int) -> tuple[str, list[Path]]:
    """Prompt de la première image du plan i, et images de référence à joindre."""
    plan = film.plans[i]
    references: list[Path] = []
    lignes = ["$imagegen Dessine la première image d'un plan de film d'animation (une image fixe, "
              "qui servira de point de départ à la vidéo).",
              f"Format : {ORIENTATION.get(film.format, ORIENTATION['16:9'])}.",
              f"Style : {film.style}"]
    lieu = film.lieu(plan.lieu) if plan.lieu else None
    persos = _personnages_du_plan(film, plan)
    joints = []
    for p in persos:
        f = film.chemin(p.image)
        if f and f.exists():
            references.append(f)
            joints.append(f"{len(references)} = {p.nom}")
    if lieu:
        f = film.chemin(lieu.image)
        if f and f.exists():
            references.append(f)
            joints.append(f"{len(references)} = le lieu « {lieu.nom} »")
    if joints:
        lignes.append("Images jointes (dans l'ordre) : " + " ; ".join(joints) + ". Respecte EXACTEMENT "
                      "l'apparence des personnages et le décor de ces images (formes, couleurs, vêtements, "
                      "proportions), mais compose une image nouvelle.")
    if lieu:
        lignes.append(f"Lieu : {lieu.nom} — {lieu.apparence or lieu.description}")
    for p in persos:
        lignes.append(f"Personnage : {p.nom} — {p.apparence or p.description}")
    if mise_en_place(film, plan):
        lignes.append(f"Personnages à l'image : {mise_en_place(film, plan)}.")
    lignes.append("Chaque personnage n'apparaît qu'UNE seule fois (pas de double, pas de reflet du même personnage).")
    lignes.append(f"Composition : {plan.image_prompt or plan.action}")
    if plan.camera:
        lignes.append(f"Cadrage : {plan.camera}")
    lignes.append("Aucun texte, aucune bulle, aucun sous-titre, aucun logo.")
    lignes.append(f"Enregistre l'image en PNG dans le dossier courant sous le nom « plan_{i + 1:02d}.png ». "
                  "Ne fais rien d'autre.")
    return "\n".join(lignes), references


def prompt_image_comfy(film: Film, i: int | None = None, perso=None, lieu=None) -> str:
    """Prompt (anglais) pour un workflow d'images local, sans images de référence."""
    if perso is not None:
        return (f"character reference sheet, full body, three-quarter view, neutral pose, plain light grey "
                f"background, {perso.apparence or perso.description}. {film.style}")
    if lieu is not None:
        return f"establishing shot, no people, {lieu.apparence or lieu.description}. {film.style}"
    plan = film.plans[i]
    morceaux = [mise_en_place(film, plan), plan.image_prompt or plan.action]
    for p in _personnages_du_plan(film, plan):
        morceaux.append(f"what {p.nom} looks like: {p.apparence}")
    lieu = film.lieu(plan.lieu) if plan.lieu else None
    if lieu:
        morceaux.append(f"setting: {lieu.apparence}")
    morceaux.append(film.style)
    morceaux.append("Each character appears only once in the image")
    return ". ".join(m for m in morceaux if m)


def prompt_klein(film: Film, i: int, fiches: list) -> str:
    """Prompt de FLUX.2 Klein quand les fiches des personnages sont jointes (image 1, image 2…)."""
    plan = film.plans[i]
    refs = "; ".join(f"image {n} shows {p.nom}" for n, (p, _) in enumerate(fiches, 1))
    lieu = film.lieu(plan.lieu) if plan.lieu else None
    morceaux = [f"Reference images: {refs}. Create a completely NEW cinematic frame (not a character sheet, no grey "
                f"background): keep each character's exact appearance, face, colors and clothes from their reference "
                f"image, in a new pose that fits the scene",
                mise_en_place(film, plan), plan.image_prompt or plan.action]
    if lieu and lieu.apparence:
        morceaux.append(f"setting: {lieu.apparence}")
    morceaux += [film.style, "Each character appears only ONCE in the image: no duplicate, no twin, no copy of the "
                             "reference pose, no mirror reflection of the same character", "No text"]
    return ". ".join(m for m in morceaux if m)


def graphe_klein_reference(graphe_t2i: dict, references: list[str], prompt: str, largeur: int, hauteur: int,
                           graine: int, prefixe: str = "filmstudio/plan") -> dict:
    """Workflow API de FLUX.2 Klein avec images de référence, construit à partir du workflow texte → image
    officiel déjà installé (mêmes fichiers de modèles, mêmes pas et même guidage)."""
    def premier(classe, champ, defaut=None):
        for n in graphe_t2i.values():
            if n.get("class_type") == classe and not isinstance((n.get("inputs") or {}).get(champ), list):
                v = (n.get("inputs") or {}).get(champ)
                if v is not None:
                    return v
        return defaut
    unet, clip, vae = premier("UNETLoader", "unet_name"), premier("CLIPLoader", "clip_name"), premier("VAELoader", "vae_name")
    if not (unet and clip and vae):
        raise ErreurProduction("Workflow FLUX.2 Klein incomplet (modèles introuvables).")
    pas = int(premier("Flux2Scheduler", "steps", 4) or 4)
    cfg = float(premier("CFGGuider", "cfg", 1.0) or 1.0)
    g = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": unet, "weight_dtype": premier("UNETLoader", "weight_dtype", "default")}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": clip, "type": premier("CLIPLoader", "type", "flux2"),
                                                     "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": vae}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": prompt}},
        "5": ({"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": ""}} if cfg > 1
              else {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["4", 0]}}),
    }
    pos, neg = ["4", 0], ["5", 0]
    for n, ref in enumerate(references):
        b = 10 + n * 10
        g[str(b)] = {"class_type": "LoadImage", "inputs": {"image": ref}}
        # (fiches déjà réduites à ~1 mégapixel avant l'envoi : aucun nœud de redimensionnement, dont les
        #  entrées changent d'une version de ComfyUI à l'autre)
        g[str(b + 2)] = {"class_type": "VAEEncode", "inputs": {"pixels": [str(b), 0], "vae": ["3", 0]}}
        g[str(b + 3)] = {"class_type": "ReferenceLatent", "inputs": {"conditioning": pos, "latent": [str(b + 2), 0]}}
        g[str(b + 4)] = {"class_type": "ReferenceLatent", "inputs": {"conditioning": neg, "latent": [str(b + 2), 0]}}
        pos, neg = [str(b + 3), 0], [str(b + 4), 0]
    g.update({
        "90": {"class_type": "CFGGuider", "inputs": {"model": ["1", 0], "positive": pos, "negative": neg, "cfg": cfg}},
        "91": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": premier("KSamplerSelect", "sampler_name", "euler")}},
        "92": {"class_type": "Flux2Scheduler", "inputs": {"steps": pas, "width": largeur, "height": hauteur}},
        "93": {"class_type": "RandomNoise", "inputs": {"noise_seed": graine}},
        "94": {"class_type": "EmptyFlux2LatentImage", "inputs": {"width": largeur, "height": hauteur, "batch_size": 1}},
        "95": {"class_type": "SamplerCustomAdvanced", "inputs": {"noise": ["93", 0], "guider": ["90", 0], "sampler": ["91", 0],
                                                                 "sigmas": ["92", 0], "latent_image": ["94", 0]}},
        "96": {"class_type": "VAEDecode", "inputs": {"samples": ["95", 0], "vae": ["3", 0]}},
        "97": {"class_type": "SaveImage", "inputs": {"images": ["96", 0], "filename_prefix": prefixe}},
    })
    return g


def prompt_video(film: Film, plan: Plan) -> str:
    morceaux = [plan.mouvement or plan.action]
    persos = _personnages_du_plan(film, plan)
    if persos:
        morceaux.append("Characters: " + "; ".join(f"{p.nom}, {p.apparence}" for p in persos if p.apparence))
    lieu = film.lieu(plan.lieu) if plan.lieu else None
    if lieu and lieu.apparence:
        morceaux.append(f"Setting: {lieu.apparence}")
    if plan.camera:
        morceaux.append(f"Camera: {plan.camera}")
    morceaux.append(film.style)
    if film.mode_voix == "modele" and plan.repliques:
        dits = " ".join(f'{r.personnage} says in {film.langue}: "{r.texte}"' for r in plan.repliques)
        morceaux.append(dits)
    return ". ".join(m.strip().rstrip(".") for m in morceaux if m and m.strip()) + "."


def image_valide(chemin: Path | None) -> bool:
    """L'image existe et se décode entièrement (pas un fichier tronqué par une coupure)."""
    if not chemin or not chemin.is_file() or chemin.stat().st_size == 0:
        return False
    try:
        from PIL import Image
        with Image.open(chemin) as img:
            img.load()
            return img.width > 0 and img.height > 0
    except Exception:
        return False


def media_valide(chemin: Path | None) -> bool:
    """Le son ou la vidéo existe et ffmpeg en lit la durée."""
    if not chemin or not chemin.is_file() or chemin.stat().st_size == 0:
        return False
    try:
        return video.duree(chemin) > 0
    except Exception:
        return False


def fiche_publication(film: Film) -> str:
    """Titre, description et hashtags prêts à copier (écrits par l'IA avec le découpage)."""
    pub = film.publication or {}
    titre = pub.get("titre") or film.titre
    description = pub.get("description") or film.pitch or ""
    tags = list(pub.get("hashtags") or ["animation", "IA"])
    if film.short and not any(t.lower() == "shorts" for t in tags):
        tags.append("Shorts")
    hashtags = " ".join("#" + re.sub(r"\s+", "", t.lstrip("#")) for t in tags if t)
    return (f"TITRE\n{titre}\n\nDESCRIPTION\n{description}\n\n{hashtags}\n\n"
            "(Ajoutez ici vos liens : chaîne, dépôt GitHub, autres vidéos…)\n")


def duree_rendu(film: Film, plan: Plan, r: Reglages) -> float:
    d = plan.duree
    if film.mode_voix == "tts" and plan.duree_voix:
        d = max(d, plan.duree_voix)
    return round(min(max(d, 2.0), max(2.0, r.duree_max_plan)), 2)


# Répliques à peine plus longues que le rendu : la dernière image est prolongée au montage, sans que cela se voie
DEBORDEMENT_VOIX = 0.5


def morceaux_rendu(film: Film, plan: Plan, r: Reglages) -> list[float]:
    """Durées des rendus d'un plan. En général un seul ; si les répliques dépassent la durée maximale d'un rendu,
    plusieurs rendus de secondes entières qui s'enchaînent (chacun part de la dernière image du précédent)."""
    d = duree_rendu(film, plan, r)
    maxi = max(2, int(r.duree_max_plan))
    if film.mode_voix != "tts" or plan.duree_voix <= max(2.0, r.duree_max_plan) + DEBORDEMENT_VOIX:
        return [d]
    total = math.ceil(plan.duree_voix)
    n = math.ceil(total / maxi)
    return [float(total // n + (1 if k < total % n else 0)) for k in range(n)]


# ---------------------------------------------------------------------------
# La production
# ---------------------------------------------------------------------------
class Production:
    def __init__(self, film: Film, reglages: Reglages, etat: Callable[[str], None] | None = None,
                 arret: threading.Event | None = None, sauver: Callable[[], None] | None = None):
        self.film = film
        self.r = reglages
        self._etat = etat
        self.arret = arret or threading.Event()
        self._sauver = sauver or (lambda: film.enregistrer() if film.dossier else None)
        self._client: comfy.ClientComfy | None = None

    # -- utilitaires ---------------------------------------------------------------
    def etat(self, texte: str) -> None:
        if self._etat:
            self._etat(texte)

    def verifier_arret(self) -> None:
        if self.arret.is_set():
            raise Arrete()

    def sauver(self) -> None:
        self._sauver()

    @property
    def client(self) -> comfy.ClientComfy:
        if self._client is None:
            reconnecter = None
            if self.r.comfy_colab:
                from . import colab
                reconnecter = colab.DISTANT.rouvrir_tunnel
            self._client = comfy.ClientComfy(comfy_local.url_comfy(self.r), reconnecter)
        return self._client

    def relancer_comfy(self, message: str) -> None:
        """Après un incident : sur Colab, une simple coupure ne demande que de rouvrir le tunnel (ComfyUI et ses
        modèles restent chargés) ; un vrai plantage relance ComfyUI. Sur ce PC, ComfyUI est redémarré."""
        if self.r.comfy_colab and coupure(message):
            from . import colab
            with colab.DISTANT._verrou:
                colab.DISTANT._fermer_tunnel()      # rouvert (et vérifié) au prochain rendu
            return
        comfy_local.GESTIONNAIRE.arreter()

    def liberer_comfy(self) -> None:
        """Avant Qwen3-TTS ou Ollama : rend la mémoire prise par ComfyUI.

        LTX-2.5 et son encodeur de texte pèsent plus de 30 Go : même « vidés » de la carte graphique, ils
        restent en mémoire vive et Windows se met à utiliser le disque (tout devient très lent). Le ComfyUI
        démarré par Film Studio est donc arrêté (il redémarrera tout seul pour les vidéos) ; celui que
        vous avez lancé vous-même est seulement prié de vider sa mémoire.

        Sur Google Colab, ComfyUI ne prend pas la mémoire de ce PC : il reste prêt pour la suite."""
        if self.r.comfy_colab:
            return
        if comfy_local.GESTIONNAIRE.actif:
            self.etat("Arrêt de ComfyUI pour libérer la mémoire avant les voix…")
            comfy_local.GESTIONNAIRE.arreter()
        elif self.r.comfy_liberer_vram:
            self.client.liberer()

    def comfy_pret(self) -> comfy.ClientComfy:
        """ComfyUI prêt à rendre : démarré par Film Studio s'il ne répond pas (si c'est permis)."""
        try:
            comfy_local.GESTIONNAIRE.assurer(self.r, self.etat, self.arret)
        except comfy_local.Arrete:
            raise Arrete() from None
        except comfy_local.ErreurComfyLocal as e:
            raise comfy.ErreurComfy(str(e)) from None
        return self.client

    def _attente_comfy(self, quoi: str):
        def attente(secondes, position):
            file = "" if position in (0, None) else f" (en file d'attente : {position})"
            self.etat(f"{quoi} : ComfyUI calcule… {int(secondes // 60)} min {int(secondes % 60):02d} s{file}")
        return attente

    # -- images (fiches et premières images) ------------------------------------------
    def _fiche_depuis_photo(self, perso, photo: Path, dossier: Path, libelle: str, b: Bilan) -> Path:
        """Fiche d'un personnage venu d'Influenceurs IA Studio : redessinée dans le style du film d'après sa
        photo (ChatGPT avec la photo jointe, ou FLUX.2 Klein en local). Sans moyen de la redessiner, la photo
        elle-même sert de fiche."""
        consigne = (f"Draw exactly the person of the attached photo (same face, age, skin tone, hair), as a "
                    f"character reference sheet in the film's style: {self.film.style}. ")
        if self.r.moteur_images == "chatgpt":
            return self._dessiner_sans_doublon(
                f"perso_{perso.id}", dossier, libelle,
                prompt_reference_personnage(self.film, perso).replace("$imagegen ", "$imagegen " + consigne, 1),
                prompt_image_comfy(self.film, perso=perso), [photo], "carre", attendus=1, b=b, personnages=[perso])
        if self._klein_workflow() is not None:
            pk = (f"Image 1 is a photo of {perso.nom}. " + consigne +
                  f"Full body, neutral pose, plain light grey background, {perso.apparence}. Only ONE person. No text")
            try:
                return self._dessiner_sans_doublon(
                    f"perso_{perso.id}", dossier, libelle, "", prompt_image_comfy(self.film, perso=perso), [], "carre",
                    attendus=1, b=b, personnages=[perso], fiches_klein=[(perso, photo)], prompt_klein_=pk)
            except (comfy.ErreurComfy, ErreurProduction):
                pass
        cible = dossier / f"perso_{perso.id}{photo.suffix.lower()}"
        shutil.copyfile(photo, cible)
        b.faits.append(f"{perso.nom} : la photo d'Influenceurs IA Studio sert de fiche")
        return cible

    def _klein_workflow(self):
        """Le workflow FLUX.2 Klein installé (texte → image), si les fiches peuvent lui être jointes."""
        if self.r.moteur_images != "comfyui" or not self.r.klein_fiches or getattr(self, "_klein_ko", None):
            return None
        if "FLUX.2_Klein_4B" not in comfy.lister_workflows("image"):
            return None
        try:
            return comfy.charger_workflow("FLUX.2_Klein_4B")
        except Exception:
            return None

    def _dessiner_klein(self, cle: str, dossier: Path, libelle: str, wf, prompt: str, fiches: list) -> Path:
        client = self.comfy_pret()
        largeur, hauteur = comfy.arrondir(self.film.largeur, 16), comfy.arrondir(self.film.hauteur, 16)
        from PIL import Image
        tmp = self.film.sous_dossier("_fiches_klein")
        noms = []
        for p, f in fiches:              # fiche réduite à ~1 mégapixel, côtés multiples de 16
            with Image.open(f) as im:
                im = im.convert("RGB")
                k = min(1.0, (1_000_000 / (im.width * im.height)) ** 0.5)
                w, h = max(16, int(im.width * k) // 16 * 16), max(16, int(im.height * k) // 16 * 16)
                cible = tmp / f"{Path(f).stem}_{w}x{h}.png"
                if not cible.exists():
                    im.resize((w, h), Image.LANCZOS).save(cible)
            noms.append(client.envoyer_image(cible))
        graphe = graphe_klein_reference(wf.graphe, noms, prompt, largeur, hauteur, random.randint(1, 2**31 - 1))
        self.etat(f"{libelle} : FLUX.2 Klein part des fiches de " + ", ".join(p.nom for p, _ in fiches) + "…")
        try:
            pid = client.lancer(graphe)
            entree = client.attendre(pid, self.r.comfy_delai_minutes * 60, self.arret, self._attente_comfy(libelle))
        except comfy.Arrete:
            raise Arrete() from None
        fichiers = client.fichiers_produits(entree, "image")
        if not fichiers:
            raise ErreurProduction("FLUX.2 Klein n'a produit aucune image.")
        f = client.telecharger(fichiers[0], dossier / f"{cle}{Path(fichiers[0]['filename']).suffix.lower()}")
        if f.suffix.lower() != ".png":
            final = dossier / f"{cle}.png"
            video.ajuster_image(f, final, largeur, hauteur)
            f.unlink(missing_ok=True)
            f = final
        return f

    def _dessiner(self, cle: str, dossier: Path, libelle: str, prompt_chatgpt: str, prompt_local: str,
                  references: list[Path], format_image: str, fiches_klein: list | None = None,
                  prompt_klein_: str = "") -> Path:
        moteur = self.r.moteur_images
        if moteur == "comfyui" and fiches_klein and prompt_klein_:
            wf_klein = self._klein_workflow()
            if wf_klein is not None:
                try:
                    return self._dessiner_klein(cle, dossier, libelle, wf_klein, prompt_klein_, fiches_klein)
                except Arrete:
                    raise
                except Exception as e:
                    if "validation" not in str(e).lower() and "klein" not in str(e).lower():
                        raise              # incident passager (ComfyUI arrêté…) : reprise habituelle
                    # workflow refusé par cette version de ComfyUI : on n'insiste pas, images sans fiches
                    self._klein_ko = str(e).splitlines()[0][:160]
                    self.etat(f"FLUX.2 Klein avec fiches refusé ({self._klein_ko}) : images faites sans fiches")
        if moteur == "chatgpt":
            def attente(s):
                self.etat(f"{libelle} : ChatGPT dessine… {int(s)} s")
            try:
                return forfait.generer_image_codex(prompt_chatgpt, cle, dossier, self.r, references, attente, self.arret)
            except forfait.Arrete:
                raise Arrete() from None
        if moteur == "comfyui":
            if not self.r.comfy_workflow_image:
                raise ErreurProduction("« Images : ComfyUI (local) » est choisi, mais aucun workflow d'images n'est "
                                       "installé (le workflow LTX-2.5 ne fait que les vidéos). Choisissez « Images : "
                                       "ChatGPT » dans l'onglet Production, ou importez un workflow d'images dans "
                                       "Réglages → ComfyUI.")
            wf = comfy.charger_workflow(self.r.comfy_workflow_image)
            self.comfy_pret()
            largeur, hauteur = {"carre": (1024, 1024)}.get(format_image, (self.film.largeur, self.film.hauteur))
            try:
                fichier, _ = self.client.rendre(wf, dossier / f"{cle}.png", prompt_local, self.film.negatif,
                                                largeur=largeur, hauteur=hauteur,
                                                delai=self.r.comfy_delai_minutes * 60, arret=self.arret,
                                                attente=self._attente_comfy(libelle))
            except comfy.Arrete:
                raise Arrete() from None
            if fichier.suffix.lower() != ".png":
                final = dossier / f"{cle}.png"
                video.ajuster_image(fichier, final, *video.infos(fichier)["taille"] or (largeur, hauteur))
                fichier.unlink(missing_ok=True)
                fichier = final
            return fichier
        raise ErreurProduction("Moteur d'images « Mes propres images » : importez les images vous-même "
                               "(bouton « Importer… »).")

    def _dessiner_sans_doublon(self, cle: str, dossier: Path, libelle: str, prompt_chatgpt: str, prompt_local: str,
                               references: list[Path], format_image: str, attendus: int | None = None,
                               fiches: list[Path] | None = None, b: Bilan | None = None, essais: int = 3,
                               personnages: list | None = None, fiches_klein: list | None = None,
                               prompt_klein_: str = "") -> Path:
        """Comme _dessiner, puis vérifie qu'aucun personnage n'est dessiné deux fois (visages comparés entre eux
        et avec les fiches de référence). Sinon : nouvelle image avec une consigne explicite, 3 essais au plus."""
        f = self._dessiner(cle, dossier, libelle, prompt_chatgpt, prompt_local, references, format_image,
                           fiches_klein, prompt_klein_)
        juge = (lambda chemin: self._juge_doublon(chemin, personnages or [], libelle)) if self._claude_dispo() else None
        for essai in range(2, essais + 1):
            raison = doublons.doublon(f, fiches or [], attendus, juge)
            if not raison:
                break
            self.etat(f"{libelle} : {raison} → nouvelle image (essai {essai}/{essais})")
            if b is not None:
                b.faits.append(f"{libelle} : {raison}, image refaite")
            f = self._dessiner(cle, dossier, libelle, prompt_chatgpt.replace(
                "$imagegen ", "$imagegen " + doublons.CONSIGNE_FR + "\n", 1),
                doublons.CONSIGNE_EN + prompt_local, references, format_image, fiches_klein,
                (doublons.CONSIGNE_EN + prompt_klein_) if prompt_klein_ else "")
        return f

    def _claude_dispo(self) -> bool:
        if getattr(self, "_claude_ok", None) is None:
            self._claude_ok = bool(forfait.trouver("claude", self.r.claude_commande))
        return self._claude_ok

    def _juge_doublon(self, chemin: Path, personnages: list, libelle: str) -> str | None:
        """Claude regarde l'image : le même personnage est-il dessiné deux fois ? (cas douteux seulement)"""
        prevus = "\n".join(f"- {p.nom} : {p.apparence or p.description}" for p in personnages) or "- (non précisé)"
        question = ("Cette image est la première image d'un plan de film. Personnages prévus dans le plan :\n"
                    f"{prevus}\n\n"
                    "Question : une même personne est-elle représentée DEUX fois (ou plus) dans l'image ? "
                    "Compte comme un doublon : même visage, même coiffure, mêmes vêtements, même s'il est vu sous un "
                    "autre angle, à un autre âge ou dans une autre pose. Ce n'est PAS un doublon : deux personnages "
                    "différents prévus dans le plan, un reflet dans un miroir voulu par la scène.\n"
                    'Réponds UNIQUEMENT en JSON : {"double": true ou false, "raison": "explication très courte en français"}')
        self.etat(f"{libelle} : Claude vérifie qu'aucun personnage n'est en double…")
        try:
            rep = forfait.regarder_image_claude(chemin, question, self.r)
            m = re.search(r"\{.*\}", rep, re.S)
            d = json.loads(m.group(0)) if m else {}
        except Exception:
            return None                   # jamais bloquant : sans avis de Claude, l'image est gardée
        if d.get("double") is True:
            return "même personnage en double (" + str(d.get("raison") or "vu par Claude")[:120] + ")"
        return None

    def _erreur_image(self, e: Exception, b: Bilan) -> bool:
        """Après l'échec d'une image dessinée par ComfyUI : True s'il faut arrêter l'étape.

        ComfyUI injoignable, planté ou à court de mémoire : on le redémarre et on reprendra plus tard.
        Réglage manquant (workflow, modèle absent) : inutile d'insister. Sinon, l'image suivante est tentée."""
        message = str(e)
        if isinstance(e, comfy.ErreurComfy) and incident_comfy(message):
            b.reprise = max(b.reprise, delai_incident(message))
            self.relancer_comfy(message)
            return True
        bas = message.lower()
        return isinstance(e, ErreurProduction) or any(m in bas for m in (
            "aucun workflow", "n'indique pas", "not in list", "importez", "value_not_in_list"))

    def references(self, forcer: bool = False, personnages: list[str] | None = None,
                   lieux: list[str] | None = None) -> Bilan:
        """Fiches de référence des personnages et des lieux (celles qui manquent, ou toutes si forcer)."""
        b = Bilan()
        dossier = self.film.sous_dossier("references")
        taches = []
        for p in self.film.personnages:
            if personnages is not None and p.id not in personnages:
                continue
            if forcer or not (p.image and self.film.chemin(p.image).exists()):
                taches.append(("perso", p))
        for l in self.film.lieux:
            if lieux is not None and l.id not in lieux:
                continue
            if forcer or not (l.image and self.film.chemin(l.image).exists()):
                taches.append(("lieu", l))
        for n, (genre, el) in enumerate(taches, 1):
            self.verifier_arret()
            libelle = f"Référence {n}/{len(taches)} ({el.nom})"
            try:
                photo = self.film.chemin(el.photo) if genre == "perso" and getattr(el, "photo", "") else None
                if photo is not None and photo.exists():
                    f = self._fiche_depuis_photo(el, photo, dossier, libelle, b)
                elif genre == "perso":
                    f = self._dessiner_sans_doublon(
                        f"perso_{el.id}", dossier, libelle, prompt_reference_personnage(self.film, el),
                        prompt_image_comfy(self.film, perso=el), [], "carre", attendus=1, b=b, personnages=[el])
                else:
                    f = self._dessiner(f"lieu_{el.id}", dossier, libelle, prompt_reference_lieu(self.film, el),
                                       prompt_image_comfy(self.film, lieu=el), [], "film")
            except forfait.ErreurForfait as e:
                b.problemes.append(f"{el.nom} : {e}")
                b.reprise = max(b.reprise, e.reprise)
                if e.bloquante:
                    break
                continue
            except (comfy.ErreurComfy, ErreurProduction, video.ErreurVideo) as e:
                b.problemes.append(f"{el.nom} : {e}")
                if self._erreur_image(e, b):
                    break
                continue
            el.image = self.film.relatif(f)
            self.sauver()
            b.faits.append(f"Référence dessinée : {el.nom}")
        return b

    def images(self, indices: list[int] | None = None, forcer: bool = False) -> Bilan:
        """Premières images des plans (sauf les plans enchaînés, qui partent du plan précédent)."""
        b = Bilan()
        indices = list(range(len(self.film.plans))) if indices is None else indices
        dossier = self.film.sous_dossier("images")
        a_faire = [i for i in indices if not self.film.plans[i].enchainer
                   and (forcer or not (self.film.plans[i].image and self.film.chemin(self.film.plans[i].image).exists()))]
        for n, i in enumerate(a_faire, 1):
            self.verifier_arret()
            plan = self.film.plans[i]
            prompt, refs = prompt_image_plan(self.film, i)
            libelle = f"Image {n}/{len(a_faire)} (plan {i + 1})"
            persos = [p for p in _personnages_du_plan(self.film, plan)]
            fiches = [self.film.chemin(p.image) for p in persos if p.image and self.film.chemin(p.image).exists()]
            # FLUX.2 Klein peut partir des fiches (1 ou 2 personnages) : visages et costumes gardés d'un plan à l'autre
            fk = [(p, self.film.chemin(p.image)) for p in persos if p.image and self.film.chemin(p.image).exists()]
            fk = fk if 1 <= len(fk) == len(persos) <= 2 else []
            try:
                f = self._dessiner_sans_doublon(f"plan_{i + 1:02d}", dossier, libelle, prompt,
                                                prompt_image_comfy(self.film, i), refs, "film",
                                                attendus=len(persos), fiches=fiches, b=b, personnages=persos,
                                                fiches_klein=fk, prompt_klein_=prompt_klein(self.film, i, fk) if fk else "")
            except forfait.ErreurForfait as e:
                b.problemes.append(f"Plan {i + 1} : {e}")
                b.reprise = max(b.reprise, e.reprise)
                if e.bloquante:
                    break
                continue
            except (comfy.ErreurComfy, ErreurProduction, video.ErreurVideo) as e:
                b.problemes.append(f"Plan {i + 1} : {e}")
                if self._erreur_image(e, b):
                    break
                continue
            plan.image = self.film.relatif(f)
            self.sauver()
            b.faits.append(f"Première image du plan {i + 1}")
        if getattr(self, "_klein_ko", None) and not getattr(self, "_klein_signale", False):
            self._klein_signale = True
            b.faits.append(f"FLUX.2 Klein avec fiches refusé par ComfyUI ({self._klein_ko}) : "
                           "premières images faites avec le workflow habituel")
        return b

    # -- voix ----------------------------------------------------------------------
    def voix(self, indices: list[int] | None = None, forcer: bool = False) -> Bilan:
        b = Bilan()
        if self.film.mode_voix != "tts":
            return b
        indices = list(range(len(self.film.plans))) if indices is None else indices
        if not any(self.film.plans[i].repliques for i in indices):
            return b
        self.liberer_comfy()
        try:
            problemes = voix.generer_plans(self.film, indices, self.r, self.etat, self.arret, forcer)
        except tts.Annule:
            raise Arrete() from None
        except tts.ErreurTTS as e:
            b.problemes.append(str(e))
            b.reprise = DELAIS_REPRISE["voix"]
            return b
        self.sauver()
        b.problemes += problemes
        b.faits.append("Voix prêtes" + (" (avec des manques)" if problemes else ""))
        return b

    # -- vidéos -----------------------------------------------------------------------
    def image_de_depart(self, i: int) -> Path:
        plan = self.film.plans[i]
        dossier = self.film.sous_dossier("images")
        if plan.enchainer and i > 0:
            precedent = self.film.plans[i - 1].prise
            if precedent and self.film.chemin(precedent.fichier).exists():
                self.etat(f"Plan {i + 1} : reprise de la dernière image du plan {i}…")
                return video.derniere_image(self.film.chemin(precedent.fichier), dossier / f"plan_{i + 1:02d}_suite.png")
            if not (plan.image and self.film.chemin(plan.image).exists()):
                raise ErreurProduction(f"Plan {i + 1} : il s'enchaîne au plan {i}, qui n'a pas encore de vidéo. "
                                       f"Rendez d'abord le plan {i}.")
        if not (plan.image and self.film.chemin(plan.image).exists()):
            raise ErreurProduction(f"Plan {i + 1} : pas de première image. Dessinez-la ou importez-la.")
        return self.film.chemin(plan.image)

    def _rendre_plan(self, wf, destination: Path, plan: Plan, depart: Path, morceaux: list[float],
                     libelle: str) -> tuple[Path, int]:
        """Rend un plan, en un ou plusieurs rendus enchaînés puis collés."""
        def rendre(cible, image, duree, quoi):
            return self.client.rendre(
                wf, cible, prompt_video(self.film, plan), self.film.negatif, image, duree, self.film.fps,
                self.film.largeur, self.film.hauteur, delai=self.r.comfy_delai_minutes * 60, arret=self.arret,
                attente=self._attente_comfy(quoi))
        if len(morceaux) == 1:
            return rendre(destination, depart, morceaux[0], libelle)
        clips, graine = [], 0
        suite = destination.with_name(f"_{destination.stem}_suite.png")
        try:
            for k, duree in enumerate(morceaux, 1):
                cible = destination.with_name(f"_{destination.stem}_{k}.mp4")
                f, g = rendre(cible, depart, duree, f"{libelle}, rendu {k}/{len(morceaux)}")
                graine = graine or g
                clips.append(f)
                if k < len(morceaux):
                    depart = video.derniere_image(f, suite)
            return video.coller(clips, destination), graine
        finally:
            for f in [*clips, suite]:
                f.unlink(missing_ok=True)

    def videos(self, indices: list[int] | None = None, nouvelle_prise: bool = False) -> Bilan:
        """Rend les plans avec ComfyUI. Sans `nouvelle_prise`, seuls les plans sans vidéo sont rendus."""
        b = Bilan()
        indices = list(range(len(self.film.plans))) if indices is None else sorted(indices)
        a_faire = [i for i in indices if nouvelle_prise or not (self.film.plans[i].prise and
                                                                 self.film.chemin(self.film.plans[i].prise.fichier).exists())]
        if not a_faire:
            return b
        wf = comfy.charger_workflow(self.r.comfy_workflow_video)
        if wf.genre != "video":
            raise ErreurProduction(f"Le workflow « {wf.nom} » produit des images, pas des vidéos.")
        tts.liberer()  # rend la mémoire vidéo à ComfyUI
        try:
            self.comfy_pret()
        except comfy.ErreurComfy as e:
            b.problemes.append(str(e))
            if incident_comfy(str(e)):
                b.reprise = delai_incident(str(e))
            return b
        dossier = self.film.sous_dossier("clips")
        for n, i in enumerate(a_faire, 1):
            self.verifier_arret()
            plan = self.film.plans[i]
            try:
                depart = self.image_de_depart(i)
            except (ErreurProduction, video.ErreurVideo) as e:
                b.problemes.append(str(e))
                continue
            envoi = video.ajuster_image(depart, dossier / f"_depart_{i + 1:02d}.png", self.film.largeur, self.film.hauteur)
            morceaux = morceaux_rendu(self.film, plan, self.r)
            d = sum(morceaux)
            numero = len(plan.prises) + 1
            destination = dossier / f"plan_{i + 1:02d}_prise_{numero}.mp4"
            libelle = f"Vidéo {n}/{len(a_faire)} (plan {i + 1}, {d:g} s" + (
                f" en {len(morceaux)} rendus)" if len(morceaux) > 1 else ")")
            self.etat(f"{libelle} : envoi à ComfyUI…")
            debut = time.time()
            try:
                fichier, graine = self._rendre_plan(wf, destination, plan, envoi, morceaux, libelle)
            except comfy.Arrete:
                raise Arrete() from None
            except comfy.ErreurComfy as e:
                b.problemes.append(f"Plan {i + 1} : {e}")
                if incident_comfy(str(e)):
                    # ComfyUI planté ou à court de mémoire : on le redémarre et on reprendra ce plan
                    b.reprise = max(b.reprise, delai_incident(str(e)))
                    self.relancer_comfy(str(e))
                    break
                continue
            except video.ErreurVideo as e:
                b.problemes.append(f"Plan {i + 1} : {e}")
                continue
            finally:
                envoi.unlink(missing_ok=True)
            try:
                d_reelle = video.duree(fichier)
            except video.ErreurVideo:
                d_reelle = d
            plan.prises.append(Prise(self.film.relatif(fichier), graine, round(d_reelle, 2),
                                     time.strftime("%Y-%m-%d %H:%M")))
            plan.prise_choisie = len(plan.prises) - 1
            self.sauver()
            b.faits.append(f"Plan {i + 1} rendu en {int(time.time() - debut)} s (prise {numero})")
        return b

    # -- montage ---------------------------------------------------------------------
    def exporter(self, destination: str | Path | None = None) -> tuple[Path, Bilan]:
        b = Bilan()
        plans = [(i, p) for i, p in enumerate(self.film.plans) if p.prise and self.film.chemin(p.prise.fichier).exists()]
        manquants = [i + 1 for i, p in enumerate(self.film.plans) if (i, p) not in plans]
        if not plans:
            raise ErreurProduction("Aucun plan n'a encore de vidéo : rien à monter.")
        if manquants:
            b.problemes.append("Plans sans vidéo, laissés de côté : " + ", ".join(map(str, manquants)))
        export = self.film.sous_dossier("export")
        montage = export / "_montage"
        montage.mkdir(exist_ok=True)
        clips, srt, t = [], [], 0.0
        for n, (i, plan) in enumerate(plans, 1):
            self.verifier_arret()
            self.etat(f"Montage : plan {n} sur {len(plans)}…")
            voix_plan = None
            if self.film.mode_voix == "tts" and plan.voix and self.film.chemin(plan.voix).exists():
                voix_plan = self.film.chemin(plan.voix)
            sortie = montage / f"plan_{i + 1:02d}.mp4"
            d = video.habiller_clip(self.film.chemin(plan.prise.fichier), sortie, self.film.largeur,
                                    self.film.hauteur, self.film.fps, voix_plan, self.film.son_modele,
                                    self.film.volume_modele)
            clips.append(sortie)
            if voix_plan:
                srt += [(t + a, t + z, texte) for a, z, texte in plan.sous_titres]
            elif self.film.mode_voix == "modele":
                srt += [(t + 0.3, t + d - 0.2, f"{r.texte}") for r in plan.repliques[:1]]
            t += d
        nom = identifiant(self.film.titre, longueur=60) or "film"
        destination = Path(destination) if destination else export / f"{nom}.mp4"
        self.etat("Montage : assemblage, musique et niveau sonore…")
        musique = self.film.chemin(self.film.musique) if self.film.musique else None
        if musique and not musique.exists():
            b.problemes.append(f"Musique introuvable : {musique}")
            musique = None
        video.assembler(clips, destination, musique, self.film.volume_musique)
        for c in clips:
            c.unlink(missing_ok=True)
        try:
            montage.rmdir()
        except OSError:
            pass
        if srt:
            video.ecrire_srt(srt, destination.with_suffix(".srt"))
            if self.film.sous_titres_incrustes:
                self.etat("Montage : sous-titres incrustés mot à mot…")
                from . import sous_titres
                temp = destination.with_name(destination.stem + "_st.mp4")
                sous_titres.incruster(destination, srt, temp, self.film.largeur, self.film.hauteur, self.film.fps, t)
                temp.replace(destination)
        fiche = destination.with_name(destination.stem + "_publication.txt")
        fiche.write_text(fiche_publication(self.film), encoding="utf-8")
        b.faits.append(f"Film exporté : {destination.name} ({int(t // 60)} min {int(t % 60):02d} s)")
        if self.film.short and t > 60:
            b.problemes.append(f"Le Short dure {t:.0f} s : YouTube le classera peut-être comme vidéo normale "
                               "au-delà de 60 s. Raccourcissez des plans.")
        return destination, b

    # -- tout ------------------------------------------------------------------------
    def tout(self, exporter: bool = True, reprise_auto: bool = True) -> tuple[Path | None, Bilan]:
        """Tout produire. Un incident passager (quota ChatGPT, ComfyUI planté, coupure réseau) n'arrête pas
        la production : on attend, puis on reprend là où on en était."""
        debut = time.monotonic()
        faits: list[str] = []
        controle = self.controler()
        if controle.problemes:
            faits.append(f"Contrôle des fichiers : {len(controle.problemes)} anomalie(s) corrigée(s), "
                         "les éléments concernés sont refaits")
            faits += ["  • " + x for x in controle.problemes]
        else:
            faits.append("Contrôle des fichiers : tout ce qui est déjà fait est intact")
        sans_progres = 0
        while True:
            avant = self.avancement()
            chemin, b = self._tout_une_fois(exporter)
            faits += b.faits
            if not (reprise_auto and b.reprise and b.problemes):
                b.faits = faits
                b.reprise = 0
                return chemin, self._verifier_fin(b)
            sans_progres = 0 if self.avancement() != avant else sans_progres + 1
            longue = b.reprise >= 600   # attente d'un quota : pas de limite sur le nombre d'essais
            if (sans_progres >= REPRISES_SANS_PROGRES and not longue) or \
                    time.monotonic() - debut + b.reprise > HEURES_MAX_REPRISE * 3600:
                b.faits = faits
                b.problemes.append("Reprise automatique abandonnée : l'incident se répète.")
                b.reprise = 0
                return chemin, self._verifier_fin(b)
            attente = b.reprise
            if sans_progres >= 2 and not longue:   # rien n'avance : on laisse plus de temps à l'incident
                attente = max(attente, min(ATTENTE_MAX_SANS_PROGRES, b.reprise * 2 ** (sans_progres - 1)))
            faits.append(f"Reprise automatique après un incident : {b.problemes[0].splitlines()[0][:140]}")
            self._patienter(attente, b.problemes[0].splitlines()[0][:80])

    # -- contrôle après interruption -------------------------------------------------
    def controler(self) -> Bilan:
        """Vérifie les fichiers déjà fabriqués (utile après une coupure : un fichier peut être resté
        à moitié écrit). Les images, voix et vidéos abîmées sont mises de côté dans « _abimes » et
        seront refaites ; les références vers des fichiers disparus sont effacées."""
        b = Bilan()
        f = self.film
        abimes = []

        def ecarter(rel: str) -> None:
            source = f.chemin(rel)
            if source.exists():
                dossier = f.sous_dossier("_abimes")
                cible = dossier / f"{time.strftime('%Y%m%d-%H%M%S')}_{source.name}"
                try:
                    source.replace(cible)
                except OSError:
                    source.unlink(missing_ok=True)
            abimes.append(Path(rel).name)

        self.etat("Contrôle des fichiers déjà fabriqués…")
        for el in f.personnages + f.lieux:
            if el.image and not image_valide(f.chemin(el.image)):
                ecarter(el.image) if f.chemin(el.image).exists() else None
                b.problemes.append(f"Fiche de {el.nom} absente ou abîmée : elle sera redessinée")
                el.image = ""
        for i, plan in enumerate(f.plans):
            self.verifier_arret()
            if plan.image and not image_valide(f.chemin(plan.image)):
                ecarter(plan.image) if f.chemin(plan.image).exists() else None
                if not plan.enchainer:
                    b.problemes.append(f"Plan {i + 1} : première image absente ou abîmée, elle sera redessinée")
                plan.image = ""
            if plan.voix and not media_valide(f.chemin(plan.voix)):
                ecarter(plan.voix) if f.chemin(plan.voix).exists() else None
                b.problemes.append(f"Plan {i + 1} : voix absente ou abîmée, elle sera régénérée")
                plan.voix, plan.empreinte_voix = "", ""
            bonnes = []
            for prise in plan.prises:
                if media_valide(f.chemin(prise.fichier)):
                    bonnes.append(prise)
                else:
                    ecarter(prise.fichier) if f.chemin(prise.fichier).exists() else None
                    b.problemes.append(f"Plan {i + 1} : vidéo {Path(prise.fichier).name} absente ou abîmée, "
                                       "le plan sera rendu à nouveau")
            if len(bonnes) != len(plan.prises):
                choisie = plan.prise
                plan.prises = bonnes
                plan.prise_choisie = bonnes.index(choisie) if choisie in bonnes else len(bonnes) - 1
        if b.problemes:
            self.sauver()
        return b

    def images_manquantes(self) -> tuple[list[str], list[int]]:
        """Fiches (noms) et premières images (numéros de plan) qui n'existent pas encore sur le disque.
        Les plans enchaînés n'ont pas besoin d'image : ils partent de la fin du plan précédent."""
        f = self.film

        def existe(rel):
            return bool(rel) and f.chemin(rel).exists()
        fiches = [x.nom for x in f.personnages + f.lieux if not existe(x.image)]
        plans = [i + 1 for i, p in enumerate(f.plans) if not p.enchainer and not existe(p.image)]
        return fiches, plans

    def verification_images(self) -> tuple[bool, str]:
        fiches, plans = self.images_manquantes()
        if not fiches and not plans:
            n = sum(not p.enchainer for p in self.film.plans)
            return True, f"Vérification : toutes les images sont là ({len(self.film.personnages) + len(self.film.lieux)} fiches, {n} premières images)"
        morceaux = []
        if fiches:
            morceaux.append("fiches " + ", ".join(fiches))
        if plans:
            morceaux.append("plans " + ", ".join(map(str, plans)))
        return False, "Images manquantes : " + " ; ".join(morceaux)

    def _verifier_fin(self, b: Bilan) -> Bilan:
        """Dernier contrôle : chaque plan a-t-il son image et sa vidéo ?"""
        if self.r.moteur_images != "manuel":
            ok, message = self.verification_images()
            if not ok and not any(x.startswith("Images manquantes") for x in b.problemes[-3:]):
                b.problemes.append(message)
        sans = [i + 1 for i, p in enumerate(self.film.plans) if not (p.prise and self.film.chemin(p.prise.fichier).exists())]
        if sans:
            b.problemes.append("Vérification : plans sans vidéo : " + ", ".join(map(str, sans)))
        else:
            b.faits.append(f"Vérification : les {len(self.film.plans)} plans ont leur vidéo")
        return b

    def avancement(self) -> tuple:
        """Ce qui est déjà fabriqué (pour savoir si une passe a fait avancer le film)."""
        f = self.film

        def existe(rel):
            return bool(rel) and f.chemin(rel).exists()
        return (sum(existe(x.image) for x in f.personnages + f.lieux), sum(existe(p.image) for p in f.plans),
                sum(existe(p.voix) for p in f.plans), sum(len(p.prises) for p in f.plans))

    def _patienter(self, secondes: float, raison: str) -> None:
        fin = time.monotonic() + secondes
        while True:
            reste = fin - time.monotonic()
            if reste <= 0:
                return
            self.verifier_arret()
            minutes, sec = divmod(int(reste), 60)
            self.etat(f"Incident passager ({raison}) : reprise automatique dans {minutes} min {sec:02d} s…")
            self.arret.wait(min(1.0, reste))

    def _tout_une_fois(self, exporter: bool = True) -> tuple[Path | None, Bilan]:
        """Une passe de production, étape par étape. Une étape qui n'a pas entièrement réussi ARRÊTE la passe :
        on ne rend pas de vidéos tant que toutes les images ne sont pas là, on ne monte pas tant que tous les
        plans ne sont pas rendus. La reprise automatique refait ensuite l'étape en échec."""
        b = Bilan()
        if self.r.moteur_images != "manuel":
            b.ajouter(self.references())
            if not b.reprise:
                b.ajouter(self.images())
            ok, message = self.verification_images()
            if ok:
                b.faits.append(message)
            else:
                b.problemes.append(message + " — étape suivante en attente (nouvel essai automatique)")
                b.reprise = b.reprise or DELAI_IMAGES_MANQUANTES
                return None, b
        bv = self.voix()
        b.ajouter(bv)
        if bv.problemes:
            b.problemes.append("Voix incomplètes — rendu des vidéos en attente (nouvel essai automatique)")
            b.reprise = b.reprise or DELAI_IMAGES_MANQUANTES
            return None, b
        b.ajouter(self.videos())
        complet = all(p.prise for p in self.film.plans)
        if not complet:
            manque = [str(i + 1) for i, p in enumerate(self.film.plans) if not p.prise]
            b.problemes.append(f"Plans sans vidéo : {', '.join(manque[:30])}{'…' if len(manque) > 30 else ''} — "
                               "montage en attente (nouvel essai automatique)")
            b.reprise = b.reprise or DELAI_IMAGES_MANQUANTES
            return None, b
        if exporter:
            chemin, b2 = self.exporter()
            b.ajouter(b2)
            return chemin, b
        return None, b
