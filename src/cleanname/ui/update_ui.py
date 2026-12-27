"""Update check and installation from the window. The work runs in a daemon thread that never touches
Qt: a timer owned by the window picks the result up, so closing the window is always safe."""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable

from PySide6.QtCore import QObject, QProcess, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QMessageBox

from cleanname import __version__
from cleanname.core import updates

CHECK_EVERY_S = 24 * 3600


class Updater(QObject):
    def __init__(self, window) -> None:  # noqa: ANN001 - the MainWindow
        super().__init__(window)
        self.window = window
        self.cancel = threading.Event()
        self.running = False
        self._progress = (0, 0)

    def check_at_startup(self, state: dict) -> None:
        """Quiet daily check: only a newer release is mentioned."""
        last = state.get("last_update_check")
        now = time.time()
        if not self.window.settings.check_for_updates or (
                isinstance(last, int | float) and 0 <= now - last < CHECK_EVERY_S):
            return
        state["last_update_check"] = now
        self.check(manual=False)

    def check(self, *, manual: bool = True) -> None:
        if not self.running:
            self._run(updates.latest_release, lambda release, _exc: self._checked(release, manual))

    def _checked(self, release: updates.Release | None, manual: bool) -> None:
        if release is not None and updates.is_newer(release.version, __version__):
            self._offer(release)
        elif manual and release is None:
            QMessageBox.warning(self.window, "Check for Updates",
                                "Could not check for updates (network unavailable or no release "
                                "published). Details are in the log.")
        elif manual:
            QMessageBox.information(self.window, "Check for Updates",
                                    f"CleanName {__version__} is up to date.")

    def _offer(self, release: updates.Release) -> None:
        box = QMessageBox(QMessageBox.Icon.Information, "Update available",
                          f"CleanName {release.version} is available (you have {__version__}).",
                          parent=self.window)
        install = box.addButton("Install and Restart", QMessageBox.ButtonRole.AcceptRole)
        notes = box.addButton("Release Notes", QMessageBox.ButtonRole.ActionRole)
        box.addButton("Later", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is install:
            self._install(release)
        elif box.clickedButton() is notes and release.url.startswith("https://github.com/"):
            QDesktopServices.openUrl(QUrl(release.url))

    def _install(self, release: updates.Release) -> None:
        if self.window._executing:
            QMessageBox.information(self.window, "Update",
                                    "Wait for the renaming to finish, then check for updates again.")
            return
        self._progress = (0, 0)
        if getattr(sys, "frozen", False):
            self._run(lambda: updates.install_frozen(release, self._set_progress, self.cancel),
                      self._installed_frozen)
        else:
            self._run(lambda: updates.update_source(updates.source_root()), self._installed_source)

    def _set_progress(self, done: int, total: int) -> None:  # worker thread: plain data only
        self._progress = (done, total)

    def _installed_frozen(self, quit_now: bool, exc: Exception | None) -> None:
        if exc is not None:
            QMessageBox.warning(self.window, "Update", f"The update failed: {exc}")
        elif not quit_now:
            QMessageBox.information(self.window, "Update",
                                    "CleanName cannot replace itself here. The disk image is open: quit "
                                    "CleanName and install from it.")
        else:
            self._quit()  # refused while renaming: the script then waits for the user to quit

    def _installed_source(self, result: tuple[bool, str] | None, exc: Exception | None) -> None:
        updated, message = result if result is not None else (False, f"The update failed: {exc}")
        if not updated:
            QMessageBox.information(self.window, "Update", message)
            return
        answer = QMessageBox.question(self.window, "Update", f"{message} Restart now?")
        if answer == QMessageBox.StandardButton.Yes and self._quit():
            QProcess.startDetached(sys.executable, sys.orig_argv[1:])  # keeps « -m cleanname »

    def _quit(self) -> bool:
        if not self.window.close():
            return False
        QApplication.quit()
        return True

    def _run(self, work: Callable[[], object], done: Callable[[object, Exception | None], None]) -> None:
        self.running = True
        box: list[tuple[object, Exception | None]] = []

        def target() -> None:
            try:
                box.append((work(), None))
            except Exception as exc:  # noqa: BLE001 - shown to the user
                box.append((None, exc))

        installing = done in (self._installed_frozen, self._installed_source)
        timer = QTimer(self)

        def poll() -> None:
            window = self.window
            if window._closed:
                timer.stop()
                timer.deleteLater()
                return
            shown = installing and not window.is_busy  # a running task owns the progress widgets
            if shown:
                got, total = self._progress
                window.progress_label.setText("Updating…")
                window.progress_bar.setRange(0, 100 if total else 0)
                window.progress_bar.setValue(got * 100 // total if total else 0)
                window.progress_label.setVisible(not box)
                window.progress_bar.setVisible(not box)
            if box:
                timer.stop()
                timer.deleteLater()  # breaks the timer <-> slot cycle
                self.running = False
                done(*box[0])

        timer.timeout.connect(poll)
        threading.Thread(target=target, name="cleanname-update", daemon=True).start()
        timer.start(100)
