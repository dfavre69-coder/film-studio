"""Ollama : modèle choisi selon la carte graphique et téléchargé s'il manque."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from filmstudio import ia, ollama
from filmstudio.config import Reglages


class FauxOllama(BaseHTTPRequestHandler):
    installes: list = ["gemma4:e2b"]
    tires: list = []
    demandes: list = []
    corps: list = []
    refus: str = ""

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/api/tags":
            self._json({"models": [{"name": n} for n in self.installes]})

    def do_POST(self):
        corps = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        if self.path == "/api/pull":
            self.tires.append(corps["model"])
            for fait in (0, 5e9, 10e9):
                self.wfile.write(json.dumps({"status": "pulling", "total": 10e9, "completed": fait}).encode() + b"\n")
            self.installes.append(corps["model"])
            self.wfile.write(b'{"status": "success"}\n')
        elif self.path == "/api/chat":
            self.demandes.append(corps["model"])
            self.corps.append(corps)
            if corps["model"].endswith("cloud") and self.refus:
                self.wfile.write(json.dumps({"error": self.refus}).encode() + b"\n")
                return
            self.wfile.write(json.dumps({"message": {"content": '{"plans": []}'}, "done": True}).encode() + b"\n")

    def _json(self, d):
        b = json.dumps(d).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


@pytest.fixture
def serveur():
    FauxOllama.installes, FauxOllama.tires, FauxOllama.demandes = ["gemma4:e2b"], [], []
    FauxOllama.corps, FauxOllama.refus = [], ""
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FauxOllama)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.mark.parametrize("vram,attendu", [(20470, "qwen3.8:27b"), (16376, "gemma4:12b"), (10240, "gemma4:e4b"),
                                          (None, "gemma4:e2b")])
def test_modele_selon_la_carte(vram, attendu):
    assert ollama.modele_optimal(vram) == attendu


def test_modele_telecharge_puis_utilise(serveur, monkeypatch):
    monkeypatch.setattr(ollama, "vram_mo", lambda: 16376)
    etats = []
    r = Reglages(moteur_scenario="ollama", ollama_url=serveur, ollama_auto=True, ollama_cloud=False,
                 ollama_modele="ancien:7b")
    rep = ia.generer("prompt", r, etats.append)
    assert rep == '{"plans": []}'
    assert FauxOllama.tires == ["gemma4:12b"] and FauxOllama.demandes == ["gemma4:12b"]
    assert any("10.0 Go (100 %)" in e for e in etats)
    ia.generer("prompt", r, etats.append)                  # déjà installé : pas de second téléchargement
    assert FauxOllama.tires == ["gemma4:12b"]


def test_modele_manuel_respecte(serveur, monkeypatch):
    monkeypatch.setattr(ollama, "vram_mo", lambda: 24000)
    r = Reglages(moteur_scenario="ollama", ollama_url=serveur, ollama_auto=False, ollama_modele="gemma4:e2b")
    ia.generer("prompt", r)
    assert FauxOllama.tires == [] and FauxOllama.demandes == ["gemma4:e2b"]


def test_modele_cloud(serveur, monkeypatch):
    monkeypatch.setattr(ollama, "vram_mo", lambda: 10240)
    r = Reglages(moteur_scenario="ollama", ollama_url=serveur)          # réglages par défaut : auto + cloud
    assert ia.generer("prompt", r) == '{"plans": []}'
    assert FauxOllama.demandes == ["deepseek-v4-flash:cloud"]
    assert "format" not in FauxOllama.corps[0]                          # non accepté par les modèles cloud


def test_cloud_sans_compte_repli_local(serveur, monkeypatch):
    monkeypatch.setattr(ollama, "vram_mo", lambda: 10240)
    ouvert = []
    monkeypatch.setattr(ollama, "ouvrir_connexion", lambda: ouvert.append(1) or True)
    FauxOllama.refus = "unauthorized: run 'ollama signin'"
    etats = []
    assert ia.generer("prompt", Reglages(moteur_scenario="ollama", ollama_url=serveur), etats.append) == '{"plans": []}'
    assert FauxOllama.demandes == ["deepseek-v4-flash:cloud", "gemma4:e4b"] and ouvert
    assert any("connectez-vous" in e for e in etats)


def test_cloud_refuse_modele_suivant(serveur, monkeypatch):
    """Modèle réservé à l'offre payante : le modèle cloud suivant est essayé."""
    monkeypatch.setattr(ollama, "vram_mo", lambda: 10240)
    FauxOllama.refus = "403 Forbidden: this model requires a subscription"
    ia.generer("prompt", Reglages(moteur_scenario="ollama", ollama_url=serveur))
    assert FauxOllama.demandes[:3] == ["deepseek-v4-flash:cloud", "qwen3.5:cloud", "gpt-oss:120b-cloud"]
    assert FauxOllama.demandes[-1] == "gemma4:e4b"                 # tous refusés : modèle local
