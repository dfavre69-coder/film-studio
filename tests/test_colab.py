"""Rendu sur Google Colab, avec un faux Colab CLI et un faux ssh (le tunnel sert un faux ComfyUI)."""
from __future__ import annotations

import json
import os
import socket
import stat
import sys
from pathlib import Path

import pytest

from filmstudio import colab, comfy, comfy_local
from filmstudio.demo import film_exemple
from filmstudio.production import Production, delai_incident
from tests.faux_comfy import WORKFLOW_VIDEO

RACINE = Path(__file__).resolve().parents[1]

FAUX_COLAB = r'''#!{py}
import json, os, re, sys
a = sys.argv[1:]
auth = None
if a[:1] == ["--auth"]:
    auth, a = a[1], a[2:]
etat = os.path.join(os.environ["HOME"], "faux_colab_session.json")
journal = os.path.join(os.environ["HOME"], "faux_colab_journal.jsonl")
def noter(d):
    open(journal, "a").write(json.dumps(d) + "\n")
cmd = a[0]
if cmd == "usage":
    if auth != "adc":
        print("Authentication required"); sys.exit(1)
    print("Current balance: 800.00 compute units\nUsage rate: 0.00/hr\nActive assignments: 0"); sys.exit(0)
if cmd == "sessions":
    if os.path.exists(etat):
        gpu = json.load(open(etat))["gpu"]
        print("[filmstudio] ep-1 | Hardware: %s | Shape: STANDARD | Variant: GPU" % gpu)
    else:
        print("[colab] No active sessions found on server.")
    sys.exit(0)
if cmd == "new":
    gpu = a[a.index("--gpu") + 1]
    noter({{"new": gpu, "high_mem": "--high-mem" in a}})
    if gpu in os.environ.get("FAUX_COLAB_REFUS", "").split(","):
        print("[colab] Error: no capacity available for %s" % gpu); sys.exit(1)
    json.dump({{"gpu": gpu}}, open(etat, "w"))
    print("[colab] Creating session 'filmstudio'...\n[colab] Session READY."); sys.exit(0)
if cmd == "stop":
    noter({{"stop": True}})
    if os.path.exists(etat):
        os.remove(etat)
    sys.exit(0)
if cmd == "exec":
    code = open(a[a.index("-f") + 1]).read()
    if "__PARAMS__" in code:
        print("FS_ECHEC parametres non remplaces"); sys.exit(1)
    m = re.search(r"P = json.loads\((.*)\)\n", code)
    params = json.loads(eval(m.group(1))) if m else None
    noter({{"exec": "preparation" if params else "arret", "params": params}})
    if params:
        print("FS: Demarrage de ComfyUI sur la carte graphique...", flush=True)
        gpu = json.load(open(etat))["gpu"]
        print("FS_OK NVIDIA %s, 23034 MiB" % gpu)
    else:
        print("FS_OK")
    sys.exit(0)
print("commande inconnue", a); sys.exit(2)
'''

# Faux ssh : au lieu d'ouvrir un tunnel, sert un faux ComfyUI sur le port local demandé
FAUX_SSH = r'''#!{py}
import sys
sys.path.insert(0, {racine!r})
from pathlib import Path
from http.server import ThreadingHTTPServer
import tests.faux_comfy as fc
a = sys.argv[1:]
port = int(a[a.index("-L") + 1].split(":")[1])
faux = fc.FauxComfy(Path({donnees!r}))
faux.serveur.shutdown(); faux.serveur.server_close()
ThreadingHTTPServer(("127.0.0.1", port), faux.serveur.RequestHandlerClass).serve_forever()
'''


def _script(dossier: Path, nom: str, texte: str) -> Path:
    p = dossier / nom
    p.write_text(texte, encoding="utf-8")
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return p


def _port_libre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def faux_colab(faux, tmp_path, monkeypatch):
    if sys.platform == "win32":
        pytest.skip("le faux Colab CLI est un script Linux")
    maison = tmp_path / "maison"
    binaires = maison / ".local" / "bin"
    binaires.mkdir(parents=True)
    (maison / ".ssh").mkdir()
    (maison / ".ssh" / "id_ed25519").write_text("cle")
    _script(binaires, "colab", FAUX_COLAB.format(py=sys.executable))
    _script(binaires, "uv", "#!/bin/sh\nexit 0\n")
    _script(binaires, "ssh", FAUX_SSH.format(py=sys.executable, racine=str(RACINE), donnees=str(tmp_path / "distant")))
    monkeypatch.setenv("HOME", str(maison))
    monkeypatch.setattr(colab, "DISTANT", colab.Distant())
    # Catalogue des modèles déjà connu : pas d'accès au réseau
    cat = comfy_local.dossier_config() / "colab_catalogue.json"
    cat.parent.mkdir(parents=True, exist_ok=True)
    cat.write_text(json.dumps({"ltx-2.5.safetensors": {"url": "https://huggingface.co/x/ltx.safetensors",
                                                       "dossier": "checkpoints"}}), encoding="utf-8")
    comfy.enregistrer_workflow(comfy.Workflow("ltx", "video", WORKFLOW_VIDEO, comfy.deviner_carte(WORKFLOW_VIDEO)))
    faux.reglages = faux.reglages.copie(comfy_colab=True, colab_port=_port_libre(), comfy_workflow_video="ltx",
                                        moteur_images="manuel", comfy_url="http://127.0.0.1:9")
    faux.maison = maison
    yield faux
    colab.DISTANT.arreter()


def _journal(maison: Path) -> list[dict]:
    p = maison / "faux_colab_journal.jsonl"
    return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []


def _film(tmp_path):
    film = film_exemple()
    film.enregistrer(tmp_path / "film")
    from PIL import Image
    img = film.sous_dossier("images") / "plan_01.png"
    Image.new("RGB", (1280, 720), (10, 20, 30)).save(img)
    film.plans[0].image = film.relatif(img)
    return film


def test_url_du_tunnel():
    from filmstudio.config import Reglages
    assert comfy_local.url_comfy(Reglages()) == "http://127.0.0.1:8188"
    assert comfy_local.url_comfy(Reglages(comfy_colab=True, colab_port=8190)) == "http://127.0.0.1:8190"


def test_rendu_sur_colab_a100_puis_l4(faux_colab, tmp_path, monkeypatch):
    monkeypatch.setenv("FAUX_COLAB_REFUS", "A100")
    film = _film(tmp_path)
    etats = []
    b = Production(film, faux_colab.reglages, etat=etats.append).videos([0])
    assert not b.problemes, b.texte()
    assert film.plans[0].prise
    j = _journal(faux_colab.maison)
    essais = [x["new"] for x in j if "new" in x]
    assert essais[0] == "A100" and essais[-1] == "L4"          # l'A100 d'abord, puis la L4
    assert any(x.get("high_mem") for x in j if x.get("new") == "A100")
    prep = [x for x in j if x.get("exec") == "preparation"][0]["params"]
    assert prep["modeles"] == [{"nom": "ltx-2.5.safetensors", "url": "https://huggingface.co/x/ltx.safetensors",
                                "dossier": "checkpoints"}]
    assert any("carte L4 obtenue" in e for e in etats) and any("ComfyUI prêt sur Colab" in e for e in etats)
    assert colab.DISTANT.actif and colab.DISTANT.gpu == "L4"
    # Déjà prêt : rien à refaire
    assert comfy_local.GESTIONNAIRE.assurer(faux_colab.reglages) is False
    # Avant les voix : la machine Colab reste prête
    Production(film, faux_colab.reglages).liberer_comfy()
    assert colab.DISTANT.actif
    # En quittant : machine libérée
    comfy_local.GESTIONNAIRE.arreter(tout=True)
    assert not colab.DISTANT.actif
    assert not (faux_colab.maison / "faux_colab_session.json").exists()
    assert not comfy_local.repond(colab.DISTANT.url())


def test_a100_preferee_quand_disponible(faux_colab, tmp_path):
    colab.DISTANT.assurer(faux_colab.reglages)
    assert colab.DISTANT.gpu == "A100"
    assert [x["new"] for x in _journal(faux_colab.maison) if "new" in x] == ["A100"]


def test_reprise_d_une_machine_deja_reservee(faux_colab):
    (faux_colab.maison / "faux_colab_session.json").write_text(json.dumps({"gpu": "L4"}))
    colab.DISTANT.assurer(faux_colab.reglages)
    assert colab.DISTANT.gpu == "L4"
    assert not [x for x in _journal(faux_colab.maison) if "new" in x]    # aucune nouvelle réservation


def test_aucune_carte_libre(faux_colab, tmp_path, monkeypatch):
    monkeypatch.setenv("FAUX_COLAB_REFUS", "A100,L4")
    film = _film(tmp_path)
    b = Production(film, faux_colab.reglages).videos([0])
    assert b.problemes and "carte disponible" in b.problemes[0]
    assert b.reprise == delai_incident(b.problemes[0]) == 600       # nouvel essai dans 10 minutes


def test_plantage_de_comfyui_relance_sans_liberer(faux_colab):
    colab.DISTANT.assurer(faux_colab.reglages)
    comfy_local.GESTIONNAIRE.arreter()                    # après un plantage
    assert colab.DISTANT.actif                            # machine et modèles gardés
    assert any(x.get("exec") == "arret" for x in _journal(faux_colab.maison))
    assert colab.DISTANT.assurer(faux_colab.reglages) is True     # ComfyUI relancé au prochain rendu


def test_pas_connecte(faux_colab, monkeypatch):
    # Le faux CLI n'accepte que « adc » : sans lui, Film Studio doit le dire clairement
    binaire = faux_colab.maison / ".local" / "bin" / "colab"
    binaire.write_text(binaire.read_text().replace('if auth != "adc"', 'if True'))
    with pytest.raises(colab.ErreurColab, match="pas connecté"):
        colab.DISTANT.assurer(faux_colab.reglages)


def test_modeles_necessaires_selon_les_reglages(faux_colab):
    modeles, inconnus = colab.modeles_necessaires(faux_colab.reglages)
    assert [m["nom"] for m in modeles] == ["ltx-2.5.safetensors"] and not inconnus
