"""Test de vitesse : le même plan rendu à plusieurs durées, pour choisir la durée maximale d'un plan.

Quand un plan ne tient plus dans la mémoire de la carte graphique, ComfyUI déborde sur la mémoire vive et
chaque seconde de vidéo coûte beaucoup plus cher. Le test mesure ce seuil sur votre machine.

Un premier rendu très court charge les modèles : il n'est pas compté. Tous les rendus partagent la même image,
le même prompt et la même graine ; la graine change d'un test à l'autre, car ComfyUI ressortirait sinon
instantanément les résultats du test précédent.
"""
from __future__ import annotations

import random
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import comfy, tts, video
from .config import dossier_config
from .production import Arrete, ErreurProduction, Production, prompt_video
from .projet import Film, Plan

DUREES_PROPOSEES = (5, 8, 10, 12, 15)
DUREES_COCHEES = (10, 12)
DUREE_CHAUFFE = 2
TOLERANCE = 1.15      # durée conseillée : la plus longue dont la seconde de vidéo coûte au plus 15 % de plus
PROMPT = ("The camera slowly pushes in, soft light shifts across the scene, light mist drifts from left to right, "
          "smooth continuous motion")


def dossier_essais() -> Path:
    return dossier_config() / "test_vitesse"


@dataclass
class Mesure:
    duree: int                 # durée demandée
    temps: float = 0.0         # secondes de calcul
    duree_reelle: float = 0.0  # durée du clip obtenu
    fichier: str = ""
    erreur: str = ""

    @property
    def cout(self) -> float:
        """Secondes de calcul par seconde de vidéo."""
        return self.temps / (self.duree_reelle or self.duree)


@dataclass
class Resultat:
    machine: str = ""
    taille: str = ""
    workflow: str = ""
    mesures: list[Mesure] = field(default_factory=list)

    @property
    def reussies(self) -> list[Mesure]:
        return [m for m in self.mesures if not m.erreur]

    def conseil(self) -> int | None:
        """La plus longue durée qui reste rapide (None s'il n'y a pas deux durées à comparer)."""
        if not self.reussies or len(self.mesures) < 2:
            return None
        meilleur = min(m.cout for m in self.reussies)
        return max(m.duree for m in self.reussies if m.cout <= meilleur * TOLERANCE)

    def texte(self) -> str:
        lignes = [f"{self.machine}", f"Workflow {self.workflow}, {self.taille}", ""]
        for m in self.mesures:
            if m.erreur:
                lignes.append(f"Plan de {m.duree} s : échec ({m.erreur})")
            else:
                lignes.append(f"Plan de {m.duree} s : {_temps(m.temps)} de calcul, soit {m.cout:.1f} s par seconde "
                              f"de vidéo ({_temps(m.cout * 60)} pour une minute de film)")
        ok = self.reussies
        if len(ok) > 1:
            rapide, lent = min(ok, key=lambda m: m.cout), max(ok, key=lambda m: m.cout)
            lignes += ["", f"À durée de film égale, les plans de {rapide.duree} s sont {lent.cout / rapide.cout:.1f} fois "
                           f"plus rapides que ceux de {lent.duree} s."]
        c = self.conseil()
        if c:
            lignes.append(f"Durée maximale conseillée parmi celles testées : {c} s.")
        return "\n".join(lignes)


def _temps(s: float) -> str:
    s = int(round(s))
    return f"{s // 60} min {s % 60:02d} s" if s >= 60 else f"{s} s"


def _image_de_test(film: Film, destination: Path) -> Path:
    """La première image d'un plan du film ouvert ; à défaut, un décor simple dessiné ici."""
    for plan in film.plans:
        f = film.chemin(plan.image) if plan.image else None
        if f and f.exists():
            return video.ajuster_image(f, destination, film.largeur, film.hauteur)
    from PIL import Image, ImageDraw
    l, h = film.largeur, film.hauteur
    haut = Image.new("RGB", (1, 2))
    haut.putpixel((0, 0), (24, 38, 84))
    haut.putpixel((0, 1), (240, 170, 110))
    img = haut.resize((l, h), Image.BILINEAR)
    d = ImageDraw.Draw(img)
    r = min(l, h) // 9
    d.ellipse([l * 0.65 - r, h * 0.35 - r, l * 0.65 + r, h * 0.35 + r], fill=(255, 226, 170))
    d.polygon([(0, h), (0, h * 0.7), (l * 0.3, h * 0.45), (l * 0.62, h * 0.8), (l, h * 0.6), (l, h)], fill=(30, 44, 58))
    destination.parent.mkdir(parents=True, exist_ok=True)
    img.save(destination)
    return destination


def lancer(prod: Production, durees: list[int]) -> Resultat:
    """Rend le plan de test à chaque durée, de la plus courte à la plus longue. Les clips du dernier test
    restent dans le dossier des réglages, pour comparer aussi la qualité."""
    durees = sorted({int(d) for d in durees if int(d) >= 2})
    if not durees:
        raise ErreurProduction("Choisissez au moins une durée à tester.")
    film, r = prod.film, prod.r
    wf = comfy.charger_workflow(r.comfy_workflow_video)
    if wf.genre != "video":
        raise ErreurProduction(f"Le workflow « {wf.nom} » produit des images, pas des vidéos.")
    tts.liberer()          # les voix ne doivent pas occuper la carte pendant la mesure
    client = prod.comfy_pret()
    dossier = dossier_essais()
    shutil.rmtree(dossier, ignore_errors=True)
    dossier.mkdir(parents=True, exist_ok=True)
    image = _image_de_test(film, dossier / "depart.png")
    prompt = prompt_video(film, Plan(mouvement=PROMPT))
    graine = random.randint(1, 2**31 - 1)
    res = Resultat(client.description(), f"{film.largeur} × {film.hauteur}, {film.fps} images/s", wf.nom)

    def rendre(duree: int, nom: str, libelle: str) -> tuple[Path, float]:
        prod.verifier_arret()
        debut = time.monotonic()
        try:
            f, _ = client.rendre(wf, dossier / nom, prompt, film.negatif, image, duree, film.fps, film.largeur,
                                 film.hauteur, graine=graine, delai=r.comfy_delai_minutes * 60, arret=prod.arret,
                                 attente=prod._attente_comfy(libelle))
        except comfy.Arrete:
            raise Arrete() from None
        return f, time.monotonic() - debut

    chauffe, _ = rendre(DUREE_CHAUFFE, "chauffe.mp4", "Test de vitesse : chargement des modèles")
    chauffe.unlink(missing_ok=True)
    for n, d in enumerate(durees, 1):
        m = Mesure(d)
        res.mesures.append(m)
        try:
            f, m.temps = rendre(d, f"plan_{d:02d}s.mp4", f"Test de vitesse {n}/{len(durees)} (plan de {d} s)")
            m.fichier, m.duree_reelle = str(f), video.duree(f)
        except (comfy.ErreurComfy, video.ErreurVideo) as e:
            m.erreur = str(e).splitlines()[0][:200]
            if d != durees[-1]:
                prod.etat("Test de vitesse : échec, les durées plus longues ne sont pas essayées.")
            prod.relancer_comfy(str(e))
            break
    (dossier / "resultat.txt").write_text(time.strftime("%Y-%m-%d %H:%M\n") + res.texte() + "\n", encoding="utf-8")
    return res
