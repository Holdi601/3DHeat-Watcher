"""
Safety copies of replays a game deletes by itself.

Some games keep only their newest replays: World of Warships the last 30
(`maxReplaysToSave` in its `engine_config.xml`), Rainbow Six Siege the last 12
matches, War Thunder a limited number of the ones it named itself, and World of
Tanks, set to record the last battle only, writes over the one before. With the
game's switch on (`copy` in the shared settings, off unless the user turns it
on) each finished replay is copied into the library's folder for the game's
originals. The game's own file is never moved, changed or deleted, and the file
of a running battle is left alone.

No battle is kept twice: a file whose content lies there already, or in a
folder with copies the user names (`have`), is not copied again. A copy the
user deletes is not made a second time.

IL-2 and DCS World delete no recordings (tracks and Tacview files stay until
the player deletes them), so there is nothing to save there.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import shutil
import sys
import threading
import time
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path
from typing import Callable

from .app import library

log = logging.getLogger("heat3d_watch")

#: How long a file must stay as it is before it counts as finished; longer while the game runs, some write in bursts.
QUIET, PLAYING = 10.0, 60.0
#: Seconds between two looks.
EVERY = 20.0
#: Room that stays free on the library's drive.
SPARE = 1 << 30


@dataclass(frozen=True)
class Source:
    """A game that deletes its own replays: where it writes them, and which file is the running battle's."""

    folders: Callable[[], list[Path]]
    pattern: str
    #: Its programs, lower case: while one runs a file must be quiet for longer.
    exes: tuple[str, ...]
    #: Never copied: the running battle.
    live: tuple[str, ...] = ("temp.*",)
    #: How many the game keeps, where that is known.
    keeps: int | None = None
    #: Each replay is a folder with a file a round.
    rounds: bool = False
    #: The game writes over these: a copy needs the time in its name.
    same_name: tuple[str, ...] = ()


def _wargaming(exe: str, steam: str, prefix: str) -> list[Path]:
    from .adapters.replays import wargaming_installs

    return [f / "replays" for f in wargaming_installs(exe, steam, prefix)]


def _war_thunder() -> list[Path]:
    from .adapters.replays import war_thunder_folders

    return war_thunder_folders()


def _siege() -> list[Path]:
    from .adapters.replays import steam_libraries

    name = "Tom Clancy's Rainbow Six Siege"
    out = [c / name / "MatchReplay" for c in steam_libraries()]
    for v in ("PROGRAMFILES(X86)", "PROGRAMFILES"):
        if os.environ.get(v):
            out.append(Path(os.environ[v]) / "Ubisoft" / "Ubisoft Game Launcher" / "games" / name / "MatchReplay")
    return out


SOURCES: dict[str, Source] = {
    "wows": Source(lambda: _wargaming("WorldOfWarships.exe", "World of Warships", "World_of_Warships"), "*.wowsreplay",
                   ("worldofwarships.exe", "worldofwarships64.exe"), keeps=30),
    "wot": Source(lambda: _wargaming("WorldOfTanks.exe", "World of Tanks", "World_of_Tanks"), "*.wotreplay",
                  ("worldoftanks.exe",), same_name=("replay_last_battle.*",)),
    "warthunder": Source(_war_thunder, "*.wrpl", ("aces.exe", "aces_be.exe")),
    "r6": Source(_siege, "*.rec", ("rainbowsix.exe", "rainbowsix_be.exe", "rainbowsix_dx11.exe", "rainbowsix_vulkan.exe"), keeps=12, rounds=True),
}


def _same(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)  # also through a link or another spelling of the path
    except OSError:
        pass
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def open_shared(p: Path):
    """A file for reading that the game may delete, rename or write to meanwhile, as if nobody read it."""
    if sys.platform != "win32":
        return open(p, "rb")
    import msvcrt

    h = _handle(p, share=7)  # read, write, delete
    return io.BufferedReader(os.fdopen(msvcrt.open_osfhandle(h, os.O_RDONLY | os.O_BINARY), "rb", buffering=0))


def _handle(p: Path, share: int) -> int:
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = wintypes.HANDLE
    k.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    h = k.CreateFileW(str(p), 0x80000000, share, None, 3, 0, None)  # GENERIC_READ, OPEN_EXISTING
    if h == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    return h


def being_written(p: Path) -> bool:
    """Somebody has the file open for writing (Windows says so; elsewhere only its quiet tells)."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    try:
        h = _handle(p, share=1 | 4)  # refused when a writer has it
    except OSError as e:
        return getattr(e, "winerror", 0) == 32
    ctypes.windll.kernel32.CloseHandle(wintypes.HANDLE(h))
    return False


def digest(p: Path) -> str:
    h = hashlib.sha256()
    with open_shared(p) as f:
        while b := f.read(1 << 20):
            h.update(b)
    return h.hexdigest()


def files_in(folder: Path, src: Source, deep: bool = False) -> list[Path]:
    """The finished replays' files in a folder (`deep`: also in the folders the user sorted them into)."""
    if not folder.is_dir():
        return []
    find = folder.rglob if deep else folder.glob
    found = find(src.pattern) if deep or not src.rounds else [*folder.glob(src.pattern), *folder.glob(f"*/{src.pattern}")]
    return sorted(p for p in found if p.is_file() and not any(fnmatch(p.name.lower(), x) for x in src.live))


def size_of(files: list[Path]) -> int:
    n = 0
    for f in files:
        try:
            n += f.stat().st_size
        except OSError:
            pass
    return n


def report(game: str) -> dict | None:
    """What the switch of a game says: how many the game keeps, what it has now, what the library has, and where."""
    src = SOURCES.get(game)
    if src is None:
        return None
    there = [f for d in src.folders() for f in files_in(d, src)]
    to = library.originals_dir(game)
    kept = files_in(to, src, deep=True)
    return {"keeps": src.keeps, "files": len(there), "bytes": size_of(there), "copies": len(kept), "copiesBytes": size_of(kept), "folder": str(to)}


class Copies:
    """Looks at the games whose switch is on, in a thread of its own so a slow drive holds up nothing."""

    def __init__(self, data: Path) -> None:
        self.state = data / "state" / "replay-copies.json"
        #: file -> (size, mtime, since when it is so)
        self.still: dict[str, tuple[int, float, float]] = {}
        self.halt = threading.Event()
        self.thread: threading.Thread | None = None
        self.last = 0.0
        self.said: set[str] = set()
        self.failed: set[str] = set()
        #: file with copies -> (size, mtime, digest), so each is read once.
        self._digests: dict[str, tuple[int, float, str]] = {}

    # -- running ---------------------------------------------------------------

    def step(self, rules, running: set[str], *, wait: bool = False) -> None:
        """A look, when the last one is over and long enough ago."""
        if self.thread is not None and self.thread.is_alive():
            return
        if not wait and time.monotonic() - self.last < EVERY and self.last:
            return
        self.last = time.monotonic()
        on = [g for g in SOURCES if (r := rules.rule(g))["watch"] and r["copy"]]
        if not on:
            return
        have = {g: [Path(p) for p in rules.game(g).get("have") or []] for g in on}
        self.thread = threading.Thread(target=self._look, args=(on, have, set(running)), name="replay-copies", daemon=True)
        self.thread.start()
        if wait:
            self.thread.join()

    def stop(self) -> None:
        self.halt.set()
        if self.thread is not None:
            self.thread.join(5)

    def _look(self, on: list[str], have: dict[str, list[Path]], running: set[str]) -> None:
        for g in on:
            try:
                self.look(g, have[g], running)
            except Exception:  # noqa: BLE001 - one game's folder must not stop the next
                log.exception("copies: %s could not be looked at", g)

    # -- one game ----------------------------------------------------------------

    def _load(self) -> dict:
        try:
            v = json.loads(self.state.read_text(encoding="utf-8"))
            return v if isinstance(v, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, v: dict) -> None:
        self.state.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state.with_suffix(".tmp")
        tmp.write_text(json.dumps(v, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.state)

    def look(self, game: str, have: list[Path] = (), running: set[str] = frozenset(), now: float | None = None) -> int:
        """Copies what is finished and not kept yet; gives how many."""
        src, now = SOURCES[game], time.time() if now is None else now
        to = library.originals_dir(game)
        quiet = PLAYING if running & set(src.exes) else QUIET
        state = self._load()
        done: dict = state.get(game) or {}
        there: set[str] = set()
        n = 0
        for d in src.folders():
            if _same(d, to):
                continue
            for f in files_in(d, src):
                key = str(f)
                there.add(key)
                if self.halt.is_set():
                    return n
                try:
                    st = f.stat()
                except OSError:
                    continue  # the game deleted it just now
                if done.get(key) == [st.st_size, st.st_mtime] or st.st_size == 0:
                    continue
                was = self.still.get(key)
                if was is None or was[:2] != (st.st_size, st.st_mtime):
                    # Not seen before: how long ago it was written counts as its quiet.
                    was = self.still[key] = (st.st_size, st.st_mtime, now if was else min(now, st.st_mtime))
                if now - was[2] < quiet or being_written(f):
                    continue
                try:
                    copied = self._one(f, st, d, to, src, have)
                except OSError as e:
                    # Gone, held or not to be read just now: tried again at the next look; the others go on.
                    if key not in self.failed:
                        self.failed.add(key)
                        log.warning("copies: %s is not copied yet: %s", f.name, e)
                    continue
                self.failed.discard(key)
                if copied:
                    n += 1
                elif key in self.said:
                    return n  # no room: said, and tried again later
                done[key] = [st.st_size, st.st_mtime]
                state[game] = done
                self._save(state)
        # What the game deleted meanwhile is not remembered for ever. Only where its folder can be seen.
        gone = [k for k in done if k not in there and Path(k).parent.is_dir()]
        if gone:
            state[game] = {k: v for k, v in done.items() if k not in gone}
            self._save(state)
        if n:
            log.info("copies: %d replay file(s) of %s kept in %s", n, game, to)
        return n

    def _kept(self, f0: Path, digest_: str, size: int, folders: list[Path], src: Source) -> bool:
        """The same content lies in one of the folders, as a file of its own."""
        for d in folders:
            for f in files_in(d, src, deep=True):
                try:
                    st = f.stat()
                    if st.st_size != size:
                        continue
                    k = self._digests.get(str(f))
                    if k is None or k[:2] != (st.st_size, st.st_mtime):
                        k = self._digests[str(f)] = (st.st_size, st.st_mtime, digest(f))
                    if k[2] == digest_ and not _same(f, f0):
                        return True
                except OSError:
                    continue
        return False

    def _one(self, f: Path, st: os.stat_result, root: Path, to: Path, src: Source, have: list[Path]) -> bool:
        """One file copied and compared; False when it is kept already, or there is no room (`said`)."""
        sum_ = digest(f)
        if self._kept(f, sum_, st.st_size, [to, *have], src):
            self.said.discard(str(f))
            return False
        dest = to / f.relative_to(root)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(dest.parent).free < st.st_size + SPARE:
            if str(f) not in self.said:
                self.said.add(str(f))
                log.warning("copies: not enough room in %s; %s is not copied yet", to, f.name)
            return False
        self.said.discard(str(f))
        dest = free_name(dest, st.st_mtime, any(fnmatch(f.name.lower(), x) for x in src.same_name))
        part = dest.with_name(dest.name + ".copy.part")  # a name of its own: the app copies to `<name>.part`
        try:
            h = hashlib.sha256()
            with open_shared(f) as a, open(part, "wb") as b:
                while x := a.read(1 << 20):
                    h.update(x)
                    b.write(x)
                b.flush()
                os.fsync(b.fileno())
            now = f.stat()
            # What was written and what lies there now are both the file that was looked at.
            if h.hexdigest() != sum_ or digest(part) != sum_ or (now.st_size, now.st_mtime) != (st.st_size, st.st_mtime):
                raise OSError(f"{f.name} changed while it was copied")
            os.utime(part, (st.st_mtime, st.st_mtime))
            _take(part, dest)
        finally:
            part.unlink(missing_ok=True)
        return True


def _take(part: Path, dest: Path) -> None:
    """Gives a copy its name, never over a file that got there meanwhile (the app may just have moved an original in)."""
    if os.name != "nt":  # Windows refuses it by itself
        try:
            os.link(part, dest)
            return
        except FileExistsError:
            raise
        except OSError:  # a drive without hard links
            if dest.exists():
                raise FileExistsError(str(dest)) from None
    os.rename(part, dest)


def free_name(p: Path, mtime: float, timed: bool) -> Path:
    """The file's own name; with its time when the game gives every battle the same one, or the name is taken."""
    if not timed and not p.exists():
        return p
    stem = f"{p.stem} {time.strftime('%Y-%m-%d %H-%M-%S', time.localtime(mtime))}"
    k = 0
    while True:
        q = p.with_name(f"{stem}{f' ({k})' if k else ''}{p.suffix}")
        if not q.exists():
            return q
        k += 1
