"""Pure geometry of the « Sizes » sunburst (no Qt): angles of the concentric rings.

Angles are in degrees, clockwise from 12 o'clock. Ring ``depth`` 1 is the children of the root,
2 their children, and so on up to ``rings``. Children thinner than ``min_angle_deg`` are folded, per
parent, into one « Smaller items » part (placed last, never opened).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from cleanname.core.library_index import SizeNode

OTHER_NAME = "Smaller items"
OTHER_INDEX = -1  # last element of the ``node_path`` of a « Smaller items » arc


@dataclass(frozen=True, slots=True)
class Arc:
    node_path: tuple[int, ...]  # child indexes from the root (OTHER_INDEX: the folded part)
    depth: int  # ring, 1-based
    start_deg: float
    span_deg: float
    size: int
    name: str
    is_dir: bool
    is_other: bool

    @property
    def end_deg(self) -> float:
        return self.start_deg + self.span_deg

    @property
    def mid_deg(self) -> float:
        return self.start_deg + self.span_deg / 2


def all_root(shortcuts: Sequence[SizeNode], name: str = "All") -> SizeNode:
    """Synthetic root « All »: the shortcut trees side by side, the biggest first."""
    ordered = sorted(shortcuts, key=lambda n: (-n.size, n.name.casefold(), n.name))
    return SizeNode(name, "", sum(n.size for n in ordered), True, list(ordered))


def resolve(root: SizeNode, path: Sequence[int]) -> SizeNode | None:
    """The node an arc's ``node_path`` points at (None for a folded « Smaller items » part)."""
    node = root
    for index in path:
        if index < 0 or index >= len(node.children):
            return None
        node = node.children[index]
    return node


def layout(root: SizeNode, *, rings: int = 4, min_angle_deg: float = 1.5) -> list[Arc]:
    """Arcs of the first ``rings`` rings below ``root`` (depth-first, so ordered by angle per ring)."""
    arcs: list[Arc] = []
    if rings < 1 or root.size <= 0 or not root.children:
        return arcs
    _fill(root, (), 1, 0.0, 360.0, rings, min_angle_deg, arcs)
    return arcs


def _fill(node: SizeNode, path: tuple[int, ...], depth: int, start: float, span: float,
          rings: int, min_angle: float, out: list[Arc]) -> None:
    total = node.size
    if total <= 0:
        return
    scale = span / total
    kept: list[tuple[int, SizeNode]] = []
    small: list[tuple[int, SizeNode]] = []
    for index, child in enumerate(node.children):
        if child.size <= 0:
            continue
        if child.size * scale < min_angle:
            small.append((index, child))
        else:
            kept.append((index, child))
    if len(small) == 1:  # a lone thin part is not worth a "Smaller items" label
        kept.append(small[0])
        small = []
    cursor = start
    for index, child in kept:
        child_span = child.size * scale
        out.append(Arc(path + (index,), depth, cursor, child_span, child.size, child.name,
                       child.is_dir, False))
        if depth < rings and child.children:
            _fill(child, path + (index,), depth + 1, cursor, child_span, rings, min_angle, out)
        cursor += child_span
    if small:
        size = sum(c.size for _i, c in small)
        out.append(Arc(path + (OTHER_INDEX,), depth, cursor, size * scale, size, OTHER_NAME,
                       False, True))


def hit_test(arcs: Sequence[Arc], angle_deg: float, ring: int) -> Arc | None:
    """The arc of ring ``ring`` covering ``angle_deg`` (None: gap, centre or outside)."""
    angle = angle_deg % 360.0
    for arc in arcs:
        if arc.depth == ring and arc.start_deg <= angle < arc.start_deg + arc.span_deg:
            return arc
    return None
