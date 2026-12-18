"""Naming format dialog: presets, five token formats with a live preview (like MP3tag "Tag - Filename").

The dialog edits private copies; every valid change is announced (debounced) through ``changed`` so
the owner can preview it on the list in memory. ``accepted`` = "Use this format" (the owner saves
:meth:`result_values`), ``rejected`` (Cancel, Esc, closing the window) = the owner restores.
It never renames files.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from cleanname.core import naming_format as nf
from cleanname.core.config import CleanSettings, NamingSettings
from cleanname.ui import style

CUSTOM = "Custom"
DEBOUNCE_MS = 300
_SAMPLE_NOTE = {
    "movie_folder": "movie", "movie_file": "movie", "series_folder": "episode",
    "season_folder": "episode", "episode_file": "episode",
}


class NamingDialog(QDialog):
    #: (NamingSettings, word separator) of a valid state, 300 ms after the last edit
    changed = Signal(object, object)

    def __init__(self, naming: NamingSettings, separator: str,
                 sample_provider: Callable[[str], dict[str, Any] | None] | None = None,
                 clean: CleanSettings | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Naming format")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setMinimumWidth(640)
        self._sample_provider = sample_provider
        self._clean = dataclasses.replace(clean) if clean is not None else CleanSettings()
        self._separator = separator
        self._preset_separator: str | None = None
        self.last_emitted: tuple[NamingSettings, str] = (dataclasses.replace(naming), separator)
        self.edits: dict[str, QLineEdit] = {}
        self.previews: dict[str, QLabel] = {}
        self.errors: dict[str, QLabel] = {}
        self.add_buttons: dict[str, QToolButton] = {}
        self._loading = False

        root = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(QLabel("Preset"))
        self.preset_combo = QComboBox()
        self.preset_combo.addItems([*nf.PRESETS, CUSTOM])
        top.addWidget(self.preset_combo, 1)
        root.addLayout(top)

        self.folders_check = QCheckBox("One folder per movie")
        self.folders_check.setToolTip(
            "Unchecked: a loose movie is only renamed where it is, without a Title (Year) folder.")
        self.folders_check.setChecked(naming.movie_folders)
        for kind in nf.KINDS:
            root.addLayout(self._row(kind))
            if kind == "movie_folder":
                root.addWidget(self.folders_check)

        self.warning_label = QLabel()
        self.warning_label.setWordWrap(True)
        style.themed_label_color(self.warning_label, lambda t: t.orange)
        root.addWidget(self.warning_label)
        note = QLabel("Nothing is renamed here: use Apply in the main window afterwards.")
        note.setEnabled(False)
        root.addWidget(note)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_button = QPushButton("Cancel")
        self.ok_button = QPushButton("Use this format")
        self.ok_button.setDefault(True)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.ok_button)
        root.addLayout(buttons)
        self.cancel_button.clicked.connect(self.reject)
        self.ok_button.clicked.connect(self.accept)

        self.folders_check.toggled.connect(self._folders_toggled)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(DEBOUNCE_MS)
        self._timer.timeout.connect(self._emit_changed)

        self._set_templates(dataclasses.asdict(naming))
        self._folders_toggled(naming.movie_folders)
        self._sync_preset()
        self.preset_combo.currentTextChanged.connect(self._preset_chosen)

    # -- construction ------------------------------------------------------------------------
    def _row(self, kind: str) -> QVBoxLayout:
        box = QVBoxLayout()
        box.setSpacing(2)
        label = QLabel(nf.KIND_LABELS[kind])
        label.setStyleSheet("font-weight: 600;")
        box.addWidget(label)
        line = QHBoxLayout()
        edit = QLineEdit()
        edit.setClearButtonEnabled(True)
        edit.setPlaceholderText(nf.DEFAULTS[kind])
        edit.textChanged.connect(lambda _t, k=kind: self._edited(k))
        add = QToolButton()
        add.setText("+")
        add.setToolTip("Insert a token")
        add.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        add.setMenu(self._token_menu(kind))
        line.addWidget(edit, 1)
        line.addWidget(add)
        box.addLayout(line)
        preview = QLabel()
        preview.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        preview.setWordWrap(True)
        error = QLabel()
        style.themed_label_color(error, lambda t: t.red)
        error.setWordWrap(True)
        error.hide()
        box.addWidget(preview)
        box.addWidget(error)
        self.edits[kind], self.previews[kind] = edit, preview
        self.errors[kind], self.add_buttons[kind] = error, add
        return box

    def _token_menu(self, kind: str) -> QMenu:
        menu = QMenu(self)
        for group, tokens in nf.TOKENS.items():
            sub = menu.addMenu(group + " ▸")
            for token, description in tokens:
                action = sub.addAction(token)
                action.setToolTip(description)
                action.setStatusTip(description)
                action.triggered.connect(lambda _c=False, k=kind, t=token: self.insert_token(k, t))
        return menu

    # -- state -------------------------------------------------------------------------------
    def insert_token(self, kind: str, token: str) -> None:
        """Insert ``token`` (``{Movie Title}``...) at the cursor of the ``kind`` field."""
        edit = self.edits[kind]
        edit.insert(token)
        edit.setFocus()

    def templates(self) -> dict[str, str]:
        return {k: e.text() for k, e in self.edits.items()}

    def naming(self) -> NamingSettings:
        return NamingSettings(**self.templates(), movie_folders=self.folders_check.isChecked())

    def separator(self) -> str:
        return self._separator

    def result_values(self) -> tuple[NamingSettings, str]:
        return self.naming(), self._separator

    def is_valid(self) -> bool:
        return not any(nf.validate(t, k) for k, t in self.templates().items())

    def _set_templates(self, templates: dict[str, str]) -> None:
        self._loading = True
        try:
            for kind, edit in self.edits.items():
                edit.setText(templates[kind])
        finally:
            self._loading = False
        self._refresh()

    def _folders_toggled(self, checked: bool) -> None:
        self.edits["movie_folder"].setEnabled(checked)
        self.add_buttons["movie_folder"].setEnabled(checked)
        self._schedule()

    def _sync_preset(self) -> None:
        current = self.templates()
        name = CUSTOM
        for preset, data in nf.PRESETS.items():
            sep = data["word_separator"]
            if data["templates"] == current and (sep is None or sep == self._separator):
                name = preset
                break
        self.preset_combo.blockSignals(True)
        self.preset_combo.setCurrentText(name)
        self.preset_combo.blockSignals(False)

    def _preset_chosen(self, name: str) -> None:
        data = nf.PRESETS.get(name)
        if data is None:
            return
        if data["word_separator"] is not None:
            self._separator = data["word_separator"]
        self._set_templates(data["templates"])
        self._schedule()

    def _edited(self, _kind: str) -> None:
        if self._loading:
            return
        self._refresh()
        self._sync_preset()
        self._schedule()

    def _sample(self, kind: str) -> dict[str, Any]:
        found = self._sample_provider(kind) if self._sample_provider is not None else None
        return found or nf.sample_for(kind)

    def _refresh(self) -> None:
        clean = dataclasses.replace(self._clean, word_separator=self._separator)
        templates = self.templates()
        samples = {kind: self._sample(kind) for kind in nf.KINDS}
        shown = nf.preview(templates, samples, clean)
        for kind in nf.KINDS:
            errors = nf.validate(templates[kind], kind)
            self.errors[kind].setText("\n".join(errors))
            self.errors[kind].setVisible(bool(errors))
            self.previews[kind].setText("" if errors else shown[kind])
        valid = self.is_valid()
        self.ok_button.setEnabled(valid)
        self.warning_label.setText(
            "\n".join(nf.plex_warnings(templates)) if valid else "")

    def _schedule(self) -> None:
        if self.is_valid():
            self._timer.start()
        else:
            self._timer.stop()

    def flush(self) -> None:
        """Announce a pending change now."""
        if self._timer.isActive():
            self._timer.stop()
            self._emit_changed()

    def _emit_changed(self) -> None:
        if not self.is_valid():
            return
        state = (self.naming(), self._separator)
        if state == self.last_emitted:
            return
        self.last_emitted = state
        self.changed.emit(*state)

    def accept(self) -> None:
        if not self.is_valid():
            return
        self.flush()
        super().accept()

    def reject(self) -> None:
        self._timer.stop()
        super().reject()
