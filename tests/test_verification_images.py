"""Toutes les images doivent être générées : celles qui manquent sont réessayées automatiquement."""
from __future__ import annotations

from filmstudio import comfy, production
from filmstudio.demo import film_exemple
from filmstudio.production import Production
from tests.faux_comfy import WORKFLOW_IMAGE, WORKFLOW_VIDEO


def _prod(faux, tmp_path, monkeypatch):
    comfy.enregistrer_workflow(comfy.Workflow("ltx", "video", WORKFLOW_VIDEO, comfy.deviner_carte(WORKFLOW_VIDEO)))
    comfy.enregistrer_workflow(comfy.Workflow("img", "image", WORKFLOW_IMAGE,
                                              comfy.deviner_carte(WORKFLOW_IMAGE, "image")))
    film = film_exemple()
    film.enregistrer(tmp_path / "film")
    attentes = []
    monkeypatch.setattr(Production, "_patienter", lambda self, s, raison: attentes.append((s, raison)))
    r = faux.reglages.copie(comfy_workflow_video="ltx", comfy_workflow_image="img", moteur_images="comfyui")
    return film, Production(film, r), attentes


def _toutes_les_images(film):
    return all(x.image and film.chemin(x.image).exists() for x in film.personnages + film.lieux) and \
        all(p.enchainer or (p.image and film.chemin(p.image).exists()) for p in film.plans)


def test_comfyui_plante_pendant_les_images(faux, tmp_path, monkeypatch):
    faux.comfy.pannes = 1                     # la toute première fiche : « out of memory »
    film, prod, attentes = _prod(faux, tmp_path, monkeypatch)
    chemin, b = prod.tout()
    assert chemin and chemin.exists() and not b.problemes, b.texte()
    assert [s for s, _ in attentes] == [production.DELAIS_REPRISE["comfy"]]
    assert _toutes_les_images(film) and all(p.prise for p in film.plans)
    assert any(f.startswith("Vérification : toutes les images") for f in b.faits)


def test_une_image_ratee_ne_bloque_pas_les_autres(faux, tmp_path, monkeypatch):
    faux.comfy.vides = 1                      # une image ne sort pas : les suivantes continuent
    film, prod, attentes = _prod(faux, tmp_path, monkeypatch)
    chemin, b = prod.tout()
    assert chemin and not b.problemes, b.texte()
    assert [s for s, _ in attentes] == [production.DELAI_IMAGES_MANQUANTES]
    assert any(f.startswith("Vérification : toutes les images") for f in b.faits)
    assert _toutes_les_images(film)
    assert any("les 3 plans ont leur vidéo" in f for f in b.faits)


def test_images_impossibles_signalees(faux, tmp_path, monkeypatch):
    faux.comfy.vides = 999
    film, prod, attentes = _prod(faux, tmp_path, monkeypatch)
    chemin, b = prod.tout()
    assert chemin is None                     # pas de film incomplet monté en douce
    assert len(attentes) == production.REPRISES_SANS_PROGRES
    assert any(p.startswith("Images manquantes") for p in b.problemes), b.texte()
    assert any("plans sans vidéo" in p for p in b.problemes)
