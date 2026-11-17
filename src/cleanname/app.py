"""Point d'entrée de CleanName.

Contrat pour l'interface graphique (étape 4) : le module
``cleanname.ui.main_window`` doit exposer ``run_gui(argv: list[str]) -> int``
qui crée l'application Qt, affiche la fenêtre et renvoie le code de sortie.
"""

from __future__ import annotations

import argparse
import importlib
import sys

from cleanname import __version__
from cleanname.logging_setup import setup_logging

_SELF_TEST_CASES: list[tuple[str, bool, str]] = [
    ("The.Matrix.1999.1080p.BluRay.x264-GROUP.mkv", False, "The Matrix (1999).mkv"),
    (
        "Dune.Part.Two.2024.2160p.UHD.BluRay.REMUX.HEVC.TrueHD.7.1-GROUP.mkv",
        False,
        "Dune Part Two (2024).mkv",
    ),
    ("Breaking.Bad.S02E03.720p.BluRay.x264-GROUP.mkv", False, "Breaking Bad - S02E03.mkv"),
    (
        "House.of.the.Dragon.S01E01.1080p.WEB-DL.DDP5.1.H.264-GROUP.mkv",
        False,
        "House of the Dragon - S01E01.mkv",
    ),
    (
        "Some.Show.2024.S01.COMPLETE.1080p.WEB-DL-GROUP",
        True,
        "Some Show (2024) - Season 01",
    ),
    ("Film.Title.2023.1080p.BluRay.x265-GROUP.fr.srt", False, "Film Title (2023).fr.srt"),
]


def run_self_test() -> int:
    """Exécute le nettoyage sur les exemples de la spec ; 0 si tout correspond."""
    from cleanname.core.cleaner import clean_name

    failures = 0
    for source, is_dir, expected in _SELF_TEST_CASES:
        result = clean_name(source, is_dir=is_dir).new_name
        ok = result == expected
        failures += 0 if ok else 1
        print(f"{source} → {result} [{'OK' if ok else 'ÉCHEC'}]")
    return 0 if failures == 0 else 1


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(prog="cleanname", description="CleanName")
    parser.add_argument("--version", action="store_true", help="affiche la version")
    parser.add_argument(
        "--self-test", action="store_true", help="vérifie le moteur sur les exemples"
    )
    args, _ = parser.parse_known_args(argv)

    if args.version:
        print(f"cleanname {__version__}")
        return 0
    if args.self_test:
        return run_self_test()

    setup_logging()
    try:
        module = importlib.import_module("cleanname.ui.main_window")
    except ModuleNotFoundError as exc:
        if exc.name not in ("cleanname.ui", "cleanname.ui.main_window"):
            raise
        print(
            "L'interface graphique de CleanName est en cours de développement "
            "(étape 4). Démonstration du moteur de nettoyage :"
        )
        return run_self_test()
    return int(module.run_gui(argv))
