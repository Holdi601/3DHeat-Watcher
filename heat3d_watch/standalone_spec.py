"""
The standalone app's description of this tool (app/spec.py): the background
recorder. It reads only what games publish for the purpose (telemetry ports,
game-state integrations, journals and logs, saved replays, platform
statistics) and, for single-player games only and when switched on, their
memory read and never written; it extracts no maps. The window starts and
stops watching, opens the sessions folder, and says which games it can see.
`python -m heat3d_watch.standalone_spec` runs the app from a checkout; the
release executables run the same.
"""

from __future__ import annotations

import sys
from pathlib import Path

from . import __version__
from .app.lang import tr
from .app.spec import Check, Page, Spec, Task
from .german import TEXTS

TOOL = "heat3d-watch"


def _checks(found: dict, levels: Path) -> list[Check]:
    from .config import load

    from . import ghpc

    s = load()
    g = ghpc.check_line()
    return [
        Check("data", "Sessions folder", True, str(s.data_dir)),
        Check("replays", *_converting(s)),
        Check(g["id"], g["label"], g["ok"], g["detail"]),
    ]


def _converting(s) -> tuple[str, bool, str]:
    from . import games

    if not s.replays:
        return "New replays are not converted", True, tr("off (config --set replays=true)")
    rules = games.Rules()
    on = [rules.rule(g)["convert"] for g in sorted({games.GAME_OF[a] for a in games.QUEUED})]
    if all(on):
        return "New replays are converted", True, tr("on")
    return "Some new replays are converted" if any(on) else "New replays are not converted", True, tr("see Games and replays")


def _games_page(app) -> None:
    from . import games_page

    games_page.draw(app)


def _home(app) -> None:
    from . import home_page

    home_page.draw(app)


def _unanswered() -> bool:
    from . import games_page

    return games_page.first()


def _begin() -> str:
    """Opening the window is enough once the user has said what to watch; not beside a watcher that runs already."""
    from . import games
    from .adapters import load as adapters
    from .cli import running
    from .config import load

    rules = games.Rules()
    if not rules.answered() or not any(games.game_of(a) and rules.watched(a) for a in adapters().values()):
        return ""
    return "" if running(load().data_dir) else "run"


def _apply_source(release) -> str:
    """A checkout or source copy updates the way it always did (heat3d_update in the repository root)."""
    root = str(Path(__file__).resolve().parents[1])
    if root not in sys.path:
        sys.path.append(root)
    import heat3d_update

    return heat3d_update.apply(release)


SPEC = Spec(
    id="heat3d-watcher",
    name="3DHeat Watcher",
    repo="Holdi601/3DHeat-Watcher",
    version=__version__,
    tools={TOOL: "heat3d_watch.cli:main"},
    default_tool=TOOL,
    description="records what games publish about your play, in the background, on your own machine",
    module="heat3d_watch.standalone_spec",
    games=[],
    checks=_checks,
    tasks=[
        Task("run", "Watch my games", [], lambda v, levels: [TOOL, "run"],
             help="records every game it can see while it runs; play as usual, then press Pause",
             kind="live", action="Start watching", output=""),
        Task("status", "Which games are running now", [], lambda v, levels: [TOOL, "status"], kind="quick",
             action="Show", output=""),
        Task("games", "What each game can give", [], lambda v, levels: [TOOL, "games"], kind="quick",
             action="Show", output=""),
        Task("open", "Open the folder with all recordings", [], lambda v, levels: [TOOL, "open"], kind="open", action="Open",
             output=""),
        Task("stop", "A watcher started elsewhere", [], lambda v, levels: [TOOL, "stop"], kind="quick",
             action="Stop it", help="asks a watcher running in the background to close its sessions and end",
             output=""),
        Task("ghpc-install", "Install or update the GHPC recorder", [],
             lambda v, levels: [TOOL, "ghpc", "install", "--yes"], kind="quick", action="Install",
             help="puts the recorder mod into Gunner, HEAT, PC! (MelonLoader must be installed first); close the game before",
             output=""),
        Task("ghpc-status", "GHPC recorder: what is installed", [], lambda v, levels: [TOOL, "ghpc", "status"],
             kind="quick", action="Show", output=""),
    ],
    # Which games are watched, and what becomes of their new replays; first the question where the library should be.
    pages=[Page("games", "Games and replays", _games_page, first=_unanswered)],
    min_free_gb=1.0,
    notice="Not affiliated with or endorsed by any game's makers or publishers.",
    # Records in the background: an icon by the clock says so and opens, pauses or quits it.
    tray=True,
    begin=_begin,
    # First whether it watches, what it caught last and what needs the user; the other jobs small below.
    home=_home,
    texts={"de": TEXTS},
)

if __name__ == "__main__":
    from .app.entry import main

    raise SystemExit(main(SPEC, apply_source=_apply_source))
