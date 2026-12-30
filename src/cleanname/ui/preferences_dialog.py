"""Settings dialog (pages: General, Naming, Collections, Files, Cleanup).

The dialog edits a private copy of the settings; the caller reads :meth:`result_settings` after
``exec()`` and applies it (persist + re-analyse).
"""

from __future__ import annotations

import copy
import re

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cleanname.core import cleanup_rules as _rules
from cleanname.core.config import Settings, save_tmdb_token, tmdb_token
from cleanname.core.cleanup_view import CATEGORY_TITLES
from cleanname.core.parsing import NeureleaseParser
from cleanname.ui import style

_LABEL_WIDTH = 150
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
        self.resize(820, 640)
        self.sections = QListWidget()  # the pages, like the sidebar of the System Settings
        self.sections.setFixedWidth(180)
        self.sections.setFrameShape(QFrame.Shape.NoFrame)
        self.sections.setAccessibleName("Settings sections")
        style.ThemeWatcher(self.sections, lambda t: (
            "QListWidget { background: transparent; border: none; outline: 0; padding: 16px 10px; }"
            "QListWidget::item { padding: 8px 12px; margin-bottom: 2px; border-radius: 8px; "
            f"color: {style.css(t.text)}; }}"
            f"QListWidget::item:selected {{ background: {style.css(t.accent)}; color: #ffffff; }}"))
        self.pages = QStackedWidget()
        self._general_page()
        self._naming_page()
        self._collections_page()
        self._files_page()
        self._cleanup_page()
        self.sections.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.sections.setCurrentRow(0)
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
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        body = QHBoxLayout()
        body.setSpacing(0)
        line = QFrame()
        line.setFrameShape(QFrame.Shape.VLine)
        line.setFrameShadow(QFrame.Shadow.Sunken)
        for widget in (self.sections, line, self.pages):
            body.addWidget(widget)
        layout.addLayout(body, 1)
        footer = QVBoxLayout()
        footer.setContentsMargins(20, 12, 20, 16)
        footer.addWidget(self.error_label)
        footer.addWidget(self.buttons)
        layout.addLayout(footer)
        self._load(self._settings)
        for edit in (self.video_edit, self.subtitle_edit, self.colon_edit):
            edit.textChanged.connect(self._validate)
        self._validate()

    # -- pages -------------------------------------------------------------------------------
    def _page(self, title: str) -> QVBoxLayout:
        """Add a page (its name in the list on the left); returns the layout for its groups."""
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(28, 24, 28, 24)
        box.setSpacing(28)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setWidget(page)
        self.sections.addItem(title)
        self.pages.addWidget(area)
        return box

    @staticmethod
    def _group(page: QVBoxLayout, title: str) -> QVBoxLayout:
        """A titled group of settings."""
        box = QVBoxLayout()
        box.setSpacing(16)
        label = QLabel(title)
        font = label.font()
        font.setPointSize(font.pointSize() + 2)
        font.setWeight(QFont.Weight.DemiBold)
        label.setFont(font)
        box.addWidget(label)
        page.addLayout(box)
        return box

    @staticmethod
    def _note(text: str = "") -> QLabel:
        note = QLabel(text)
        note.setWordWrap(True)
        style.themed_label_color(note, lambda t: t.dim)
        return note

    def _add(self, group: QVBoxLayout, label: str, control: QWidget, help_text: str | QLabel = "") -> None:
        """One setting: its name (none for a check box, which has its own), the control, the explanation below."""
        box = QVBoxLayout()
        box.setSpacing(6)
        if label:
            line = QHBoxLayout()
            line.setSpacing(16)
            name = QLabel(label)
            name.setBuddy(control)
            name.setFixedWidth(_LABEL_WIDTH)
            line.addWidget(name, 0, Qt.AlignmentFlag.AlignTop if isinstance(control, QPlainTextEdit)
                           else Qt.AlignmentFlag.AlignVCenter)
            line.addWidget(control, 1 if isinstance(control, (QLineEdit, QPlainTextEdit)) else 0)
            if not isinstance(control, (QLineEdit, QPlainTextEdit)) or control.maximumWidth() < _LABEL_WIDTH:
                line.addStretch(1)
            box.addLayout(line)
        else:
            box.addWidget(control)
        if help_text:
            note = self._note(help_text) if isinstance(help_text, str) else help_text
            note.setContentsMargins(_LABEL_WIDTH + 16 if label else 22, 0, 0, 0)
            box.addWidget(note)
        group.addLayout(box)

    def _general_page(self) -> None:
        page = self._page("General")
        group = self._group(page, "At launch")
        self.startup_verify_check = QCheckBox("Refresh shortcuts contents on startup")
        self._add(group, "", self.startup_verify_check,
                  "Checks every shortcut in the background when the app opens and tells you about new items to rename.")
        self.update_check = QCheckBox("Check for updates at launch")
        self._add(group, "", self.update_check)
        group = self._group(page, "Safety")
        self.verify_combo = _combo(_VERIFY)
        self._add(group, "Verify copies", self.verify_combo,
                  "When a file moves to another volume, the copy is compared with the original before that one is "
                  "removed. Renames on the same volume are atomic and need no verification.")
        page.addStretch(1)

    def _naming_page(self) -> None:
        page = self._page("Naming")
        group = self._group(page, "Names")
        self.case_combo = _combo(_TITLE_CASE)
        self.separator_combo = _combo(_SEPARATORS)
        self.portable_check = QCheckBox("Portable names")
        self.colon_edit = QLineEdit()
        self.colon_edit.setMaximumWidth(120)
        self.edition_check = QCheckBox("Keep edition tags")
        self._add(group, "Title case", self.case_combo)
        self._add(group, "Word separator", self.separator_combo)
        self._add(group, "Replace “:” with", self.colon_edit, "A colon is not allowed in file names.")
        self._add(group, "", self.portable_check, "Avoids the characters that Windows and NAS volumes refuse.")
        self._add(group, "", self.edition_check, "Director’s Cut, Extended…")
        group = self._group(page, "Recognition")
        self.second_check = QCheckBox("Second opinion (neurelease)")
        self.second_note = self._note(
            "A neural parser cross-checks each name and lowers confidence when it disagrees." if self._neurelease else
            "neurelease is not installed, so there is no second opinion. "
            "Install it with: pip install 'cleanname[neural]'.")
        self.second_check.setEnabled(self._neurelease)
        self._add(group, "", self.second_check, self.second_note)
        page.addStretch(1)

    def _collections_page(self) -> None:
        page = self._page("Collections")
        group = self._group(page, "Films")
        self.collection_mode_combo = _combo(_COLLECTION_MODES)
        self.collection_sort_combo = _combo(_COLLECTION_SORTS)
        self._add(group, "Group films", self.collection_mode_combo,
                  "Proposes to put the films of a saga together in one “… Collection” folder. Nothing moves until you "
                  "click Fix or Apply.")
        self._add(group, "Order", self.collection_sort_combo,
                  "By release date: the year is written before the title of each film folder.")
        group = self._group(page, "Online metadata (TMDB)")
        self.online_check = QCheckBox("Allow online lookups")
        self.token_edit = QLineEdit()
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.token_edit.setPlaceholderText(
            "A token is saved (type to replace it)" if tmdb_token() else "API read access token (v4)")
        self.forget_token_check = QCheckBox("Forget the saved token")
        self.language_edit = QLineEdit()
        self.language_edit.setMaximumWidth(120)
        self.titles_check = QCheckBox("Replace episode titles")
        self._add(group, "", self.online_check)
        self._add(group, "Token", self.token_edit)
        self._add(group, "", self.forget_token_check)
        self._add(group, "Language", self.language_edit)
        self._add(group, "", self.titles_check)
        group.addWidget(self._note("This product uses the TMDB API but is not endorsed or certified by TMDB."))
        page.addStretch(1)

    def _files_page(self) -> None:
        page = self._page("Files")
        group = self._group(page, "Extensions")
        self.video_edit = QLineEdit()
        self.subtitle_edit = QLineEdit()
        self._add(group, "Videos", self.video_edit)
        self._add(group, "Subtitles", self.subtitle_edit, "Separated by commas.")
        group = self._group(page, "Scan")
        self.depth_spin = QSpinBox()
        self.depth_spin.setRange(0, 20)
        self.items_spin = QSpinBox()
        self.items_spin.setRange(1, 1_000_000)
        self.items_spin.setSingleStep(100)
        self.exclude_edit = QPlainTextEdit()
        self.exclude_edit.setPlaceholderText("One pattern per line (e.g. *.part)")
        self.exclude_edit.setFixedHeight(130)
        self._add(group, "Depth", self.depth_spin)
        self._add(group, "Maximum items", self.items_spin, "These limits apply to files added next.")
        self._add(group, "Exclude patterns", self.exclude_edit)
        page.addStretch(1)

    def _cleanup_page(self) -> None:
        page = self._page("Cleanup")
        group = self._group(page, "Behaviour")
        self.cleanup_mode_combo = _combo(_CLEANUP_MODES)
        self.cleanup_mode_note = self._note(
            "Dry run lists what could be cleaned and never changes anything. Confirm asks before "
            "cleaning. Automatic cleans only when you click Apply, and only the categories marked "
            "Auto below.")
        self.cleanup_action_combo = _combo(_CLEANUP_ACTIONS)
        self.cleanup_action_warning = QLabel("Permanent — cannot be undone")
        style.themed_label_color(self.cleanup_action_warning, lambda t: t.red, " font-weight: 600;")
        self.cleanup_depth_spin = QSpinBox()
        self.cleanup_depth_spin.setRange(0, 100)
        self.cleanup_depth_spin.setSpecialValueText("0 (unlimited)")
        self.cleanup_entries_spin = QSpinBox()
        self.cleanup_entries_spin.setRange(0, 100_000_000)
        self.cleanup_entries_spin.setSingleStep(10_000)
        self.cleanup_entries_spin.setSpecialValueText("0 (no limit)")
        self._add(group, "Mode", self.cleanup_mode_combo, self.cleanup_mode_note)
        self._add(group, "Action", self.cleanup_action_combo, self.cleanup_action_warning)
        self._add(group, "Scan depth", self.cleanup_depth_spin, "0 = unlimited. Independent of the main scan depth.")
        self._add(group, "Maximum entries", self.cleanup_entries_spin,
                  "The scan stops with a partial report beyond this number.")
        group = self._group(page, "Categories")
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
        for row in range(self.cleanup_table.rowCount()):
            self.cleanup_table.setRowHeight(row, style.ROW_HEIGHT)
        self.cleanup_table.setMinimumHeight(style.ROW_HEIGHT * 8)
        group.addWidget(self.cleanup_table)
        self.empty_quarantine_button = QPushButton("Empty Quarantine…")
        self.empty_quarantine_button.clicked.connect(self.empty_quarantine_requested.emit)
        group.addWidget(self.empty_quarantine_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.cleanup_action_combo.currentIndexChanged.connect(self._sync_cleanup_warning)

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
