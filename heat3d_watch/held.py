"""
Replays that arrive while converting is switched off. A switch that says off is
off, but it must not end silently: the watcher notes how many new replays of a
game wait (`<data>/state/held.json`), the window's page "Games and replays" says
so with a button, and switching converting on takes in what waited as well.
"""

from __future__ import annotations

import json
import logging
import time

from . import games
from .app import library
from .config import load as settings

log = logging.getLogger("heat3d_watch")

#: Seconds between two looks into the folders.
EVERY = 15.0


def _file(data):
    return data / "state" / "held.json"


def _read(data) -> dict:
    v = games._json(_file(data))
    return {g: e for g, e in v.items() if isinstance(e, dict)}


class Held:
    """The watcher's side: looks into the folders of the games whose replays nobody converts."""

    def __init__(self, adapters) -> None:
        self.adapters = [a for a in adapters if a.id in games.QUEUED]
        self.last = 0.0
        self.said: set[str] = set()

    def step(self, ctx, rules, queued: set[str], active=(), now: bool = False) -> None:
        """`active`: the ids of the adapters that run at this moment; they keep their own notes."""
        if not now and self.last and time.monotonic() - self.last < EVERY:
            return
        self.last = time.monotonic()
        old, new = _read(ctx.data), {}
        for a in self.adapters:
            g = games.game_of(a)
            rule, was = rules.rule(g), old.get(g) or {}
            if not rule["watch"] or (rule["convert"] and rules.answered() and g in queued):
                # Not watched, or the app's queue has them: what comes meanwhile is not the watcher's to count.
                new[g] = {"elsewhere": True}
                continue
            if rule["convert"]:
                continue
            start = time.time() if was.get("elsewhere") else was.get("from", 0)
            found = was if a.id in active else self._look(a, ctx, start, was)
            new[g] = {**({"from": start} if start else {}), "count": found.get("count", 0), "oldest": found.get("oldest", 0),
                      "ready": g in queued or a.missing() is None}
            if new[g]["count"] and new[g]["ready"] and g not in self.said:
                self.said.add(g)
                log.info("%s: a new replay is not converted, because converting is switched off. Switch it on under Games and replays "
                         "in the window, or with `convert %s --on`", a.id, g)
        if new != old:
            games._write(_file(ctx.data), new)

    @staticmethod
    def _look(a, ctx, start: float, was: dict) -> dict:
        times = a.unseen(ctx)
        if times is None:  # its notes cannot be read at this moment
            return was
        times = [t for t in times if t >= start]
        return {"count": len(times), "oldest": min(times, default=0)}


def report(rules=None, data=None) -> dict[str, dict]:
    """Game -> `{count, oldest}` of the new replays that wait because converting is off, where a converter was found."""
    rules = rules or games.Rules()
    out = {}
    for g, e in _read(data or settings().data_dir).items():
        r = rules.rule(g)
        if e.get("count") and e.get("ready") and r["watch"] and not r["convert"]:
            out[g] = {"count": int(e["count"]), "oldest": float(e.get("oldest") or 0)}
    return out


def switch(on: bool, game: str | None = None, every: bool = False) -> None:
    """
    Converting on or off: for one game, for the default, or for `every` game whatever its own switch says.
    On, the replays that waited count as new, so they are converted too.
    """
    rules, mine = games.Rules(), []
    if on:
        for g, h in report(rules).items():
            if g == game or game is None and (every or rules.game(g).get("convert") is None):
                library.change({"replays": {"games": {g: {"convert": True}}}}, now=int(h["oldest"] * 1000))
                mine.append(g)
    if game is not None:
        library.change({"replays": {"games": {game: {"convert": on}}}})
        return
    library.change({"replays": {"default": {"convert": on}}})
    # What was only set for its waiting replays follows the default again; the date it counts from stays.
    own = (library.read().get("replays") or {}).get("games") or {}
    back = {g for g, r in own.items() if isinstance(r, dict) and r.get("convert") is not None} if every else set(mine)
    if back:
        library.change({"replays": {"games": {g: {"convert": None} for g in sorted(back)}}})


def where(game: str | None = None) -> str:
    """The folder the matches go to now: the library's when the app converts them, else the watcher's own."""
    if games.Rules().answered() and (d := library.matches_dir(game) if game else library.read().get("outputDir")):
        if (game in games.queue_reads()) if game else games.queue_reads():
            return str(d)
    return str(settings().data_dir / "sessions")
