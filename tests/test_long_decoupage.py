"""Longs films : plan d'ensemble puis séquence par séquence, jusqu'au nombre de plans demandé."""
from __future__ import annotations

import json
import re

from filmstudio import ia
from filmstudio.config import Reglages
from filmstudio.demo import film_exemple


def test_cent_plans_par_sequences(monkeypatch):
    appels = []

    def faux_generer(prompt, reglages, etat=None, arret=None):
        if "ÉTAPE 1 SUR 2" in prompt:
            appels.append("ensemble")
            return json.dumps({"titre": "Le télégraphe", "personnages": [{"nom": "Edison", "apparence": "young man"}],
                               "lieux": [{"nom": "Gare", "apparence": "1860s station"}],
                               "sequences": [{"titre": f"S{i}", "resume": "…", "nb_plans": n}
                                             for i, n in enumerate((10, 30, 25, 20), 1)]})     # somme 85 ≠ 100
        m = int(re.search(r"Écris EXACTEMENT (\d+) plans", prompt).group(1))
        k = int(re.search(r"SÉQUENCE (\d+) SUR", prompt).group(1))
        appels.append(("seq", k, m))
        donne = m // 2 if k == 2 and not any(a == ("seq", 2, m) for a in appels[:-1]) and m > 10 else m
        return json.dumps({"plans": [{"lieu": "Gare", "personnages": ["Edison"], "image": f"s{k}", "action": "x",
                                      "duree": 6} for _ in range(donne)]})
    monkeypatch.setattr(ia, "generer", faux_generer)
    texte = ia.ecrire_decoupage(film_exemple(), "Edison jeune télégraphiste", 100, 6, 12, Reglages(), print)
    film, _ = ia.film_depuis_ia(texte, film_exemple())
    assert len(film.plans) == 100
    assert appels[0] == "ensemble"
    assert all(m <= ia.TAILLE_LOT for a in appels[1:] for m in [a[2]])
    assert film.titre == "Le télégraphe" and film.personnage("Edison") is not None


def test_petit_film_en_un_appel(monkeypatch):
    vus = []
    monkeypatch.setattr(ia, "generer", lambda p, r, e=None, a=None: vus.append(p) or '{"plans": [{"image": "a"}]}')
    ia.ecrire_decoupage(film_exemple(), "x", 8, 6, 12, Reglages())
    assert len(vus) == 1 and "ÉTAPE" not in vus[0]


def test_reprise_apres_echec(monkeypatch, tmp_path):
    """Une séquence échoue (même après les nouveaux essais) : au lancement suivant, on repart de là."""
    from filmstudio import config
    monkeypatch.setattr(config, "dossier_config", lambda: tmp_path)
    appels, panne = [], {"active": True}

    def faux_generer(prompt, reglages, etat=None, arret=None):
        if "ÉTAPE 1 SUR 2" in prompt:
            appels.append("ensemble")
            return json.dumps({"titre": "T", "personnages": [], "lieux": [],
                               "sequences": [{"titre": f"S{i}", "resume": "", "nb_plans": 15} for i in range(4)]})
        k = int(re.search(r"SÉQUENCE (\d+) SUR", prompt).group(1))
        m = int(re.search(r"Écris EXACTEMENT (\d+) plans", prompt).group(1))
        appels.append(k)
        if k == 3 and panne["active"]:
            return "désolé, je n'ai pas pu"                          # illisible, à chaque essai
        return json.dumps({"plans": [{"image": f"s{k}"} for _ in range(m)]})
    monkeypatch.setattr(ia, "generer", faux_generer)
    import pytest
    with pytest.raises(ia.ReponseIllisible):
        ia.ecrire_decoupage(film_exemple(), "x", 60, 6, 12, Reglages())
    assert appels.count(3) == 3                                       # 3 essais pour la séquence en panne
    panne["active"], appels[:] = False, []
    texte = ia.ecrire_decoupage(film_exemple(), "x", 60, 6, 12, Reglages())
    assert appels == [3, 4]                                           # ni plan d'ensemble ni séquences 1-2 refaits
    assert len(json.loads(texte)["plans"]) == 60
    assert not list(tmp_path.glob("decoupages_en_cours/*.json"))      # avancement effacé une fois fini


def test_claude_repond_sans_outils(faux, monkeypatch, tmp_path):
    from filmstudio import forfait
    r = tmp_path / "rep.txt"
    r.write_text('{"plans": []}', encoding="utf-8")
    monkeypatch.setenv("FAUX_REPONSE", str(r))
    vu = {}
    vrai = forfait.executer

    def espion(cmd, prompt, dossier, env, *a, **k):
        vu.update(cmd=cmd, env=env, prompt=prompt)
        return vrai(cmd, prompt, dossier, env, *a, **k)
    monkeypatch.setattr(forfait, "executer", espion)
    forfait.generer_claude("Écris le JSON", faux.reglages)
    assert "--disallowedTools" in vu["cmd"] and "Write" in vu["cmd"] and "--max-turns" in vu["cmd"]
    assert vu["env"]["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "64000" and "sans utiliser d'outil" in vu["prompt"]
