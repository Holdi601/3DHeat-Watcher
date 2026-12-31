"""
The window's start page: is it watching, what did it catch last, what needs the
user; everything else small below. It looks again every two seconds and draws
itself anew only when something changed.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from . import config, games, held
from .app.lang import num, tr
from .app.spec import load_settings, save_settings
from .cli import running
from .games_page import View


#: In the window's own settings: the user leaves converting off and does not want to hear of it here again.
OFF_IS_FINE = "convert_off_is_fine"


def last(data: Path) -> dict | None:
    """The newest recording that ended: `{game, started, seconds, positions, folder}`; statistics of a launcher are none."""
    f = data / "watcher.sqlite"
    if not f.is_file():
        return None
    try:
        con = sqlite3.connect(f"{f.as_uri()}?mode=ro", uri=True, timeout=1)
        try:
            row = con.execute("SELECT game, started, seconds, positions, folder FROM sessions WHERE adapter NOT IN "
                              f"({','.join('?' * len(games.NO_GAME))}) ORDER BY COALESCE(ended, started) DESC LIMIT 1", games.NO_GAME).fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return None
    return dict(zip(("game", "started", "seconds", "positions", "folder"), row)) if row else None


def when(t: float, now: float | None = None) -> str:
    """"today, 21:14"; "yesterday, 21:14"; "2026-12-28, 21:14"."""
    a, b = time.localtime(t), time.localtime(now if now is not None else time.time())
    at = time.strftime("%H:%M", a)
    if a[:3] == b[:3]:
        return tr("today, {time}", time=at)
    if time.localtime(time.mktime((*b[:2], b[2] - 1, 12, 0, 0, 0, 0, -1)))[:3] == a[:3]:
        return tr("yesterday, {time}", time=at)
    return tr("{day}, {time}", day=time.strftime("%Y-%m-%d", a), time=at)


def what(r: dict, now: float | None = None) -> str:
    """A recording in one line: when, how long, how much."""
    bits = [when(r["started"], now)]
    if (r["seconds"] or 0) >= 60:
        bits.append(tr("{n} min", n=num(round(r["seconds"] / 60))))
    if r["positions"]:
        bits.append(tr("{n} positions", n=num(r["positions"])))
    return "  ·  ".join(bits)


class Home(View):
    def __init__(self, app) -> None:
        self.state: tuple | None = None
        super().__init__(app)
        self.redraw()

    def stamp(self) -> tuple:
        own = self.app.proc is not None and self.app.run.get("kind") == "live"
        # The watcher this window runs is a process of its own: only another one counts as "elsewhere".
        return (*super().stamp(), self.app.paused(), own, not own and self.app.proc is None and bool(running(self.data)), str(last(self.data)))

    def redraw(self) -> None:
        for w in self.box.winfo_children():
            w.destroy()
        app = self.app
        *_, own, other, _ = self.stamp()
        self.now(own, other)
        self.title("CAUGHT LAST")
        self.caught()
        self.needs(own or other)
        jobs = [t for t in app.spec.tasks if t.id not in ("run", "stop") and (not t.id.startswith("ghpc") or self.has_ghpc())]
        self.title("MORE")
        app.more_jobs(self.box, jobs)

    def has_ghpc(self) -> bool:
        """The recorder for Gunner, HEAT, PC! is of use only with the game."""
        from . import ghpc

        if not hasattr(self, "_ghpc"):
            try:
                self._ghpc = ghpc.status()["install"] is not None
            except OSError:
                self._ghpc = False
        return self._ghpc

    def title(self, text: str) -> None:
        px = self.app.theme.px
        self.app.label(self.box, text, size=8, weight="bold", fg="faint").pack(anchor="w", pady=(px(14), px(6)))

    def job(self, id: str):
        return next(t for t in self.app.spec.tasks if t.id == id)

    def now(self, own: bool, other: bool) -> None:
        """The one thing first: whether it watches, with the button that changes it."""
        from .app.gui import dot

        app, px = self.app, self.app.theme.px
        card = app.card(self.box, pad=22)
        card.pack(fill="x")
        paused = app.paused() and not (own or other)
        if own or other:
            def pause() -> None:
                app.pause()
                if other:
                    app.start_task(self.job("stop"))

            app.button(card, "Pause", pause, "Quiet", "Card.", big=True).pack(side="right")
        else:
            def start() -> None:
                app.start_task(self.job("run"))

            app.button(card, "Watch again" if paused else "Start watching", start, "Primary", "Card.", big=True).pack(side="right")
            app.primary = start
        box = app.frame(card, "panel")
        box.pack(side="left", fill="x", expand=True)
        head = app.frame(box, "panel")
        head.pack(anchor="w")
        dot(app.theme, head, app.c("good" if own or other else "faint"), app.c("panel"), 14).pack(side="left", padx=(0, px(10)))
        app.label(head, "Watching your games" if own or other else "Paused" if paused else "Not watching", size=18, weight="bold", bg="panel",
                  family=app.theme.display).pack(side="left")
        text = "Play as usual. Every game it can see is recorded." if own else \
            "It runs in the background, started without this window. Play as usual." if other else \
            "Nothing is recorded. It stays paused, also the next time you open it." if paused else \
            "Start it, then play as usual. Every game it can see is recorded."
        lines = [(text, "dim")]
        if own and self.rules.answered():  # only then it begins by itself (standalone_spec._begin)
            lines.append(("It begins by itself when you open this window. Press Pause to stop it: it then stays off until you start it again.", "text"))
        for text, fg in lines:
            lab = app.label(box, text, size=10, fg=fg, bg="panel", wrap=480)
            lab.pack(anchor="w", pady=(px(4), 0))
            app.autowrap(lab, box, px(16))
        if own:
            app.link(box, "Show details", lambda: app.show("run"), bg="panel").pack(anchor="w", pady=(px(4), 0))
        app.flash_place = app.label(box, "", size=9.5, bg="panel", wrap=480)
        app.autowrap(app.flash_place, box, px(16))
        app._show_flash()

    def caught(self) -> None:
        from .app.gui import open_folder

        app, px = self.app, self.app.theme.px
        r = last(self.data)
        card = app.card(self.box, pad=14)
        card.pack(fill="x")
        if r is None:
            app.label(card, "Nothing yet. What you play while it watches shows up here.", size=10, fg="dim", bg="panel").pack(anchor="w")
            return
        folder = Path(r["folder"])
        if folder.is_dir():
            app.link(card, "Open its folder", lambda: open_folder(folder), bg="panel").pack(side="right", padx=(px(12), 0))
        app.label(card, r["game"], size=11, weight="bold", bg="panel").pack(side="left")
        app.label(card, what(r), size=9.5, fg="dim", bg="panel").pack(side="left", padx=(px(12), 0))

    def needs(self, watching: bool) -> None:
        """One line for each thing; that there is nothing is said only while it watches."""
        app, px = self.app, self.app.theme.px
        off = config.load().replays and self.rules.converting() is False and not load_settings(app.spec.id).get(OFF_IS_FINE)
        waiting = bool(held.report(self.rules, self.data)) and not load_settings(app.spec.id).get(OFF_IS_FINE)
        answered = self.rules.answered()
        if not (off or waiting or not answered or watching):
            return
        self.title("WHAT NEEDS YOU")
        if waiting:
            self.draw_waiting(self.box, "Secondary", self.leave_off)
        elif off:
            self.draw_off()
        if not answered:
            card = app.card(self.box, pad=14)
            card.pack(fill="x")

            def ask() -> None:
                app.library_later = False
                app.show("own:games")

            app.button(card, "Choose a folder", ask, "Secondary", "Card.").pack(side="right", padx=(px(12), 0))
            text = app.frame(card, "panel")
            text.pack(side="left", fill="x", expand=True)
            lab = app.label(text, tr("You have not chosen a folder for your library yet. Until then, matches go to {folder}", folder=held.where()),
                            size=9.5, fg="dim", bg="panel", wrap=480)
            lab.pack(anchor="w")
            app.autowrap(lab, text, px(4))
        elif not (waiting or off):
            card = app.card(self.box, pad=14)
            card.pack(fill="x")
            app.label(card, "Nothing. Just play.", size=10, fg="dim", bg="panel").pack(anchor="w")

    def draw_off(self) -> None:
        """Converting is off for every game: said once, with the switch, until the user says it is meant so."""
        app, px = self.app, self.app.theme.px
        card = app.card(self.box, pad=14)
        card.pack(fill="x", pady=(0, px(8)))
        app.button(card, "Switch on", lambda: self.set_convert(True, every=True), "Secondary", "Card.").pack(side="right", padx=(px(12), 0))
        app.link(card, "Leave it so", self.leave_off, bg="panel", fg="dim").pack(side="right", padx=(px(12), 0))
        lab = app.label(card, "New matches are not converted.", size=10, bg="panel", wrap=480)
        lab.pack(side="left", fill="x", expand=True)

    def leave_off(self) -> None:
        s = load_settings(self.app.spec.id)
        s[OFF_IS_FINE] = True
        save_settings(self.app.spec.id, s)
        self.redraw()


def draw(app) -> None:
    app.own_view = Home(app)
