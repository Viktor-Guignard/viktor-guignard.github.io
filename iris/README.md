# IRIS

Une assistante vocale personnelle qui tourne entièrement sur ton Mac : rien n'est envoyé dans le cloud, rien n'est facturé à l'usage.

Tu lui parles, elle répond à voix haute et fait apparaître des cartes à l'écran (notes, chiffres, graphiques, images, météo, minuteur, caméra).

## Comment ça marche

| Brique | Ce qui tourne | Où |
|---|---|---|
| Écoute | Whisper large v3 turbo (via MLX) | sur le Mac |
| Cerveau | un modèle local servi par Ollama (Qwen3 14B par défaut) | sur le Mac |
| Voix | les voix françaises de macOS (commande `say`) | sur le Mac |
| Interface | une page web servie en local, ouverte dans ton navigateur | sur le Mac |

Seuls trois outils sortent sur Internet, et uniquement quand tu les demandes : la recherche Wikipédia, les images (Wikipédia) et la météo (Open-Meteo). Tout le reste fonctionne hors ligne.

## Ce qu'il faut

- Un Mac avec une puce Apple (M1 ou plus récent) et au moins 16 Go de mémoire. Avec 24 Go ou plus, le modèle par défaut est à l'aise.
- [Homebrew](https://brew.sh).
- Environ 12 Go d'espace disque pour les modèles.

## Installation

Dans le Terminal, depuis ce dossier :

```bash
./install.sh
```

Le script installe Ollama et uv, télécharge le cerveau (environ 9 Go) et prépare le programme. Il ne se lance qu'une fois.

## Lancement

Double-clique sur `start.command` (ou `./start.command` dans le Terminal). L'interface s'ouvre dans le navigateur à l'adresse `http://localhost:8765`.

Au tout premier lancement, le modèle d'écoute (environ 1,6 Go) se télécharge : dans Réglages, la ligne « Écoute » passe à « prête » quand c'est fini. Le navigateur demande aussi l'accès au micro, à accepter.

## Utilisation

- **Parler** : touche l'orbe (ou la barre Espace), puis parle normalement. IRIS répond dès que tu t'arrêtes.
- **Couper la parole** : touche l'orbe ou Espace pendant qu'elle parle.
- **Arrêter** : touche l'orbe pendant qu'elle écoute, appuie sur Échap, ou dis « au revoir ».
- **Écrire** : le champ en bas marche aussi, même micro coupé.
- **Cartes** : elles se déplacent à la souris. « Ranger » les remet en grille, « Effacer » vide l'écran.

Exemples : « quelle météo à Lyon ? », « lance un minuteur de dix minutes pour les pâtes », « combien de place il me reste sur le disque ? », « montre-moi une photo d'un ara rouge », « qui a construit la tour Eiffel ? », « ouvre Notes », « mets le volume à trente ».

## Réglages

Tout se règle dans `config.toml` (relance `start.command` après modification).

- **Un prénom** : `user_name = "…"` pour qu'elle t'appelle par ton prénom.
- **Un autre nom** : `name = "…"` change le nom affiché dans l'orbe et celui qu'elle se donne.
- **Une meilleure voix** : macOS propose des voix « Premium » nettement plus naturelles. Réglages Système → Accessibilité → Contenu énoncé → Voix du système → Gérer les voix → Français, puis télécharge une voix Premium. IRIS la choisit toute seule au prochain lancement.
- **Un autre cerveau** : `ollama pull <modèle>`, puis remplace `model` dans `config.toml`. Le modèle doit savoir appeler des outils.

## Limites connues

- **Coupure à la voix** : désactivée par défaut, car sur haut-parleurs le micro entend IRIS et elle se couperait toute seule. Avec un casque, active « Couper la parole à la voix » dans Réglages.
- **Intelligence** : un modèle local de cette taille gère bien les commandes et les questions simples, moins bien les raisonnements longs.
- **Pas de mot d'activation** : il faut toucher l'orbe pour démarrer une conversation ; ensuite elle écoute en continu jusqu'à « au revoir ».
- **Pas encore branché** : mails, agenda, fichiers, domotique, vision par caméra (la carte caméra affiche l'image, mais IRIS ne la voit pas).

## Si ça ne marche pas

Ouvre Réglages dans l'interface : la section « État » dit quelle brique pose problème.

| Message | Quoi faire |
|---|---|
| Serveur hors ligne | Relance `start.command`. |
| Ollama ne répond pas | Lance `ollama serve` dans un Terminal, ou ouvre l'application Ollama. |
| Le modèle … n'est pas téléchargé | Lance la commande `ollama pull …` indiquée. |
| Micro refusé | Autorise le micro pour `localhost` dans les réglages du navigateur. |
| Elle n'entend rien | Vérifie le micro choisi dans Réglages Système → Son → Entrée. |

## Pour développer

```bash
uv run pytest
```

Les tests utilisent un faux serveur Ollama et des doublures pour l'écoute et la voix : ils tournent sur n'importe quelle machine. `IRIS_MOCK=1 uv run python -m server` lance l'interface avec ces doublures.

```
server/   le programme : écoute (stt), cerveau (llm), voix (tts), outils (tools), liaison (app)
web/      l'interface : orbe, cartes, micro
tests/    les tests
```
