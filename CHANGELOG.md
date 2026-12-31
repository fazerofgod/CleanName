# Changelog

All notable changes to CleanName are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project adheres to
[Semantic Versioning](https://semver.org/).

## [Non publié]

### Fixed
- `_PushGit_CleanName.command` says when a version is already published instead of ending with an error.

## [0.5.2] - 2026-12-31

### Fixed
- Films of another year in the folder of a film are films, not bonuses (`300 - La Naissance d'un Empire (2014).mkv` in
  `300/` became `La Naissance d'un Empire-other.mkv`).
- A version label already in a name is kept (`Heat (1995) - version 2.mkv`), and never swapped with the plain file.

## [0.5.1] - 2026-12-31

### Added
- Synology DSM 7 package with a native window in the DSM desktop, designed like the Mac app: shortcuts, Files, Folders,
  Sizes and Actions views, Clean with quarantine, history, watched and magic folders, settings, detailed progress.
  `_BuildDSM_CleanName.command`, `docs/DSM.md`.
- Synology package source on GitHub, for automatic updates from Package Center: `packaging/publish_dsm.py`, offered by
  `_PushGit_CleanName.command`.
- The window title shows the version (Mac and Synology).
- Folders without write access are kept out of shortcuts, magic folders and watched folders: the Synology chooser does
  not list them, the Mac app refuses them with a message (the macOS chooser cannot hide them).

### Fixed
- Films whose first word has a hyphen keep it (`Spider-Man.2021` became `Man (2021)`). When it may be a release group
  (`WALL-E.2008`, `sparks-inception.2010`), the film is marked for review instead of being renamed silently.
- The part of a title after " - " is kept (`Mission Impossible - Fallout (2018)` became `Mission Impossible (2018)`).
- `{edition-…}` tags already in a name are kept, including custom ones; some were removed by a second pass.

## [0.5.0] - 2026-12-30

### Added
- Movie collections (Settings > Collections, on by default for sagas; switched on once in existing settings,
  existing watched folders keep their own choice): films grouped in "… Collection" folders by saga or by studio, by
  name or by release date. The Collection button of the header proposes them. Sources: your overrides, `.nfo`
  files, the TMDB cache, then names. Unclear cases are flagged for review and not moved to a collection.
- "Season folders" naming preset (`Saison 01/01 - 01 - Title.mkv`); names it made are read back correctly.
- Optional TMDB lookup (off by default, your own token): sagas, studios, release dates and episode titles, cached
  locally. File > Look Up Online.
- Watched Folders…: new films and series are organised once complete; unclear entries wait, failures are rolled
  back then quarantined, everything can be undone. `cleanname-cli watch`.
- Magic folders: the "+" of the sidebar offers Add Shortcut… or Add Magic Folder…. A magic folder (gold icon) is a
  shortcut whose films and series are renamed automatically; a message explains it first. Removing it from the list
  stops the automatic renaming. Watched folders accept the type `auto` (films and series together, in place).
- Actions view: one tab per kind of action (errors, collections, renames, moves, merges, to review…), a banner that
  explains it, Fix All for the whole tab and Fix for one line or one group.
- Errors say where they come from and how to solve them, in the tooltip of the row (Files and Folders) and in the
  details panel. A red banner counts them; Fix Errors solves what the app can: another name for files that clash,
  a new read of the folder for files that moved or changed. Names change in the list only, until Apply.
- `cleanname-cli apply` and `undo`; `--preset`, `--collections`, `--collection-sort`, `--offline`.
- `docs/WATCH.md`.

### Changed
- The journal lists the planned operations before the first one: a batch cut by a crash can be fully undone.
- Only one CleanName process moves files at a time.
- Nothing is checked by default: you choose what to rename. Checks are not kept after Apply nor between launches.
- Settings: sections on the left, one roomy page on the right, an explanation under each option.
- The menu (now a gear) and the search are on top of the (wider) sidebar, the views in the header before the type filter.
- Lists: taller rows and a stronger alternate background.
- With collections on, a shortcut opens from its cache without a new analysis, and editing a film only analyses its
  own files.
- Files list: folder names in Medium instead of Bold, no more blue background; a thin line separates the folders.
- Sidebar: counts are aligned on the right; one shortcut is refreshed from its context menu (no more icon in the row);
  margin under Refresh.

### Fixed
- `Subs/<video name>.<lang>.srt` is linked to its episode when the folder holds several videos.
- A show folder holding the loose episodes of a single season no longer fails to rename into itself.

## [0.4.0] - 2026-12-29

### Fixed
- Garbage collection runs on the GUI thread only (`ui/gc_guard.py`): a collection on a worker thread walked
  widget wrappers and could crash or leave the window busy forever.
- A cancelled re-analysis keeps manual names, ignores and overrides; the plan is re-checked.
- Cancel works during Undo; a later Undo resumes without redoing what was already restored.
- Undo Selected Batch builds its plan off the UI thread (no freeze on network volumes).
- Cross-volume move (`fsops.copy_verify_move`): a source modified during the copy (size or mtime changed) is
  refused and left intact; when the source cannot be removed after the copy, the copy is removed so no duplicate
  is left behind.
- `fsops.is_case_only` compares NFC names, like the planner (which now reuses it): an NFD name read from SMB
  with only a case change is renamed in two steps instead of failing with "target exists".
- Error and warning texts in the Naming, Preferences, Clean Up and Quarantine dialogs use the theme's red/orange
  (readable in dark mode); light-theme dimmed text reaches 5:1 contrast (was 3.7:1).
- Undo Last Apply asks with named buttons ("Undo" / "Cancel"), Cancel by default.
- A subtitle with exactly the video's stem (`Dr.No.srt` next to `Dr.No.mkv`) follows its video; the last word
  was read as a language (`No` = Norwegian, `Man`...) and the subtitle stayed unlinked.
- Invisible format marks (zero-width space, LRM/RLM, bidi overrides such as U+202E, BOM) are removed from names;
  ZWJ/ZWNJ are kept.

### Added
- Update check against the GitHub releases (daily at launch, Settings > Check for updates at launch;
  Help > Check for Updates…): the packaged app downloads and verifies (SHA256) the .dmg, swaps itself after quit
  and restores the previous version on failure; from source, `git pull --ff-only` on a clean checkout.
- Apply shows how many pending changes are hidden by the filters; "No match" state with Clear filters.
- Footer: Undo button after an Apply, clickable status counters (zeros hidden); Apply problems grouped by cause
  with Select; empty states with Refresh / Add Folder; Naming Format, Empty Quarantine and logs in the menu bar.
- Accessibility: painted buttons and segments expose their text (or tooltip) to VoiceOver; status cells, shortcut
  items (offline, "N to rename") and the sizes view (chart and list rows) have accessible text; explicit tab
  order shortcuts → table → details.

### Removed
- Dead `core/availability.py`, the old `scripts/build_app.sh` and the empty `src/cleanname/.py`.

### Changed
- "Refresh" wording everywhere (was Verify / Re-analyze); "Clear List" (was "Clear selection"); banner reads
  "N folder moves / merges to review".
- Settings that do not affect names no longer re-analyse; Apply counts cached; search debounced (150 ms);
  history files cached by mtime and size.
- `ruff` added to the dev dependencies.
- `core/library_index.LibraryIndex` renamed `FolderIndex` (`core/library.LibraryIndex` is the in-memory matcher).
- Root launchers renamed: `_Run_CleanName.command` (was `CleanName.command`), `_Build_CleanName.command`,
  `_AppleSign_CleanName.command`; `publish_CleanName.command` replaced by `_PushGit_CleanName.command`
  (commit + push, then optional GitHub release). Added `handover_CleanName.md` and
  `packaging/create_signing_identity.sh`.

## [0.3.0] - 2026-11-25

### Changed
- Organize mode: a movie no longer gets a folder of its own by default. A lone movie goes straight into the movies
  root (`Movies/Title (Year).ext`). It gets a folder (`Movies/Title (Year)/...`) only when other files come with
  it: a subtitle, a `.nfo`, artwork, an extra (featurette, behind the scenes...) or a sample. A folder that the
  library already holds for that movie is still reused. Each movie decides for itself.
  Not applied yet to the in-place organizer (`core/inplace.py`), which still builds one folder per movie.

### Tests
- Added `tests/test_movie_folders.py`; regenerated `tests/data/planner_golden.json` (only lone movies changed:
  `Dune (2021)` and `Gag Reel` are no longer in a folder of their own).

## [0.2.0] - 2026-11-25

### Added
- `core/fastwalk.py`: directory listing built for network volumes. The attributes come with the listing
  (`getattrlistbulk`, with a `scandir` + `lstat` fallback) and folders are listed concurrently on daemon threads
  (`walk`, `DirLister`). Measured on SMB over a VPN: about 68 ms per folder with `scandir` + `stat` against 9-13 ms
  with both; a flat folder of 588 movies went from 6.7 ms to about 1 ms per entry. Same values as `stat` (type,
  size, dates, inode, device) on the 165 entries compared.
- `scripts/bench_walk.py`: read-only benchmark of the listing on a volume.

### Changed
- The library index walks concurrently (8 folders at once under `/Volumes`, 2 elsewhere) and no longer makes a
  `stat` per entry; the rows it stores are identical to the previous ones.

### Tests
- Added `tests/test_fastwalk.py` and `tests/test_library_index_walk.py` (same rows as a plain walk, concurrency,
  quiet cancel).

## [0.1.1] - 2026-11-25

### Fixed
- The UI thread no longer touches network volumes. An unreachable NAS or VPN used to freeze the window for up
  to 2 s per shortcut (about 10 s with 5 shortcuts on a dead volume): reachability is now read from a cache
  that the volume monitor feeds in the background.
- The remount at launch is decided on the monitor's first answer, once per volume, and every shortcut of that
  volume is tested again after the mount.

### Changed
- `VolumeMonitor` keeps a thread-safe reachability cache (`core/volume_state.py`): one probe per volume instead
  of one per shortcut; reachable shortcuts are retested every 10 s and unreachable ones every 30 s;
  `refresh()` asks for fresh answers without blocking.
- Folder checks made by the UI (dropped folders, new shortcuts, Reveal in Finder, cleanup confirmation) use the
  cache under `/Volumes/*` instead of `is_dir` / `lexists` / `resolve`.

### Tests
- Added `tests/test_volume_state.py` and `tests/test_ui_no_network.py` (a dead volume never freezes the UI;
  the launch remount follows the monitor).

## [0.1.0]
- Initial version (see the Git history).
