"""Safety copies of replays a game deletes by itself (made-up folders; the game's own files are never touched)."""

import os
import sys
import time
from pathlib import Path

import pytest

from heat3d_watch import cli, copies, games
from heat3d_watch.app import library


@pytest.fixture
def world(monkeypatch, tmp_path):
    """Two installs of World of Warships, a Rainbow Six folder, and a library."""
    a, b, r6 = tmp_path / "one" / "replays", tmp_path / "two" / "replays", tmp_path / "MatchReplay"
    for d in (a, b, r6):
        d.mkdir(parents=True)
    src = dict(copies.SOURCES)
    src["wows"] = copies.Source(lambda: [a, b], "*.wowsreplay", ("worldofwarships64.exe",), keeps=30)
    src["wot"] = copies.Source(lambda: [tmp_path / "wot"], "*.wotreplay", (), same_name=("replay_last_battle.*",))
    src["warthunder"] = copies.Source(lambda: [], "*.wrpl", ())
    src["r6"] = copies.Source(lambda: [r6], "*.rec", ("rainbowsix.exe",), keeps=12, rounds=True)
    monkeypatch.setattr(copies, "SOURCES", src)
    library.change({"setupDone": True, **library.root_patch(tmp_path / "Library")})
    return a, b, r6, tmp_path / "Library" / "Originals"


def put(p: Path, text: str, ago: float = 3600) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    os.utime(p, (time.time() - ago,) * 2)
    return p


def names(d: Path) -> list[str]:
    return sorted(str(p.relative_to(d)).replace("\\", "/") for p in d.rglob("*") if p.is_file())


def test_off_until_asked_for(world, tmp_path):
    a, _b, _r6, to = world
    put(a / "one.wowsreplay", "battle 1")
    c = copies.Copies(tmp_path / "data")
    c.step(games.Rules(), set(), wait=True)
    assert not to.exists()
    library.change({"replays": {"default": {"copy": True}}})  # the one change that turns it on
    c.step(games.Rules(), set(), wait=True)
    assert names(to) == ["World of Warships/one.wowsreplay"]
    # Not where the user switched the game off, or wants its originals gone.
    for rule in ({"watch": False}, {"after": "delete"}, {"copy": False}):
        library.change({"replays": {"games": {"wows": {"watch": None, "after": None, "copy": None}}}})
        library.change({"replays": {"games": {"wows": rule}}})
        put(a / "two.wowsreplay", "battle 2")
        c.step(games.Rules(), set(), wait=True)
        assert names(to) == ["World of Warships/one.wowsreplay"], rule


def test_copied_never_moved_and_the_copy_outlives_the_game_s_file(world, tmp_path):
    a, b, _r6, to = world
    f = put(a / "one.wowsreplay", "battle 1")
    g = put(b / "two.wowsreplay", "battle 2")
    before = f.stat()
    c = copies.Copies(tmp_path / "data")
    assert c.look("wows") == 2
    kept = to / "World of Warships" / "one.wowsreplay"
    assert kept.read_text() == "battle 1" and kept.stat().st_mtime == pytest.approx(before.st_mtime, abs=2)
    assert f.read_text() == "battle 1" and f.stat().st_mtime == before.st_mtime and g.exists()
    f.unlink()  # the game makes room
    assert c.look("wows") == 0 and kept.is_file()
    assert "one.wowsreplay" not in (tmp_path / "data" / "state" / "replay-copies.json").read_text()


def test_the_running_battle_is_left_alone(world, tmp_path):
    a, _b, _r6, to = world
    put(a / "temp.wowsreplay", "still played")
    f = put(a / "new.wowsreplay", "just written", ago=0)
    c, now = copies.Copies(tmp_path / "data"), f.stat().st_mtime
    running = {"worldofwarships64.exe"}
    assert c.look("wows", now=now + 5) == 0
    assert c.look("wows", running=running, now=now + 30) == 0, "longer while the game runs"
    f.write_text("just written, and more")
    os.utime(f, (now + 40, now + 40))
    assert c.look("wows", running=running, now=now + 70) == 0, "it grew: the waiting starts again"
    assert c.look("wows", running=running, now=now + 131) == 1
    assert names(to) == ["World of Warships/new.wowsreplay"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows says who writes")
def test_a_file_held_for_writing_waits_and_the_game_may_delete_while_it_is_read(world, tmp_path):
    a, _b, _r6, to = world
    f = put(a / "one.wowsreplay", "battle 1")
    c = copies.Copies(tmp_path / "data")
    with open(f, "r+b"):
        assert copies.being_written(f) and c.look("wows") == 0
    assert not copies.being_written(f)
    with copies.open_shared(f) as h:
        f.unlink()
        assert h.read() == b"battle 1"


def test_no_battle_twice(world, tmp_path):
    a, b, _r6, to = world
    put(a / "one.wowsreplay", "battle 1")
    put(b / "one again.wowsreplay", "battle 1")  # the same file in the other install
    put(a / "mine.wowsreplay", "battle 2")
    put(a / "third.wowsreplay", "battle 3")
    put(tmp_path / "by hand" / "steam" / "renamed.wowsreplay", "battle 2")
    c = copies.Copies(tmp_path / "data")
    assert c.look("wows", [tmp_path / "by hand"]) == 2
    assert names(to) == ["World of Warships/one.wowsreplay", "World of Warships/third.wowsreplay"]
    # Another start of the watcher knows it, also without its own notes.
    assert copies.Copies(tmp_path / "data").look("wows", [tmp_path / "by hand"]) == 0
    assert copies.Copies(tmp_path / "elsewhere").look("wows", [tmp_path / "by hand"]) == 0
    # A copy the user deletes stays deleted.
    (to / "World of Warships" / "third.wowsreplay").unlink()
    assert copies.Copies(tmp_path / "data").look("wows", [tmp_path / "by hand"]) == 0


def test_the_same_name_for_another_battle(world, tmp_path):
    a, b, _r6, to = world
    put(a / "one.wowsreplay", "battle 1")
    put(b / "one.wowsreplay", "battle 2")
    c = copies.Copies(tmp_path / "data")
    assert c.look("wows") == 2
    assert sorted(p.read_text() for p in (to / "World of Warships").iterdir()) == ["battle 1", "battle 2"]
    # World of Tanks writes the last battle over the one before.
    f = put(tmp_path / "wot" / "replay_last_battle.wotreplay", "tanks 1", ago=7200)
    assert c.look("wot") == 1
    put(f, "tanks 2")
    assert c.look("wot") == 0, "changed just now: it must be quiet first"
    assert c.look("wot", now=time.time() + 11) == 1
    assert sorted(p.read_text() for p in (to / "World of Tanks").iterdir()) == ["tanks 1", "tanks 2"]


def test_a_match_of_several_rounds(world, tmp_path):
    _a, _b, r6, to = world
    for k in (1, 2):
        put(r6 / "Match-1" / f"Match-1-R0{k}.rec", f"round {k}")
    c = copies.Copies(tmp_path / "data")
    assert c.look("r6") == 2
    put(r6 / "Match-1" / "Match-1-R03.rec", "round 3")
    assert c.look("r6") == 1
    assert names(to) == [f"Rainbow Six Siege/Match-1/Match-1-R0{k}.rec" for k in (1, 2, 3)]


def test_no_room_is_said_and_tried_again(world, tmp_path, monkeypatch):
    from collections import namedtuple

    a, _b, _r6, to = world
    put(a / "one.wowsreplay", "battle 1")
    c = copies.Copies(tmp_path / "data")
    with monkeypatch.context() as m:
        m.setattr(copies.shutil, "disk_usage", lambda p: namedtuple("u", "total used free")(9, 9, 0))
        assert c.look("wows") == 0 and names(to) == []
    assert c.look("wows") == 1 and names(to) == ["World of Warships/one.wowsreplay"]


def test_a_copy_that_breaks_off_leaves_nothing(world, tmp_path, monkeypatch):
    a, _b, _r6, to = world
    put(a / "one.wowsreplay", "battle 1")
    c = copies.Copies(tmp_path / "data")
    with monkeypatch.context() as m:
        m.setattr(copies.os, "fsync", lambda fd: (_ for _ in ()).throw(OSError("the drive is gone")))
        assert c.look("wows") == 0
    assert names(to) == []
    assert c.look("wows") == 1


def test_the_numbers_and_the_command(world, tmp_path, capsys):
    from heat3d_watch import games_page as page
    from heat3d_watch.adapters import load

    a, *_ = world
    put(a / "one.wowsreplay", "battle 1")
    put(tmp_path / "by hand" / "x.wowsreplay", "battle 1")
    row = next(g for g in games.listed(load().values()) if g["id"] == "wows")
    assert row["copies"]["files"] == 1 and row["copies"]["copies"] == 0 and row["copies"]["keeps"] == 30
    assert "newest 30" in page.copy_words(row["copies"])[1]
    assert all("copies" not in g for g in games.listed(load().values()) if g["id"] in ("il2", "dcs", "cs2"))
    assert cli.main(["copies", "wows", "--on", "--have", str(tmp_path / "by hand"), "--now"]) == 0
    assert "wows        on" in capsys.readouterr().out
    assert copies.report("wows")["copies"] == 0, "it lies in the folder the user named"
    put(a / "two.wowsreplay", "battle 22")
    assert cli.main(["copies", "--now"]) == 0
    assert copies.report("wows")["copies"] == 1 and copies.report("wows")["copiesBytes"] == 9
    assert cli.main(["copies", "wows", "--off"]) == 0
    assert not games.Rules().rule("wows")["copy"] and games.Rules().game("wows")["have"]
    assert cli.main(["copies", "chess"]) == 2


def test_one_file_that_cannot_be_read_does_not_hold_up_the_others(world, tmp_path, monkeypatch):
    a, _b, _r6, to = world
    for k in "123":
        put(a / f"{k}.wowsreplay", f"battle {k}")
    real = copies.digest

    def digest(p: Path) -> str:
        if p.name == "1.wowsreplay":
            raise PermissionError(13, "not allowed", str(p))
        return real(p)

    monkeypatch.setattr(copies, "digest", digest)
    c = copies.Copies(tmp_path / "data")
    assert c.look("wows") == 2
    assert names(to) == ["World of Warships/2.wowsreplay", "World of Warships/3.wowsreplay"]
    monkeypatch.setattr(copies, "digest", real)  # it can be read again: made up for
    assert c.look("wows") == 1


def test_a_file_that_got_there_meanwhile_is_not_written_over(world, tmp_path, monkeypatch):
    a, _b, _r6, to = world
    put(a / "one.wowsreplay", "battle 1")
    dest = to / "World of Warships" / "one.wowsreplay"
    fsync = os.fsync

    def slow(fd):
        put(dest, "an original the app just moved in")
        put(dest.with_name("one.wowsreplay.part"), "what the app copies")
        return fsync(fd)

    c = copies.Copies(tmp_path / "data")
    with monkeypatch.context() as m:
        m.setattr(copies.os, "fsync", slow)
        assert c.look("wows") == 0
    assert dest.read_text() == "an original the app just moved in"
    assert dest.with_name("one.wowsreplay.part").read_text() == "what the app copies"
    assert c.look("wows") == 1
    assert dest.read_text() == "an original the app just moved in"
    assert len(names(to)) == 3 and any(p.read_text() == "battle 1" for p in dest.parent.iterdir())


def test_the_game_s_own_folder_does_not_count_as_a_copy(world, tmp_path):
    a, _b, _r6, to = world
    put(a / "one.wowsreplay", "battle 1")
    assert copies.Copies(tmp_path / "data").look("wows", have=[a]) == 1
    assert names(to) == ["World of Warships/one.wowsreplay"]
