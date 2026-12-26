"""A window that is never shut down must not abort the process at interpreter exit (QThread destroyed while running)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

SCRIPT = """
import sys
from pathlib import Path
from PySide6.QtWidgets import QApplication
app = QApplication([])
from cleanname.core.config import Settings
from cleanname.ui.main_window import MainWindow
window = MainWindow(Settings(), state_path=Path(sys.argv[1]))
window.show()
app.processEvents()
"""


def test_window_left_alive_exits_cleanly(tmp_path: Path) -> None:
    src = Path(__file__).resolve().parents[1] / "src"
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "CLEANNAME_HOME": str(tmp_path / "home"),
           "PYTHONPATH": os.pathsep.join(filter(None, [str(src), os.environ.get("PYTHONPATH")]))}
    env.pop("PYTEST_CURRENT_TEST", None)
    run = subprocess.run([sys.executable, "-c", SCRIPT, str(tmp_path / "state.json")], env=env,
                         capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr[-2000:]
    assert "Destroyed while thread" not in run.stderr
