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

    def dessiner(self, cle, dossier, libelle, p_gpt, p_local, refs, fmt, *a):
        prompts.append((cle, p_local))
        return vrai(self, cle, dossier, libelle, p_gpt, p_local, refs, fmt, *a)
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


def test_mise_en_place_dans_les_prompts(faux, tmp_path, monkeypatch):
    from filmstudio import production
    film, prod = _prod(faux, tmp_path, monkeypatch)
    plan = film.plans[0]
    plan.personnes = "exactly one character in the frame: Lumi, on the right; the left side shows ferns"
    local = production.prompt_image_comfy(film, 0)
    assert local.startswith("exactly one character in the frame") and "appears only once" in local
    gpt, _ = production.prompt_image_plan(film, 0)
    assert "Personnages à l'image : exactly one character" in gpt
    plan.personnes = ""                      # anciens films : nombre déduit des personnages du plan
    n = len(production._personnages_du_plan(film, plan))
    assert production.mise_en_place(film, plan).startswith(f"exactly {n} ") if n else production.mise_en_place(film, plan) == ""


def test_graphe_klein_reference():
    from filmstudio.production import graphe_klein_reference
    t2i = {"1": {"class_type": "UNETLoader", "inputs": {"unet_name": "flux-2-klein-base-4b.safetensors", "weight_dtype": "default"}},
           "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen_3_4b.safetensors", "type": "flux2"}},
           "3": {"class_type": "VAELoader", "inputs": {"vae_name": "flux2-vae.safetensors"}},
           "4": {"class_type": "Flux2Scheduler", "inputs": {"steps": 20, "width": ["9", 0], "height": ["9", 1]}},
           "5": {"class_type": "CFGGuider", "inputs": {"cfg": 5.0, "model": ["1", 0]}}}
    g = graphe_klein_reference(t2i, ["lumi.png", "hibou.png"], "a prompt", 1280, 720, 7)
    types = [n["class_type"] for n in g.values()]
    assert types.count("LoadImage") == 2 and types.count("ReferenceLatent") == 4
    assert g["92"]["inputs"]["steps"] == 20 and g["90"]["inputs"]["cfg"] == 5.0
    assert g["5"]["class_type"] == "CLIPTextEncode"          # guidage > 1 : vrai négatif vide
    assert g["94"]["inputs"]["width"] == 1280 and g["1"]["inputs"]["unet_name"].startswith("flux-2-klein")


def test_klein_part_des_fiches(faux, tmp_path, monkeypatch):
    film, prod = _prod(faux, tmp_path, monkeypatch)
    prod.references()
    comfy.enregistrer_workflow(comfy.Workflow("FLUX.2_Klein_4B", "image", WORKFLOW_IMAGE,
                                              comfy.deviner_carte(WORKFLOW_IMAGE, "image")))
    vus = []

    def klein(self, cle, dossier, libelle, wf, prompt, fiches):
        vus.append((cle, [p.nom for p, _ in fiches], prompt))
        from PIL import Image
        f = dossier / f"{cle}.png"
        Image.new("RGB", (64, 36), "blue").save(f)
        return f
    monkeypatch.setattr(Production, "_dessiner_klein", klein)
    b = prod.images()
    assert not b.problemes, b.texte()
    avec = [p for p in film.plans if not p.enchainer and 1 <= len(p.personnages) <= 2]
    assert vus and len(vus) == len(avec)
    assert all("Each character appears only ONCE" in pr and "Reference images: image 1 shows" in pr for _, _, pr in vus)
    prod.r.klein_fiches = False              # réglage coupé : retour au texte → image
    vus.clear()
    prod.images(forcer=True)
    assert not vus


def test_klein_refuse_repli_sans_fiches(faux, tmp_path, monkeypatch):
    film, prod = _prod(faux, tmp_path, monkeypatch)
    prod.references()
    comfy.enregistrer_workflow(comfy.Workflow("FLUX.2_Klein_4B", "image", WORKFLOW_IMAGE,
                                              comfy.deviner_carte(WORKFLOW_IMAGE, "image")))
    essais = []

    def klein(self, *a):
        essais.append(1)
        raise comfy.ErreurComfy("Prompt outputs failed validation — nœud 11 (ImageScaleToTotalPixels) : "
                                "Required input is missing resolution_steps")
    monkeypatch.setattr(Production, "_dessiner_klein", klein)
    b = prod.images()
    assert not b.problemes, b.texte()                    # toutes les images faites quand même
    assert len(essais) == 1                              # Klein n'est essayé qu'une fois
    assert any("Klein avec fiches refusé" in f for f in b.faits)


def test_graphe_klein_sans_redimensionnement():
    from filmstudio.production import graphe_klein_reference
    t2i = {"1": {"class_type": "UNETLoader", "inputs": {"unet_name": "k.safetensors"}},
           "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": "q.safetensors"}},
           "3": {"class_type": "VAELoader", "inputs": {"vae_name": "v.safetensors"}}}
    g = graphe_klein_reference(t2i, ["a.png"], "p", 1024, 576, 1)
    assert not any("Scale" in n["class_type"] for n in g.values())


def test_une_etape_ratee_arrete_la_passe(faux, tmp_path, monkeypatch):
    film, prod = _prod(faux, tmp_path, monkeypatch)
    from filmstudio.production import Bilan
    appels = []
    monkeypatch.setattr(Production, "references", lambda self: Bilan())
    monkeypatch.setattr(Production, "images", lambda self, *a, **k: Bilan())
    monkeypatch.setattr(Production, "verification_images", lambda self: (False, "Images manquantes : plans 2"))
    monkeypatch.setattr(Production, "voix", lambda self, *a, **k: appels.append("voix") or Bilan())
    monkeypatch.setattr(Production, "videos", lambda self, *a, **k: appels.append("videos") or Bilan())
    chemin, b = prod._tout_une_fois()
    assert chemin is None and b.reprise and not appels       # ni voix ni vidéos tant que les images manquent
