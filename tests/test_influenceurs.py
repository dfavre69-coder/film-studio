"""Un personnage d'Influenceurs IA Studio dans un film : portrait pour la fiche, voix clonée."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from PIL import Image

from filmstudio import comfy, ia, influenceurs, voix
from filmstudio.config import Reglages
from filmstudio.demo import film_exemple
from filmstudio.production import Production
from tests.faux_comfy import WORKFLOW_IMAGE, WORKFLOW_VIDEO


def fausse_installation(racine: Path) -> Path:
    inst = racine / "influenceurs-ia-studio-2.9.0"
    (inst / "core").mkdir(parents=True)
    (inst / "core" / "jobs.py").write_text("# appli", encoding="utf-8")
    media = inst / "data" / "media" / "inf_007"
    media.mkdir(parents=True)
    Image.new("RGB", (96, 168), "tan").save(media / "portrait_1.png")
    (media / "voice_ref.wav").write_bytes(b"RIFF....WAVEfmt fausse voix")
    con = sqlite3.connect(inst / "data" / "studio.db")
    con.execute("CREATE TABLE influencers (id INTEGER PRIMARY KEY, handle TEXT, name TEXT, gender TEXT, age INTEGER,"
                " city TEXT, niche TEXT, bio TEXT, persona TEXT, appearance TEXT, portrait_prompt TEXT,"
                " voice_instruct TEXT, seed INTEGER, portrait TEXT, voice_ref TEXT, voice_ref_text TEXT,"
                " favorite INTEGER DEFAULT 0, created REAL)")
    con.execute("INSERT INTO influencers (id, name, gender, age, niche, appearance, portrait, voice_ref, voice_ref_text)"
                " VALUES (7, 'Inès Belkacem', 'F', 24, 'Danse', ?, 'inf_007/portrait_1.png', 'inf_007/voice_ref.wav',"
                " 'Salut, moi c''est Inès.')",
                (json.dumps({"origin": "Algerian", "hair": "long dark curly hair", "eyes": "brown eyes"}),))
    con.execute("INSERT INTO influencers (id, name, gender, age, portrait) VALUES (8, 'Sans Portrait', 'M', 22, '')")
    con.commit()
    con.close()
    return inst


def test_installation_trouvee_et_listee(tmp_path):
    inst = fausse_installation(tmp_path)
    assert influenceurs.installations(str(inst))[0] == inst.resolve()
    liste = influenceurs.lister(inst)
    assert [i["name"] for i in liste] == ["Inès Belkacem"]          # sans portrait : ignoré
    choix = influenceurs.choix_pour_film(inst, liste[0])
    assert choix["apparence"] == "24-year-old Algerian woman, long dark curly hair, brown eyes"
    assert choix["voix"].endswith("voice_ref.wav")


def test_decoupage_avec_influenceur(tmp_path, faux, monkeypatch):
    inst = fausse_installation(tmp_path)
    choix = influenceurs.choix_pour_film(inst, influenceurs.lister(inst)[0])
    base = film_exemple()
    base.enregistrer(tmp_path / "film")
    base.influenceur = choix
    prompt = ia.construire_prompt(base, "Une danseuse rencontre un vieux musicien.", 3)
    assert "PERSONNAGE IMPOSÉ : Inès Belkacem" in prompt
    reponse = json.dumps({"titre": "Le bal", "personnages": [
        {"nom": "Inès", "description": "danseuse", "apparence": "red flamenco dress"},
        {"nom": "Gaspard", "description": "musicien", "apparence": "old man with a violin"}],
        "lieux": [{"nom": "Place", "apparence": "village square at dusk"}],
        "plans": [{"lieu": "Place", "personnages": ["Inès"], "image": "Ines dances", "action": "danse", "duree": 5},
                  {"lieu": "Place", "personnages": ["Gaspard"], "image": "Gaspard plays", "action": "joue", "duree": 5}]})
    film, remarques = ia.film_depuis_ia(reponse, base)
    ines = film.personnage("Inès Belkacem")
    assert ines is not None and ines.source == "Influenceurs IA Studio #7"
    assert ines.apparence.startswith("24-year-old Algerian woman") and "red flamenco dress" in ines.apparence
    assert film.chemin(ines.photo).exists() and film.chemin(ines.voix_reference).exists()
    assert ines.voix_texte == "Salut, moi c'est Inès."
    # sa voix est clonée, même si le film utilise un modèle CustomVoice
    r = Reglages(tts_modele="Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice")
    rv = voix.reglages_pour(film, ines.id, r)
    assert rv.tts_voix_reference.endswith("_voix.wav") and rv.tts_modele.endswith("1.7B-Base")
    # fiche : sans ChatGPT ni Klein, la photo elle-même sert de fiche
    comfy.enregistrer_workflow(comfy.Workflow("ltx", "video", WORKFLOW_VIDEO, comfy.deviner_carte(WORKFLOW_VIDEO)))
    comfy.enregistrer_workflow(comfy.Workflow("img", "image", WORKFLOW_IMAGE, comfy.deviner_carte(WORKFLOW_IMAGE, "image")))
    film.dossier = base.dossier
    monkeypatch.setattr(Production, "_patienter", lambda self, s, raison: None)
    prod = Production(film, faux.reglages.copie(comfy_workflow_video="ltx", comfy_workflow_image="img",
                                                moteur_images="comfyui"))
    b = prod.references()
    assert not b.problemes, b.texte()
    assert any("photo d'Influenceurs IA Studio sert de fiche" in f for f in b.faits)
    assert film.chemin(ines.image).exists()
