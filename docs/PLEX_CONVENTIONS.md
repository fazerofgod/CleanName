# Conventions de nommage Plex et choix CleanName

## Partie 1 — « Conventions officielles Plex (vérifiées sur support.plex.tv le 17/11/2026) »

### Films
- Structure : `/Movies/MovieName (release year)/MovieName (release year).ext` ; le fichier seul est aussi accepté (`Avatar (2009).mkv`).
- IDs : `{imdb-tt0372784}`, `{tmdb-272}`, ex. `Batman Begins (2005) {imdb-tt0372784}`.
- Éditions : `{edition-Director's Cut}`, 32 caractères au plus, ex. `Blade Runner (1982) {edition-Director's Cut}.mp4`.
- Parties : ` - Split_Name` avec `cdX`, `discX`, `diskX`, `dvdX`, `partX` ou `ptX`, ex. `The Dark Knight (2008) - pt1.mp4` ; 8 parties au plus.
- Multi-versions : `MovieName (Release Year) - ArbitraryText.ext`, ex. `Pulp Fiction (1994) - 1080p.mkv` et `Pulp Fiction (1994) - SD.m4v` dans le même dossier ; avec des extras, Plex recommande les sous-dossiers d'extras (`200381043-multi-version-movies`).
- Plusieurs films dans un même dossier : acceptés côte à côte, ex. `/Movies/Avatar (2009).mkv` et `/Movies/Batman Begins (2005).mp4`.
- Médias personnels (vidéos de famille) : nom libre, hors du dossier des films, ex. `/Home Videos/Picnic in the Park.m4v` (`200265246-personal-media-movies`) ; séries perso : `Christmas - s2012e01 - Getting Ready.m4v`, saison à 4 chiffres acceptée (`200265256-naming-home-series-media`).
- Ignorés par Plex : fichier dont le nom contient « sample » et de moins de 300 Mo ; dossiers `extras`, `samples`, `bonus`, `bonus disc` ; fichier `.plexignore` dans un dossier parent. Lecture impossible des images disque (`.iso`, `.img`, `.dvdmedia`) et des structures `VIDEO_TS` / `BDMV` (`200264956`).

### Séries
- Épisodes : `ShowName – s02e17 – Optional_Info.ext` dans `Season 02/` ; tirets, points ou espaces indifférents ; le dossier de saison se nomme « Season » en anglais.
- IDs sur le dossier de série : `{tmdb-123456}`, `{tvdb-123456}`, `{imdb-tt123456}`.
- Éditions de série : Plex supporte désormais `{edition-…}` au niveau de la SÉRIE entière (page `multiple-editions-tv-shows`), ex. `/TV Shows/Babylon 5 (1994) {edition-Bluray Remaster}/Season 01`. **CleanName ne gère PAS encore cette forme.**
- Parties d'épisode : ` - ptN` après le code, ex. `Grey's Anatomy (2005) - s01e01 - pt1.avi`.
- Multi-épisodes : `sXXeYY-eZZ`, ex. `Grey's Anatomy (2005) - s02e01-e03.avi`.
- Spéciaux : saison 00, dans un dossier `Season 00` ou `Specials`, ex. `Grey's Anatomy (2005) - s00e01 - Straight to the Heart.mkv`.
- Séries par date : `ShowName – 2011-11-15 – Optional_Info.ext` (ou `15-11-2011`) dans un dossier `Season NN`, ex. `/The Colbert Report (2005)/Season 08/The Colbert Report (2005) - 2011-11-15 - Elijah Wood.avi`. La documentation ne donne aucun exemple de dossier « Season 2011 ».

### Extras (films et séries)
- Dossiers exacts : `Behind The Scenes`, `Deleted Scenes`, `Featurettes`, `Interviews`, `Scenes`, `Shorts`, `Trailers`, `Other`.
- Suffixes inline : `-behindthescenes`, `-deleted`, `-featurette`, `-interview`, `-scene`, `-short`, `-trailer`, `-other`, sans espace avant le tiret ; index possible : `-deleted1`, `-deleted2`.
- Film : `Movies/MovieName (Release Date)/Descriptive_Name-Extra_Type.ext`, ex. `Theatrical Trailer #1-trailer.mp4`.
- Épisode : inline à côté de l'épisode, dans le dossier de saison, ex. `Game of Thrones - S01E01 - Winter is Coming-deleted.mkv`.
- Bande-annonce de saison : `Show/Season NN/Trailers/Name.ext` (plus la forme `Trailers/Season NN - Name`).
- Série et saison : `TV Show (Release Date)/Extra_Directory_Type/Descriptive_name.ext`, ex. `Game of Thrones/Trailers/Trailer 1.mkv`, `Game of Thrones/Season 01/Behind The Scenes/A look at season 1.mkv` ; inline au niveau série : `An Interview With Emilia Clarke-interview.mkv`.

### Sous-titres
- Films : `Movie_Name (Release Date).[Language_Code].ext` ; codes ISO 639-1 (2 lettres) ou ISO 639-2/B (3 lettres).
- Séries : `Show_Name SxxEyy.[Language_Code].ext`.
- Drapeaux `.forced.` (ex. `Avatar (2009).en.forced.ass`), `.sdh.` et `.cc.` ; SDH/CC exigent PMS 1.20.3.3401+ et l'agent Plex Movie récent.
- Dossier `subs` ou `subtitles` au même niveau que les vidéos (PMS 1.41.0+).
- Formats : SRT, SMI, SSA/ASS, WebVTT ; encodage UTF-8 recommandé. Sans code de langue, Plex affiche « Unknown ».

### Illustrations locales (`200220677-local-media-assets-movies`, `200220717-local-media-assets-tv-shows`)
- Noms : `poster`, `fanart`, `art`, `background`, `banner`, `logo`/`clearlogo`, `landscape`, `thumb`, `square`, `squareart`, `backgroundsquare`, `default`, `folder`, `movie`, `show`, `theme` (`theme.mp3`), avec index possible `poster-2.png`, `fanart-1.jpg`.
- Saisons : `Season01.jpg`, `Season01a.jpg`, `Season01-bannera.jpg`, `season-specials-poster.jpg`.
- Nommées d'après la vidéo : `<nom de la vidéo>-poster.jpg`, `<nom de la vidéo>-fanart.jpg`.

## Partie 2 — « Choix propres à CleanName » (ce ne sont PAS des règles Plex)

- Épisodes en majuscules `S02E03` ; numéros sur 2 chiffres, 3 à partir de 100 ; multi-épisodes `S01E01-E02`.
- Dossier de film sans édition : l'édition figure seulement dans le nom du fichier ; tag d'édition désactivable dans les réglages.
- IDs placés sur les noms de dossiers, dans un ordre stable.
- Extras de film inline À CÔTÉ du film (choix de l'utilisateur) ; extras de série selon les formes documentées.
- Sous-titres remontés à côté de la vidéo, nommés `<stem de la vidéo>.<langue>[.forced|.sdh|.cc].<ext>` ; langue déduite du nom (ex. `English.srt` → `en`).
- Samples laissés intacts ; NFO et images rattachés seulement s'ils portent le même nom que la vidéo, ou le même nom suivi d'un suffixe d'illustration (`-poster`, `-fanart-2`…) qui est conservé au renommage.
- Types de contenu ajoutés (menu « Content type », après Episode) :
  - **Movie version** : au moins deux vidéos de même titre et même année (ou choix de l'utilisateur) forment des versions. Si TOUTES ont une résolution connue et distincte, toutes prennent ` - <résolution>` (ce qui laisse stable l'exemple Plex `- 1080p` + `- SD`). Sinon la plus grosse garde le nom nu et les autres prennent leur résolution (connue et unique) ou ` - Version 2`, ` - Version 3`… (de la plus grosse à la plus petite). Un avertissement est ajouté si des extras coexistent (Plex recommande des sous-dossiers), sans rien déplacer. La résolution vient de la release, sinon d'un ` - SD` / ` - 720p` final du nom ; la taille ne sert qu'à l'ordre.
  - **Personal / Home video** : le nom est CONSERVÉ, nettoyé seulement (séparateurs et tags techniques) ; aucun dossier créé, aucune année exigée ; un code `s2012e01` (saison à 4 chiffres) est laissé tel quel.
  - **Special** : épisode de la saison 00 (`Season 00`). Sans numéro d'épisode : erreur « special needs an episode number » (Plex conseille plutôt un extra de série). Les épisodes détectés comme spéciaux par le parseur vont aussi en saison 00. Le dossier `Specials/` est reconnu comme saison 0 et renommé `Season 00`.
- Portée d'un extra de série (choix « Scope: Show / Season / Episode » dans le même menu) : stockée dans l'override sous la forme `trailer@season` ; les overrides sans `@` restent valides.
- Plusieurs films dans un même dossier « pack » (aucun ne correspond au titre du dossier) : un groupe par couple (titre, année), le dossier commun n'est pas renommé, chaque film prend son dossier `Titre (Année)/` comme un film isolé. Si l'un des films correspond au titre du dossier, l'ancien comportement est conservé (les autres vidéos sont des « other » à vérifier).
- Dossiers de saison localisés (`Saison 1`, `Staffel 1`, `Temporada 1`, `Stagione 1`, `Seizoen 1`, `Säsong 1`, avec ou sans zéro, insensible à la casse) renommés `Season 01` : Plex exige le mot anglais.
- Parties d'épisode : ` - ptN` conservé après le code (`- S01E01 - pt1`) ; variantes cd / disc / disk / dvd / part / pt reconnues ; avertissement au-delà de 8 parties.
- Avertissements « Ignored by Plex » (sans action automatique) : sample < 300 Mo (un fichier « sample » de 300 Mo ou plus n'est plus un sample certain), extra trouvé dans un dossier ignoré, image/structure disque, `.plexignore` présent, sous-titre sans langue.
- Idempotence : `tests/test_plex_examples.py` vérifie que les exemples documentés par Plex, dans une arborescence conforme, ne produisent aucune opération. Normalisations volontaires (testées à part) : `s02e01` devient `S02E01` ; un extra de film rangé dans `Trailers/` passe en suffixe inline ; un film isolé à plat prend son dossier `Titre (Année)/`.
- Série par date sans saison connue : aucune saison n'est inventée, l'élément est à vérifier.
- Mode points (réglage `clean.word_separator` = `dot`, Settings > Naming > « Word separator ») : les noms GÉNÉRÉS (fichiers et dossiers) remplacent les espaces par des points, et les séparateurs ` - ` par un simple point : `The.Matrix.(1999)/The.Matrix.(1999).mkv`, `Breaking.Bad.(2008)/Season 02/Breaking.Bad.(2008).S02E03.Bit.by.a.Dead.Bee.mkv`, sous-titre `The.Matrix.(1999).en.srt`, extra inline `Breaking.Bad.(2008).S02E03.Making.Of-behindthescenes.mkv` (le suffixe Plex reste collé avec son tiret), `{edition-Director's.Cut}` et `{imdb-tt…}` gardent leurs accolades. Choix : les dossiers de saison restent `Season 02` (avec une espace), car Plex documente la forme « Season » + numéro et rien ne garantit que `Season.02` soit reconnu. Un nom déjà au format points est reconnu comme conforme (aucun renommage en boucle) ; un nom sans année ni trait de release reste inchangé, comme en mode espaces. Le changement de réglage invalide le cache d'analyse (empreinte de configuration). Appliqué de façon centralisée par `formatting.apply_word_separator`.
- Regroupement des séries (mode Plex, opérations normales et cochables) : plusieurs dossiers d'une même série dans une même portée (`Show.S01…`, `Show.S02…`, `Show`) vont dans UN dossier `Show (Année)/Season NN` ; le dossier existant le plus conforme est réutilisé, et deux dossiers `Show` / `Show (Année)` fusionnent dans celui qui porte l'année (si leurs années diffèrent, ce sont des séries différentes : à vérifier). L'année connue par un dossier est partagée avec les dossiers de la même série qui n'en ont pas. Un épisode isolé dans un dossier de film (dont le titre correspond à un autre film du dossier) est rattaché à sa série ; un épisode dans un dossier générique rejoint le dossier de série déjà présent à côté. Aucune fusion silencieuse : un fichier déjà présent à la destination reste un conflit bloquant.
- Dossier de saison par défaut (réglage `naming.season_folder`, schéma de réglages v4) : `{Series Title} - Saison {season}` sans zéro, ex. `HE, OUA-OUA - Saison 1`, `Marsupilami - Saison 1` (saison 0 : `Show - Saison 0`). Plex accepte un dossier de saison dont le nom contient le numéro de saison ; le preset « Plex (Season 01) » rétablit la forme documentée `Season 01`, le preset « Default » est le nouveau format, « Compact » est inchangé. Les réglages dont `season_folder` valait l'ancien défaut `Season {season:00}` migrent vers le nouveau ; une valeur personnalisée est conservée. Les dossiers `Season 01` / `Saison 1` / `Staffel 1` existants sont renommés au nouveau format ; `<n'importe quoi> - Saison N` (ou `- Season N`) est reconnu comme dossier de saison. Un dossier de série plat (`HE, OUA-OUA/` contenant des épisodes de plusieurs saisons, ex. `S01-06`) est conservé tel quel (sa casse aussi) et ses épisodes sont rangés par saison dedans. `S01-06` est lu comme saison 1 épisode 6 (`S01-S03`, `S01E01-03` restent des plages).
- Numérotation absolue (anime) : aucune saison n'est inventée, l'élément est en erreur et doit être corrigé à la main.

## Sources

Toutes préfixées par `https://support.plex.tv/articles/` :
- `naming-and-organizing-your-movie-media-files/`
- `naming-and-organizing-your-tv-show-files/`
- `local-files-for-trailers-and-extras/`
- `local-files-for-tv-show-trailers-and-extras/`
- `multiple-editions/`
- `multiple-editions-tv-shows/`
- `200265246-personal-media-movies/`
- `200265256-naming-home-series-media/`
- `200264956` (disques et structures non lues)
- `200220677-local-media-assets-movies/`
- `200220717-local-media-assets-tv-shows/`
- `200381043-multi-version-movies/`
- `200471133-adding-local-subtitles-to-your-media/`
