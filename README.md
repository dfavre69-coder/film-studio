# Film Studio

![Film Studio : votre histoire devient un court-métrage d'animation](docs/capture.png)

**Des courts-métrages d'animation par IA, fabriqués sur votre PC, avec des personnages qui restent les mêmes d'un plan à l'autre.**

Vous écrivez votre idée en quelques phrases. Film Studio s'occupe du reste :

1. **Le découpage.** Claude écrit les personnages, les lieux et les plans, avec leurs répliques. Il passe par votre abonnement, sans clé API. Vous pouvez aussi utiliser Ollama en local, ou copier-coller le prompt dans l'IA de votre choix.
2. **Les fiches de référence.** ChatGPT dessine une fiche pour chaque personnage et chaque lieu. Il passe lui aussi par votre abonnement, sans clé API.
3. **La première image de chaque plan.** ChatGPT la dessine en recevant les fiches. Les personnages gardent ainsi la même apparence.
4. **Les voix.** Qwen3-TTS lit les répliques en français. Chaque personnage peut avoir sa propre voix (clonée ou prédéfinie).
5. **Les vidéos.** ComfyUI anime chaque plan sur votre carte graphique, avec le modèle de votre choix (LTX-2.5, Wan…). Un plan peut repartir de la dernière image du précédent, pour un enchaînement sans coupure.
6. **Le montage.** ffmpeg assemble les plans, mixe les voix, le son du modèle et la musique, normalise le volume et écrit les sous-titres (.srt).

**Shorts YouTube.** Cochez « Short YouTube » et vous obtenez une vidéo verticale de moins d'une minute. Le découpage commence par une accroche dès la première seconde et se termine sur une fin qui boucle. Les sous-titres sont incrustés mot à mot dans l'image, car beaucoup regardent les Shorts sans le son. Une **fiche de publication** (titre, description, hashtags) est prête à copier, pour les films comme pour les Shorts.

Rien n'est figé. Chaque plan garde ses prises : vous pouvez en refaire une, choisir la meilleure, corriger une réplique ou remplacer une image. Seul ce qui a changé est refait.

## Aperçu

| Personnages et lieux | Production |
|---|---|
| ![Fiches des personnages et des lieux](docs/personnages.png) | ![Fabrication du film, étape par étape](docs/production.png) |

Chaque personnage a sa fiche de référence et peut avoir sa propre voix. Un seul bouton enchaîne les fiches, les premières images, les voix, les vidéos et le montage.

## Ce qu'il faut

| | Obligatoire ? | Rôle |
|---|---|---|
| Windows 10/11 et une carte NVIDIA (16 Go de mémoire vidéo ou plus conseillés) | oui | rendu des vidéos |
| ComfyUI avec un modèle image → vidéo (LTX-2.5 conseillé) : `install.bat` installe les deux | oui | vidéos |
| Abonnement Claude (Pro ou Max) + Claude Code | non | découpage (sinon Ollama ou copier-coller) |
| Abonnement ChatGPT + Codex | non | fiches et premières images (sinon ComfyUI ou vos images) |
| Un environnement Python avec [Qwen3-TTS](https://github.com/QwenLM/Qwen3-TTS) | non | voix françaises |

## Installation

1. Téléchargez le dépôt (bouton **Code → Download ZIP**) et décompressez-le.
2. Double-cliquez sur **`install.bat`**. Il installe Python si besoin, puis les dépendances, et crée un raccourci sur le Bureau. Il propose aussi :
   - d'installer et de connecter Claude Code et Codex ;
   - d'installer ComfyUI (avec l'outil officiel comfy-cli) ;
   - de télécharger les modèles vidéo LTX-2.5 ;
   - de préparer le workflow officiel « LTX-2.5 Image to Video », converti automatiquement au format API.
3. C'est prêt. Film Studio démarre et arrête ComfyUI tout seul quand il en a besoin. Le [guide](docs/GUIDE.md) explique comment utiliser un autre workflow si vous le souhaitez.

Si Whiteboard Studio est installé, Film Studio reprend ses réglages au premier lancement : Qwen3-TTS, voix clonée, Ollama, Claude Code et Codex.

## Premier film en 5 minutes

1. **Film d'exemple** charge « La luciole qui avait peur du noir » : 3 plans, 2 personnages et 2 lieux.
2. Cliquez sur **Enregistrer** et choisissez un dossier.
3. Dans l'onglet **4. Production**, cliquez sur **▶ Tout produire**.
4. **Regarder le film**.

## Plans de 10 secondes et test de vitesse

Un plan dure 10 secondes au plus. Au-delà, une carte de 16 Go manque de mémoire vidéo et la production peut devenir deux fois plus lente. Si les répliques d'un plan durent plus longtemps, il est fait en plusieurs rendus enchaînés.

**Production → Test de vitesse…** chronomètre plusieurs durées sur votre machine et propose le meilleur réglage.

## Rendu sur Google Colab (A100 ou L4 de Google)

Votre abonnement Google AI (Gemini) inclut des unités de calcul Google Colab chaque mois. Film Studio peut s'en servir pour rendre les images et les vidéos sur une carte graphique de Google au lieu de celle de votre PC. Les voix, Claude, Ollama et le montage restent sur votre PC.

1. Double-cliquez une fois sur **`installer_colab.bat`**. Il installe WSL et Ubuntu si besoin (le Colab CLI officiel de Google ne fonctionne que sous Linux), puis le CLI et une clé SSH, et connecte votre compte Google.
2. Dans **Réglages → Google Colab**, cochez **Rendre sur Google Colab**. **Essai complet…** vérifie toute la chaîne.

Pendant une production, Film Studio fait tout seul :

- il réserve une carte en essayant **l'A100 d'abord, puis la L4** (réglable) ;
- il installe ComfyUI sur la machine et télécharge les modèles de vos workflows (LTX-2.5, Z-Image, FLUX.2 Klein) depuis les serveurs de Google, en quelques minutes ;
- il ouvre un tunnel SSH : le ComfyUI de Colab répond sur `http://127.0.0.1:8190`, et le reste de Film Studio fonctionne comme en local ;
- il **libère la machine** après 15 minutes sans rendu (réglable) et en quittant. Les unités ne sont consommées que pendant qu'une machine est réservée ;
- s'il n'y a aucune carte libre, il réessaie toutes les 10 minutes. Si ComfyUI plante, il le relance sans perdre la machine ni les modèles.

Les workflows restent ceux installés dans Film Studio. Un workflow importé à la main dont les modèles ne viennent pas d'un workflow officiel n'a pas ses fichiers sur Colab.

## Ollama : modèle choisi tout seul, local ou cloud

Avec « Ollama » coché pour le découpage, Film Studio choisit le modèle lui-même (case « modèle Ollama choisi tout seul ») :

- **dans le cloud** (case « dans le cloud », par défaut) : `deepseek-v4-flash:cloud` (puis `qwen3.5:cloud` et `gpt-oss:120b-cloud` si le précédent est refusé), qui tourne chez Ollama. Rien à télécharger, la carte graphique reste libre pour les images et les vidéos. Il faut un compte gratuit ollama.com (avec des limites d'usage) : si vous n'êtes pas connecté, la fenêtre `ollama signin` s'ouvre et le découpage se fait en attendant avec un modèle local ;
- **en local** : le meilleur modèle qui tient dans votre carte graphique (`qwen3.8:27b` à partir de 20 Go, `gemma4:12b` à partir de 12 Go, `gemma4:e4b` à partir de 8 Go), téléchargé au premier découpage avec l'avancement affiché.

Ollama est démarré tout seul s'il est installé mais arrêté. Le modèle cloud se change dans Réglages › Ollama.

## Longs films (plus de 20 plans)

Une IA à qui l'on demande 100 plans d'un coup en écrit souvent bien moins. Au-delà de 20 plans, le découpage se fait en deux temps, quel que soit le moteur (Claude ou Ollama) :

1. **Plan d'ensemble** : titre, tous les personnages, tous les lieux, et les séquences du film (résumé de chacune, nombre de plans ; la somme fait exactement le nombre demandé) ;
2. **Séquence par séquence** (20 plans au plus par appel), avec le déroulé complet et la fin de la séquence précédente pour enchaîner ; s'il manque des plans, ils sont redemandés.

Le résultat est assemblé en un seul découpage, comme d'habitude.

Robustesse : chaque appel est refait jusqu'à 3 fois si la réponse est illisible ou si l'outil a un incident passager, et l'avancement (plan d'ensemble, séquences déjà écrites) est gardé sur disque : relancer « Écrire le découpage » repart de la séquence qui a échoué. Avec Claude, les outils de Claude Code (écriture de fichiers, commandes…) sont désactivés pour ces appels — sans quoi Claude enregistrait parfois le JSON dans un fichier et ne renvoyait qu'un compte rendu — et la longueur de réponse autorisée est relevée (`CLAUDE_CODE_MAX_OUTPUT_TOKENS`).

## Personnages d'Influenceurs IA Studio

Si [Influenceurs IA Studio](https://github.com/dfavre69-coder/influenceurs-ia-studio) est installé sur la machine, Film Studio le trouve tout seul et l'onglet « 1. Histoire » propose : **Avec un personnage d'Influenceurs IA Studio**. L'influenceur choisi :

- est imposé à Claude comme l'un des personnages principaux du découpage, avec son nom ;
- garde son visage : sa fiche est redessinée dans le style du film **d'après son portrait** (ChatGPT avec la photo jointe, ou FLUX.2 Klein en local ; à défaut, la photo sert de fiche) ;
- parle avec **sa propre voix** : l'extrait de référence de l'influenceur est cloné par Qwen3-TTS (un modèle « Base » est pris automatiquement pour ses répliques).

La base d'Influenceurs IA Studio est seulement lue ; le portrait et la voix sont copiés dans le dossier du film.

## Personnages en double

**Prévenir** : au découpage, Claude écrit pour chaque plan le nombre exact de personnages visibles et la place de chacun (« exactly one character in the frame: Léon, standing on the right; the left side shows the open doorway »). Cette mise en place ouvre le prompt de chaque première image, ChatGPT comme ComfyUI.

**Ressemblance avec FLUX.2 Klein** : si le workflow FLUX.2 Klein est installé et que les images sont faites en local, les plans à un ou deux personnages partent de leurs fiches de référence (visage, couleurs, vêtements gardés d'un plan à l'autre), avec la consigne « chaque personnage n'apparaît qu'une seule fois ». Réglage `klein_fiches` (vrai par défaut) dans config.json.

Si la version de ComfyUI refuse le workflow Klein avec fiches, l'appli n'insiste pas : les premières images sont faites avec le workflow habituel (signalé dans le bilan).

**Rattraper** :

Les modèles d'image (ChatGPT comme ComfyUI) dessinent parfois deux fois le même personnage. Chaque fiche de personnage et chaque première image de plan est vérifiée automatiquement : les visages sont détectés (YuNet) et comparés entre eux et avec les fiches des personnages du plan (SFace). Modèles OpenCV d'environ 39 Mo, téléchargés une fois dans le dossier des réglages.

- un personnage du plan reconnu deux fois, ou deux visages identiques alors qu'il y a plus de visages que de personnages prévus → l'image est refaite, avec une consigne explicite (« chaque personnage n'apparaît qu'une seule fois »), jusqu'à 3 essais ;
- une fiche de personnage doit montrer un seul personnage ;
- les petits visages lointains (foules) ne comptent pas ; deux personnages différents qui se ressemblent ne sont pas pris pour un doublon s'ils sont bien prévus dans le plan ;
- cas douteux (un visage baissé ou de profil ressemble peu au même visage de face) : **Claude regarde l'image** (coiffure, vêtements, silhouette, liste des personnages prévus) et dit s'il y a un doublon — Claude Code avec le seul outil de lecture, par l'abonnement ;
- sans OpenCV, sans connexion ou sans Claude, le contrôle concerné est simplement sauté.

## Ligne de commande

```
python -m filmstudio exemple "D:\Films\Luciole"
python -m filmstudio produire "D:\Films\Luciole"
python -m filmstudio etape videos "D:\Films\Luciole" --plans 2,3 --refaire
python -m filmstudio verifier-comfy
python -m filmstudio verifier-ia --outil codex
python -m filmstudio colab essai --gpu A100
python -m filmstudio colab etat
```

## Publier sur GitHub

Double-cliquez sur **`publier_github.bat`**. La première fois, il crée le dépôt sur votre compte. Les fois suivantes, il envoie vos modifications.

## Licence

MIT. Film Studio ne contient aucun modèle d'IA. Les modèles que vous utilisez dans ComfyUI ont leur propre licence : vérifiez-la avant tout usage commercial. Le [guide](docs/GUIDE.md#licences-des-modèles) donne les principaux cas.
