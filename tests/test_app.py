import os
import subprocess
from pathlib import Path

import pytest

from cleanname import __version__
from cleanname.app import main

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = [ROOT / "run.sh", ROOT / "_Run_CleanName.command"]


def test_self_test(capsys):
    assert main(["--self-test"]) == 0
    out = capsys.readouterr().out
    assert out.count("[OK]") == 6
    assert "ÉCHEC" not in out


def test_version(capsys):
    assert main(["--version"]) == 0
    assert f"cleanname {__version__}" in capsys.readouterr().out


def test_no_ui_fallback(capsys):
    try:
        import cleanname.ui.main_window  # noqa: F401
    except ModuleNotFoundError:
        pass
    else:
        pytest.skip("interface graphique disponible")
    assert main([]) == 0
    assert "en cours de développement" in capsys.readouterr().out


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_script_syntax(script):
    subprocess.run(["bash", "-n", str(script)], check=True)


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_script_executable(script):
    assert os.access(script, os.X_OK)
