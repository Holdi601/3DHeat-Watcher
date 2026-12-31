"""
3DHeat Watcher: records what games publish about a player's play, in the
background, into files on the player's own machine.

Every source it reads is one the game offers for the purpose - a telemetry
port, a game-state integration, a journal or log file, a replay the game saves,
the platform's own statistics files, the highlights the graphics driver keeps -
or, for single-player games only, the game's memory read and never written. See
`docs/watcher.md` for the rules, and `python -m heat3d_watch games` for what
each game gives.
"""

from __future__ import annotations

import sys
from pathlib import Path

__version__ = "1.6.2"
#: A checkout or a downloaded copy of the source says its version in the repository's VERSION file (the same number,
#: tests/test_core.py), which the updater compares with releases. The standalone program is the version it was built
#: as, whatever file lies beside it.
if not getattr(sys, "frozen", False):
    try:
        __version__ = (Path(__file__).resolve().parents[1] / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        pass
