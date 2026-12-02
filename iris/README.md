# IRIS

Une assistante vocale personnelle installée sur ton Mac. Tu lui parles, elle répond à voix haute et fait apparaître des cartes à l'écran (notes, chiffres, graphiques, images, météo, minuteur, caméra). Elle retient ce que tu lui apprends sur toi et te rappelle ce que tu lui demandes.

Son cerveau se choisit : Gemini, en ligne, avec ta clé gratuite, ou un modèle local qui ne sort pas du Mac.

## Comment ça marche

| Brique | Ce qui tourne | Où |
|---|---|---|
| Écoute | Whisper large v3 turbo (via MLX) | sur le Mac |
| Cerveau | Gemini, avec ta clé | chez Google |
| Cerveau de secours (option) | un modèle local servi par Ollama (Qwen3 14B par défaut) | sur le Mac |
| Voix | les voix françaises de macOS (commande `say`) | sur le Mac |
| Mémoire et rappels | des fichiers dans le dossier `~/.iris` | sur le Mac |
| Interface | une page web servie en local, ouverte dans ton navigateur | sur le Mac |

Ce qui sort du Mac :

- **Avec Gemini** : le texte de la conversation (ce que tu dis, une fois transcrit, ce qu'elle a retenu sur toi et le résultat des outils) part chez Google. Le son du micro et l'image de la caméra restent sur le Mac.
- **Avec le cerveau local** : rien.
- **Dans les deux cas** : la recherche Wikipédia, les images (Wikipédia) et la météo (Open-Meteo) passent par Internet, uniquement quand tu les demandes.

## Ce qu'il faut

- Un Mac avec une puce Apple (M1 ou plus récent).
- [Homebrew](https://brew.sh).
- Une clé Gemini gratuite, à créer sur [Google AI Studio](https://aistudio.google.com/apikey) avec ton compte Google. Elle est distincte de ton abonnement Google : sans carte bancaire enregistrée, rien ne peut être facturé, et quand le quota gratuit est épuisé IRIS le dit et il faut attendre.
- Environ 2 Go d'espace disque. Pour le cerveau local en plus : 16 Go de mémoire au minimum et environ 10 Go de disque.

## Installation

Dans le Terminal, depuis ce dossier :

```bash
./install.sh
```

Le script installe uv et prépare le programme. Il ne se lance qu'une fois.

Pour installer aussi le cerveau local (Ollama et un modèle d'environ 9 Go), qui prend le relais quand Gemini est indisponible ou quand tu n'as pas de clé :

```bash
./install.sh --local
```

## Lancement

Double-clique sur `start.command` (ou `./start.command` dans le Terminal). L'interface s'ouvre dans le navigateur à l'adresse `http://localhost:8765`.

Au tout premier lancement :

1. Ouvre Réglages dans l'interface, colle ta clé Gemini et clique sur Enregistrer. La ligne « Cerveau » passe au vert. La clé est gardée sur le Mac, dans `~/.iris`, lisible par toi seul.
2. Le modèle d'écoute (environ 1,6 Go) se télécharge : la ligne « Écoute » passe à « prête » quand c'est fini.
3. Le navigateur demande l'accès au micro, à accepter.

## Utilisation

- **Parler** : touche l'orbe (ou la barre Espace), puis parle normalement. IRIS répond dès que tu t'arrêtes.
- **Couper la parole** : touche l'orbe ou Espace pendant qu'elle parle.
- **Arrêter** : touche l'orbe pendant qu'elle écoute, appuie sur Échap, ou dis « au revoir ».
- **Écrire** : le champ en bas marche aussi, même micro coupé.
- **Cartes** : elles se déplacent à la souris. « Ranger » les remet en grille, « Effacer » vide l'écran.

- **Mémoire** : « retiens que mon frère s'appelle Malo », « qu'est-ce que tu sais sur moi ? », « oublie ce que tu sais sur mon frère ». Elle retient aussi d'elle-même ce que tu lui apprends de durable.
- **Rappels** : « rappelle-moi dans vingt minutes de sortir le linge », « rappelle-moi tous les jours à huit heures de prendre mes vitamines », « quels sont mes rappels ? », « annule le rappel du linge ». À l'heure dite, elle l'annonce à voix haute, affiche une carte et envoie une notification macOS.

Exemples : « quelle météo à Lyon ? », « lance un minuteur de dix minutes pour les pâtes », « combien de place il me reste sur le disque ? », « montre-moi une photo d'un ara rouge », « qui a construit la tour Eiffel ? », « ouvre Notes », « mets le volume à trente ».

## Réglages

Tout se règle dans `config.toml` (relance `start.command` après modification).

- **Un prénom** : `user_name = "…"` pour qu'elle t'appelle par ton prénom.
- **Un autre nom** : `name = "…"` change le nom affiché dans l'orbe et celui qu'elle se donne.
- **Une meilleure voix** : macOS propose des voix « Premium » nettement plus naturelles. Réglages Système → Accessibilité → Contenu énoncé → Voix du système → Gérer les voix → Français, puis télécharge une voix Premium. IRIS la choisit toute seule au prochain lancement.
- **Choisir le cerveau** : `provider` vaut `"auto"` (Gemini si une clé est enregistrée, sinon le cerveau local), `"gemini"` ou `"ollama"`.
- **Un autre cerveau local** : `ollama pull <modèle>`, puis remplace `model` dans `config.toml`. Le modèle doit savoir appeler des outils.

## Limites connues

- **Coupure à la voix** : désactivée par défaut, car sur haut-parleurs le micro entend IRIS et elle se couperait toute seule. Avec un casque, active « Couper la parole à la voix » dans Réglages.
- **Quota Gemini** : la clé gratuite limite le nombre de demandes par minute et par jour. IRIS essaie plusieurs modèles Gemini à la suite, puis le cerveau local s'il est installé.
- **Cerveau local** : un modèle de cette taille gère bien les commandes et les questions simples, moins bien les raisonnements longs.
- **Rappels** : ils sonnent tant qu'IRIS est lancée. Ceux qui tombent pendant qu'elle est éteinte sont annoncés « en retard » au lancement suivant.
- **Pas de mot d'activation** : il faut toucher l'orbe pour démarrer une conversation ; ensuite elle écoute en continu jusqu'à « au revoir ».
- **Pas encore branché** : mails, agenda, fichiers, domotique, vision par caméra (la carte caméra affiche l'image, mais IRIS ne la voit pas).

## Si ça ne marche pas

Ouvre Réglages dans l'interface : la section « État » dit quelle brique pose problème.

| Message | Quoi faire |
|---|---|
| Serveur hors ligne | Relance `start.command`. |
| Aucun cerveau n'est prêt | Colle ta clé Gemini dans Réglages, ou lance `./install.sh --local`. |
| Google refuse la clé Gemini | Recopie la clé en entier depuis Google AI Studio, ou crées-en une nouvelle. |
| Le quota gratuit de Gemini est épuisé | Attends quelques minutes (ou le lendemain pour le quota du jour). |
| Le cerveau local (Ollama) ne répond pas | Lance `ollama serve` dans un Terminal, ou ouvre l'application Ollama. |
| Le modèle … n'est pas téléchargé | Lance la commande `ollama pull …` indiquée. |
| Micro refusé | Autorise le micro pour `localhost` dans les réglages du navigateur. |
| Elle n'entend rien | Vérifie le micro choisi dans Réglages Système → Son → Entrée. |

## Pour développer

```bash
uv run pytest
```

Les tests utilisent de faux serveurs Gemini et Ollama et des doublures pour l'écoute et la voix : ils tournent sur n'importe quelle machine. `IRIS_MOCK=1 uv run python -m server` lance l'interface avec ces doublures.

```
server/   le programme : écoute (stt), cerveaux (gemini, llm, brain), voix (tts), outils (tools),
          mémoire (store), rappels (reminders), liaison (app)
web/      l'interface : orbe, cartes, micro
tests/    les tests
```
