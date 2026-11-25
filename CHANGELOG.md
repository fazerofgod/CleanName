# Changelog

All notable changes to CleanName are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project adheres to
[Semantic Versioning](https://semver.org/).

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
