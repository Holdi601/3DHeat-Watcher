"""
Which games are watched, and what becomes of their new replays: the user's rules,
kept in the one settings file the 3DHeat app shows too (`app/library.py`).

One rule per game over a default: watch it or not, convert its new replays by
itself or not, and what becomes of the original afterwards. The watcher obeys
them at every look, so a switch in either window counts within seconds.

New replays are taken in by the app's own queue. With the app open it does that
by itself; with the app closed the watcher starts it without a window
(`3dheat-app --library-intake`, the companion), and what it converts still counts
in the watcher's statistics. Without the app, or before the user has said where the
library should be, the replay adapters convert into the sessions folder, and
originals are never moved or deleted. Off means off in every case; what arrives
then is counted and offered (`held.py`).
"""

from __future__ import annotations

import io
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

from . import copies
from .app import library, update

log = logging.getLogger("heat3d_watch")

#: Adapter id -> the game's id in the library, where they differ.
GAME_OF = {
    "cs2-gsi": "cs2", "cs2-demos": "cs2",
    "dota2-gsi": "dota2", "dota-replays": "dota2",
    "warthunder-replays": "warthunder", "warthunder-webmap": "warthunder",
    "wot-replays": "wot", "wows-replays": "wows", "squad-demos": "squad", "deadlock-demos": "deadlock",
    "lol-live": "lol", "lol-replays": "lol", "valorant-replays": "valorant",
    "il2-tacview": "il2", "tacview-realtime": "dcs",
    "forza-horizon-4": "forza", "forza-horizon-5": "forza", "forza-horizon-6": "forza", "forza-motorsport": "forza",
    "assetto-corsa": "assettocorsa", "assetto-corsa-rally": "acrally",
    "rocketleague-stats": "rocketleague",
}
#: Adapters of no game: Steam's statistics, highlights.
NO_GAME = ("steam-stats", "steam-timeline", "nvidia-highlights")
#: Replay adapters whose files the app's queue converts instead when the game's rule says so. The others only
#: read what a replay says about the player, and go on doing that.
QUEUED = ("cs2-demos", "dota-replays", "deadlock-demos", "warthunder-replays", "wot-replays", "wows-replays", "squad-demos")
#: Names where several adapters share a game.
NAMES = {"forza": "Forza Horizon and Forza Motorsport", "il2": "IL-2 Sturmovik: Great Battles", "dcs": "DCS World"}
#: The first 3DHeat app that converts new replays without its window.
QUEUE_FROM = "0.3.0"
#: Seconds between two tries to start the companion.
RETRY = 60.0


def game_of(adapter) -> str | None:
    """The game an adapter belongs to, or None (it watches a launcher, not a game)."""
    return None if adapter.id in NO_GAME else GAME_OF.get(adapter.id, adapter.id)


def folder() -> Path:
    return library.data_dir() / "library"


def _json(p: Path) -> dict:
    try:
        v = json.loads(p.read_text(encoding="utf-8-sig"))
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(p: Path, v: dict) -> None:
    text = json.dumps(v, ensure_ascii=False)
    try:
        if p.read_text(encoding="utf-8") == text:
            return
    except (OSError, ValueError):
        pass
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    try:
        os.replace(tmp, p)
    except OSError:  # somebody reads it at this moment; the next look writes it
        tmp.unlink(missing_ok=True)


def file_version(exe: Path) -> str:
    """The version a Windows program carries in itself, or "" when it cannot be told."""
    if sys.platform != "win32":
        return ""
    import ctypes

    v = ctypes.WinDLL("version")
    size = v.GetFileVersionInfoSizeW(str(exe), None)
    buf = ctypes.create_string_buffer(size or 1)
    if not size or not v.GetFileVersionInfoW(str(exe), 0, size, buf):
        return ""
    at, n = ctypes.c_void_p(), ctypes.c_uint()
    if not v.VerQueryValueW(buf, "\\", ctypes.byref(at), ctypes.byref(n)) or n.value < 16:
        return ""
    words = ctypes.cast(at, ctypes.POINTER(ctypes.c_uint32))
    return f"{words[2] >> 16}.{words[2] & 0xFFFF}.{words[3] >> 16}"


def app() -> Path | None:
    """
    The 3DHeat app of this machine, which says where it is when it starts (`app.json`). One from before
    `QUEUE_FROM` does not know `--library-intake` and would open its window instead: as if it were not there.
    An older app may have been put back since `app.json` was written, so the program itself is asked too.
    """
    told = _json(folder() / "app.json")
    exe = Path(str(told.get("exe") or ""))
    if not told.get("exe") or not exe.is_file():
        return None
    for v in (str(told.get("version") or "0"), file_version(exe)):
        if v and update.is_newer(QUEUE_FROM, v):
            return None
    return exe


def app_is_open() -> bool:
    """An open app holds `run/app.lock`; it takes new replays in by itself."""
    try:
        f = open(folder() / "run" / "app.lock", "r+b")
    except OSError:
        return False
    with f:
        try:
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(f, fcntl.LOCK_UN)
            return False
        except OSError:
            return True


def queue_reads() -> set[str]:
    """The games whose replays the app can convert now: it knows them and their converter is there."""
    if app() is None:
        return set()
    return {g["id"] for g in _json(folder() / "games.json").get("games") or []
            if g.get("files") and (g.get("converter") or {}).get("installed")}


class Rules:
    """The settings as they are now, read again only when the file changed."""

    def __init__(self) -> None:
        self._stamp: tuple | None = None
        self._all: dict = {}

    def all(self) -> dict:
        try:
            st = library.file().stat()
            stamp = (str(library.file()), st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = (str(library.file()), 0, 0)
        if stamp != self._stamp:
            self._all, self._stamp = library.read(), stamp
        return self._all

    def answered(self) -> bool:
        """The user said where the library should be, and what becomes of new replays."""
        return bool(self.all().get("setupDone"))

    def rule(self, game: str) -> dict:
        return library.rule(self.all().get("replays") or {}, game)

    def game(self, game: str) -> dict:
        """What the settings say of the game itself, as they are."""
        return ((self.all().get("replays") or {}).get("games") or {}).get(game) or {}

    def watched(self, adapter) -> bool:
        """Whether an adapter may run at all by its game's switch."""
        g = game_of(adapter)
        return g is None or self.rule(g)["watch"]

    def converts_itself(self, adapter, queued: set[str]) -> bool:
        """Whether a replay adapter converts its game's files into the sessions folder."""
        if adapter.id not in QUEUED:
            return True
        g = game_of(adapter)
        # The app's queue runs only once the library question is answered.
        return self.rule(g)["convert"] and (g not in queued or not self.answered())

    def converting(self) -> bool | None:
        """Whether new replays become matches: of every game, of none (False), or of some (None)."""
        on = [self.rule(g)["convert"] for g in sorted({GAME_OF[a] for a in QUEUED})]
        return True if all(on) else None if any(on) else False

    def queue_wanted(self, queued: set[str]) -> bool:
        return self.answered() and any(r["watch"] and r["convert"] for r in map(self.rule, queued))


# ---------------------------------------------------------------------- the games of this machine


def listed(adapters, processes: dict | None = None) -> list[dict]:
    """
    Every game the watcher knows, one row each, for the app and the watcher's window:
    `{id, name, found}`. Found: running now, seen running before, or installed through Steam.
    `copies`, of a game that deletes its own replays: how many there are and how many are kept (`copies.report`).
    """
    from .adapters.replays import steam_libraries

    before = {g["id"] for g in _json(folder() / "watcher-games.json").get("games") or [] if g.get("found") and "id" in g}
    try:
        steam = {d.name.lower() for c in steam_libraries() for d in c.iterdir() if d.is_dir()}
    except OSError:
        steam = set()
    rows: dict[str, dict] = {}
    told: dict[str, dict] = {}
    for a in adapters:
        g = game_of(a)
        if g is None:
            continue
        if g not in rows and (c := copies.report(g)) is not None:
            told[g] = c
        row = rows.setdefault(g, {"id": g, "name": NAMES.get(g, a.game), "found": g in before})
        running = processes is not None and any(e.lower() in processes for e in a.exes if e.lower() not in ("java.exe", "javaw.exe"))
        row["found"] = row["found"] or running or a.game.lower() in steam
    for g, c in told.items():
        rows[g]["copies"] = c
    return sorted(rows.values(), key=lambda r: (not r["found"], r["name"].lower()))


def tell(adapters, processes: dict | None = None) -> None:
    """The watcher's games, where the app reads them (`<data>/library/watcher-games.json`)."""
    try:
        _write(folder() / "watcher-games.json", {"games": listed(adapters, processes)})
    except OSError as e:
        log.warning("the list of games could not be written: %s", e)


def rows(adapters) -> list[dict]:
    """The rows of the window: the app's list (it counts what waits), with the games only the watcher knows."""
    out = {g["id"]: dict(g) for g in _json(folder() / "games.json").get("games") or [] if g.get("id")}
    own = {game_of(a) for a in adapters if a.id in QUEUED}
    ready = queue_reads() | {game_of(a) for a in adapters if a.id in QUEUED and a.missing() is None}
    for g in listed(adapters):
        r = out.setdefault(g["id"], {**g, "files": g["id"] in own, "folders": []})
        r["found"] = bool(r.get("found")) or g["found"]
        if g.get("copies"):
            r["copies"] = g["copies"]
    for g, r in out.items():
        r["ready"] = g in ready  # a converter for its replays was found, by the app or by the watcher
    return sorted(out.values(), key=lambda r: (not r.get("found"), str(r.get("name", "")).lower()))


# ---------------------------------------------------------------------- the companion


class Companion:
    """The app's queue without its window, running while the app is closed and there is something to convert."""

    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self.tried = 0.0

    def command(self) -> list[str] | None:
        exe = app()
        if exe is None:
            return None
        if sys.platform == "win32" and exe.suffix.lower() == ".exe":
            # Windows does not replace a program that runs: a copy runs, so the app's own update is never in its way.
            copy = folder() / "run" / "3dheat-library.exe"
            a = exe.stat()
            try:
                b = copy.stat()
                same = (b.st_size, int(b.st_mtime)) == (a.st_size, int(a.st_mtime))
            except OSError:
                same = False
            if not same:
                copy.parent.mkdir(parents=True, exist_ok=True)
                tmp = copy.with_suffix(".tmp")
                shutil.copy2(exe, tmp)
                os.replace(tmp, copy)
            exe = copy
        return [str(exe), "--library-intake"]

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def step(self, wanted: bool) -> None:
        """Start it when it is wanted, ask it to end when not; it finishes the match it is at."""
        if not wanted:
            self.stop()
            return
        if self.running() or time.monotonic() - self.tried < RETRY and self.tried:
            return
        self.tried = time.monotonic()
        self.proc = None
        try:
            cmd = self.command()
            if cmd is None:
                return
            flags = 0
            if sys.platform == "win32":
                flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
            else:
                cmd = ["nice", "-n", "10", *cmd] if shutil.which("nice") else cmd
            # Its input is the leash: when the watcher ends, however it ends, the input closes and so does it.
            self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                         creationflags=flags, cwd=str(folder()))
            log.info("library: new replays are converted in the background")
        except OSError as e:
            log.warning("library: the 3DHeat app could not be started for new replays: %s", e)

    def stop(self) -> None:
        if self.proc is None:
            return
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        if self.proc.poll() is not None:
            self.proc = None
            return
        # Still at a match: it ends by itself after it. Not waited for.
        self.proc, self.tried = None, 0.0


# ---------------------------------------------------------------------- statistics


def _parts(match: Path) -> tuple[dict, bytes | None]:
    """A converted match's document and its main table."""
    if match.suffix.lower() != ".3dheat":
        docs = sorted(match.parent.glob(match.name.split(".")[0] + "*.match.json"))
        return (_json(docs[0]) if docs else {}), match.read_bytes()
    with zipfile.ZipFile(match) as z:
        members = json.loads(z.read("manifest.json")).get("members") or []
        by = {m.get("role"): m.get("name") for m in reversed(members)}
        doc = json.loads(z.read(by["match"])) if by.get("match") else {}
        return doc, z.read(by["table"]) if by.get("table") else None


class Tail:
    """
    The app's log of converted replays (`originals.jsonl`), read on from where it was
    left, each match counted once in the watcher's statistics.
    """

    def __init__(self, adapters: dict) -> None:
        self.by_game = {game_of(a): a for a in adapters.values() if a.id in QUEUED}

    def _state(self, ctx) -> Path:
        return ctx.data / "state" / "library-log.json"

    def step(self, ctx, rules: Rules) -> int:
        f = folder() / "originals.jsonl"
        state = _json(self._state(ctx))
        size = f.stat().st_size if f.exists() else 0
        if state.get("file") != str(f) or state.get("at", 0) > size:
            # Matches from before the watcher looked here are not its to count.
            state = {"file": str(f), "at": size, "jobs": []}
            _write(self._state(ctx), state)
            return 0
        if size == state["at"]:
            return 0
        with open(f, "rb") as h:
            h.seek(state["at"])
            data = h.read()
        end = data.rfind(b"\n") + 1  # a line being written is read next time
        n = 0
        for line in io.BytesIO(data[:end]):
            try:
                v = json.loads(line)
            except ValueError:
                continue
            job = v.get("job")
            if not v.get("matches") or job is None or job in state["jobs"] or v.get("picked") or v.get("what") == "failed":
                continue
            state["jobs"] = (state["jobs"] + [job])[-500:]
            a = self.by_game.get(v.get("game"))
            if a is not None and rules.rule(v["game"])["watch"]:
                try:
                    self.count(a, v, ctx)
                    n += 1
                except Exception:  # noqa: BLE001 - one match must not stop the next
                    log.exception("library: %s could not be counted", v["matches"][0])
        state["at"] += end
        _write(self._state(ctx), state)
        return n

    def count(self, a, v: dict, ctx) -> None:
        from .adapters import replays

        match = Path(v["matches"][0])
        doc, table = _parts(match)
        try:
            when = Path(v["replay"]).stat().st_mtime
        except OSError:
            when = match.stat().st_mtime
        session = ctx.open(a, when=when, meta={"replay": v["replay"], "converted": str(match)})
        try:
            if doc:
                record = replays.RECORD[a.id]
                record(session, doc)
            if table:
                with tempfile.TemporaryDirectory() as d:
                    t = Path(d) / "match.parquet"
                    t.write_bytes(table)
                    replays.count_events(session, t)
        finally:
            ctx.close(session)
