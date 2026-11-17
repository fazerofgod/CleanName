# Conventions de nommage Plex et choix CleanName

## Partie 1 — « Conventions officielles Plex (vérifiées sur support.plex.tv le 17/11/2026) »

### Films
- Structure : `/Movies/MovieName (release year)/MovieName (release year).ext` ; le fichier seul est aussi accepté (`Avatar (2009).mkv`).
- IDs : `{imdb-tt0372784}`, `{tmdb-272}`, ex. `Batman Begins (2005) {imdb-tt0372784}`.
- Éditions : `{edition-Director's Cut}`, 32 caractères au plus, pas d'éditions pour les séries, ex. `Blade Runner (1982) {edition-Director's Cut}.mp4`.
- Parties : ` - Split_Name` avec `cdX`, `discX`, `diskX`, `dvdX`, `partX` ou `ptX`, ex. `The Dark Knight (2008) - pt1.mp4` ; 8 parties au plus.
- Multi-versions : `MovieName (Release Year) - ArbitraryText.ext`, ex. `Pulp Fiction (1994) - 1080p.mkv`.

### Séries
- Épisodes : `ShowName – s02e17 – Optional_Info.ext` dans `Season 02/` ; tirets, points ou espaces indifférents ; le dossier de saison se nomme « Season » en anglais.
- IDs sur le dossier de série : `{tmdb-123456}`, `{tvdb-123456}`, `{imdb-tt123456}`.
- Multi-épisodes : `sXXeYY-eZZ`, ex. `Grey's Anatomy (2005) - s02e01-e03.avi`.
- Spéciaux : saison 00, dans un dossier `Season 00` ou `Specials`, ex. `Grey's Anatomy (2005) - s00e01 - Straight to the Heart.mkv`.
- Séries par date : `ShowName – 2011-11-15 – Optional_Info.ext` (ou `15-11-2011`) dans un dossier `Season NN`, ex. `/The Colbert Report (2005)/Season 08/The Colbert Report (2005) - 2011-11-15 - Elijah Wood.avi`. La documentation ne donne aucun exemple de dossier « Season 2011 ».

### Extras (films et séries)
- Dossiers exacts : `Behind The Scenes`, `Deleted Scenes`, `Featurettes`, `Interviews`, `Scenes`, `Shorts`, `Trailers`, `Other`.
- Suffixes inline : `-behindthescenes`, `-deleted`, `-featurette`, `-interview`, `-scene`, `-short`, `-trailer`, `-other`, sans espace avant le tiret ; index possible : `-deleted1`, `-deleted2`.
- Film : `Movies/MovieName (Release Date)/Descriptive_Name-Extra_Type.ext`, ex. `Theatrical Trailer #1-trailer.mp4`.
- Épisode : inline à côté de l'épisode, dans le dossier de saison, ex. `Game of Thrones - S01E01 - Winter is Coming-deleted.mkv`.
- Série et saison : `TV Show (Release Date)/Extra_Directory_Type/Descriptive_name.ext`, ex. `Game of Thrones/Trailers/Trailer 1.mkv`, `Game of Thrones/Season 01/Behind The Scenes/A look at season 1.mkv` ; inline au niveau série : `An Interview With Emilia Clarke-interview.mkv`.

### Sous-titres
- Films : `Movie_Name (Release Date).[Language_Code].ext` ; codes ISO 639-1 (2 lettres) ou ISO 639-2/B (3 lettres).
- Séries : `Show_Name SxxEyy.[Language_Code].ext`.
- Drapeaux `.forced.` (ex. `Avatar (2009).en.forced.ass`), `.sdh.` et `.cc.` ; SDH/CC exigent PMS 1.20.3.3401+ et l'agent Plex Movie récent.
- Dossier `subs` ou `subtitles` au même niveau que les vidéos (PMS 1.41.0+).
- Formats : SRT, SMI, SSA/ASS, WebVTT ; encodage UTF-8 recommandé.

## Partie 2 — « Choix propres à CleanName » (ce ne sont PAS des règles Plex)

- Épisodes en majuscules `S02E03` ; numéros sur 2 chiffres, 3 à partir de 100 ; multi-épisodes `S01E01-E02`.
- Dossier de film sans édition : l'édition figure seulement dans le nom du fichier ; tag d'édition désactivable dans les réglages.
- IDs placés sur les noms de dossiers, dans un ordre stable.
- Extras de film inline À CÔTÉ du film (choix de l'utilisateur) ; extras de série selon les formes documentées.
- Sous-titres remontés à côté de la vidéo, nommés `<stem de la vidéo>.<langue>[.forced|.sdh|.cc].<ext>` ; langue déduite du nom (ex. `English.srt` → `en`).
- Samples laissés intacts ; NFO et images rattachés seulement s'ils portent le même nom que la vidéo.
- Série par date sans saison connue : aucune saison n'est inventée, l'élément est à vérifier.
- Numérotation absolue (anime) : aucune saison n'est inventée, l'élément est en erreur et doit être corrigé à la main.

## Sources

Toutes préfixées par `https://support.plex.tv/articles/` :
- `naming-and-organizing-your-movie-media-files/`
- `naming-and-organizing-your-tv-show-files/`
- `local-files-for-trailers-and-extras/`
- `local-files-for-tv-show-trailers-and-extras/`
- `multiple-editions/`
- `200381043-multi-version-movies/`
- `200471133-adding-local-subtitles-to-your-media/`
