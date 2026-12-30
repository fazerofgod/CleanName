"""Read-only details panel for the selected item (presentation only)."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFormLayout,
    QFrame,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from cleanname.core.models import MediaItem
from cleanname.core.problems import explain
from cleanname.ui import style
from cleanname.ui.table_model import confidence_label, status_label, type_label

_DASH = "—"


def _join(values: list) -> str:
    return ", ".join(str(v) for v in values) or _DASH


def release_fields(item: MediaItem) -> list[tuple[str, str]]:
    """Label/value pairs of the analysed release (``-`` for missing values)."""
    r = item.release
    if r is None:
        return [("Parser", _DASH), ("Confidence", f"{confidence_label(item.confidence)} "
                f"({round(item.confidence * 100)}%)")]
    audio = _join(r.audio_codecs) if r.audio_codecs else _DASH
    if r.audio_channels:
        audio = r.audio_channels if audio == _DASH else f"{audio} {r.audio_channels}"
    return [
        ("Title", r.title or _DASH),
        ("Year", str(r.year) if r.year else _DASH),
        ("Season", str(r.season) if r.season is not None else _DASH),
        ("Episodes", _join(r.episodes)),
        ("Episode title", r.episode_title or _DASH),
        ("Air date", r.air_date.isoformat() if r.air_date else _DASH),
        ("Edition", r.edition or _DASH),
        ("Resolution", r.resolution or _DASH),
        ("Source", r.source or _DASH),
        ("Video", r.video_codec or _DASH),
        ("HDR", _join(r.hdr)),
        ("Audio", audio),
        ("Languages", _join(r.languages)),
        ("Group", r.release_group or _DASH),
        ("Parser", r.parser or _DASH),
        ("Confidence", f"{confidence_label(item.confidence)} ({round(item.confidence * 100)}%)"),
    ]


def _selectable(text: str, *, wrap: bool = True) -> QLabel:
    label = QLabel(text)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    label.setWordWrap(wrap)
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return label


def _heading(text: str) -> QLabel:
    label = QLabel(text)
    font = label.font()
    font.setBold(True)
    label.setFont(font)
    return label


class DetailsPanel(QScrollArea):
    """Shows source path, analysed fields, extra info, linked files, warnings and traces."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setMinimumWidth(280)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._item_id: str | None = None
        self.show_item(None, [], 0)

    def current_item_id(self) -> str | None:
        return self._item_id

    def show_item(self, item: MediaItem | None, linked: list[MediaItem], selected_count: int = 1) -> None:
        """Rebuild the content for ``item`` (None: nothing; ``selected_count`` > 1: summary)."""
        body = QWidget()
        layout = QVBoxLayout(body)
        style.compact(layout, style.PANEL_MARGIN)
        self._item_id = item.id if item is not None and selected_count == 1 else None
        if item is None or selected_count != 1:
            text = "No selection" if selected_count == 0 or item is None else f"{selected_count} items selected"
            layout.addWidget(QLabel(text))
        else:
            self._fill(layout, item, linked)
        layout.addStretch(1)
        self.setWidget(body)

    def _fill(self, layout: QVBoxLayout, item: MediaItem, linked: list[MediaItem]) -> None:
        layout.addWidget(_heading("Source"))
        layout.addWidget(_selectable(str(item.source)))
        layout.addWidget(_heading("Target"))
        layout.addWidget(_selectable(str(item.target_path or item.source)))
        layout.addWidget(_heading("Analysis"))
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.addRow("Type", _selectable(type_label(item)))
        form.addRow("Status", _selectable(status_label(item.status)))
        for label, value in release_fields(item):
            form.addRow(label, _selectable(value))
        layout.addLayout(form)
        if item.extra is not None:
            layout.addWidget(_heading("Extra"))
            extra_form = QFormLayout()
            extra_form.setContentsMargins(0, 0, 0, 0)
            extra_form.addRow("Category", _selectable(item.extra.category.value))
            extra_form.addRow("Scope", _selectable(item.extra.scope.value))
            extra_form.addRow("Reason", _selectable(item.extra.reason))
            layout.addLayout(extra_form)
        if linked:
            layout.addWidget(_heading("Linked files"))
            for sidecar in linked:
                label = _selectable(f"{sidecar.source.name} → {sidecar.final_name}")
                label.setToolTip(str(sidecar.source))
                layout.addWidget(label)
        problems = [f"Error: {p.cause}\n→ {p.solution}" for p in explain(item)]
        problems += [f"Warning: {w}" for w in item.warnings]
        if problems:
            layout.addWidget(_heading("Warnings and errors"))
            for line in problems:
                layout.addWidget(_selectable(line))
        if item.traces:
            layout.addWidget(_heading("Applied rules"))
            for trace in item.traces:
                detail = f" ({trace.detail})" if trace.detail else ""
                layout.addWidget(_selectable(f"{trace.rule}: {trace.before} → {trace.after}{detail}"))
