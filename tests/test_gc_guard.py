"""Cyclic garbage is never collected on a worker thread (it walks GUI objects: segfault, lost signals)."""

from __future__ import annotations

import gc
import threading

from cleanname.ui.gc_guard import install_gui_thread_gc


def test_cycles_are_only_collected_on_the_gui_thread(qtbot) -> None:
    install_gui_thread_gc()
    on_gui: list[bool] = []

    def record(_phase: str, _info: dict) -> None:
        on_gui.append(threading.current_thread() is threading.main_thread())

    def make_cycles() -> None:
        for _ in range(50_000):
            cycle: list = []
            cycle.append(cycle)

    gc.callbacks.append(record)
    try:
        worker = threading.Thread(target=make_cycles)
        worker.start()
        worker.join()
        assert False not in on_gui
        qtbot.waitUntil(lambda: bool(on_gui), timeout=5000)
        assert all(on_gui)
    finally:
        gc.callbacks.remove(record)
