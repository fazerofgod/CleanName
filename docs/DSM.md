# CleanName sur Synology (DSM 7)

Un paquet `.spk` qui fait tourner CleanName sur le NAS, avec une fenêtre native dans le bureau DSM. Les dossiers surveillés restent actifs même quand le Mac est éteint.

## Installer

Il faut DSM 7.0 ou plus récent et un processeur 64 bits (Panneau de configuration > Centre d'infos).

| Processeur | Fichier |
|---|---|
| Intel ou AMD | `CleanName-<version>-x86_64.spk` |
| ARM 64 bits | `CleanName-<version>-armv8.spk` (jamais essayé sur un NAS) |

1. Centre de paquets > Installation manuelle, choisir le fichier, accepter l'avertissement sur l'éditeur.
2. Panneau de configuration > Dossier partagé > Modifier > Permissions > **Utilisateur système interne** > `cleanname` > Lecture/écriture, pour chaque dossier partagé à traiter. DSM ne permet pas à un paquet de s'accorder ce droit.
3. Ouvrir CleanName depuis le menu DSM, avec un compte administrateur.

Mise à jour à la main : installer le nouveau `.spk` par-dessus. Réglages et historique sont conservés.

## Mises à jour automatiques

Une seule fois, sur le NAS, après la première publication :

1. Centre de paquets > Paramètres > Sources de paquets > Ajouter. Nom : `CleanName`. Emplacement : `https://fazerofgod.github.io/CleanName/x86_64/` (Intel, AMD) ou `https://fazerofgod.github.io/CleanName/armv8/` (ARM 64 bits).
2. Centre de paquets > Paramètres > Mise à jour automatique : l'activer et cocher CleanName. Si la case est grisée, la mise à jour reste proposée dans le Centre de paquets, à valider d'un clic.

Publier une version depuis le Mac : `_PushGit_CleanName.command`, puis répondre « o » à « Publier aussi la version Synology ». Pour voir sans rien mettre en ligne : `python3 packaging/publish_dsm.py --dry-run`.

- Les `.spk` vont dans une release GitHub `dsm-v<version>`, jamais marquée « latest » (l'app Mac lit cette étiquette). La page lue par les NAS est la branche `gh-pages`, mise à jour en dernier.
- Une version publiée par erreur se corrige en publiant une version plus récente : DSM ne revient pas en arrière seul.
- Paquet d'essai installé à la main : lui donner un petit numéro (`--build 1`, `2`…). Au-dessus du nombre de commits, il bloquerait la mise à jour automatique suivante.
- Qui contrôle le compte GitHub peut installer du code sur les NAS abonnés : y activer la double authentification.

## Utiliser

La fenêtre reprend celle de l'app Mac : raccourcis à gauche, vues Files, Folders, Sizes et Actions en haut.

- **Ajouter un dossier** : « Choose a Folder… » ou « + ». La première lecture est la plus longue : une carte montre l'étape, les fichiers lus et le temps restant. La liste est ensuite gardée en mémoire, même après un redémarrage.
- **Renommer** : rien n'est coché au départ. Cocher, corriger au besoin (double-clic sur le nouveau nom, menu du type), puis Apply.
- **Annuler** : menu engrenage > Operation History… > Undo.
- **Actions** : ce qui est à corriger, par catégorie, avec Fix et Fix All.
- **Clean…** : met les fichiers parasites en quarantaine ; History les restaure. La suppression définitive demande de taper `DELETE`.
- **Dossier magique** (« + » > Add Magic Folder…) et **Watched Folders…** : rangent tout seuls les nouveaux films et séries. **Tout ce qui est sûr est rangé sans demander, y compris ce qui est déjà dans le dossier.** Détails : [WATCH.md](WATCH.md).

Absents de la version DSM : glisser-déposer, Show in Finder, éditeur de format de nommage, nettoyage automatique avant Apply, second avis neurelease.

## Limites

- **Droits** : le service agit avec les droits de `cleanname`, pas ceux de la personne connectée. L'application est donc réservée aux administrateurs.
- **Entre deux dossiers partagés**, un déplacement est une copie vérifiée puis une suppression : lent pour de gros films. Dans un même partage, il est immédiat.
- **Téléchargement en cours** : DSM ne fournit pas `lsof`. Seuls les suffixes (`.part`…) et le délai de stabilité (60 s) protègent un fichier en cours d'écriture dans un dossier surveillé.
- **`@eaDir`** : un ancien dossier qui contient encore les vignettes de DSM n'est pas supprimé une fois vidé.
- Arrêter le paquet pendant une copie de plus de 50 s l'interrompt. La source reste intacte ; un fichier `.cleanname-partial-*` peut rester.

## Dépanner

Données et journaux : `/var/packages/CleanName/var/` (`logs/cleanname.log`, `logs/error.log`, `service.out`).

| Message | Que faire |
|---|---|
| `service_down` | Démarrer CleanName dans le Centre de paquets, sinon lire `service.out` |
| `not_logged_in` | Se reconnecter à DSM |
| `not_admin` | Utiliser un compte du groupe `administrators` |
| Dossier grisé ou absent | Donner l'accès à `cleanname` (voir Installer) |

## Construire

Double-clic sur `_BuildDSM_CleanName.command`, ou `python3 packaging/build_spk.py [x86_64|armv8] [--build N]`. Résultat dans `dist/`. Il faut Python 3.12 ou plus récent, et Internet la première fois.

- Python 3.12 pour Linux est inclus dans le paquet (SHA-256 vérifié), car celui de DSM est trop ancien.
- Le numéro de build est le nombre de commits. DSM garde l'ancienne interface en cache si ce numéro ne change pas : pour réinstaller sans commit, utiliser `--build` avec un nombre différent, plus grand que le précédent essai.
- Voir la fenêtre sans NAS : `PYTHONPATH=src python scripts/dsm_preview.py --fake`.

## Fonctionnement

```
Fenêtre DSM (Ext JS 3)  packaging/dsm/ui/cleanname.js
   │  jeton SynoToken
api.cgi                 cleanname/dsm/cgi.py : session DSM + groupe administrators
   │  socket Unix privé
service                 cleanname/dsm/service.py et api.py : Session + dossiers surveillés
```

Contrat entre la fenêtre et le service : [DSM_API.md](DSM_API.md). Les classes de fenêtre de DSM sont peu documentées : une mise à jour majeure de DSM peut demander une retouche.
