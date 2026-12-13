"""Rendu sur Colab : une coupure du tunnel ne fait ni perdre le rendu en cours, ni abandonner la production."""
from __future__ import annotations

import socket

from filmstudio import comfy, production
from tests.faux_comfy import WORKFLOW_IMAGE


def _port_ferme() -> str:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return f"http://127.0.0.1:{port}"


def test_attente_survit_a_une_coupure(faux, tmp_path):
    wf = comfy.Workflow("img", "image", WORKFLOW_IMAGE, comfy.deviner_carte(WORKFLOW_IMAGE, "image"))
    bon = comfy.ClientComfy(faux.comfy.url)
    pid = bon.lancer(comfy.appliquer(wf.graphe, wf.carte, {"prompt": "x", "graine": 1, "largeur": 64,
                                                           "hauteur": 64}))
    reconnexions = []
    client = comfy.ClientComfy(_port_ferme())          # tunnel tombé

    def reconnecter():
        reconnexions.append(1)
        client.url = faux.comfy.url                    # tunnel rouvert
    client.reconnecter = reconnecter
    entree = client.attendre(pid, delai=60)
    assert reconnexions and client.fichiers_produits(entree, "image")


def test_coupure_longue_finit_par_remonter(faux, monkeypatch):
    monkeypatch.setattr(comfy, "TOLERANCE_COUPURE", 0)
    client = comfy.ClientComfy(_port_ferme())
    try:
        client.attendre("inconnu", delai=60)
    except comfy.ErreurComfy as e:
        assert production.incident_comfy(str(e))
    else:
        raise AssertionError("la coupure aurait dû remonter")


def test_incidents_colab_reessayes_reglages_non():
    for m in ("Préparation de la machine Colab impossible : session expired",
              "Le tunnel SSH vers Colab s'est fermé : raison inconnue",
              "Colab ne répond pas avec une carte disponible pour l'instant",
              "ComfyUI ne répond pas à http://127.0.0.1:8190 (timed out)."):
        assert production.incident_comfy(m), m
    for m in ("Film Studio n'est pas connecté à votre compte Google Colab.",
              "WSL et Ubuntu (« Ubuntu ») sont nécessaires pour le rendu sur Colab",
              "Hugging Face refuse l'accès (403) malgré votre jeton."):
        assert not production.incident_comfy(m), m
    assert production.coupure("Le tunnel SSH vers Colab s'est fermé")
    assert not production.coupure("Le rendu a échoué dans ComfyUI : OutOfMemoryError")
