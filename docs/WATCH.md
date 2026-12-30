# Collections, séries par saison et dossiers surveillés

Note d'exploitation des trois fonctions ajoutées après la v0.4.0. Tout est désactivé par défaut : sans réglage, les résultats restent ceux d'avant.

## Collections de films

Activé par défaut (`sequels`). Settings > Collections, ou en ligne de commande :

```sh
.venv/bin/cleanname-cli apply ~/Films --mode plex --collections sequels --collection-sort date --dry-run
```

| Réglage (`collections`) | Valeurs | Effet |
|---|---|---|
| `mode` | `off`, `sequels`, `distributor` | rien, par saga, par studio |
| `sort` | `name`, `date` | `Titre (Année)/` ou `1981 - Titre (1981)/` |
| `overrides` | `"Titre (Année)"` ou `"Titre"` → saga | votre décision, prioritaire sur tout |
| `studios` | alias → libellé | complète la table intégrée (Pixar, Disney, Marvel…) |

```json
"collections": {
  "mode": "sequels",
  "sort": "date",
  "overrides": {"Raiders of the Lost Ark (1981)": "Indiana Jones"},
  "studios": {"Walt Disney Animation Studios": "Disney"}
}
```

`overrides` et `studios` se modifient dans `settings.json`, application fermée.

La saga ou le studio vient, dans l'ordre, de vos corrections, du `.nfo` (`<set>`, `<studio>`, `<premiered>`), du cache TMDB, puis des noms de fichiers (suites numérotées, « Harry Potter and… »).

Restent à vérifier, sans déplacement vers une collection : une saga dont un seul film est présent, deux films de même titre et d'années différentes, un studio inconnu, une date absente en tri par date, des titres au même début mais séparés de plus de 20 ans (« Snow White and… » 1937 et 2012).

Un film déjà rangé dans un dossier `… Collection` n'en est pas sorti par le mode sur place.

## Séries par saison

Le préréglage « Season folders » (Naming Format…, ou `--preset seasons`) produit :

```
Friends/Saison 01/01 - 01 - Celui qui avait un nouveau travail.mkv
```

- Les zéros se règlent dans le gabarit : `{season:00}`, `{episode:000}`. La casse, les caractères interdits et le remplacement de « : » sont dans Settings.
- Les sous-titres suivent leur vidéo, les bonus vont dans leur dossier Plex, les samples restent où ils sont.
- Un double épisode donne `02 - 12-E13 - Titre.mkv`.
- Plex documente les noms `S01E01` et les dossiers `Season 01`. Il peut ne pas reconnaître ce préréglage.

## Titres et sagas en ligne (TMDB)

Désactivé par défaut. Dans Settings > General > Online metadata, activez l'option et collez votre jeton de lecture (API Read Access Token, v4), ou définissez `CLEANNAME_TMDB_TOKEN`.

- Le jeton est dans `tmdb_token` (lisible par vous seul), jamais dans `settings.json`.
- Seuls le titre, l'année, le numéro de saison, l'identifiant TMDB et la langue sont envoyés.
- Dans la fenêtre, la recherche part seulement avec File > Look Up Online. En ligne de commande et dans les dossiers surveillés, elle est automatique si l'option est active ; `--offline` l'évite pour `plan` et `apply`.
- Un résultat n'est retenu que si le titre est identique et unique, année comprise quand elle est connue. Si plusieurs séries portent le même nom, ajoutez l'année au dossier : `Friends (1994)`.
- `replace_episode_titles` remplace les titres déjà présents. Sinon, seuls les titres manquants sont complétés.

This product uses the TMDB API but is not endorsed or certified by TMDB.

## Dossiers surveillés

Le plus simple : « + » de la barre latérale > Add Magic Folder… ajoute un dossier de type `auto`, affiché avec une icône dorée. Le retirer de la barre latérale arrête aussi sa surveillance.

Tous les réglages : menu ⚙ > Watched Folders…. La surveillance tourne tant que l'application est ouverte. **Toute entrée sûre est rangée sans demander, y compris celles déjà présentes dans le dossier.**

```json
"watch": {
  "interval_seconds": 10,
  "grace_seconds": 60,
  "max_queue": 100,
  "max_attempts": 3,
  "folders": [
    {"path": "/Users/moi/Downloads/Films", "type": "film",
     "destination": "/Volumes/NAS/Films", "collections": "sequels"},
    {"path": "/Users/moi/Downloads/Series", "type": "serie"}
  ]
}
```

| Clé d'un dossier | Valeurs |
|---|---|
| `type` | `auto` (films et séries mélangés, sur place uniquement), `film`, `serie` ; `musique` et `application` sont acceptés mais pas encore traités |
| `destination` | dossier existant ; vide = rangement sur place |
| `collections` | `off`, `sequels`, `distributor` (types `film` et `auto`) |
| `preset` | préréglage de nommage ; vide = `seasons` pour le type `serie`, vos réglages pour `film` et `auto` |
| `enabled` | `true` ou `false` |

### Quand une entrée est-elle traitée ?

Une entrée est un fichier ou un dossier placé directement dans le dossier surveillé. Elle part quand sa taille et ses dates n'ont pas changé pendant `grace_seconds`, sur au moins deux relevés, qu'aucun nom n'est partiel (`.part`, `.crdownload`, `.!qB`…) et qu'aucun programme de ce Mac n'y écrit. Elle est rangée en entier ou pas du tout.

| État | Signification | Que faire |
|---|---|---|
| `settling`, `queued` | en attente de stabilité ou de son tour | rien |
| `held` | ambigu, en conflit, ou annulé par vous | corriger puis Retry, ou Accept pour accepter ce qui est à vérifier |
| `done` | rangé, ou rien à faire | Undo si besoin |
| `quarantined` | 3 échecs : déplacé dans `.cleanname-failed/` | Undo le remet en place, puis Retry |
| `failed` | retour arrière incomplet | ouvrir History et vérifier le lot indiqué |

Un conflit bloque toujours, même avec Accept. Après un Undo, l'entrée n'est pas reprise sans Retry.

### Ligne de commande

```sh
.venv/bin/cleanname-cli watch run --once --dry-run   # montre sans rien écrire
.venv/bin/cleanname-cli watch run                    # jusqu'à Ctrl-C ou SIGTERM
.venv/bin/cleanname-cli watch status
.venv/bin/cleanname-cli watch log --limit 100
.venv/bin/cleanname-cli watch pause                  # et : resume
.venv/bin/cleanname-cli watch retry ID               # et : accept ID
.venv/bin/cleanname-cli undo LOT
```

Un seul surveillant tourne à la fois, application et ligne de commande confondues. Un `watch run` déjà lancé ne relit pas `settings.json` : relancez-le après un changement.

### Après un incident

- **Arrêt brutal** : l'entrée passe en `held` avec le numéro du lot. Le journal contient les opérations prévues ; `undo LOT` retrouve aussi celle qui était en cours.
- **Volume démonté** : le surveillant attend. Il ne crée jamais la destination.
- **« another CleanName is moving files »** : un autre déplacement est en cours ; réessayez ensuite.

### Limites

- Une écriture faite depuis une autre machine sur un NAS n'est pas visible : seuls la taille, les dates et les noms comptent. Un téléchargement interrompu plus de `grace_seconds`, sans suffixe `.part`, peut donc être rangé incomplet. Augmentez ce délai, ou téléchargez ailleurs puis déplacez.
- Un dossier de saison copié avec de longues pauses peut être rangé en plusieurs fois.
- Un sous-titre arrivé après sa vidéo reste seul.
- Une saga reconnue par les noms seuls n'est regroupée que si ses films attendent ensemble, ou si son dossier `… Collection` existe déjà.
- Déplacer un fichier encore partagé par un client torrent interrompt ce partage.

## Vers un déploiement en conteneur

Recommandation, non réalisée : isoler le moteur sans interface.

- `cleanname.cli` et `core/` n'importent pas Qt (un test le vérifie), mais l'installation tire encore PySide6. Première étape : le passer en dépendance optionnelle `gui` dans `pyproject.toml`.
- Image minimale : Python 3.12, le paquet sans `gui`, `lsof`, et `cleanname-cli watch run` comme processus principal. SIGTERM laisse finir l'entrée en cours : prévoyez un délai d'arrêt long pour les grosses copies.
- `CLEANNAME_HOME` sur un volume persistant (réglages, historique, état). Sources et destination dans un même volume : le déplacement est alors un simple renommage.
- Le jeton passe par `CLEANNAME_TMDB_TOKEN`.
- Un seul conteneur par `CLEANNAME_HOME` : les verrous ne protègent pas entre deux machines.
- Sous Linux, le renommage sans écrasement se fait en deux temps (test puis renommage) : aucun autre programme ne doit écrire dans la destination au même moment.
