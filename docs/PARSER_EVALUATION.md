# Évaluation des parseurs de noms de release

Date de la mesure : 2026-11-17. Corpus : `tests/data/release_corpus.json` (109 noms). Banc : `scripts/bench_parsers.py`.

## Candidats

| Parseur | Licence | Langage | Maintenance | Remarque |
|---|---|---|---|---|
| guessit (retenu, primaire) | LGPL-3.0 | Python | active (4.x) | Règles + regex ; déjà intégré avec réconciliation du titre. |
| neurelease 0.3.0 | MIT pour le code ; licence des poids non précisée | Python (wheel `macosx_11_0_arm64` uniquement) | récente (0.3.0 du 2026-11-17) | Modèle neuronal, confiance par champ. Wheel limité à macOS arm64. |
| Oleoo | MIT | JS / Go / Rust | non évaluée | Aucun binding Python : intégration impossible sans sous-processus. |
| parse-torrent-name | non vérifiée ici | Python | abandonné (2016) | Écarté. |
| parse-torrent-title | non vérifiée ici | Python (fork de PTN) | à revérifier | Non mesuré : même famille de regex que PTN, sans gain attendu sur guessit. |

Seuls guessit et neurelease ont été mesurés.

## Résultats du benchmark (2026-11-17)

Corpus : 40 cas issus des tests existants, 43 noms réels variés et 26 noms « hard » choisis a priori pour leur ambiguïté (sans sélection sur les erreurs d'un parseur). Les attendus sont l'interprétation correcte du nom, pas la sortie d'un parseur. Les corpus « tests existants » ont été réglés sur guessit : ils le favorisent.

| Métrique | guessit (pipeline actuel) | neurelease |
|---|---|---|
| Titre (casefold + title_key) | 100 % | 97,2 % |
| Année | 100 % | 100 % |
| Saison | 100 % | 100 % |
| Épisodes | 100 % | 100 % |
| Type de média | 100 % | 100 % |
| Tout juste | 100 % | 97,2 % |
| Temps moyen par nom | 3,25 ms | 2,22 ms |
| Erreurs / exceptions | 0 | 0 |

Erreurs de titre de neurelease (3) : « The Office US » au lieu de « The Office (US) » (convention de nom, sans gravité), « Marvels Agents of S H I E L D » (ponctuation perdue) et « Kill Bill » au lieu de « Kill Bill Vol 1 » (vraie erreur). Avec la comparaison souple utilisée par le second avis (lettres et chiffres seulement), les deux parseurs s'accordent sur 108 noms sur 109 ; le seul désaccord est « Kill Bill Vol 1 », où guessit a raison.

Cas où guessit se trompe et neurelease a raison : aucun (guessit n'a aucune erreur sur ce corpus).

## Décision

Neurelease est intégré comme second avis uniquement, jamais comme parseur primaire :

- désaccord sur titre, année, saison ou épisodes : avertissement `second opinion (neurelease) reads: ...` et confiance plafonnée à 0,59 (statut REVIEW) ;
- accord : confiance +0,05 (plafond 0,99) ;
- le nom proposé vient toujours de guessit ;
- réglage `Settings.parsing.second_opinion` (vrai par défaut) ; sans effet si neurelease n'est pas installé ;
- dépendance optionnelle : `pip install "cleanname[neural]"`.

Cette décision est limite : les mesures montrent l'équivalence sur année, saison, épisodes et type, un titre légèrement moins bon, et aucun gain démontré (guessit a 100 % sur le corpus). L'intérêt attendu est de signaler en REVIEW des noms réels hors corpus où guessit se tromperait ; le coût mesuré est de l'ordre de 1 fausse alerte pour 100 noms. Le réglage permet de le désactiver sans désinstaller.

## Limites

- Corpus de 109 noms, majoritairement films et séries occidentales ; peu d'anime, aucun nom très dégradé. Les écarts de 1 à 3 cas ne sont pas statistiquement significatifs.
- Le corpus existant est biaisé en faveur de guessit (cas réglés sur lui).
- Le type de média est dérivé de la structure (saison, épisode, date, dossier) comme pour guessit ; le champ `content` de neurelease n'est qu'un signal (il se trompe sur des cas simples : « The Daily Show » lu comme film, « Batman Begins » lu comme jeu).
- Wheel macOS arm64 seulement ; licence des poids du modèle non précisée : à clarifier avant toute distribution dans l'application empaquetée.
- Les licences et la maintenance de parse-torrent-title et Oleoo n'ont pas été revérifiées pour ce document.

## Chiffres de l'auteur

L'auteur de neurelease annonce 95 % contre 78 % pour guessit sur les films. Ces chiffres sont auto-déclarés, sur un corpus que nous ne maîtrisons pas ; ils ne sont pas reproduits par notre mesure (guessit : 100 % sur nos films, avec la réconciliation de titre de CleanName).
