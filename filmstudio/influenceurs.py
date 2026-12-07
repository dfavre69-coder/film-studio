"""Personnages d'Influenceurs IA Studio dans les films : si l'appli est installée sur la machine, un de ses
influenceurs peut jouer dans le film — son portrait sert de modèle pour sa fiche, et il parle avec SA voix
(extrait de référence cloné par Qwen3-TTS)."""
from __future__ import annotations

import glob
import json
import os
import shutil
import sqlite3
from pathlib import Path

from .projet import Film, Personnage, identifiant


def _est_installation(d: Path) -> bool:
    try:
        return (d / "data" / "studio.db").is_file() and (d / "core" / "jobs.py").is_file()
    except OSError:
        return False


def installations(dossier_prefere: str = "") -> list[Path]:
    """Dossiers d'Influenceurs IA Studio trouvés sur la machine (le plus récemment utilisé d'abord)."""
    vus, trouves = set(), []

    def ajouter(p):
        try:
            p = Path(p).resolve()
        except OSError:
            return
        if str(p).lower() not in vus and _est_installation(p):
            vus.add(str(p).lower())
            trouves.append(p)

    if dossier_prefere:
        ajouter(dossier_prefere)
    home = Path.home()
    racines = [Path(f"{l}:/") for l in "CDEFG" if os.path.exists(f"{l}:/")] if os.name == "nt" else [Path("/")]
    racines += [home, home / "Documents", home / "Desktop", home / "Bureau"]
    for r in racines:
        for motif in ("*influenceur*", "*/*influenceur*", "*/*/*influenceur*"):
            try:
                for p in glob.glob(str(r / motif)):
                    ajouter(p)
            except OSError:
                continue
            if len(trouves) >= 10:
                break
    trouves.sort(key=lambda p: (p / "data" / "studio.db").stat().st_mtime, reverse=True)
    if dossier_prefere:      # le dossier choisi reste en tête
        trouves.sort(key=lambda p: 0 if str(p).lower() == str(Path(dossier_prefere).resolve()).lower() else 1)
    return trouves


def lister(installation: Path) -> list[dict]:
    """Influenceurs qui ont un portrait (lecture seule de la base de l'appli)."""
    db = Path(installation) / "data" / "studio.db"
    con = sqlite3.connect(str(db), timeout=10)      # simple lecture (SELECT), compatible avec le mode WAL
    con.row_factory = sqlite3.Row
    try:
        lignes = con.execute("SELECT * FROM influencers WHERE portrait IS NOT NULL AND portrait != '' "
                             "ORDER BY favorite DESC, name").fetchall()
    finally:
        con.close()
    media = Path(installation) / "data" / "media"
    out = []
    for l in lignes:
        d = dict(l)
        try:
            d["appearance"] = json.loads(d.get("appearance") or "{}")
        except ValueError:
            d["appearance"] = {}
        d["portrait_abs"] = str(media / d["portrait"]) if d.get("portrait") else ""
        d["voix_abs"] = str(media / d["voice_ref"]) if d.get("voice_ref") else ""
        if Path(d["portrait_abs"]).is_file():
            out.append(d)
    return out


def libelle(inf: dict) -> str:
    return f"{inf['name']} ({inf.get('age')} ans, {inf.get('niche') or ''})".replace(", )", ")")


def description_en(inf: dict) -> str:
    a = inf.get("appearance") or {}
    qui = "woman" if inf.get("gender") == "F" else "man"
    morceaux = [f"{inf.get('age')}-year-old {a.get('origin', '')} {qui}".replace("  ", " "), a.get("hair"), a.get("eyes")]
    return ", ".join(m for m in morceaux if m)


def choix_pour_film(installation: Path, inf: dict) -> dict:
    """Ce que le film garde de l'influenceur choisi (pour le découpage puis la fiche et la voix)."""
    return {"dossier": str(installation), "id": inf["id"], "nom": inf["name"], "age": inf.get("age"),
            "genre": inf.get("gender"), "apparence": description_en(inf), "portrait": inf["portrait_abs"],
            "voix": inf["voix_abs"] if Path(inf["voix_abs"] or "x").is_file() else "",
            "voix_texte": inf.get("voice_ref_text") or "", "bio": inf.get("bio") or ""}


def consigne_decoupage(choix: dict) -> str:
    if not choix:
        return ""
    il = "elle" if choix.get("genre") == "F" else "il"
    return (f"\n\nPERSONNAGE IMPOSÉ : {choix['nom']} ({choix.get('age')} ans ; apparence : {choix['apparence']}). "
            f"{il.capitalize()} est l'un des personnages principaux du film et garde EXACTEMENT ce nom ; décris "
            f"seulement sa tenue dans « apparence », pas son visage.")


def appliquer(film: Film, choix: dict) -> list[str]:
    """Après le découpage : relie le personnage imposé à l'influenceur (photo pour la fiche, voix clonée)."""
    if not choix:
        return []
    remarques = []
    nom = choix["nom"].lower()
    prenom = nom.split()[0]
    perso = next((p for p in film.personnages if p.nom.lower() == nom), None) or \
        next((p for p in film.personnages if prenom in p.nom.lower().split()), None)
    if perso is None:
        perso = Personnage(id=identifiant(choix["nom"], {p.id for p in film.personnages}), nom=choix["nom"],
                           description="Personnage d'Influenceurs IA Studio")
        film.personnages.insert(0, perso)
        remarques.append(f"{choix['nom']} ajouté(e) aux personnages (l'IA ne l'avait pas repris).")
    elif perso.nom != choix["nom"]:
        perso.nom = choix["nom"]
    tenue = perso.apparence.strip()
    perso.apparence = choix["apparence"] + (f", {tenue}" if tenue and choix["apparence"] not in tenue else "")
    perso.source = f"Influenceurs IA Studio #{choix['id']}"
    if film.dossier is not None:
        dossier = film.sous_dossier("influenceur")
        photo = Path(choix["portrait"])
        if photo.is_file():
            cible = dossier / f"{perso.id}_portrait{photo.suffix.lower()}"
            shutil.copyfile(photo, cible)
            perso.photo = film.relatif(cible)
            perso.image = ""          # la fiche sera faite d'après la photo
        voix = Path(choix.get("voix") or "")
        if choix.get("voix") and voix.is_file():
            cible = dossier / f"{perso.id}_voix{voix.suffix.lower()}"
            shutil.copyfile(voix, cible)
            perso.voix_reference = film.relatif(cible)
            perso.voix_texte = choix.get("voix_texte") or ""
        else:
            remarques.append(f"{choix['nom']} n'a pas encore de voix dans Influenceurs IA Studio : voix du narrateur.")
    return remarques
