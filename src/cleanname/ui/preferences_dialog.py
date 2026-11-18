"""Settings dialog (tabs: General, Naming, Files, Safety, Parsing).

The dialog edits a private copy of the settings; the caller reads :meth:`result_settings` after
``exec()`` and applies it (persist + re-analyse).
"""

from __future__ import annotations

import copy
import re

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from cleanname.core.config import Settings
from cleanname.core.parsing import NeureleaseParser

_EXT_RE = re.compile(r"^[a-z0-9]{1,10}$")
_FORBIDDEN = set('/\\:*?"<>|')
_TITLE_CASE = [("Auto", "auto"), ("Preserve", "preserve"), ("Title Case", "title")]
_VERIFY = [("Hash (safest)", "hash"), ("Size (faster)", "size")]


def parse_extensions(text: str) -> list[str] | None:
    """``"mkv, .MP4"`` -> ``["mkv", "mp4"]`` (de-duplicated); None when an entry is invalid."""
    out: list[str] = []
    for part in text.split(","):
        ext = part.strip().lstrip(".").lower()
        if not ext:
            continue
        if not _EXT_RE.match(ext):
            return None
        if ext not in out:
            out.append(ext)
    return out


def _combo(options: list[tuple[str, str]]) -> QComboBox:
    box = QComboBox()
    for label, key in options:
        box.addItem(label, key)
    return box


class PreferencesDialog(QDialog):
    def __init__(self, settings: Settings, parent: QWidget | None = None, *,
                 neurelease_available: bool | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self._original = settings
        self._settings = copy.deepcopy(settings)
        self._neurelease = (NeureleaseParser.is_available()
                            if neurelease_available is None else neurelease_available)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._general_tab(), "General")
        self.tabs.addTab(self._naming_tab(), "Naming")
        self.tabs.addTab(self._files_tab(), "Files")
        self.tabs.addTab(self._safety_tab(), "Safety")
        self.tabs.addTab(self._parsing_tab(), "Parsing")
        self.error_label = QLabel()
        self.error_label.setStyleSheet("color: #c0392b;")
        self.error_label.setWordWrap(True)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.RestoreDefaults | QDialogButtonBox.StandardButton.Cancel
            | QDialogButtonBox.StandardButton.Ok)
        self.ok_button = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults).setText("Restore Defaults")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults).clicked.connect(
            self.restore_defaults)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)
        layout.addWidget(self.tabs)
        layout.addWidget(self.error_label)
        layout.addWidget(self.buttons)
        self._load(self._settings)
        for edit in (self.video_edit, self.subtitle_edit, self.colon_edit):
            edit.textChanged.connect(self._validate)
        self._validate()

    # -- tabs --------------------------------------------------------------------------------
    def _general_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        self.startup_verify_check = QCheckBox("Verify shortcuts contents on startup")
        note = QLabel("Checks every shortcut in the background when the app opens and tells you "
                      "about new items to rename.")
        note.setWordWrap(True)
        form.addRow(self.startup_verify_check)
        form.addRow(note)
        return page

    def _naming_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        self.case_combo = _combo(_TITLE_CASE)
        self.portable_check = QCheckBox("Portable names (safe for Windows and NAS)")
        self.colon_edit = QLineEdit()
        self.colon_edit.setMaximumWidth(120)
        self.edition_check = QCheckBox("Keep edition tags (Director's Cut, Extended…)")
        form.addRow("Title case", self.case_combo)
        form.addRow("", self.portable_check)
        form.addRow("Replace “:” with", self.colon_edit)
        form.addRow("", self.edition_check)
        return page

    def _files_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        self.video_edit = QLineEdit()
        self.subtitle_edit = QLineEdit()
        self.depth_spin = QSpinBox()
        self.depth_spin.setRange(0, 20)
        self.exclude_edit = QPlainTextEdit()
        self.exclude_edit.setPlaceholderText("One pattern per line (e.g. *.part)")
        self.exclude_edit.setMaximumHeight(110)
        self.items_spin = QSpinBox()
        self.items_spin.setRange(1, 1_000_000)
        self.items_spin.setSingleStep(100)
        form.addRow("Video extensions", self.video_edit)
        form.addRow("Subtitle extensions", self.subtitle_edit)
        form.addRow("Scan depth", self.depth_spin)
        form.addRow("Exclude patterns", self.exclude_edit)
        form.addRow("Maximum items", self.items_spin)
        form.addRow("", QLabel("Extensions are comma-separated. Scan limits apply to files added next."))
        return page

    def _safety_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        self.verify_combo = _combo(_VERIFY)
        form.addRow("Verify copies across volumes", self.verify_combo)
        note = QLabel("Renames on the same volume are atomic and need no verification.")
        note.setWordWrap(True)
        form.addRow("", note)
        return page

    def _parsing_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        self.second_check = QCheckBox("Second opinion (neurelease)")
        self.second_note = QLabel()
        self.second_note.setWordWrap(True)
        if not self._neurelease:
            self.second_check.setEnabled(False)
            self.second_note.setText(
                "neurelease is not installed, so there is no second opinion. "
                "Install it with: pip install 'cleanname[neural]'.")
        else:
            self.second_note.setText(
                "A neural parser cross-checks each name and lowers confidence when it disagrees.")
        form.addRow(self.second_check)
        form.addRow(self.second_note)
        return page

    # -- model <-> widgets -------------------------------------------------------------------
    def _load(self, s: Settings) -> None:
        self.startup_verify_check.setChecked(s.verify_shortcuts_on_startup)
        self.case_combo.setCurrentIndex(max(0, self.case_combo.findData(s.clean.title_case)))
        self.portable_check.setChecked(s.clean.portable_names)
        self.colon_edit.setText(s.clean.colon_replacement)
        self.edition_check.setChecked(s.clean.keep_edition_tags)
        self.video_edit.setText(", ".join(s.extensions.video))
        self.subtitle_edit.setText(", ".join(s.extensions.subtitle))
        self.depth_spin.setValue(s.scan.max_depth)
        self.exclude_edit.setPlainText("\n".join(s.scan.exclude_patterns))
        self.items_spin.setValue(s.scan.max_items)
        self.verify_combo.setCurrentIndex(max(0, self.verify_combo.findData(s.execution.verify)))
        self.second_check.setChecked(s.parsing.second_opinion)

    def restore_defaults(self) -> None:
        """Reset the widgets to the default values of the dialog's sections (not yet saved)."""
        self._load(Settings())

    def validation_error(self) -> str:
        video = parse_extensions(self.video_edit.text())
        if video is None or not video:
            return "Video extensions: enter a comma-separated list such as mkv, mp4."
        if parse_extensions(self.subtitle_edit.text()) is None:
            return "Subtitle extensions: use letters and digits only, separated by commas."
        if _FORBIDDEN & set(self.colon_edit.text()):
            return "The replacement for “:” cannot contain any of / \\ : * ? \" < > |"
        return ""

    def _validate(self) -> None:
        message = self.validation_error()
        self.error_label.setText(message)
        self.ok_button.setEnabled(not message)

    def result_settings(self) -> Settings:
        """Copy of the settings with the dialog's values (valid only when there is no error)."""
        s = copy.deepcopy(self._original)
        s.verify_shortcuts_on_startup = self.startup_verify_check.isChecked()
        s.clean.title_case = self.case_combo.currentData()
        s.clean.portable_names = self.portable_check.isChecked()
        s.clean.colon_replacement = self.colon_edit.text()
        s.clean.keep_edition_tags = self.edition_check.isChecked()
        s.extensions.video = parse_extensions(self.video_edit.text()) or s.extensions.video
        subtitles = parse_extensions(self.subtitle_edit.text())
        s.extensions.subtitle = subtitles if subtitles is not None else s.extensions.subtitle
        s.scan.max_depth = self.depth_spin.value()
        s.scan.exclude_patterns = [
            line.strip() for line in self.exclude_edit.toPlainText().splitlines() if line.strip()]
        s.scan.max_items = self.items_spin.value()
        s.execution.verify = self.verify_combo.currentData()
        if self._neurelease:
            s.parsing.second_opinion = self.second_check.isChecked()
        return s

    def accept(self) -> None:
        if not self.validation_error():
            super().accept()
