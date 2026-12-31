"""
Replays and demos: what a game saves of a match, converted once the match is over.

A replay holds everything a live interface keeps back in multiplayer games -
every player's position, every kill where it happened - and it is a file the
game writes for its players, so reading it touches nothing in the game. The
watcher looks at the folders games save them to, waits until a new file has
stopped growing (the game is still writing it otherwise), and converts it in a
worker thread, so a long conversion never holds up the rest of the watcher.

The first time a folder is seen, the replays already in it are only noted, not
converted: a player with years of demos would otherwise find the watcher busy
for a day. `python -m heat3d_watch replays <adapter> [folder]` converts the
existing ones on request.

Counter-Strike 2
----------------
CS2 saves the demos a player downloads from the match history (watch tab) to
`<CS2>/game/csgo/replays/` and ones recorded with the `record` console command
to `<CS2>/game/csgo/`. Each is converted with this repository's own CS2
converter (3DHeat CS2, github.com/Holdi601/3DHeat-CS2: every player's position, look direction, health and
money every eighth tick; kills, deaths, damage, grenades, plants and defuses
where they happened; rounds, score, economy) into the session folder, as the
`<map>/<match>.parquet` table and `<match>.match.json` summary the viewer's heat
and match tabs read. The match's scoreboard becomes the session's statistics:
for the player whose Steam account is signed in on this machine (from Steam's
`loginusers.vdf`) under its plain names - kills, deaths, assists, ADR, KAST,
headshot percentage, opening kills, clutches - and the score and rounds.

Dota 2
------
Dota 2 saves the replays a player downloads (a match's details, or Watch >
Replays) to `<Dota>/game/dota/replays/<match id>.dem`; Valve keeps every public
match's replay on its servers for a few weeks, and `python -m heat3d_watch
dota-replay <match id>` fetches one by its id through OpenDota. The watcher
does not read them itself: an external reader does (3DHeat Dota Replay,
github.com/Holdi601/3DHeat-Ext-DotaReplay, `exporters/ext/dota-replay`, command
`heat3d-dota-replay`, reading through gem-dota, MIT), a project of its own,
run in a process of its own on each
new replay when it is on PATH, installed, or beside the watcher; missing, the
watcher says once how to install it. It writes every hero's position,
height, health, level, facing, mana, experience, attributes and items 7.5
times a second while alive, kills and deaths where they happened, towers,
barracks, Roshan and Tormentors where they fell, every ward where it was
planted and where it ended, the combat log's entries about the heroes
(damage, heals, abilities, items, purchases, runes, gold, experience,
modifiers), and every player's map pings, map drawings and orders - into
`dota/<match>.parquet`; every other unit (creeps, summons, illusions,
couriers, buildings) once a second into `<match>.units.parquet`; the whole
combat log into `<match>.combatlog.parquet`; and the match, the chat, the
draft, everything else the parser extracts and the game's own end-of-match
record into `<match>.match.json`, in the session folder. Everything else
the replay holds is kept whole beside them (3DHeat's converter rule):
every frame and network message in `<match>.packets.parquet`, every entity
property change in `<match>.entities.parquet`, every string table entry in
`<match>.strings.parquet`, counted in the match document's
`selfCheck.completeness`. Positions are Dota's world
units, the same the game-state integration reports. The signed-in player's
scoreboard line becomes the session's statistics: kills, deaths, assists,
last hits, denies, net worth, GPM, XPM, hero damage, wards, and whether the
match was won. A new Dota patch can change the replay's entities before gem
follows; a replay gem cannot read to the end is converted as far as it goes
and marked `incomplete` in its summary.

War Thunder
-----------
War Thunder saves a replay of each battle to `<War Thunder>/Replays/*.wrpl`
when replay saving is on in its options. The watcher does not read them
itself: an external converter does (3DHeat War Thunder replay converter,
`exporters/ext/warthunder-replay`, command `heat3d-wt-replay`), a project of
its own. When the command is on PATH, or
the package is installed or beside the watcher, each new replay is run through
it into the session folder as `<map>/<match>.parquet` and `<match>.match.json`;
when it is not, the watcher says once how to install it and leaves the folder
alone. What the converter reads, and what it does not, is in its README. The
replay's author's line of the results - kills, ground kills, deaths, assists,
score, captures - becomes the session's statistics.

World of Tanks and World of Warships
------------------------------------
Both save a replay of each battle to `<game>/replays/` when recording is on
(`*.wotreplay`, `*.wowsreplay`); the installs are found through the Wargaming
Game Center's list, `C:/Games/World_of_Tanks*` / `World_of_Warships*`, and
Steam. As with War Thunder, the watcher does not read the files itself: an
external converter of each does (`exporters/ext/wot-replay`, command
`heat3d-wot-replay`; `exporters/ext/wows-replay`, command
`heat3d-wows-replay`), each a project of its own. Found on PATH, installed,
or beside the watcher,
it turns each new replay into `<map>/<match>.parquet` and `<match>.match.json`
in the session folder; missing, the watcher says once how to install it. The
recording player's line - vehicle or ship, kills, damage (World of Tanks),
whether they survived, and the result (World of Tanks) - becomes the
session's statistics. What each converter reads, and what it does not, is in
its README.

Squad
-----
Squad's dedicated servers record a demo of a match when an admin with the
`demos` permission runs AdminDemoRec <name> (and AdminDemoStop), into
`<server>/SquadGame/Saved/Demos/<name>.replay` - an Unreal Engine network
replay holding what the server replicated, every player's movement included.
The watcher does not read them itself: an external reader does (3DHeat Squad
demo reader, `exporters/ext/squad-demo`, command `heat3d-squad-demo`), a
project of its own. It is run on each new
demo in the folders a local server writes to, or in a folder the settings add
for demos copied off a rented server, into the session folder as
`<map>/<match>.parquet` and `<match>.match.json`. The layer, the map, the
number of players and the match length become the session's statistics.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .. import converters
from ..session import Axes, Session, reopen
from .base import Adapter, Context

log = logging.getLogger("heat3d_watch")

#: How long a new file must keep its size before it counts as written.
SETTLE_SECONDS = 10.0
#: The watcher's own folder: tools it works with are looked for beside it.
ROOT = Path(__file__).resolve().parents[2]


def cs2_tool() -> Path | None:
    """
    The folder of 3DHeat CS2 (github.com/Holdi601/3DHeat-CS2), the converter CS2
    demos go through: `HEAT3D_CS2` when set, else a clone beside the watcher's
    (`3DHeat-CS2` or `cs2`), else wherever Python can import it from.
    """
    import importlib.util

    candidates = [Path(os.environ["HEAT3D_CS2"])] if os.environ.get("HEAT3D_CS2") else []
    candidates += [ROOT.parent / "3DHeat-CS2", ROOT.parent / "cs2"]
    for c in candidates:
        if (c / "heat3d_cs2" / "__init__.py").is_file():
            return c
    spec = importlib.util.find_spec("heat3d_cs2")
    if spec is not None and spec.origin:
        return Path(spec.origin).resolve().parents[1]
    return None


def steam_root() -> Path | None:
    """Steam's own folder, from the registry or the usual place."""
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
                path = Path(winreg.QueryValueEx(k, "SteamPath")[0])
                if path.is_dir():
                    return path
        except OSError:
            pass
    for p in (Path(r"C:\Program Files (x86)\Steam"), Path.home() / ".steam" / "steam"):
        if p.is_dir():
            return p
    return None


def steam_libraries() -> list[Path]:
    """Every Steam library's `steamapps/common`, from `libraryfolders.vdf`."""
    root = steam_root()
    if root is None:
        return []
    found = [root]
    vdf = root / "steamapps" / "libraryfolders.vdf"
    try:
        text = vdf.read_text(encoding="utf-8", errors="replace")
        found += [Path(m.replace("\\\\", "\\")) for m in re.findall(r'"path"\s+"([^"]+)"', text)]
    except OSError:
        pass
    out, seen = [], set()
    for lib in found:
        common = lib / "steamapps" / "common"
        key = str(common).lower()
        if key not in seen and common.is_dir():
            seen.add(key)
            out.append(common)
    return out


def signed_in_steam_ids() -> set[str]:
    """The 64-bit ids of the Steam accounts signed in on this machine (`loginusers.vdf`)."""
    root = steam_root()
    if root is None:
        return set()
    try:
        text = (root / "config" / "loginusers.vdf").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set()
    return set(re.findall(r'"(7656\d{13})"', text))


@dataclass
class ReplayAdapter(Adapter):
    """A folder of replays, watched; each new one converted into a session."""

    kind: str = "replay"
    interval: float = 5.0
    #: File name patterns of this game's replays.
    patterns: tuple[str, ...] = ()
    _seen: dict[str, list[float]] = field(default_factory=dict)
    _pending: dict[str, tuple[float, float]] = field(default_factory=dict)
    _queue: "queue.Queue[Path]" = field(default_factory=queue.Queue)
    _worker: threading.Thread | None = None
    _halt: threading.Event = field(default_factory=threading.Event)
    _rules: object = None

    def folders(self, ctx: Context) -> list[Path]:
        """Where this game saves replays, plus the folders the settings add."""
        own = [Path(p) for p in ctx.settings.replay_folders.get(self.id, [])]
        return own + [Path(p) for p in self._rule()["folders"] if Path(p) not in own]

    def _rule(self) -> dict:
        """The user's rule for this game, as it is now (`..games`)."""
        from .. import games

        if self._rules is None:
            self._rules = games.Rules()
        return self._rules.rule(games.game_of(self))

    def convert(self, path: Path, ctx: Context) -> None:
        """Turn one replay into a session. Runs in the worker thread."""
        raise NotImplementedError

    # -- the folder watch, shared by every game ---------------------------------

    def _state_path(self, ctx: Context) -> Path:
        return ctx.data / "state" / f"replays-{self.id}.json"

    def _files(self, ctx: Context) -> list[Path]:
        out: list[Path] = []
        for folder in self.folders(ctx):
            if not folder.is_dir():
                continue
            for pattern in self.patterns:
                out += [p for p in folder.glob(pattern) if p.is_file()]
        return out

    def start(self, ctx: Context) -> None:
        path = self._state_path(ctx)
        first = not path.exists()
        try:
            self._seen = json.loads(path.read_text(encoding="utf-8")) if not first else {}
        except (OSError, ValueError):
            self._seen = {}
        if first:
            # Only note what is already there; see the module docstring.
            for f in self._files(ctx):
                st = f.stat()
                self._seen[str(f)] = [st.st_size, st.st_mtime]
            self._save(ctx)
        self._once_more(ctx)
        self._halt.clear()
        self._worker = threading.Thread(target=self._work, args=(ctx,), name=f"convert-{self.id}", daemon=True)
        self._worker.start()

    def _once_more(self, ctx: Context) -> None:
        """
        Up to 1.6.1 a match with tables beside its own (World of Tanks, World of Warships, Squad) could not be read
        after it was converted, and the replay counted as done. The log says which ones: they are new again, once.
        """
        done = self._state_path(ctx).with_suffix(".again")
        if done.exists():
            return
        try:
            log_text = (ctx.data / "watcher.log").read_text(encoding="utf-8", errors="replace")
        except OSError:
            log_text = ""
        failed = set(re.findall(rf"{re.escape(self.id)}: could not convert (.+)", log_text))
        again = [f for f in self._seen if Path(f).name in failed and Path(f).is_file()]
        for f in again:
            del self._seen[f]
        if again:
            log.info("%s: %d replay(s) that did not work before are tried again", self.id, len(again))
            self._save(ctx)
        done.write_text("tried again\n", encoding="utf-8")

    def unseen(self, ctx: Context) -> list[float] | None:
        """
        While the watch does not run (converting is switched off): the dates of the finished replays that came
        since it last looked. The very first look notes what is there, as `start` does. None: cannot be told now.
        """
        path = self._state_path(ctx)
        files = []
        for f in self._files(ctx):
            try:
                st = f.stat()
            except OSError:
                continue
            files.append((str(f), [st.st_size, st.st_mtime]))
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(dict(files)), encoding="utf-8")
            return []
        try:
            seen = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        done = time.time() - SETTLE_SECONDS
        return [st[1] for f, st in files if seen.get(f) != st and st[1] < done]

    def poll(self, ctx: Context) -> None:
        now = time.time()
        # Converting was switched on then: what the game wrote before is not new.
        since = (self._rule()["since"] or 0) / 1000
        for f in self._files(ctx):
            key = str(f)
            try:
                st = f.stat()
            except OSError:
                continue
            if self._seen.get(key) == [st.st_size, st.st_mtime]:
                continue
            if st.st_mtime < since:
                self._seen[key] = [st.st_size, st.st_mtime]
                self._save(ctx)
                continue
            last = self._pending.get(key)
            if last is None or last[0] != st.st_size:
                self._pending[key] = (st.st_size, now)
                continue
            if now - last[1] < SETTLE_SECONDS:
                continue
            del self._pending[key]
            self._seen[key] = [st.st_size, st.st_mtime]
            self._save(ctx)
            self._queue.put(f)

    def _work(self, ctx: Context) -> None:
        while not self._halt.is_set():
            try:
                f = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                log.info("%s: converting %s", self.id, f.name)
                self.convert(f, ctx)
            except Exception:  # noqa: BLE001 - one bad replay does not stop the next
                log.exception("%s: could not convert %s", self.id, f.name)

    def _save(self, ctx: Context) -> None:
        p = self._state_path(ctx)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self._seen), encoding="utf-8")

    def stop(self, ctx: Context) -> None:
        self._halt.set()
        if self._worker is not None:
            self._worker.join(5)

    def convert_existing(self, ctx: Context, folder: Path | None = None) -> int:
        """
        Convert every replay in the folders (or `folder`) now, in this thread -
        `python -m heat3d_watch replays <adapter> [folder]`. Each one converted
        is noted as seen, so the folder watch does not convert it a second
        time. Returns how many were converted.
        """
        files = (
            [p for pat in self.patterns for p in folder.glob(pat) if p.is_file()]
            if folder is not None else self._files(ctx)
        )
        try:
            seen = json.loads(self._state_path(ctx).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            seen = {}
        if not self._state_path(ctx).exists():
            # The folder watch's first look, taken now: what is there counts as noted, as in `start`.
            for f in self._files(ctx):
                st = f.stat()
                seen[str(f)] = [st.st_size, st.st_mtime]
        done = 0
        for f in sorted(set(files)):
            try:
                log.info("%s: converting %s", self.id, f.name)
                self.convert(f, ctx)
            except Exception:  # noqa: BLE001 - one bad replay does not stop the next
                log.exception("%s: could not convert %s", self.id, f.name)
                continue
            st = f.stat()
            seen[str(f)] = [st.st_size, st.st_mtime]
            done += 1
        self._seen = seen
        self._save(ctx)
        return done


@dataclass
class Cs2Demos(ReplayAdapter):
    def folders(self, ctx: Context) -> list[Path]:
        out = []
        for common in steam_libraries():
            csgo = common / "Counter-Strike Global Offensive" / "game" / "csgo"
            if csgo.is_dir():
                out += [csgo / "replays", csgo]
        return out + super().folders(ctx)

    def command(self) -> list[str] | None:
        """How to run 3DHeat CS2: the one the 3DHeat app installed, unless `HEAT3D_CS2` names a folder; else its source."""
        given = os.environ.get("HEAT3D_CS2")
        own = None if given and converters.python() else converters.installed("heat3d-cs2", "heat3d_cs2")
        if own is None and converters.python() and cs2_tool() is not None:
            return [sys.executable, "-m", "heat3d_cs2"]
        return own

    def missing(self) -> str | None:
        command = self.command()
        if command and command[0] != sys.executable:
            return None
        try:
            import demoparser2  # noqa: F401
        except ImportError:
            return "install 3DHeat CS2 and its requirements (github.com/Holdi601/3DHeat-CS2)"
        if cs2_tool() is None:
            return "3DHeat CS2 not found: clone github.com/Holdi601/3DHeat-CS2 beside the watcher, or set HEAT3D_CS2"
        return None

    def convert(self, path: Path, ctx: Context) -> None:
        command = self.command()
        if command is None:
            raise FileNotFoundError(self.missing() or "3DHeat CS2 was not found")
        session = ctx.open(self, when=path.stat().st_mtime, meta={"replay": str(path)})
        try:
            out = subprocess.run(
                [*command, "demos", str(path), "-o", str(session.folder), "--jobs", "1"],
                cwd=cs2_tool(),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3600,
                env=converters.env(command),
            )
            session.meta["converter"] = (out.stdout + out.stderr).strip()[-2000:]
            match = converters.match_in(session.folder)
            if out.returncode != 0 or match is None:
                session.event("replay_failed", file=path.name)
                return
            record_match(session, match[0], signed_in_steam_ids())
            if match[1] is not None:
                count_events(session, match[1])
        finally:
            ctx.close(session)


def record_match(session, match: dict, me: set[str]) -> None:
    """A CS2 match summary into the session: what happened, the score, and the signed-in player's line."""
    session.meta["match"] = {k: match.get(k) for k in ("match", "map", "teams", "score")}
    session.stat("map", str(match.get("map") or ""))
    session.stat("rounds", len(match.get("rounds") or []))
    for team, score in (match.get("score") or {}).items():
        session.stat(f"score.{team}", score)
    for p in match.get("players") or []:
        if str(p.get("steamid")) not in me:
            continue
        session.meta["player"] = p.get("name")
        for key, name in (
            ("kills", "kills"),
            ("deaths", "deaths"),
            ("assists", "assists"),
            ("adr", "adr"),
            ("kast", "kast"),
            ("headshotPct", "headshot_pct"),
            ("openingKills", "opening_kills"),
            ("openingDeaths", "opening_deaths"),
            ("tradeKills", "trade_kills"),
            ("clutchesWon", "clutches_won"),
            ("utilityDamage", "utility_damage"),
            ("enemiesFlashed", "enemies_flashed"),
            ("plants", "plants"),
            ("defuses", "defuses"),
            ("roundsPlayed", "rounds_played"),
        ):
            value = p.get(key)
            if isinstance(value, (int, float)):
                session.stat(name, value)
        won = None
        for team, score in (match.get("score") or {}).items():
            if team == p.get("team"):
                others = [s for t, s in (match.get("score") or {}).items() if t != team]
                won = bool(others) and score > max(others)
        if won is not None:
            session.stat("won", 1 if won else 0)


def count_events(session, table) -> None:
    """The converter's table's events, counted for the statistics without copying its rows."""
    import pyarrow.parquet as pq

    events = pq.read_table(table, columns=["event"]).column("event").to_pylist()
    counts: dict[str, int] = {}
    for e in events:
        counts[str(e)] = counts.get(str(e), 0) + 1
    with session._lock:
        for e, n in counts.items():
            session.counts[e] = session.counts.get(e, 0) + n
        session.positions += len(events)


@dataclass
class ExtReader:
    """
    A replay reader kept outside the watcher, in a repository of its own
    (`3DHeat-Ext-<Name>`, `exporters/ext/<folder>`), so that it is installed,
    updated and maintained on its own. It is found as its command
    on PATH, or where the 3DHeat app installed it (`app`), else run as `python -m <module>` when the package is installed or
    its source folder is found - in the environment variable `env`, or beside
    the watcher (`ext/<folder>`, `3DHeat-Ext-<Name>`). Nothing of it is
    imported here; it is only run, with absolute paths, from the watcher's own
    working folder.
    """

    #: What it is called in messages, its command, its package, its folder under ext/, its repository, the variable.
    title: str
    command: str
    module: str
    folder: str
    repo: str
    env: str
    #: Its folder among the extractors the 3DHeat app installed.
    app: str = ""
    _said: bool = False

    @property
    def install(self) -> str:
        return (f"{self.title} is not installed: get it from https://github.com/Holdi601/{self.repo} and run "
                f"`python -m pip install -e .` in its folder (it installs the `{self.command}` command); "
                f"its docs: https://holdi601.github.io/{self.repo}/")

    def source_folder(self) -> Path | None:
        """The reader's source folder, when it is not installed: `env`, or beside the watcher."""
        candidates = [Path(os.environ[self.env])] if os.environ.get(self.env) else []
        candidates += [ROOT.parent / "ext" / self.folder, ROOT.parent / self.repo]
        return next((c for c in candidates if (c / self.module / "__init__.py").is_file()), None)

    def command_line(self) -> list[str] | None:
        """How to run the reader (`converters.command`): PATH, the 3DHeat app's own, else its source; None when nowhere."""
        return converters.command(self.command, self.module, self.source_folder(), self.app, self.env)

    def missing(self, adapter: str) -> str | None:
        """Why the reader cannot run here, said once in the log; None when it can."""
        if self.command_line() is not None:
            return None
        if not self._said:
            log.info("%s: %s", adapter, self.install)
            self._said = True
        return self.install

    def run(self, args: list[str], timeout: float = 3600) -> subprocess.CompletedProcess:
        """The reader run with `args`, in a process of its own; its output captured."""
        command = self.command_line()
        if command is None:
            raise FileNotFoundError(self.install)
        env = converters.env(command)
        folder = self.source_folder()
        if folder is not None and command[0] == sys.executable:
            env["PYTHONPATH"] = os.pathsep.join(p for p in (str(folder), env.get("PYTHONPATH", "")) if p)
        return subprocess.run([*command, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, env=env)

    def read(self, path: Path) -> dict:
        """
        One replay read by the reader (`convert <replay> -o <folder>`): the
        `<file>.json` it writes, which holds everything it read. A replay it
        cannot read raises, as reading it here did.
        """
        import tempfile

        with tempfile.TemporaryDirectory(prefix="heat3d-") as tmp:
            out = self.run(["convert", str(Path(path).resolve()), "-o", tmp])
            doc = Path(tmp) / f"{Path(path).name}.json"
            if out.returncode != 0 or not doc.is_file():
                said = (out.stdout + out.stderr).strip()[-2000:]
                raise ValueError(f"{self.command} could not read {Path(path).name}: {said or f'exit {out.returncode}'}")
            return json.loads(doc.read_text(encoding="utf-8"))


#: The Dota 2 replay reader (exporters/ext/dota-replay, repository 3DHeat-Ext-DotaReplay).
DOTA_REPLAY = ExtReader("the Dota 2 replay reader", "heat3d-dota-replay", "heat3d_ext_dota_replay", "dota-replay",
                        "3DHeat-Ext-DotaReplay", "HEAT3D_DOTA_REPLAY", "heat3d-dota")


def dota_replay_folders() -> list[Path]:
    """`<Dota>/game/dota/replays` in every Steam library Dota 2 is installed in."""
    out = []
    for common in steam_libraries():
        game = common / "dota 2 beta" / "game" / "dota"
        if game.is_dir():
            out.append(game / "replays")
    return out


@dataclass
class DotaReplays(ReplayAdapter):
    """
    Dota 2's .dem replays, read by the external reader `heat3d-dota-replay`
    (3DHeat-Ext-DotaReplay; `HEAT3D_DOTA_REPLAY` may name its source folder)
    into the session's `dota/` folder.
    """

    def folders(self, ctx: Context) -> list[Path]:
        return dota_replay_folders() + super().folders(ctx)

    def missing(self) -> str | None:
        why = DOTA_REPLAY.missing(self.id)
        command = DOTA_REPLAY.command_line()
        if why is None and command and command[0] == sys.executable:
            # Run with this Python: the parser it reads through must be here too.
            import importlib.util

            if importlib.util.find_spec("gem") is None:
                return "pip install gem-dota (the Dota 2 replay parser, MIT), which heat3d-dota-replay reads through"
        return why

    def convert(self, path: Path, ctx: Context) -> None:
        if DOTA_REPLAY.command_line() is None:
            raise FileNotFoundError(DOTA_REPLAY.install)
        session = ctx.open(self, when=path.stat().st_mtime, meta={"replay": str(path)})
        try:
            # The external reader, in a process of its own: a long match's parse takes several hundred megabytes,
            # given back when it ends.
            out = DOTA_REPLAY.run(["convert", str(path.resolve()), "-o", str((session.folder / "dota").resolve())])
            session.meta["converter"] = (out.stdout + out.stderr).strip()[-2000:]
            match = converters.match_in(session.folder / "dota")
            if out.returncode != 0 or match is None:
                session.event("replay_failed", file=path.name)
                return
            record_dota_match(session, match[0], signed_in_steam_ids())
            if match[1] is not None:  # the match's own table, not its units' or its combat log's
                count_events(session, match[1])
        finally:
            ctx.close(session)


def record_dota_match(session, match: dict, me: set[str]) -> None:
    """A Dota 2 match summary into the session: the result, and the signed-in player's line."""
    session.meta["match"] = {k: match.get(k) for k in ("match", "winner", "score", "teams", "duration")}
    if match.get("selfCheck"):
        # The converter's self-check (docs/converters.md in the viewer's repository), its sidecars in `dota/`.
        session.meta["selfCheck"] = match["selfCheck"]
    if isinstance(match.get("duration"), (int, float)):
        session.stat("duration", match["duration"])
    for team, score in (match.get("score") or {}).items():
        session.stat(f"score.{team}", score)
    for p in match.get("players") or []:
        if str(p.get("steamid")) not in me:
            continue
        session.meta["player"] = p.get("name")
        session.stat("hero", str(p.get("heroName") or p.get("hero") or ""))
        session.stat("team", str(p.get("team") or ""))
        for key, name in (
            ("kills", "kills"),
            ("deaths", "deaths"),
            ("assists", "assists"),
            ("level", "level"),
            ("lastHits", "last_hits"),
            ("denies", "denies"),
            ("netWorth", "net_worth"),
            ("goldPerMin", "gpm"),
            ("xpPerMin", "xpm"),
            ("heroDamage", "hero_damage"),
            ("towerDamage", "tower_damage"),
            ("heroHealing", "hero_healing"),
            ("observersPlaced", "observers_placed"),
            ("sentriesPlaced", "sentries_placed"),
            ("campsStacked", "camps_stacked"),
        ):
            value = p.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                session.stat(name, value)
        if match.get("winner"):
            session.stat("won", 1 if match["winner"] == p.get("team") else 0)


#: The Deadlock demo reader (exporters/ext/deadlock, repository 3DHeat-Ext-Deadlock).
DEADLOCK = ExtReader("the Deadlock demo reader", "heat3d-deadlock", "heat3d_ext_deadlock", "deadlock",
                     "3DHeat-Ext-Deadlock", "HEAT3D_DEADLOCK", "heat3d-deadlock")


def deadlock_replay_folders() -> list[Path]:
    """`<Deadlock>/game/citadel/replays` in every Steam library Deadlock is installed in."""
    out = []
    for common in steam_libraries():
        game = common / "Deadlock" / "game" / "citadel"
        if game.is_dir():
            out.append(game / "replays")
    return out


@dataclass
class DeadlockDemos(ReplayAdapter):
    """
    Deadlock's .dem demos (the replays the game downloads), read by the
    external reader `heat3d-deadlock` (3DHeat-Ext-Deadlock; `HEAT3D_DEADLOCK`
    may name its source folder) into the session's `deadlock/` folder.
    """

    def folders(self, ctx: Context) -> list[Path]:
        return deadlock_replay_folders() + super().folders(ctx)

    def missing(self) -> str | None:
        why = DEADLOCK.missing(self.id)
        command = DEADLOCK.command_line()
        if why is None and command and command[0] == sys.executable:
            # Run with this Python: the Source 2 demo reader it reads through must be here too.
            import importlib.util

            if importlib.util.find_spec("gem") is None:
                return "pip install gem-dota (the Source 2 demo reader, MIT), which heat3d-deadlock reads through"
        return why

    def convert(self, path: Path, ctx: Context) -> None:
        if DEADLOCK.command_line() is None:
            raise FileNotFoundError(DEADLOCK.install)
        session = ctx.open(self, when=path.stat().st_mtime, meta={"replay": str(path)})
        try:
            # The external reader, in a process of its own: a whole match takes minutes and a few hundred megabytes.
            out = DEADLOCK.run(["convert", str(path.resolve()), "-o", str((session.folder / "deadlock").resolve())])
            session.meta["converter"] = (out.stdout + out.stderr).strip()[-2000:]
            match = converters.match_in(session.folder / "deadlock")
            if out.returncode != 0 or match is None:
                session.event("replay_failed", file=path.name)
                return
            record_deadlock_match(session, match[0], signed_in_steam_ids())
            if match[1] is not None:  # the match's own table, not its units' or its combat log's
                count_events(session, match[1])
        finally:
            ctx.close(session)


def record_deadlock_match(session, match: dict, me: set[str]) -> None:
    """A Deadlock match document into the session: the result, and the signed-in player's line."""
    session.meta["match"] = {k: match.get(k) for k in ("match", "map", "winner", "teams", "durationSeconds", "gameBuild")}
    if match.get("selfCheck"):
        # The converter's self-check (docs/converters.md in the viewer's repository), its sidecars in `deadlock/`.
        session.meta["selfCheck"] = match["selfCheck"]
    if isinstance(match.get("durationSeconds"), (int, float)):
        session.stat("duration", match["durationSeconds"])
    for p in match.get("players") or []:
        if str(p.get("steamId")) not in me:
            continue
        session.meta["player"] = p.get("name")
        session.stat("hero", str(p.get("heroName") or ""))
        session.stat("team", str(p.get("team") or ""))
        for key, name in (
            ("kills", "kills"),
            ("deaths", "deaths"),
            ("assists", "assists"),
            ("souls", "souls"),
            ("lastHits", "last_hits"),
            ("denies", "denies"),
            ("heroDamage", "hero_damage"),
            ("heroHealing", "hero_healing"),
            ("objectiveDamage", "objective_damage"),
        ):
            value = p.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                session.stat(name, value)
        if match.get("winner"):
            session.stat("won", 1 if match["winner"] == p.get("team") else 0)


ADAPTERS = [
    Cs2Demos(
        id="cs2-demos",
        game="Counter-Strike 2",
        patterns=("*.dem",),
        source="demos CS2 saves: <CS2>/game/csgo/replays/*.dem (downloaded from the match history) and <CS2>/game/csgo/*.dem (recorded)",
        records=(
            "every player's position, look direction, health and money (every 8th tick)",
            "kills, deaths, damage, grenades, plants and defuses where they happened",
            "rounds, score, economy; the signed-in player's scoreboard line as statistics",
        ),
        enable="download a match's demo in CS2 (Watch > Your Matches), or record one with the console's `record`",
        # As the converter's own tables say in their footer, and the CS2 game-state adapter: Source units, scale 1.
        axes=Axes(up="z", flip_y=True, units="inches (Source units)"),
        verified="the converter is tested on real tournament demos; the folder watch and statistics by tests",
        multiplayer=True,
    ),
    DotaReplays(
        id="dota-replays",
        game="Dota 2",
        patterns=("*.dem",),
        source="replays Dota 2 saves: <Dota>/game/dota/replays/<match id>.dem (downloaded in the client, or with `dota-replay <match id>`)",
        records=(
            "every hero's position, height, health and level, 7.5 times a second while alive",
            "kills and deaths where they happened; towers, barracks, Roshan and Tormentors where they fell; wards where they were planted",
            "every player's map pings, map drawings and orders (move, attack, cast, buy, ...) where they pointed",
            "the score and every player's line; the signed-in player's as statistics",
            "everything else the replay holds, kept whole beside the table: every frame and network message, every entity property change, every string table entry",
        ),
        enable="download a match's replay in Dota 2, or fetch a public one: `python -m heat3d_watch dota-replay <match id>`; "
        "install the reader: github.com/Holdi601/3DHeat-Ext-DotaReplay (`heat3d-dota-replay`, brings gem-dota)",
        # As the converter's table says in its footer, and the Dota game-state adapter: Source 2 world units.
        axes=Axes(up="z", flip_y=True, units="Dota world units (Hammer units; the map is about 16400 across)"),
        verified="checked on a public match's replay: kills, deaths, assists, level, last hits and denies match the game's own "
        "end-of-match record for all ten players; every message in the packets sidecar re-serialises byte for byte; the "
        "table and statistics by tests on synthetic data",
        multiplayer=True,
        completeness={
            # The page's opening paragraph for this source, in place of the live adapters' (heat.raw.parquet).
            "intro": "The converter follows 3DHeat's [converter rule](https://github.com/Holdi601/3DHeat/blob/main/docs/"
            "converters.md): what the replay holds is read or kept, never dropped. Besides the table, everything else "
            "the replay holds is kept whole in sidecars beside it in the session's `dota/` folder - "
            "`<match>.packets.parquet`, `<match>.entities.parquet`, `<match>.strings.parquet` (columns `time`, `tick`, "
            "`type`, `name`, `entity`, `decoded`, `payload`, as each applies) - and the match document's "
            "(`<match>.match.json`) `selfCheck.completeness` counts each `type` - `lost` is 0.",
            "read": (
                "the table (`dota/<match>.parquet`): every hero's position, height, health, level, facing, mana, experience, "
                "attributes, armour, speed, damage, items and the player's cursor 7.5 times a second; kills, deaths, objectives, "
                "wards, the combat log's entries about heroes; map pings (`ping`, DOTA_UM_LocationPing), map drawings "
                "(`map_line`, DOTA_UM_MapLine) and every unit order (`order`, DOTA_UM_SpectatorPlayerUnitOrders: `other` the "
                "order type, `value` the ability or item id, `text` the target's class; at the ordered point, else at the hero)",
                "`<match>.units.parquet`: every other unit once a second; `<match>.combatlog.parquet`: the whole combat log as "
                "gem reads it, every field",
                "the match document: everything gem extracts, and whole the replay's own records - `fileHeader` "
                "(DEM_FileHeader), `fileInfo` (DEM_FileInfo: playback length, every player's name, hero, Steam id, team), "
                "`matchDetails` (DOTA_UM_MatchDetails: the game coordinator's end-of-match scoreboard, every player's numbers, "
                "items, damage by type, picks and bans) and `matchMetadata` (DOTA_UM_MatchMetadata)",
                "`selfCheck.crossCheck`: kills, deaths, assists, level, last hits and denies as read from the stream against "
                "`matchDetails`, per player",
            ),
            "raw": (
                "`<match>.packets.parquet`: every frame that is not a packet (`type` `frame <n>`) and every network message "
                "(`message <n>`, `name` Valve's), whole in `payload`, in file order (`seq`, `frame`), with `decoded` the "
                "protobuf as JSON (a bytes field given as its length), every message type decoded: svc_PacketEntities (the entity stream), DOTA_UM_SpectatorPlayerUnitOrders, UM_ParticleManager, "
                "the combat log messages, GE_SosStartSoundEvent, DOTA_UM_TE_* (projectiles, animations, blood), "
                "DOTA_UM_OverheadEvent, DOTA_UM_UnitEvent, svc_UpdateStringTable, net_Tick, ...; the send tables, class list "
                "and server info a later entity decoder needs are among them",
                "`<match>.entities.parquet`: every entity's every property each time it changed (`type` the property, `name` "
                "the class, `entity` its index; `value`, `vector` or `decoded`), its whole state when created, and each "
                "creation, entering, leaving and deletion - millions of rows for a whole match",
                "`<match>.strings.parquet`: every string table entry from every update and every full snapshot, the value "
                "whole; `userinfo`, `ActiveModifiers` and `EconItems` decoded from their protobufs",
                "`selfCheck.completeness` in the match document counts frames and messages by Valve's name, combat log "
                "entries (`combatlog <type>`), game events (`gameevent <name>`), string table entries (`stringtable <name>`) "
                "and entity updates (`entity <class>`); a few are kept raw only (full entity snapshots gem skips because it "
                "rebuilds from the deltas, and entries of tables whose values nothing reads), lost 0",
            ),
            "missing": (
                "voice: the replay has the voice setup but no voice data",
                "names behind hashes and ids: sounds and particles are named by hashes of the game's files, abilities by "
                "ids; the replay does not carry the names (items are named through gem's catalogue where it has them)",
                "anything only the players' own clients knew (their camera, their screen) beyond what the server broadcast; "
                "the cursor and every order are in",
            ),
            "size": "the sidecars together are somewhat larger than the replay itself, the packets and the entities the biggest; "
            "a whole match takes a minute or two in one process",
        },
    ),
    DeadlockDemos(
        id="deadlock-demos",
        game="Deadlock",
        patterns=("*.dem",),
        source="demos Deadlock saves: <Deadlock>/game/citadel/replays/<match id>.dem (match history -> the match -> Download Replay)",
        records=(
            "every hero's position, facing, health, level, souls and score, 8 times a second",
            "kills, deaths and assists where they happened; Guardians, Walkers, Base Guardians, Shrines, the Patron and the Mid-Boss where they fell",
            "every ability cast, every shot (with its direction), damage between heroes, souls, item buys, chat, map pings and map lines",
            "every other unit (troopers, neutrals, objectives, summons) once a second",
            "the result and every player's line; the signed-in player's as statistics",
            "everything else the demo holds, kept whole beside the table: every network message, every entity property change, every string table entry",
        ),
        enable="download a match's replay in Deadlock (match history -> the match -> Download Replay); install the reader: "
        "github.com/Holdi601/3DHeat-Ext-Deadlock (`heat3d-deadlock`, brings gem-dota)",
        # As the converter's table says in its footer: Source 2 world units (an inch), Z up, drawn with Y negated.
        axes=Axes(up="z", flip_y=True, units="Deadlock world units (an inch; the minimap spans -10752..10752)"),
        verified="checked on a real match's demo: deaths and kills match the game's own scoreboard for all twelve players, "
        "and the heroes stand on the level the reader builds from the install; the folder watch and statistics by tests "
        "on synthetic data",
        multiplayer=True,
    ),
]


# -- War Thunder: an external converter, run as a command -----------------------

#: The command the War Thunder replay converter installs.
WT_COMMAND = "heat3d-wt-replay"
WT_INSTALL = (
    "the War Thunder replay converter is not installed: "
    "pip install -e <3DHeat>/exporters/ext/warthunder-replay (it installs the `heat3d-wt-replay` command)"
)


def wt_converter() -> list[str] | None:
    """
    How to run the War Thunder replay converter, an extension kept outside the
    watcher (exporters/ext/warthunder-replay): its `heat3d-wt-replay` command
    when it is on PATH, or the 3DHeat app installed it, else `python -m heat3d_ext_warthunder` when the package
    is installed, or found in `HEAT3D_WT_REPLAY` or beside the watcher
    (`ext/warthunder-replay`). None when it is nowhere. Nothing of it is
    imported here; it is only run.
    """
    return converters.command(WT_COMMAND, "heat3d_ext_warthunder", wt_folder(), "heat3d-warthunder", "HEAT3D_WT_REPLAY")


def wt_folder() -> Path | None:
    """The folder the converter runs in, when it is a source folder rather than installed."""
    candidates = [Path(os.environ["HEAT3D_WT_REPLAY"])] if os.environ.get("HEAT3D_WT_REPLAY") else []
    candidates += [ROOT.parent / "ext" / "warthunder-replay", ROOT.parent / "3DHeat-WarThunder-Replay"]
    return next((c for c in candidates if (c / "heat3d_ext_warthunder" / "__init__.py").is_file()), None)


def war_thunder_folders() -> list[Path]:
    """Where War Thunder saves client replays: `<game>/Replays`, in Steam's libraries or the launcher's install."""
    out = [common / "War Thunder" / "Replays" for common in steam_libraries()]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        out.append(Path(local) / "WarThunder" / "Replays")
    return out


@dataclass
class WarThunderReplays(ReplayAdapter):
    """
    War Thunder's .wrpl replays, converted by the external converter
    (exporters/ext/warthunder-replay, `heat3d-wt-replay`) into the session
    folder as `<map>/<match>.parquet` and `.match.json`. The watcher only runs
    the command: reading the replay format lives in the converter alone.
    """

    _said: bool = False

    def folders(self, ctx: Context) -> list[Path]:
        return war_thunder_folders() + super().folders(ctx)

    def missing(self) -> str | None:
        if wt_converter() is None:
            if not self._said:
                log.info("%s: %s", self.id, WT_INSTALL)
                self._said = True
            return WT_INSTALL
        return None

    def convert(self, path: Path, ctx: Context) -> None:
        command = wt_converter()
        if command is None:
            log.warning("%s: %s", self.id, WT_INSTALL)
            return
        session = ctx.open(self, when=path.stat().st_mtime, meta={"replay": str(path)})
        try:
            out = subprocess.run(
                [*command, str(path), "-o", str(session.folder)],
                cwd=wt_folder(),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3600,
                env=converters.env(command),
            )
            session.meta["converter"] = (out.stdout + out.stderr).strip()[-2000:]
            match = converters.match_in(session.folder)
            if out.returncode != 0 or match is None:
                session.event("replay_failed", file=path.name)
                return
            record_wt_match(session, match[0])
            if match[1] is not None:
                count_events(session, match[1])
        finally:
            ctx.close(session)


def record_wt_match(session, match: dict) -> None:
    """A War Thunder match summary into the session: the battle, and the replay's author's line."""
    session.meta["match"] = {k: match.get(k) for k in ("match", "map", "mission", "battleClass", "teams")}
    session.stat("map", str(match.get("map") or ""))
    counts = match.get("counts") or {}
    for key in ("aircraftUids", "groundUids", "aircraftSamples", "groundSamples"):
        if isinstance(counts.get(key), (int, float)):
            session.stat(key, counts[key])
    author = str(match.get("authorUserId") or "")
    for p in match.get("players") or []:
        if not author or str(p.get("userId")) != author:
            continue
        session.meta["player"] = p.get("name")
        for key, name in (("kills", "kills"), ("groundKills", "ground_kills"), ("deaths", "deaths"),
                          ("assists", "assists"), ("score", "score"), ("captureZone", "captures")):
            if isinstance(p.get(key), (int, float)):
                session.stat(name, p[key])


ADAPTERS.append(
    WarThunderReplays(
        id="warthunder-replays",
        game="War Thunder",
        patterns=("*.wrpl",),
        source="replays War Thunder saves: <War Thunder>/Replays/*.wrpl (with replay saving on), converted by the "
        "external converter `heat3d-wt-replay` (exporters/ext/warthunder-replay)",
        records=(
            "every aircraft's position and attitude about 4 times a second (as many as the replay holds)",
            "ground units' positions from the replay's ground sync (in 2026 replays; not in 2025 ones)",
            "who each unit was (player, vehicle id, team) where a kill or hit names it; kills, deaths and hits "
            "where they happened; chat; the map",
            "the replay author's kills, deaths, score and captures as statistics",
        ),
        enable="turn on saving replays in War Thunder's options and install the converter: "
        "pip install -e <3DHeat>/exporters/ext/warthunder-replay",
        # The converter's table: the game's metres, x east, y up, z north; z mirrored for the viewer.
        axes=Axes(up="y", flip_z=True, units="metres (x east, y up, z north)"),
        verified="the converter is checked on public replays from several game versions (kills and names agree "
        "with the results) and by tests on built replays; this hook by tests with a "
        "stand-in command",
        multiplayer=True,
    )
)


# -- World of Tanks and World of Warships: external converters, run as commands --


def wargaming_installs(exe: str, steam_name: str, prefix: str) -> list[Path]:
    """
    Where a Wargaming game is installed: what the Wargaming Game Center lists
    (`%PROGRAMDATA%/Wargaming.net/GameCenter/preferences.xml`, its
    `working_dir`s), the usual `C:/Games/<prefix>*`, and Steam's libraries.
    Only folders with the game's `exe` in them count.
    """
    found: list[Path] = []
    prefs = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "Wargaming.net" / "GameCenter" / "preferences.xml"
    try:
        text = prefs.read_text(encoding="utf-8", errors="replace")
        found += [Path(p.strip()) for p in re.findall(r"<working_dir>([^<]+)</working_dir>", text)]
    except OSError:
        pass
    games = Path(os.environ.get("SystemDrive", "C:") + os.sep) / "Games"
    if games.is_dir():
        found += sorted(games.glob(f"{prefix}*"))
    found += [common / steam_name for common in steam_libraries()]
    out, seen = [], set()
    for f in found:
        key = str(f).lower()
        if key not in seen and (f / exe).is_file():
            seen.add(key)
            out.append(f)
    return out


@dataclass
class WargamingReplays(ReplayAdapter):
    """
    World of Tanks' and World of Warships' replays, converted by an external
    converter of each (exporters/ext/wot-replay, `heat3d-wot-replay`;
    exporters/ext/wows-replay, `heat3d-wows-replay`) into the session folder as
    `<map>/<match>.parquet` and `.match.json`. The watcher only runs the
    command: reading the replay format lives in the converter alone.
    """

    #: The converter's command, its Python package, and its folder beside the watcher (`ext/<folder>`).
    command: str = ""
    module: str = ""
    ext_folder: str = ""
    #: An environment variable that may name the converter's source folder.
    env: str = ""
    #: Its folder among the extractors the 3DHeat app installed.
    app: str = ""
    #: The game's executable and Steam folder name, and the start of its folder under C:/Games.
    game_exe: str = ""
    steam_name: str = ""
    games_prefix: str = ""
    _said: bool = False

    @property
    def install(self) -> str:
        return (f"the {self.game} replay converter is not installed: pip install -e "
                f"<3DHeat>/exporters/ext/{self.ext_folder} (it installs the `{self.command}` command)")

    def source_folder(self) -> Path | None:
        """The converter's source folder, when it is one rather than installed: `env`, or beside the watcher."""
        candidates = [Path(os.environ[self.env])] if self.env and os.environ.get(self.env) else []
        candidates.append(ROOT.parent / "ext" / self.ext_folder)
        return next((c for c in candidates if (c / self.module / "__init__.py").is_file()), None)

    def converter(self) -> list[str] | None:
        """
        How to run the converter: its command when it is on PATH, or the 3DHeat app installed it, else
        `python -m <module>` when it is installed or its source folder is
        found. None when it is nowhere. Nothing of it is imported here.
        """
        return converters.command(self.command, self.module, self.source_folder(), self.app, self.env)

    def folders(self, ctx: Context) -> list[Path]:
        installs = wargaming_installs(self.game_exe, self.steam_name, self.games_prefix)
        return [f / "replays" for f in installs] + super().folders(ctx)

    def missing(self) -> str | None:
        if self.converter() is None:
            if not self._said:
                log.info("%s: %s", self.id, self.install)
                self._said = True
            return self.install
        return None

    def convert(self, path: Path, ctx: Context) -> None:
        command = self.converter()
        if command is None:
            log.warning("%s: %s", self.id, self.install)
            return
        session = ctx.open(self, when=path.stat().st_mtime, meta={"replay": str(path)})
        try:
            out = subprocess.run(
                [*command, str(path), "-o", str(session.folder)],
                cwd=self.source_folder(),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3600,
                env=converters.env(command),
            )
            session.meta["converter"] = (out.stdout + out.stderr).strip()[-2000:]
            match = converters.match_in(session.folder)
            if out.returncode != 0 or match is None:
                session.event("replay_failed", file=path.name)
                return
            record_wargaming_match(session, match[0])
            if match[1] is not None:
                count_events(session, match[1])
        finally:
            ctx.close(session)


def record_wargaming_match(session, match: dict) -> None:
    """A World of Tanks or Warships match summary into the session: the battle, and the recording player's line."""
    session.meta["match"] = {k: match.get(k) for k in ("match", "map", "mapName", "clientVersion", "recorded")}
    session.stat("map", str(match.get("mapName") or match.get("map") or ""))
    for key in ("duration", "hz"):
        if isinstance(match.get(key), (int, float)):
            session.stat(key, match[key])
    for p in match.get("players") or []:
        if not p.get("own"):
            continue
        session.meta["player"] = p.get("name")
        session.stat("vehicle", str(match.get("vehicle") or p.get("vehicle") or ""))
        for key, name in (("kills", "kills"), ("damageDealt", "damage")):
            if isinstance(p.get(key), (int, float)) and not isinstance(p.get(key), bool):
                session.stat(name, p[key])
        if isinstance(p.get("survived"), bool):
            session.stat("survived", 1 if p["survived"] else 0)
        if match.get("winnerTeam") is not None and p.get("team") is not None:
            session.stat("won", 1 if match["winnerTeam"] == p["team"] else 0)


ADAPTERS += [
    WargamingReplays(
        id="wot-replays",
        game="World of Tanks",
        patterns=("*.wotreplay",),
        command="heat3d-wot-replay",
        module="heat3d_ext_wot",
        ext_folder="wot-replay",
        env="HEAT3D_WOT_REPLAY",
        app="heat3d-wot",
        game_exe="WorldOfTanks.exe",
        steam_name="World of Tanks",
        games_prefix="World_of_Tanks",
        source="replays World of Tanks saves: <World of Tanks>/replays/*.wotreplay (with battle recording on), "
        "converted by the external converter `heat3d-wot-replay` (exporters/ext/wot-replay)",
        records=(
            "every vehicle's position and heading about 10 times a second while the recording client knew of it: "
            "its own team throughout, an enemy while spotted",
            "player, team and vehicle (nation:tank) of each; deaths where the victim fell and kills where the "
            "killer stood, to about a second, from the results",
            "the map; the recording player's kills, damage, survival and the result as statistics",
        ),
        enable="turn on battle recording in World of Tanks' settings (General > Record battles) and install the "
        "converter: pip install -e <3DHeat>/exporters/ext/wot-replay",
        axes=Axes(up="y", flip_z=True, units="metres (x east, y up, z north)"),
        verified="the converter is checked on public replays from several game versions and by tests on "
        "built replays; this hook by tests with a stand-in command",
        multiplayer=True,
    ),
    WargamingReplays(
        id="wows-replays",
        game="World of Warships",
        patterns=("*.wowsreplay",),
        command="heat3d-wows-replay",
        module="heat3d_ext_wows",
        ext_folder="wows-replay",
        env="HEAT3D_WOWS_REPLAY",
        app="heat3d-wows",
        game_exe="WorldOfWarships.exe",
        steam_name="World of Warships",
        games_prefix="World_of_Warships",
        source="replays World of Warships saves: <World of Warships>/replays/*.wowsreplay (with replays on), "
        "converted by the external converter `heat3d-wows-replay` (exporters/ext/wows-replay)",
        records=(
            "every ship's position and heading while the recording client saw it (about 6 to 7 times a second "
            "while moving), the player's own ship throughout",
            "player, ally or enemy, and ship (the recording player's by name, the others by the game's ship "
            "number); ships sunk where they sank and their killers where they stood",
            "the map; the recording player's ship, kills and survival as statistics",
        ),
        enable="turn on replay recording in World of Warships (`isReplayEnabled` in its preferences.xml, or "
        "the game's own setting where it has one) and install the converter: "
        "pip install -e <3DHeat>/exporters/ext/wows-replay",
        axes=Axes(up="y", flip_z=True, units="World of Warships world units (x east, y up, z north; one is 15 m "
                  "by hull geometry, 30 m by the game's ranges)"),
        verified="the converter is checked on public replays from several game versions "
        "and by tests on built replays; this hook by tests with a stand-in command",
        multiplayer=True,
    ),
]


# -- Squad: server demos, read by an external converter run as a command --

#: The command the Squad demo reader installs.
SQUAD_COMMAND = "heat3d-squad-demo"
SQUAD_INSTALL = (
    "the Squad demo reader is not installed: "
    "pip install -e <3DHeat>/exporters/ext/squad-demo (it installs the `heat3d-squad-demo` command)"
)


def _squad_sources() -> list[Path]:
    candidates = [Path(os.environ["HEAT3D_SQUAD_DEMO"])] if os.environ.get("HEAT3D_SQUAD_DEMO") else []
    return candidates + [ROOT.parent / "ext" / "squad-demo", ROOT.parent / "3DHeat-Squad-Demo"]


def squad_converter() -> list[str] | None:
    """
    How to run the Squad demo reader, an extension kept outside the watcher
    (exporters/ext/squad-demo): its `heat3d-squad-demo` command when it is on
    PATH, or the 3DHeat app installed it, else `python -m heat3d_ext_squad` when the package is installed, or
    found in `HEAT3D_SQUAD_DEMO` or beside the watcher. None when it is
    nowhere. Nothing of it is imported here; it is only run.
    """
    return converters.command(SQUAD_COMMAND, "heat3d_ext_squad", squad_folder(), "heat3d-squad", "HEAT3D_SQUAD_DEMO")


def squad_folder() -> Path | None:
    """The folder the reader runs in, when it is a source folder rather than installed."""
    return next((c for c in _squad_sources() if (c / "heat3d_ext_squad" / "__init__.py").is_file()), None)


def squad_demo_folders() -> list[Path]:
    """
    Where Squad demos land on this machine: a dedicated server's
    `SquadGame/Saved/Demos` (a local server installed through Steam, or one in
    Steam's libraries), and the game client's own `Saved/Demos` for demos
    recorded with RecordingStart. Demos copied off a rented server go in a
    folder listed under `squad-demos` in the settings' `replay_folders`, or
    are converted with `python -m heat3d_watch replays squad-demos <folder>`.
    """
    out = []
    for common in steam_libraries():
        for install in ("Squad Dedicated Server", "Squad"):
            out.append(common / install / "SquadGame" / "Saved" / "Demos")
    local = os.environ.get("LOCALAPPDATA")
    if local:
        out.append(Path(local) / "SquadGame" / "Saved" / "Demos")
    return out


@dataclass
class SquadDemos(ReplayAdapter):
    """
    Squad server demos (`.replay`, recorded with the admin command
    AdminDemoRec), converted by the external reader (exporters/ext/squad-demo,
    `heat3d-squad-demo`) into the session folder as `<map>/<match>.parquet`
    and `.match.json`. The watcher only runs the command: reading Unreal's
    replay format lives in the reader alone.
    """

    _said: bool = False

    def folders(self, ctx: Context) -> list[Path]:
        return squad_demo_folders() + super().folders(ctx)

    def missing(self) -> str | None:
        if squad_converter() is None:
            if not self._said:
                log.info("%s: %s", self.id, SQUAD_INSTALL)
                self._said = True
            return SQUAD_INSTALL
        return None

    def convert(self, path: Path, ctx: Context) -> None:
        command = squad_converter()
        if command is None:
            log.warning("%s: %s", self.id, SQUAD_INSTALL)
            return
        session = ctx.open(self, when=path.stat().st_mtime, meta={"replay": str(path)})
        try:
            out = subprocess.run(
                [*command, str(path), "-o", str(session.folder)],
                cwd=squad_folder(),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3600,
                env=converters.env(command),
            )
            session.meta["converter"] = (out.stdout + out.stderr).strip()[-2000:]
            match = converters.match_in(session.folder)
            if out.returncode != 0 or match is None:
                session.event("replay_failed", file=path.name)
                return
            record_squad_match(session, match[0])
            if match[1] is not None:
                count_events(session, match[1])
        finally:
            ctx.close(session)


def record_squad_match(session, match: dict) -> None:
    """A Squad demo's summary into the session: the layer, the teams, and each player's line."""
    session.meta["match"] = {k: match.get(k) for k in ("match", "map", "layer", "game_version", "teams")}
    if match.get("recorded_unix"):
        session.started = float(match["recorded_unix"])
    session.stat("map", str(match.get("map") or ""))
    session.stat("layer", str(match.get("layer") or ""))
    players = [p for p in match.get("players") or [] if p.get("name")]
    session.stat("players", len(players))
    if isinstance(match.get("duration_s"), (int, float)):
        session.stat("match_seconds", round(match["duration_s"], 1))


ADAPTERS.append(
    SquadDemos(
        id="squad-demos",
        game="Squad",
        patterns=("*.replay",),
        source="server demos Squad records with the admin command AdminDemoRec: "
        "<server>/SquadGame/Saved/Demos/*.replay, read by the external reader `heat3d-squad-demo` "
        "(exporters/ext/squad-demo)",
        records=(
            "every player's position, body yaw and speed each time the server replicates it (up to 8 times a "
            "second), on foot and in ground vehicles",
            "each player's name, team, faction and squad, following team changes",
            "not: helicopters' movement, kills and deployables - see the reader's README",
        ),
        enable="record on the server: give the admin the `demos` permission in Admins.cfg, then AdminDemoRec "
        "<name> and AdminDemoStop in the game's console; copy the demo here and install the reader: "
        "pip install -e <3DHeat>/exporters/ext/squad-demo",
        axes=Axes(up="z", units="Unreal units (centimetres)"),
        verified="the reader is checked on public server demos (movement agrees with the velocity "
        "it carries; every row's team matches its soldier's faction) and by tests on built demos; this hook by "
        "tests with a stand-in command",
        multiplayer=True,
    )
)

#: What a match's own document says of the player, into the statistics, by adapter: used for a replay
#: converted here and for one the 3DHeat app's queue converted (`..games`).
RECORD = {
    "cs2-demos": lambda session, match: record_match(session, match, signed_in_steam_ids()),
    "dota-replays": lambda session, match: record_dota_match(session, match, signed_in_steam_ids()),
    "deadlock-demos": lambda session, match: record_deadlock_match(session, match, signed_in_steam_ids()),
    "warthunder-replays": record_wt_match,
    "wot-replays": record_wargaming_match,
    "wows-replays": record_wargaming_match,
    "squad-demos": record_squad_match,
}


def mend(data: Path) -> list[Session]:
    """
    Up to 1.6.1 a match that its converter wrote as one `.3dheat` file was not found, and its session says
    `replay_failed` although the match lies in its folder. Such a session is finished from that file, so nothing is
    converted again and a replay the game has deleted meanwhile is not needed. Returns them, for the statistics.
    """
    out: list[Session] = []
    for at in sorted((data / "sessions").glob("*/*/meta.json")):
        try:
            meta = json.loads(at.read_text(encoding="utf-8"))
            if meta.get("adapter") not in RECORD or "replay_failed" not in (meta.get("events") or {}) or not meta.get("ended"):
                continue
            folder = at.parent
            if next(folder.rglob("*.match.json"), None) is not None:  # loose files were found: it failed for a reason
                continue
            match = converters.match_in(folder)
            if match is None:
                continue
            s = reopen(folder, meta)
            s.ended = datetime.fromisoformat(meta["ended"]).timestamp()
            RECORD[s.adapter](s, match[0])
            if match[1] is not None:
                count_events(s, match[1])
            log_file = folder / "events.jsonl"
            lines = log_file.read_text(encoding="utf-8").splitlines(keepends=True)
            log_file.write_text("".join(x for x in lines if '"event":"replay_failed"' not in x), encoding="utf-8")
            s.write_meta()
            out.append(s)
        except Exception:  # noqa: BLE001 - one session that cannot be read does not stop the next
            log.exception("%s could not be finished", at.parent.name)
    return out
