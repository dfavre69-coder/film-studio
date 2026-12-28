"""Plans limités à 10 s, plans longs en plusieurs rendus, et test de vitesse."""
import json

import pytest

from filmstudio import comfy, essai_vitesse, ia, video
from filmstudio.config import Reglages
from filmstudio.essai_vitesse import Mesure, Resultat
from filmstudio.production import Production, morceaux_rendu
from filmstudio.projet import Film, Plan
from tests.faux_comfy import WORKFLOW_VIDEO


def _workflow(faux):
    wf = comfy.Workflow("ltx", "video", WORKFLOW_VIDEO, comfy.deviner_carte(WORKFLOW_VIDEO))
    comfy.enregistrer_workflow(wf)
    faux.reglages.comfy_workflow_video = "ltx"


def _film(tmp_path, **plan):
    film = Film(largeur=128, hauteur=64, fps=8, plans=[Plan(image="images/a.png", mouvement="x", **plan)])
    film.enregistrer(tmp_path / "film")
    essai_vitesse._image_de_test(Film(largeur=128, hauteur=64), film.dossier / "images" / "a.png")
    return film


def test_anciens_reglages_ramenes_une_seule_fois(tmp_path):
    f = tmp_path / "config.json"
    f.write_text(json.dumps({"duree_max_plan": 12.0, "duree_plan": 11}), encoding="utf-8")
    r = Reglages.charger(f)
    assert r.duree_max_plan == 10 and r.duree_plan == 10
    r.duree_max_plan = 12.0            # choix volontaire après la mise à jour
    r.enregistrer(f)
    assert Reglages.charger(f).duree_max_plan == 12
    f.write_text(json.dumps({"duree_max_plan": 8.0}), encoding="utf-8")
    assert Reglages.charger(f).duree_max_plan == 8


def test_decoupage_limite_a_10_secondes():
    p = ia.construire_prompt(Film(), "x", 6, 15)
    assert "environ 10 secondes. Durée totale visée : environ 60" in p and "22 mots au plus" in p and "{{" not in p
    rep = json.dumps({"plans": [{"titre": "a", "duree": 14}, {"titre": "b"}]})
    film, _ = ia.film_depuis_ia(rep, Film(), duree_plan=15)
    assert [x.duree for x in film.plans] == [10, 10]


@pytest.mark.parametrize("voix,duree,attendu", [
    (0, 6, [6]), (8.2, 6, [8.2]), (0, 14, [10]), (10.4, 6, [10]), (10.6, 6, [6, 5]), (12.3, 6, [7, 6]),
    (20.0, 6, [10, 10]), (24.5, 6, [9, 8, 8])])
def test_morceaux(voix, duree, attendu):
    assert morceaux_rendu(Film(), Plan(duree=duree, duree_voix=voix), Reglages()) == attendu


def test_plan_long_en_deux_rendus(faux, tmp_path):
    _workflow(faux)
    film = _film(tmp_path, duree=3, duree_voix=6.6)
    r = faux.reglages.copie(duree_max_plan=4.0)
    b = Production(film, r).videos()
    assert not b.problemes, b.texte()
    assert len(faux.comfy.recus) == 2
    prise = film.plans[0].prise
    assert 6.8 < video.duree(film.chemin(prise.fichier)) < 7.6
    assert [p.name for p in (film.dossier / "clips").iterdir()] == ["plan_01_prise_1.mp4"]
    departs = [next(n["inputs"]["image"] for n in g.values() if n["class_type"] == "LoadImage") for g in faux.comfy.recus]
    assert departs[0] != departs[1]     # le second part de la dernière image du premier


def test_panne_au_milieu_ne_laisse_rien(faux, tmp_path):
    _workflow(faux)
    film = _film(tmp_path, duree=3, duree_voix=6.6)
    faux.comfy.pannes = 1
    b = Production(film, faux.reglages.copie(duree_max_plan=4.0)).videos()
    assert b.problemes and b.reprise and not film.plans[0].prises
    assert not list((film.dossier / "clips").iterdir())


def test_test_de_vitesse(faux, tmp_path):
    _workflow(faux)
    film = _film(tmp_path)
    avant = (film.dossier / "film.json").read_bytes()
    res = essai_vitesse.lancer(Production(film, faux.reglages), [4, 3])
    assert [m.duree for m in res.mesures] == [3, 4] and all(m.temps > 0 and not m.erreur for m in res.mesures)
    assert len(faux.comfy.recus) == 3                    # chargement + 2 mesures
    graines = {g["7"]["inputs"]["seed"] for g in faux.comfy.recus}
    assert len(graines) == 1
    essai_vitesse.lancer(Production(film, faux.reglages), [3, 4])
    assert faux.comfy.recus[-1]["7"]["inputs"]["seed"] not in graines   # pas de résultat ressorti du cache
    assert (film.dossier / "film.json").read_bytes() == avant
    assert "conseillée" in (essai_vitesse.dossier_essais() / "resultat.txt").read_text(encoding="utf-8")


def test_test_de_vitesse_memoire_insuffisante(faux):
    _workflow(faux)
    prod = Production(Film(largeur=128, hauteur=64, fps=8), faux.reglages)     # film vide, jamais enregistré
    vrai = prod.client.rendre

    def rendre(wf, destination, prompt, neg, image, duree, *a, **k):
        if duree == 4:
            faux.comfy.pannes = 1
        return vrai(wf, destination, prompt, neg, image, duree, *a, **k)
    prod.client.rendre = rendre
    res = essai_vitesse.lancer(prod, [3, 4, 5])
    assert [bool(m.erreur) for m in res.mesures] == [False, True]
    assert res.conseil() == 3 and "échec" in res.texte()


def test_conseil():
    r = Resultat("m", "t", "w", [Mesure(8, 80, 8), Mesure(10, 105, 10), Mesure(12, 260, 12)])
    assert r.conseil() == 10 and "2.2 fois" in r.texte()
    assert Resultat(mesures=[Mesure(10, 100, 10)]).conseil() is None


def test_interface(faux, monkeypatch):
    tk = pytest.importorskip("tkinter")
    import time
    from filmstudio import gui
    _workflow(faux)
    faux.reglages.copie(duree_max_plan=12.0).enregistrer()
    for fil in ("_chercher_influenceurs", "_modele_ollama_conseille"):     # recherches en arrière-plan inutiles ici
        monkeypatch.setattr(gui.Application, fil, lambda *a, **k: None)
    try:
        app = gui.Application()
    except tk.TclError:
        pytest.skip("pas d'écran")
    try:
        app.film.largeur, app.film.hauteur, app.film.fps = 128, 64, 8
        monkeypatch.setattr(app, "_recuperer", lambda *a, **k: None)
        questions = []
        monkeypatch.setattr(gui.messagebox, "askyesno", lambda t, m, **k: questions.append(m) or True)
        monkeypatch.setattr(gui.messagebox, "showinfo", lambda t, m, **k: questions.append(m))
        monkeypatch.setattr(gui.messagebox, "showerror", lambda t, m, **k: questions.append("ERREUR " + m))
        monkeypatch.setattr(Resultat, "conseil", lambda self: 5)
        app._test_vitesse()
        fen = next(w for w in app.winfo_children() if isinstance(w, gui.FenetreTestVitesse))
        assert [d for d, v in fen.cases.items() if v.get()] == [10, 12]
        for d, v in fen.cases.items():
            v.set(d in (5, 8))
        fen._ok()
        fin = time.time() + 40
        while not questions and time.time() < fin:
            app.update()
            time.sleep(0.02)
        assert questions and "Passer la durée maximale d'un plan à 5 s" in questions[0], questions
        assert Reglages.charger().duree_max_plan == 5
        assert float(app.sb_duree_plan.cget("to")) == 5 and app._duree_plan() == 5
        assert "disabled" not in [str(b.cget("state")) for b in app.boutons_action]
    finally:
        app.destroy()
