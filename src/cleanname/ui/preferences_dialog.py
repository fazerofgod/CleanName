"""Settings dialog (tabs: General, Naming, Files, Safety, Parsing, Cleanup).

The dialog edits a private copy of the settings; the caller reads :meth:`result_settings` after
``exec()`` and applies it (persist + re-analyse).
"""

from __future__ import annotations

import copy
import re

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from cleanname.core import cleanup_rules as _rules
from cleanname.core.config import Settings, save_tmdb_token, tmdb_token
from cleanname.core.cleanup_view import CATEGORY_TITLES
from cleanname.core.parsing import NeureleaseParser
from cleanname.ui import style

_EXT_RE = re.compile(r"^[a-z0-9]{1,10}$")
_FORBIDDEN = set('/\\:*?"<>|')
_TITLE_CASE = [("Auto", "auto"), ("Preserve", "preserve"), ("Title Case", "title")]
_COLLECTION_MODES = [("Off", "off"), ("Sagas and sequels", "sequels"), ("Studio", "distributor")]
_COLLECTION_SORTS = [("By name", "name"), ("By release date", "date")]
_SEPARATORS = [("Spaces", "space"), ("Dots", "dot")]
_VERIFY = [("Hash (safest)", "hash"), ("Size (faster)", "size")]
_CLEANUP_MODES = [("Dry run", "dry_run"), ("Confirm", "confirm"), ("Automatic", "auto")]
_CLEANUP_ACTIONS = [("Quarantine", "quarantine"), ("Delete permanently", "delete")]
_CATEGORY_HELP = {
    "system_files": "Finder and Windows folder files (.DS_Store, Thumbs.db, desktop.ini)",
    "web_shortcuts": "Web shortcuts (.url, .webloc, .website)",
    "release_checks": "Release checksums (.sfv, .md5, .sha1, .diz…)",
    "logs": "Log files (.log)",
    "text_metadata": "Text and metadata (.nfo, .txt, .html, .xml, .json…)",
    "images": "Images (.jpg, .png, .gif, .webp…) except Plex artwork",
    "parity": "Parity files (.par, .par2)",
    "torrents": "Torrent files (.torrent)",
    "samples": "Certified sample videos and Sample folders",
    "proofs_screens": "Proof and screenshot files and folders",
    "promo_names": "Promotional names (uploaded-by, visit-us, readme…)",
}
_COL_CATEGORY, _COL_LEVEL, _COL_DESC, _COL_ENABLED, _COL_AUTO = range(5)
_AUTO_L2_WARNING = "only when explicitly enabled"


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
    #: the "Empty Quarantine…" button of the Cleanup tab (the main window opens the dialog)
    empty_quarantine_requested = Signal()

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
        self.tabs.addTab(self._cleanup_tab(), "Cleanup")
        self.error_label = QLabel()
        style.themed_label_color(self.error_label, lambda t: t.red)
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
        self.startup_verify_check = QCheckBox("Refresh shortcuts contents on startup")
        note = QLabel("Checks every shortcut in the background when the app opens and tells you "
                      "about new items to rename.")
        note.setWordWrap(True)
        form.addRow(self.startup_verify_check)
        form.addRow(note)
        self.update_check = QCheckBox("Check for updates at launch")
        form.addRow(self.update_check)
        group = QGroupBox("Collections")
        rows = QFormLayout(group)
        self.collection_mode_combo = _combo(_COLLECTION_MODES)
        self.collection_sort_combo = _combo(_COLLECTION_SORTS)
        rows.addRow("Group movies", self.collection_mode_combo)
        rows.addRow("Order", self.collection_sort_combo)
        form.addRow(group)
        form.addRow(self._online_group())
        return page

    def _online_group(self) -> QGroupBox:
        group = QGroupBox("Online metadata (TMDB)")
        rows = QFormLayout(group)
        self.online_check = QCheckBox("Allow online lookups")
        self.token_edit = QLineEdit()
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.token_edit.setPlaceholderText(
            "A token is saved (type to replace it)" if tmdb_token() else "API read access token (v4)")
        self.forget_token_check = QCheckBox("Forget the saved token")
        self.language_edit = QLineEdit()
        self.language_edit.setMaximumWidth(120)
        self.titles_check = QCheckBox("Replace episode titles")
        rows.addRow(self.online_check)
        rows.addRow("Token", self.token_edit)
        rows.addRow("", self.forget_token_check)
        rows.addRow("Language", self.language_edit)
        rows.addRow(self.titles_check)
        notice = QLabel("This product uses the TMDB API but is not endorsed or certified by TMDB.")
        notice.setWordWrap(True)
        rows.addRow(notice)
        return group

    def _naming_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        self.case_combo = _combo(_TITLE_CASE)
        self.separator_combo = _combo(_SEPARATORS)
        self.portable_check = QCheckBox("Portable names (safe for Windows and NAS)")
        self.colon_edit = QLineEdit()
        self.colon_edit.setMaximumWidth(120)
        self.edition_check = QCheckBox("Keep edition tags (Director's Cut, Extended…)")
        form.addRow("Title case", self.case_combo)
        form.addRow("Word separator", self.separator_combo)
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

    def _cleanup_tab(self) -> QWidget:
        page = QWidget()
        box = QVBoxLayout(page)
        form = QFormLayout()
        self.cleanup_mode_combo = _combo(_CLEANUP_MODES)
        self.cleanup_mode_note = QLabel(
            "Dry run lists what could be cleaned and never changes anything. Confirm asks before "
            "cleaning. Automatic cleans only when you click Apply, and only the categories marked "
            "Auto below.")
        self.cleanup_mode_note.setWordWrap(True)
        self.cleanup_action_combo = _combo(_CLEANUP_ACTIONS)
        self.cleanup_action_warning = QLabel("Permanent — cannot be undone")
        style.themed_label_color(self.cleanup_action_warning, lambda t: t.red, " font-weight: 600;")
        self.cleanup_depth_spin = QSpinBox()
        self.cleanup_depth_spin.setRange(0, 100)
        self.cleanup_depth_spin.setSpecialValueText("0 (unlimited)")
        self.cleanup_depth_spin.setToolTip("Scan depth: 0 = unlimited (independent of the main scan depth)")
        self.cleanup_entries_spin = QSpinBox()
        self.cleanup_entries_spin.setRange(0, 100_000_000)
        self.cleanup_entries_spin.setSingleStep(10_000)
        self.cleanup_entries_spin.setSpecialValueText("0 (no limit)")
        self.cleanup_entries_spin.setToolTip("Safety cap: the scan stops with a partial report beyond this many entries")
        form.addRow("Mode", self.cleanup_mode_combo)
        form.addRow("", self.cleanup_mode_note)
        form.addRow("Action", self.cleanup_action_combo)
        form.addRow("", self.cleanup_action_warning)
        form.addRow("Scan depth: 0 = unlimited", self.cleanup_depth_spin)
        form.addRow("Max entries", self.cleanup_entries_spin)
        self.cleanup_table = QTableWidget(len(_rules.CATEGORIES), 5)
        self.cleanup_table.setHorizontalHeaderLabels(
            ["Category", "Level", "Description", "Enabled", "Auto"])
        self.cleanup_table.verticalHeader().setVisible(False)
        self.cleanup_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.cleanup_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.cleanup_table.setAlternatingRowColors(True)
        head = self.cleanup_table.horizontalHeader()
        head.setSectionResizeMode(_COL_DESC, QHeaderView.ResizeMode.Stretch)
        for col in (_COL_CATEGORY, _COL_LEVEL, _COL_ENABLED, _COL_AUTO):
            head.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.cleanup_categories = list(_rules.CATEGORIES)
        for row, name in enumerate(self.cleanup_categories):
            level = _rules.CATEGORIES[name].level
            self.cleanup_table.setItem(row, _COL_CATEGORY, QTableWidgetItem(CATEGORY_TITLES.get(name, name)))
            self.cleanup_table.setItem(row, _COL_LEVEL, QTableWidgetItem(str(level)))
            self.cleanup_table.setItem(row, _COL_DESC, QTableWidgetItem(_CATEGORY_HELP.get(name, "")))
            for col in (_COL_ENABLED, _COL_AUTO):
                cell = QTableWidgetItem()
                cell.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                cell.setCheckState(Qt.CheckState.Unchecked)
                self.cleanup_table.setItem(row, col, cell)
            auto = self.cleanup_table.item(row, _COL_AUTO)
            if level == _rules.LEVEL_2:
                auto.setText(_AUTO_L2_WARNING)
                auto.setToolTip("Level 2 files are probably useless, not certainly: "
                                "they are cleaned automatically only if you enable Auto here.")
        style.ThemeWatcher(self.cleanup_table, lambda t: style.check_indicator_css(t, "QTableView"))
        self.cleanup_table.resizeRowsToContents()
        self.empty_quarantine_button = QPushButton("Empty Quarantine…")
        self.empty_quarantine_button.clicked.connect(self.empty_quarantine_requested.emit)
        row = QHBoxLayout()
        row.addWidget(self.empty_quarantine_button)
        row.addStretch(1)
        box.addLayout(form)
        box.addWidget(self.cleanup_table, 1)
        box.addLayout(row)
        self.cleanup_action_combo.currentIndexChanged.connect(self._sync_cleanup_warning)
        return page

    def _sync_cleanup_warning(self) -> None:
        self.cleanup_action_warning.setVisible(self.cleanup_action_combo.currentData() == "delete")

    def _load_cleanup(self, s: Settings) -> None:
        c = s.cleanup
        self.cleanup_depth_spin.setValue(c.max_depth)
        self.cleanup_entries_spin.setValue(c.max_entries)
        self.cleanup_mode_combo.setCurrentIndex(max(0, self.cleanup_mode_combo.findData(c.mode)))
        self.cleanup_action_combo.setCurrentIndex(max(0, self.cleanup_action_combo.findData(c.action)))
        for row, name in enumerate(self.cleanup_categories):
            cat = getattr(c.categories, name)
            self.cleanup_table.item(row, _COL_ENABLED).setCheckState(
                Qt.CheckState.Checked if cat.enabled else Qt.CheckState.Unchecked)
            self.cleanup_table.item(row, _COL_AUTO).setCheckState(
                Qt.CheckState.Checked if cat.auto else Qt.CheckState.Unchecked)
        self._sync_cleanup_warning()

    # -- model <-> widgets -------------------------------------------------------------------
    def _load(self, s: Settings) -> None:
        self.startup_verify_check.setChecked(s.verify_shortcuts_on_startup)
        self.update_check.setChecked(s.check_for_updates)
        for combo, value in ((self.collection_mode_combo, s.collections.mode),
                             (self.collection_sort_combo, s.collections.sort)):
            combo.setCurrentIndex(max(0, combo.findData(value)))
        self.online_check.setChecked(s.metadata.online_enabled)
        self.language_edit.setText(s.metadata.language)
        self.titles_check.setChecked(s.metadata.replace_episode_titles)
        self.case_combo.setCurrentIndex(max(0, self.case_combo.findData(s.clean.title_case)))
        self.separator_combo.setCurrentIndex(
            max(0, self.separator_combo.findData(s.clean.word_separator)))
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
        self._load_cleanup(s)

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
        s.check_for_updates = self.update_check.isChecked()
        s.collections.mode = self.collection_mode_combo.currentData()
        s.collections.sort = self.collection_sort_combo.currentData()
        s.metadata.online_enabled = self.online_check.isChecked()
        s.metadata.language = self.language_edit.text().strip() or s.metadata.language
        s.metadata.replace_episode_titles = self.titles_check.isChecked()
        s.clean.title_case = self.case_combo.currentData()
        s.clean.word_separator = self.separator_combo.currentData()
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
        s.cleanup.mode = self.cleanup_mode_combo.currentData()
        s.cleanup.action = self.cleanup_action_combo.currentData()
        s.cleanup.max_depth = self.cleanup_depth_spin.value()
        s.cleanup.max_entries = self.cleanup_entries_spin.value()
        for row, name in enumerate(self.cleanup_categories):
            cat = getattr(s.cleanup.categories, name)
            cat.enabled = self.cleanup_table.item(row, _COL_ENABLED).checkState() == Qt.CheckState.Checked
            cat.auto = self.cleanup_table.item(row, _COL_AUTO).checkState() == Qt.CheckState.Checked
        return s

    def accept(self) -> None:
        if self.validation_error():
            return
        text = self.token_edit.text().strip()
        if text or self.forget_token_check.isChecked():
            try:
                save_tmdb_token(text)  # its own file, never the settings
            except OSError as exc:
                self.error_label.setText(f"Could not save the token: {exc.strerror}")
                return
        super().accept()
