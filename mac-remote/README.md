# mac-remote

Piloter un Mac depuis Safari sur un iPhone, un iPad ou un autre Mac : l'écran du Mac en haut,
un clavier et un trackpad en bas sur le téléphone ; sur un ordinateur, sa propre souris (ou
son trackpad) et son clavier. Aucune app à installer, pas de Xcode.

## Installation (sur le Mac)

```sh
cd mac-remote
python3 -m venv .venv && source .venv/bin/activate
pip install --only-binary=:all: -r requirements.txt
python3 server.py
```

`--only-binary=:all:` force les paquets précompilés : sans lui, pip peut vouloir compiler
`cryptography` (Mac Intel), ce qui exige les outils de développement d'Apple.

Il faut un vrai Python 3.10+ : le `python3` de macOS n'est qu'un raccourci vers les
Command Line Tools. Sans Xcode ni Command Line Tools, [micromamba](https://mamba.readthedocs.io)
installe Python et git dans le dossier personnel, sans mot de passe administrateur :

```sh
mkdir -p ~/.micromamba && cd ~/.micromamba
curl -fsSL https://micro.mamba.pm/api/micromamba/osx-64/latest | tar -xj bin/micromamba   # osx-arm64 sur Apple Silicon
MAMBA_ROOT_PREFIX=~/.micromamba bin/micromamba create -y -n tools -c conda-forge python=3.12 git
~/.micromamba/envs/tools/bin/python3 -m venv .venv   # depuis mac-remote/, à la place de « python3 -m venv »
```

Au premier lancement, macOS demande deux permissions pour l'app qui lance le script
(Terminal, iTerm, Claude Code…) dans Réglages Système › Confidentialité et sécurité :

- **Enregistrement de l'écran** : sans elle, l'image est noire ou ne montre que le fond d'écran ;
- **Accessibilité** : sans elle, les clics et les frappes sont ignorés.

Le script signale au démarrage celles qui manquent. Relance-le après les avoir accordées.

## Utilisation (sur l'iPhone)

1. Ouvre dans Safari l'adresse affichée par le script (`http://…:8787/?t=…`).
2. Partager › « Sur l'écran d'accueil » pour l'avoir en plein écran.

Hors de chez toi : installe [Tailscale](https://tailscale.com) sur le Mac et l'iPhone,
puis utilise l'adresse en `100.x.y.z` affichée par le script.

| Geste sur le trackpad | Effet |
|---|---|
| Glisser à un doigt | Déplacer le curseur |
| Tape à un doigt | Clic (deux tapes rapides : double-clic) |
| Tape à deux doigts | Clic droit |
| Glisser à deux doigts | Défilement |
| Appui long (½ s), puis glisser | Glisser-déposer (le curseur s'entoure de vert) |
| Tape, puis glisser aussitôt | Glisser-déposer |

Les mêmes gestes marchent directement sur l'image du Mac, là où se pose le doigt :

| Geste sur l'image | Effet |
|---|---|
| Glisser à un doigt | Le curseur suit le doigt |
| Tape à un doigt | Clic à cet endroit (deux tapes rapides : double-clic) |
| Tape sur le curseur | Clic exactement là où il est, sans le déplacer |
| Tape à deux doigts | Clic droit |
| Glisser à deux doigts | Défilement de ce qui est sous les doigts |
| Appui long (½ s) sur un élément, puis glisser | Glisser-déposer de cet élément |
| Tape, puis glisser aussitôt | Glisser-déposer |

iPhone tenu à l'horizontale : l'écran du Mac s'affiche seul, en grand ; le clavier et le
trackpad reviennent à la verticale.

Le bouton plein écran (⛶, au bout de la barre) ne laisse que l'image :

- **Mac, iPad** : plein écran du navigateur. Échap en sort. Dans Chrome et Edge, le clavier
  y est verrouillé : Échap, ⌘W, ⌘T… partent au Mac ; maintenir Échap pour sortir.
- **iPhone** (Safari n'y a pas de plein écran) : barre, clavier et trackpad s'effacent ;
  la pastille « Quitter le plein écran », en haut à gauche, les fait revenir. Ajoutée à
  l'écran d'accueil, la page est déjà sans barre de Safari.

Par défaut, la page prend le matériel disponible : clavier et trackpad à l'écran sur un
téléphone, rien sur un ordinateur ; sur un iPad, le clavier à l'écran s'efface à la première
frappe sur un vrai clavier, et le trackpad au premier survol d'une souris. Les boutons
« Clavier » et « Trackpad » affichent ou masquent chacun leur partie (bouton allumé :
affiché) ; ce choix-là est mémorisé sur l'appareil. Sans l'un ni l'autre, l'écran du Mac prend
toute la hauteur et se pilote par les gestes sur l'image.

| Clavier | Effet |
|---|---|
| ⌘, ctrl, opt, ⇧ | S'appliquent à la touche suivante (⌘ puis c = copier) |
| ⇪ | Verrouille les majuscules (témoin vert) jusqu'au prochain appui |
| #+= | Symboles et lettres accentuées |

Le clavier reprend la géométrie d'un clavier Apple français (ISO) : touches de même largeur,
rangées décalées comme sur le Mac, touche Entrée en L.

Le bouton « Dicter » écrit sur le Mac ce que tu dis ; quand la dictée corrige un mot déjà
écrit, la correction suit sur le Mac.

- **Par l'adresse HTTPS** (voir plus bas) : un toucher, le bouton passe au rouge et écoute ;
  retouche-le pour arrêter. Safari demande l'accès au micro ; pour ne plus le voir,
  aA › Réglages du site web › Micro › Autoriser.
- **Par une adresse `http://`**, Safari refuse le micro aux pages : le bouton ouvre alors le
  clavier de l'iPhone. Touche son micro pour dicter, ou tape avec, correcteur et accents
  compris. « Retour » envoie Entrée ; retouche « Dicter » (ou « OK ») pour le refermer.

Dans les deux cas, la dictée doit être activée sur l'iPhone : Réglages › Général › Clavier ›
Activer la dictée. Sur un ordinateur en `http://`, le bouton renvoie à la dictée de
l'ordinateur lui-même (touche 🎤 ou son raccourci), qui écrit aussi sur le Mac.

### Depuis un autre Mac (ou un iPad avec clavier et trackpad)

Ouvre la même adresse dans Safari. La souris ou le trackpad survolent l'image et le curseur
du Mac suit ; clic, clic droit (ou ⌃-clic), bouton du milieu, double-clic, glisser-déposer et
défilement passent tels quels, avec ⌘ ⇧ ⌥ ⌃ tenus (⌘-clic, ⇧-clic, ⌥-glisser). Le clavier
écrit sur le Mac : accents, touches mortes (^ puis e), appui long pour les accents, flèches,
Suppr, Début/Fin, F1–F12 et raccourcis (⌘C, ⌘Z, ⌘⇧3…). Safari en plein écran (⌃⌘F) donne
l'image la plus grande.

- Les raccourcis que macOS ou Safari gardent pour eux (⌘Tab, ⌘Espace, ⌘Q, ⌘W, ⌘T, ⌘N…)
  agissent sur l'ordinateur où tu tapes. Pour les envoyer au Mac, affiche le clavier à
  l'écran (« Clavier ») : ⌘ puis la lettre.
- ⌘C et ⌘V utilisent le presse-papiers du Mac piloté : il n'est pas partagé avec l'ordinateur
  où tu tapes.
- Les raccourcis suivent les caractères : un clavier QWERTY qui tape ⌘A fait ⌘A sur un Mac
  AZERTY.

Plusieurs écrans : l'image montre l'écran où se trouve le curseur. La pastille « Écran 1/2 »,
en haut à droite de l'image, passe à l'écran suivant ; au trackpad, pousser le curseur au-delà
du bord d'un écran le fait passer sur l'écran voisin, et l'image suit.

## Options

```
--port 8787        port d'écoute
--fps 30           images par seconde
--max-width 3840   largeur maximale de l'image envoyée, en pixels
--bitrate 25       débit vidéo maximal en Mbit/s (le téléphone le baisse si le réseau suit mal)
--new-token        change le jeton (invalide les anciens liens et les sessions ouvertes)
--set-password     choisit le mot de passe de la page de connexion, puis quitte
--clear-password   supprime le mot de passe (retour au lien à jeton), puis quitte
--clear-totp       supprime le code Google Authenticator, puis quitte
--virtual-display  auto (défaut) : écran virtuel si aucun écran n'est branché ;
                   always : toujours, en plus des autres ; off : jamais
--virtual-size     taille de l'écran virtuel en points, rendu Retina, avant qu'un appareil
                   se connecte (défaut 1746x806, ce que demande un iPhone à l'horizontale)
--source           auto (défaut) : l'écran du Mac ; si quelqu'un d'autre est devant l'écran,
                   ta session « à part » ; local : toujours l'écran du Mac ;
                   session : toujours par le Partage d'écran
--dry-run          mire + entrées journalisées, pour tester sans Mac
```

## Quelqu'un d'autre devant l'écran (changement rapide d'utilisateur)

Si une autre personne ouvre sa session devant le Mac, celle du serveur passe en arrière-plan :
sa capture se fige, et le clavier et la souris iraient à l'autre personne. Le serveur le voit,
n'envoie alors plus aucune entrée, et la page le dit.

Pour continuer à voir ta session pendant ce temps, le serveur se connecte au Partage d'écran
du Mac lui-même (127.0.0.1:5900) avec ton compte et demande ta session « à part » : macOS
lui donne un écran virtuel, sans toucher à l'écran de l'autre personne. Il faut :

- Réglages Système › Général › Partage › **Partage d'écran** activé, ton compte autorisé ;
- ton mot de passe de session dans ton Trousseau, tapé par toi (rien ne s'affiche) :

```sh
security add-generic-password -U -s mac-remote-rfb -a "$USER" -w
```

Le serveur le relit à chaque connexion et ne l'écrit nulle part. Pour le retirer :
`security delete-generic-password -s mac-remote-rfb -a "$USER"`.

Le clavier, la souris et le défilement passent par la même connexion et n'agissent que dans
ta session. Le Mac y traduit chaque caractère en touche de ta disposition (AZERTY compris) ;
un caractère qu'aucune touche ne produit (emoji, flèche, symbole) est collé par le
presse-papiers de ta session, qui retrouve son contenu une demi-seconde après. L'écran de ta
session garde la taille de l'écran du Mac : lui donner une autre taille est possible (essai
du 18/12/2026), mais l'écran de la personne devant le Mac est devenu noir pendant l'essai,
donc ce n'est pas activé. `rfb_probe.py` est le script d'essai qui a servi à vérifier ce que
le Partage d'écran accepte (protocole d'Apple, sans documentation officielle).

Le serveur demande au Mac d'envoyer l'image dès qu'elle change : sans cela, sur un écran
calme, une touche ou un mouvement n'apparaissait qu'au bout d'une à deux secondes (mesuré :
1,3 s, contre 0,03 s maintenant). `test_session.py` vérifie ce mode : sans option, avec de
fausses connexions ; avec `--live`, sur une vraie connexion, quand quelqu'un d'autre est devant
l'écran et que la page est fermée.

Si le Mac est sur sa fenêtre de connexion (personne devant l'écran), la page la montre et tu
peux y ouvrir ta session. Dès que quelqu'un d'autre ouvre la sienne, le serveur referme cette
connexion et rouvre ta session « à part » : il ne montre ni ne pilote jamais l'écran d'un autre.

## Sans écran branché (Mac mini)

Sans écran, macOS ne dessine rien, ou seulement un écran de secours en 1920x1080 sans Retina
(texte flou). Le serveur crée alors un écran virtuel Retina (même technique que BetterDisplay
ou DeskPad), qui prend la forme de l'écran de l'appareil qui pilote (à l'horizontale) : en
plein écran, l'image le remplit sans bandes noires. Sa taille par défaut est la surface d'un
MacBook Air 13 pouces (1470x956 points), jamais moins que l'écran de l'appareil :

- **Mac** : la taille de son écran (1512x982 points pour un MacBook Pro 14 pouces, rendus
  en 3024x1964 pixels), un pixel envoyé par pixel affiché.
- **iPad** : un peu plus grand que son écran (1418x990 points pour un iPad 11 pouces).
- **iPhone** : 1746x806 points, un Mac de taille normale en petit.

Le bouton « Taille » (barre du bas, iPhone à la verticale) change de cran, de « plus grand »
à « plus d'espace », comme dans Réglages › Moniteurs ; au plus 1920x1200 points. Chaque
appareil retient son choix.

Les fenêtres restent sur l'écran quand il change de forme ; macOS les recadre au besoin.
Le serveur vérifie toutes les 2 s : l'écran virtuel disparaît quand un vrai écran est
rebranché, et revient quand on le débranche. Il disparaît aussi à l'arrêt du serveur.
`--virtual-display always` le garde en plus des autres écrans (pastille « Écran 1/2 »).

Cette API de macOS n'est pas documentée : une mise à jour de macOS peut la casser. Le journal
le dit alors (« écran virtuel impossible ») ; une prise HDMI factice fait le même travail.

## Connexion et adresse fixe

Sans réglage, l'accès passe par le lien à jeton (`…/?t=…`), stocké dans
`~/.mac-remote-token`. Ce lien donne le contrôle total du Mac.

Le bouton « Sécurité » de la télécommande le remplace par une page de connexion, au choix :

- **Google Authenticator** (ou toute application de codes à 6 chiffres) : « Ajouter à
  l'application » ouvre l'application sur le téléphone ; sinon, saisis la clé affichée.
  L'activation demande un premier code. La clé est enregistrée dans `~/.mac-remote-totp`.
- **Un mot de passe** : seule son empreinte (scrypt) est enregistrée, dans
  `~/.mac-remote-password`. `python3 server.py --set-password` le choisit aussi.
- **Les deux** : la page demande alors le mot de passe et le code.

L'adresse n'a alors plus de jeton et ne change plus : `http://<nom-du-mac>.local:8787/` à
la maison, ou l'adresse Tailscale partout. L'appareil reste connecté 30 jours.

- Dès qu'une connexion est réglée, le lien à jeton ne marche plus. La changer déconnecte
  les autres appareils.
- Cinq erreurs de suite bloquent les essais 30 s, puis le double à chaque nouvelle erreur.
  Un code ne sert qu'une fois.
- Téléphone perdu ou mot de passe oublié : `python3 server.py --clear-totp` ou
  `--clear-password` sur le Mac, puis relance le serveur.

## Adresse HTTPS (Tailscale)

Tailscale fournit un vrai certificat pour l'adresse du Mac dans ton réseau, sans rien
exposer sur Internet. Avec elle, tout est chiffré et la dictée marche en un toucher.

1. Console Tailscale › DNS › HTTPS Certificates › Enable HTTPS. Le nom du Mac
   (`mac.ton-reseau.ts.net`) est alors publié dans les registres publics de certificats.
2. Sur le Mac, une fois (le réglage survit aux redémarrages) :

   ```sh
   /Applications/Tailscale.app/Contents/MacOS/Tailscale serve --bg 8787
   ```

3. Sur l'iPhone, avec Tailscale activé : `https://<nom-du-mac>.<ton-reseau>.ts.net/`, sans
   port. La première ouverture prend jusqu'à une minute, le temps d'obtenir le certificat.

C'est un autre site pour Safari : il faut s'y connecter une fois (code ou mot de passe), et
l'ajouter à nouveau à l'écran d'accueil. `tailscale serve --https=443 off` le retire.

## Sécurité

La vidéo est toujours chiffrée (WebRTC). Le reste — page, mot de passe, clavier, souris —
circule en clair sur le réseau local. Pour que tout soit chiffré, passe par
[Tailscale](https://tailscale.com) : installe-le sur le Mac et l'iPhone, et ouvre l'adresse
Tailscale du Mac (`http://100.x.y.z:8787/` ou son nom MagicDNS). `server.py --host <IP Tailscale>`
ferme en plus l'accès par le réseau local.

## Limites

- Pas de son.
- Avec un vrai écran branché, l'image garde son format (bandes noires) et sa définition ;
  `--virtual-display always` ajoute un écran virtuel à la forme de l'appareil.
- Un écran affiché à la fois (celui du curseur), un seul appareil à la fois.
- Capture par ScreenCaptureKit (macOS 12.3+), repli sur mss (moins de 10 images/s en Retina).
- Encodage logiciel (x264, préréglage « veryfast ») : moins de 10 ms par image en
  3024×1964 sur un Mac mini M6. Sur un Mac Intel, baisse `--max-width` si l'image saccade.
  Une seule image clé au départ, puis seulement si le réseau en perd une : le débit suit
  le réseau sans relancer l'encodeur, et la taille de chaque image reste bornée.
- Les raccourcis suivent la disposition clavier active au lancement du script : relance-le
  si tu en changes.
- Tant que le téléphone regarde l'écran, macOS affiche l'icône de partage d'écran dans la
  barre des menus. « Arrêter le partage » coupe l'image (écran noir sur le téléphone) mais
  pas le clavier ni la souris ; recharger la page relance la capture. Pour tout couper,
  arrête le script. Quand la connexion vidéo se ferme (environ 30 s après avoir quitté la
  page), la capture s'arrête : l'icône disparaît et les vidéos protégées (Netflix…) se
  lisent de nouveau sur l'écran du Mac.
