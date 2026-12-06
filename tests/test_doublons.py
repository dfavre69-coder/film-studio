"""Un personnage dessiné deux fois dans une image : l'image est refaite automatiquement."""
from __future__ import annotations

import shutil

import pytest

from filmstudio import comfy, doublons
from filmstudio.demo import film_exemple
from filmstudio.production import Production
from tests.faux_comfy import WORKFLOW_IMAGE, WORKFLOW_VIDEO


def _prod(faux, tmp_path, monkeypatch):
    comfy.enregistrer_workflow(comfy.Workflow("ltx", "video", WORKFLOW_VIDEO, comfy.deviner_carte(WORKFLOW_VIDEO)))
    comfy.enregistrer_workflow(comfy.Workflow("img", "image", WORKFLOW_IMAGE,
                                              comfy.deviner_carte(WORKFLOW_IMAGE, "image")))
    film = film_exemple()
    film.enregistrer(tmp_path / "film")
    monkeypatch.setattr(Production, "_patienter", lambda self, s, raison: None)
    r = faux.reglages.copie(comfy_workflow_video="ltx", comfy_workflow_image="img", moteur_images="comfyui")
    return film, Production(film, r)


def test_image_refaite_si_personnage_en_double(faux, tmp_path, monkeypatch):
    film, prod = _prod(faux, tmp_path, monkeypatch)
    appels, prompts = [], []
    vrai = Production._dessiner

    def dessiner(self, cle, dossier, libelle, p_gpt, p_local, refs, fmt):
        prompts.append((cle, p_local))
        return vrai(self, cle, dossier, libelle, p_gpt, p_local, refs, fmt)
    monkeypatch.setattr(Production, "_dessiner", dessiner)

    def doublon(chemin, references=(), attendus=None, juge=None):
        appels.append(chemin.name)
        # la première image du plan 1 contient un double, la seconde est bonne
        return "un personnage apparaît 2 fois" if chemin.name == "plan_01.png" and appels.count("plan_01.png") == 1 else None
    monkeypatch.setattr(doublons, "doublon", doublon)
    b = prod.references()
    b.ajouter(prod.images())
    assert not b.problemes, b.texte()
    essais = [p for c, p in prompts if c == "plan_01"]
    assert len(essais) == 2 and essais[1].startswith(doublons.CONSIGNE_EN)
    assert any("plan 1" in f and "image refaite" in f for f in b.faits), b.texte()
    assert all(c == "plan_01" or prompts.count((c, p)) == 1 for c, p in prompts)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg absent")
def test_doublon_sans_modeles_ne_bloque_pas(tmp_path):
    # contrôle indisponible (autouse) : jamais d'erreur, jamais de doublon signalé
    f = tmp_path / "x.png"
    from PIL import Image
    Image.new("RGB", (64, 64), "red").save(f)
    assert doublons.doublon(f) is None


def test_claude_regarde_les_cas_douteux(faux, tmp_path, monkeypatch):
    """Visage baissé d'un côté, de face de l'autre : la comparaison des visages hésite, Claude tranche."""
    film, prod = _prod(faux, tmp_path, monkeypatch)
    from PIL import Image
    img = tmp_path / "plan.png"
    Image.new("RGB", (320, 200), "grey").save(img)
    reponse = tmp_path / "reponse.txt"
    monkeypatch.setenv("FAUX_REPONSE", str(reponse))
    reponse.write_text('{"double": true, "raison": "le même garçon à gauche et à droite"}', encoding="utf-8")
    persos = film.personnages[:1]
    assert "même garçon" in prod._juge_doublon(img, persos, "Image 1/1")
    appel = [j for j in faux.lire_journal() if j["outil"] == "claude"][-1]
    assert "--allowedTools" in appel["args"] and "Read" in appel["args"] and not appel["cle_api"]
    assert "image.jpg" in appel["prompt"]
    reponse.write_text('{"double": false, "raison": "deux personnages différents"}', encoding="utf-8")
    assert prod._juge_doublon(img, persos, "Image 1/1") is None
    reponse.write_text("je ne sais pas", encoding="utf-8")
    assert prod._juge_doublon(img, persos, "Image 1/1") is None     # jamais bloquant
