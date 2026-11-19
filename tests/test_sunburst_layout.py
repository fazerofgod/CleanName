"""Sizes sunburst geometry (pure, no Qt)."""

from __future__ import annotations

import time

import pytest

from cleanname.core.library_index import SizeNode
from cleanname.core.sunburst_layout import OTHER_NAME, all_root, hit_test, layout, resolve


def f(name: str, size: int) -> SizeNode:
    return SizeNode(name, name, size, False)


def d(name: str, *children: SizeNode) -> SizeNode:
    return SizeNode(name, name, sum(c.size for c in children), True, list(children))


def ring(arcs, depth):
    return [a for a in arcs if a.depth == depth]


def test_angles_are_proportional_and_fill_the_ring() -> None:
    root = d("r", f("a", 50), f("b", 30), f("c", 20))
    arcs = layout(root)
    assert [round(a.span_deg, 6) for a in arcs] == [180.0, 108.0, 72.0]
    assert sum(a.span_deg for a in ring(arcs, 1)) == pytest.approx(360.0)
    assert [a.start_deg for a in arcs] == pytest.approx([0.0, 180.0, 288.0])
    assert all(a.depth == 1 and not a.is_other for a in arcs)


def test_children_span_their_parent_exactly() -> None:
    root = d("r", d("x", f("x1", 10), f("x2", 30)), f("y", 60))
    arcs = layout(root)
    x = next(a for a in arcs if a.name == "x")
    kids = [a for a in arcs if a.depth == 2]
    assert x.span_deg == pytest.approx(144.0)
    assert sum(a.span_deg for a in kids) == pytest.approx(x.span_deg)
    assert kids[0].start_deg == pytest.approx(x.start_deg)
    assert kids[0].node_path == (0, 0) and kids[1].node_path == (0, 1)
    assert sum(a.span_deg for a in ring(arcs, 2)) == pytest.approx(144.0)


def test_small_parts_fold_into_one_smaller_items_per_parent() -> None:
    small = [f(f"s{i}", 1) for i in range(10)]
    root = d("r", f("big", 990), *small)  # each small part: 0.36 deg < 1.5
    arcs = layout(root)
    assert [a.name for a in arcs] == ["big", OTHER_NAME]
    other = arcs[-1]
    assert other.is_other and not other.is_dir and other.size == 10
    assert other.node_path == (-1,) and resolve(root, other.node_path) is None
    assert sum(a.span_deg for a in arcs) == pytest.approx(360.0)
    # folding is per parent: the sub-folder folds its own small files
    sub = d("sub", f("k", 900), *[f(f"t{i}", 1) for i in range(10)])
    arcs = layout(d("r", sub, f("z", 910)))
    others = [a for a in arcs if a.is_other]
    assert len(others) == 1 and others[0].depth == 2 and others[0].node_path == (0, -1)
    assert others[0].start_deg == pytest.approx(next(a for a in arcs if a.name == "k").end_deg)


def test_a_lone_thin_part_is_kept_as_is() -> None:
    arcs = layout(d("r", f("big", 100000), f("tiny", 1)))
    assert [a.name for a in arcs] == ["big", "tiny"] and not any(a.is_other for a in arcs)


def test_depth_is_bounded() -> None:
    deep = f("leaf", 5)
    for n in range(8):
        deep = d(f"d{n}", deep)
    root = d("r", deep)
    assert max(a.depth for a in layout(root)) == 4
    assert max(a.depth for a in layout(root, rings=2)) == 2
    assert layout(root, rings=0) == []


def test_hit_test_by_angle_and_ring() -> None:
    root = d("r", d("x", f("x1", 25), f("x2", 25)), f("y", 50))
    arcs = layout(root)
    assert hit_test(arcs, 10, 1).name == "x" and hit_test(arcs, 200, 1).name == "y"
    assert hit_test(arcs, 10, 2).name == "x1" and hit_test(arcs, 100, 2).name == "x2"
    assert hit_test(arcs, 200, 2) is None  # a file has no ring 2
    assert hit_test(arcs, 10, 0) is None and hit_test(arcs, 10, 5) is None
    assert hit_test(arcs, 370, 1).name == "x"  # angles wrap
    assert hit_test(arcs, 180.0, 1).name == "y" and hit_test(arcs, 179.999, 1).name == "x"
    assert hit_test(arcs, -1, 1).name == "y"


def test_empty_cases() -> None:
    assert layout(d("r")) == []
    assert layout(SizeNode("z", "z", 0, True, [f("a", 0), f("b", 0)])) == []
    assert layout(f("file", 10)) == []
    zero = d("r", f("a", 0), f("b", 40))
    assert [a.name for a in layout(zero)] == ["b"]
    assert hit_test([], 10, 1) is None


def test_single_child_takes_the_full_circle() -> None:
    arcs = layout(d("r", d("only", f("x", 7))))
    assert [(a.name, a.depth) for a in arcs] == [("only", 1), ("x", 2)]
    assert all(a.span_deg == pytest.approx(360.0) and a.start_deg == 0.0 for a in arcs)
    assert hit_test(arcs, 359.99, 1).name == "only"


def test_all_root_orders_shortcuts_by_size() -> None:
    root = all_root([d("small", f("a", 1)), d("big", f("b", 9))])
    assert root.name == "All" and root.size == 10
    assert [c.name for c in root.children] == ["big", "small"]
    assert resolve(root, (0, 0)).name == "b" and resolve(root, (5,)) is None


def test_layout_of_50000_nodes_is_fast() -> None:
    shows = []
    for a in range(20):
        seasons = []
        for b in range(25):
            seasons.append(d(f"S{b}", *[f(f"e{c}", 1 + (a * b * c) % 97) for c in range(100)]))
        shows.append(d(f"Show {a}", *seasons))
    root = all_root([d("lib", *shows)])
    start = time.perf_counter()
    arcs = layout(root)
    elapsed = time.perf_counter() - start
    assert elapsed < 1.0, elapsed
    assert max(a.depth for a in arcs) <= 4 and len(arcs) < 5000  # thin seasons fold into "Smaller items"
    assert sum(a.span_deg for a in ring(arcs, 1)) == pytest.approx(360.0)
