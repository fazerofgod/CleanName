# Changelog

All notable changes to CleanName are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project adheres to
[Semantic Versioning](https://semver.org/).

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
