"""Écriture du découpage par une IA : prompt, lecture de la réponse, création du film."""
from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Callable

from . import influenceurs
from .config import DUREE_MAX_CONSEILLEE, Reglages
from .projet import NARRATEUR, Film, Lieu, Personnage, Plan, Replique, identifiant

GABARIT = Path(__file__).parent / "assets" / "prompt_film.md"
MOTS_PAR_SECONDE = 2.5     # débit d'une voix française posée


CONSIGNES_SHORT = """
## C'est un Short YouTube

Il sera vu sur un téléphone, à la verticale, souvent sans le son, au milieu de dizaines d'autres vidéos. Il doit retenir le spectateur dès la première seconde.

- Durée totale : {total} secondes au plus (jamais plus de 58). Plans courts, de 3 à 5 secondes.
- Plan 1 = l'accroche : une image forte, surprenante ou émouvante dès la première seconde, avec une réplique qui pose une question ou une tension. Jamais d'introduction, de titre ni de présentation.
- Une seule idée, un seul petit arc : situation, rebondissement, chute. Rythme rapide, pas de temps mort.
- La fin rejoint le début (même lieu, même cadrage ou même phrase) pour que la vidéo boucle naturellement et soit revue.
- Cadrage vertical : le sujet au centre de l'image, en plan rapproché ou en gros plan, rien d'important sur les bords ; le tiers bas de l'image reste dégagé (les sous-titres et les boutons de YouTube s'y affichent).
- Répliques très courtes (10 mots au plus), qui se comprennent aussi lues sans le son.
- `hashtags` : inclure "Shorts".
"""


class ReponseIllisible(ValueError):
    pass


def construire_prompt(film: Film, pitch: str, nb_plans: int = 6, duree_plan: float = 6,
                      duree_max: float = DUREE_MAX_CONSEILLEE) -> str:
    texte = GABARIT.read_text(encoding="utf-8")
    nb_plans = max(1, int(nb_plans))
    duree_plan = min(duree_plan, duree_max)
    remplacements = {
        "{{NB_PLANS}}": str(nb_plans),
        "{{DUREE_MAX}}": f"{duree_max:g}",
        "{{MOTS_MAX}}": str(max(5, round((duree_max - 1) * MOTS_PAR_SECONDE))),
        "{{DUREE_PLAN}}": f"{duree_plan:g}",
        "{{DUREE_TOTALE}}": f"{nb_plans * duree_plan:g}",
        "{{LANGUE}}": film.langue or "français",
        "{{PITCH}}": ((pitch or film.pitch or "").strip() or "(aucune idée fournie : invente une histoire courte et "
                      "touchante)") + influenceurs.consigne_decoupage(film.influenceur),
        "{{STYLE}}": film.style.strip() or "au choix",
        "{{FORMAT}}": {"16:9": "paysage 16:9", "9:16": "vertical 9:16 (format Short)", "1:1": "carré"}.get(
            film.format, film.format),
        "{{SHORT}}": CONSIGNES_SHORT.format(total=min(55, round(nb_plans * duree_plan))) if film.short else "",
    }
    for cle, val in remplacements.items():
        texte = texte.replace(cle, val)
    return texte


def extraire_json(reponse: str):
    """Trouve et lit le JSON d'une réponse d'IA, même entouré de texte ou un peu abîmé."""
    texte = (reponse or "").strip().lstrip("﻿")
    bloc = re.search(r"```(?:json)?\s*(.*?)```", texte, re.S | re.I)
    if bloc:
        texte = bloc.group(1).strip()
    debuts = [i for i in (texte.find("{"), texte.find("[")) if i >= 0]
    if not debuts:
        raise ReponseIllisible("Aucun JSON trouvé dans la réponse.")
    debut = min(debuts)
    fin = max(texte.rfind("}"), texte.rfind("]"))
    texte = texte[debut:fin + 1]
    essais = [texte]
    repare = re.sub(r"^\s*//.*$", "", texte, flags=re.M)
    repare = re.sub(r",(\s*[}\]])", r"\1", repare)
    repare = repare.replace("“", '"').replace("”", '"')
    essais.append(repare)
    erreur = None
    for e in essais:
        for strict in (True, False):
            try:
                return json.loads(e, strict=strict)
            except json.JSONDecodeError as err:
                erreur = err
    raise ReponseIllisible(f"JSON invalide : {erreur}")


def _txt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        return ", ".join(_txt(x) for x in v)
    return str(v).strip()


def _nombre(v, defaut: float, mini: float, maxi: float) -> float:
    try:
        x = float(str(v).replace(",", ".").rstrip("s ").strip())
    except (TypeError, ValueError):
        return defaut
    return min(maxi, max(mini, x))


def film_depuis_ia(reponse: str, base: Film, duree_plan: float = 6,
                  duree_max: float = DUREE_MAX_CONSEILLEE
                   ) -> tuple[Film, list[str]]:
    """Construit un film (personnages, lieux, plans) à partir de la réponse de l'IA.

    Les réglages de `base` (style, format, voix, dossier…) sont conservés. Renvoie aussi les
    remarques sur ce qui a dû être corrigé."""
    donnees = extraire_json(reponse)
    if isinstance(donnees, list):
        donnees = {"plans": donnees}
    if not isinstance(donnees, dict):
        raise ReponseIllisible("La réponse n'est pas un objet JSON.")
    plans_bruts = donnees.get("plans") or donnees.get("scenes") or donnees.get("shots") or []
    if not plans_bruts:
        raise ReponseIllisible("La réponse ne contient aucun plan (« plans »).")
    remarques: list[str] = []
    film = Film.depuis_dict(base.vers_dict(), base.dossier)
    film.personnages, film.lieux, film.plans = [], [], []
    film.influenceur = dict(base.influenceur or {})
    film.titre = _txt(donnees.get("titre")) or base.titre

    ids: set[str] = set()
    for p in donnees.get("personnages") or []:
        if not isinstance(p, dict) or not _txt(p.get("nom")):
            continue
        ident = identifiant(_txt(p["nom"]), ids)
        ids.add(ident)
        film.personnages.append(Personnage(id=ident, nom=_txt(p["nom"]), description=_txt(p.get("description")),
                                           apparence=_txt(p.get("apparence") or p.get("appearance")),
                                           voix=_txt(p.get("voix"))))
    ids = set()
    for l in donnees.get("lieux") or []:
        if not isinstance(l, dict) or not _txt(l.get("nom")):
            continue
        ident = identifiant(_txt(l["nom"]), ids)
        ids.add(ident)
        film.lieux.append(Lieu(id=ident, nom=_txt(l["nom"]), description=_txt(l.get("description")),
                               apparence=_txt(l.get("apparence") or l.get("appearance"))))

    for n, p in enumerate(plans_bruts, 1):
        if not isinstance(p, dict):
            remarques.append(f"Plan {n} ignoré (format inattendu).")
            continue
        plan = Plan(titre=_txt(p.get("titre")) or f"Plan {n}", action=_txt(p.get("action")),
                    image_prompt=_txt(p.get("image") or p.get("image_prompt")),
                    personnes=_txt(p.get("personnes") or p.get("staging")),
                    mouvement=_txt(p.get("mouvement") or p.get("motion")), camera=_txt(p.get("camera")),
                    duree=_nombre(p.get("duree"), min(duree_plan, duree_max), 2, duree_max),
                    enchainer=bool(p.get("enchainer")) and n > 1)
        nom_lieu = _txt(p.get("lieu"))
        if nom_lieu:
            lieu = film.lieu(nom_lieu)
            if lieu is None:
                ident = identifiant(nom_lieu, {l.id for l in film.lieux})
                lieu = Lieu(id=ident, nom=nom_lieu)
                film.lieux.append(lieu)
                remarques.append(f"Plan {n} : lieu « {nom_lieu} » absent de la liste, ajouté (à décrire).")
            plan.lieu = lieu.id
        noms = p.get("personnages") or []
        if isinstance(noms, str):
            noms = [x.strip() for x in noms.split(",") if x.strip()]
        for nom in noms:
            perso = film.personnage(_txt(nom))
            if perso is None:
                ident = identifiant(_txt(nom), {x.id for x in film.personnages})
                perso = Personnage(id=ident, nom=_txt(nom))
                film.personnages.append(perso)
                remarques.append(f"Plan {n} : personnage « {_txt(nom)} » absent de la liste, ajouté (à décrire).")
            if perso.id not in plan.personnages:
                plan.personnages.append(perso.id)
        for r in p.get("repliques") or p.get("dialogues") or []:
            if isinstance(r, str):
                r = {"personnage": NARRATEUR, "texte": r}
            if not isinstance(r, dict) or not _txt(r.get("texte")):
                continue
            qui = _txt(r.get("personnage")) or NARRATEUR
            perso = film.personnage(qui)
            if perso is not None:
                qui = perso.nom
            elif qui.lower() not in ("narrateur", "narrator", "voix off"):
                remarques.append(f"Plan {n} : « {qui} » parle mais n'est pas un personnage : lu par le narrateur.")
                qui = NARRATEUR
            else:
                qui = NARRATEUR
            plan.repliques.append(Replique(qui, _txt(r["texte"])))
        film.plans.append(plan)
    pub = donnees.get("publication")
    if isinstance(pub, dict):
        tags = pub.get("hashtags") or []
        if isinstance(tags, str):
            tags = [t for t in re.split(r"[\s,]+", tags) if t]
        film.publication = {"titre": _txt(pub.get("titre")), "description": _txt(pub.get("description")),
                            "hashtags": [t.strip().lstrip("#") for t in tags if str(t).strip()][:8]}
    if film.short:
        total = sum(p.duree for p in film.plans)
        if total > 60:
            remarques.append(f"Short trop long : environ {total:.0f} s prévues (60 s au plus). "
                             "Raccourcissez des plans ou supprimez-en.")
    for perso in film.personnages:
        if not perso.apparence:
            remarques.append(f"Personnage « {perso.nom} » sans apparence : décrivez-le pour qu'il reste reconnaissable.")
    remarques += influenceurs.appliquer(film, film.influenceur)
    return film, remarques


# ---------------------------------------------------------------------------
# Longs films : découpage en deux temps (plan d'ensemble, puis séquence par séquence)
# ---------------------------------------------------------------------------
TAILLE_LOT = 20      # au-delà, un seul appel donne souvent bien moins de plans que demandé

ETAPE_ENSEMBLE = """

=== ÉTAPE 1 SUR 2 : PLAN D'ENSEMBLE (n'écris PAS encore les plans) ===
Le film fait {n} plans : trop pour une seule réponse. Conçois d'abord le film entier. Réponds UNIQUEMENT avec ce JSON :
{{"titre": "...", "publication": {{...comme décrit plus haut...}},
  "personnages": [...comme décrit plus haut, TOUS les personnages du film...],
  "lieux": [...comme décrit plus haut, TOUS les lieux du film...],
  "sequences": [{{"titre": "titre court", "resume": "4 à 6 phrases : ce qui se passe, qui fait et dit quoi, comment ça se termine",
                  "lieux": ["noms"], "personnages": ["noms"], "nb_plans": 12}}]}}
Entre {nmin} et {nmax} séquences de 8 à 20 plans ; la SOMME des nb_plans vaut EXACTEMENT {n}. L'histoire complète,
du début à la fin, doit tenir dans ces séquences."""

ETAPE_SEQUENCE = """

=== ÉTAPE 2 : SÉQUENCE {k} SUR {total} ===
Le film est déjà conçu. Personnages et lieux (garde EXACTEMENT ces noms, n'en invente pas d'autres) :
{elements}

Déroulé du film :
{deroule}

Écris maintenant UNIQUEMENT la séquence {k} « {titre} » : {resume}
{suite}Écris EXACTEMENT {m} plans, dans l'ordre, au format des plans décrit plus haut.
Réponds UNIQUEMENT avec ce JSON : {{"plans": [ ... {m} plans ... ]}}"""


def _repartir(sequences: list[dict], n: int) -> list[dict]:
    """Ajuste le nombre de plans des séquences pour faire exactement n, au plus TAILLE_LOT par appel."""
    seqs = [s for s in sequences if isinstance(s, dict)] or [{"titre": "Film", "resume": "", "nb_plans": n}]
    voulus = [max(1, int(_nombre(s.get("nb_plans"), n / len(seqs), 1, 200))) for s in seqs]
    total = sum(voulus)
    parts = [max(1, round(v * n / total)) for v in voulus]
    i = 0
    while sum(parts) != n:                      # arrondis : on corrige une séquence à la fois
        j = i % len(parts)
        if sum(parts) > n and parts[j] > 1:
            parts[j] -= 1
        elif sum(parts) < n:
            parts[j] += 1
        i += 1
    out = []
    for s, m in zip(seqs, parts):               # séquence trop longue pour un appel : coupée en morceaux
        morceaux = -(-m // TAILLE_LOT)
        for q in range(morceaux):
            taille = m // morceaux + (1 if q < m % morceaux else 0)
            titre = _txt(s.get("titre")) + (f" ({q + 1}/{morceaux})" if morceaux > 1 else "")
            out.append({**s, "titre": titre, "nb_plans": taille})
    return out


def _appel_json(prompt: str, reglages: Reglages, etat, arret, quoi: str, essais: int = 3):
    """Un appel à l'IA dont on attend du JSON ; refait en cas de réponse illisible ou d'incident passager."""
    derniere = None
    for n in range(1, essais + 1):
        try:
            return extraire_json(generer(prompt, reglages, etat, arret))
        except ReponseIllisible as e:
            derniere = e
        except Exception as e:                       # incident de l'outil (Claude Code, Ollama)
            if getattr(e, "bloquante", False) or type(e).__name__ in ("Arrete", "ErreurCloud"):
                raise
            derniere = e
        if etat and n < essais:
            etat(f"{quoi} : nouvel essai ({n + 1}/{essais}) après « {str(derniere)[:80]} »")
    raise derniere


def _cache_decoupage(cle: str) -> Path:
    from .config import dossier_config
    d = dossier_config() / "decoupages_en_cours"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{cle}.json"


def ecrire_decoupage(film: Film, pitch: str, nb_plans: int, duree_plan: float, duree_max: float,
                     reglages: Reglages, etat: Callable[[str], None] | None = None,
                     arret: threading.Event | None = None) -> str:
    """Écrit le découpage. Jusqu'à TAILLE_LOT plans : un seul appel. Au-delà : un plan d'ensemble (personnages,
    lieux, séquences), puis chaque séquence séparément, en rappelant la fin de la précédente. Renvoie le JSON
    complet, comme une réponse en un seul appel."""
    base = construire_prompt(film, pitch, nb_plans, duree_plan, duree_max)
    if nb_plans <= TAILLE_LOT:
        return json.dumps(_appel_json(base, reglages, etat, arret, "Découpage"), ensure_ascii=False)

    def dire(m):
        if etat:
            etat(m)
    # Avancement gardé sur disque : après un échec ou un arrêt, on repart de la dernière séquence écrite
    import hashlib
    cache = _cache_decoupage(hashlib.sha1(base.encode("utf-8")).hexdigest()[:16])
    try:
        etat_cache = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
    except (OSError, ValueError):
        etat_cache = {}

    def sauver():
        cache.write_text(json.dumps(etat_cache, ensure_ascii=False), encoding="utf-8")

    ensemble = etat_cache.get("ensemble")
    if ensemble:
        dire(f"Reprise du découpage : plan d'ensemble et {len(etat_cache.get('lots') or [])} séquence(s) déjà écrits.")
    else:
        dire(f"Long film ({nb_plans} plans) : plan d'ensemble d'abord…")
        nseq = max(2, round(nb_plans / 14))
        ensemble = _appel_json(base + ETAPE_ENSEMBLE.format(n=nb_plans, nmin=max(2, nseq - 2), nmax=nseq + 3),
                               reglages, etat, arret, "Plan d'ensemble")
        if not isinstance(ensemble, dict):
            raise ReponseIllisible("Le plan d'ensemble n'est pas un objet JSON.")
        etat_cache = {"ensemble": ensemble, "lots": []}
        sauver()
    sequences = _repartir(ensemble.get("sequences") or [], nb_plans)
    elements = json.dumps(
        {"personnages": [{"nom": p.get("nom"), "apparence": p.get("apparence")}
                         for p in ensemble.get("personnages") or [] if isinstance(p, dict)],
         "lieux": [l.get("nom") for l in ensemble.get("lieux") or [] if isinstance(l, dict)]}, ensure_ascii=False)
    deroule = "\n".join(f"{i}. {_txt(s.get('titre'))} ({s['nb_plans']} plans) : {_txt(s.get('resume'))}"
                        for i, s in enumerate(sequences, 1))
    plans: list = []
    lots = etat_cache.setdefault("lots", [])
    for k, s in enumerate(sequences, 1):
        m = s["nb_plans"]
        if k <= len(lots):                          # séquence déjà écrite lors d'un essai précédent
            plans += lots[k - 1]
            continue
        suite = ""
        if plans:
            fin = plans[-2:]
            suite = ("La séquence précédente se termine par ces plans (enchaîne naturellement) :\n"
                     + json.dumps(fin, ensure_ascii=False)[:1500] + "\n")
        demande = base + ETAPE_SEQUENCE.format(k=k, total=len(sequences), elements=elements, deroule=deroule,
                                               titre=_txt(s.get("titre")), resume=_txt(s.get("resume")),
                                               suite=suite, m=m)
        recus: list = []
        for essai in (1, 2):
            dire(f"Séquence {k}/{len(sequences)} « {_txt(s.get('titre'))} » : {m} plans"
                 + (" (plans manquants redemandés)" if essai == 2 else "") + "…")
            d = _appel_json(demande, reglages, etat, arret, f"Séquence {k}")
            lot = d.get("plans") if isinstance(d, dict) else d if isinstance(d, list) else []
            recus += [p for p in (lot or []) if isinstance(p, dict)]
            if len(recus) >= m * 0.8:
                break
            demande = base + ETAPE_SEQUENCE.format(
                k=k, total=len(sequences), elements=elements, deroule=deroule, titre=_txt(s.get("titre")),
                resume=_txt(s.get("resume")), m=m - len(recus),
                suite="Les plans suivants de cette séquence sont déjà écrits ; écris ceux qui viennent APRÈS :\n"
                      + json.dumps(recus[-2:], ensure_ascii=False)[:1500] + "\n")
        plans += recus[:m]
        lots.append(recus[:m])
        sauver()
    dire(f"Découpage assemblé : {len(plans)} plans sur {nb_plans} demandés.")
    complet = {k: v for k, v in ensemble.items() if k != "sequences"}
    complet["plans"] = plans
    try:
        cache.unlink()
    except OSError:
        pass
    return json.dumps(complet, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Envoi du prompt à une IA
# ---------------------------------------------------------------------------
def generer(prompt: str, reglages: Reglages, etat: Callable[[str], None] | None = None,
            arret: threading.Event | None = None) -> str:
    """Envoie le prompt au moteur choisi dans les réglages (Claude ou Ollama) et renvoie la réponse."""
    if reglages.moteur_scenario == "claude":
        from . import forfait

        def attente(s):
            if etat:
                etat(f"Claude écrit le découpage… {int(s)} s")
        return forfait.generer_claude(prompt, reglages, attente, arret)
    if reglages.moteur_scenario == "ollama":
        from . import ollama

        def ecrire(cloud=None, modele_cloud=""):
            modele = ollama.preparer(reglages, etat, arret, cloud, modele_cloud)
            r = reglages.copie(ollama_modele=modele)

            def progression(texte, stats):
                if etat:
                    etat(f"Ollama ({modele}) écrit le découpage… {stats.caracteres} caractères"
                         + (" (réflexion)" if stats.reflexion else ""))
            return ollama.generer(prompt, r, progression, arret)

        if not (reglages.ollama_auto and reglages.ollama_cloud):
            return ecrire()
        essais = [reglages.ollama_modele_cloud] + [m for m in ollama.CLOUD_SECOURS if m != reglages.ollama_modele_cloud]
        derniere = None
        for mc in essais:
            try:
                return ecrire(True, mc)
            except ollama.ErreurCloud as e:
                derniere = e
                m = str(e).lower()
                if any(k in m for k in ("unauthorized", "401", "signin", "sign in")):
                    ollama.ouvrir_connexion()
                    if etat:
                        etat("Modèle cloud : connectez-vous à votre compte ollama.com dans la fenêtre ouverte. "
                             "En attendant, découpage avec un modèle local.")
                    break
                if etat:
                    etat(f"Modèle cloud {mc} indisponible ({str(e)[:100]}) : essai suivant…")
        if etat and derniere is not None:
            etat("Aucun modèle cloud disponible : découpage avec un modèle local.")
        return ecrire(cloud=False)
    raise ValueError("Mode copier-coller : copiez le prompt dans votre IA, puis collez sa réponse.")
