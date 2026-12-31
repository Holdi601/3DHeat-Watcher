"""Converting switched off: nothing is converted, the window says what waits, and switching it on takes that in too."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from heat3d_watch import cli, config, games, games_page as page, held
from heat3d_watch.adapters import load, replays
from heat3d_watch.app import library
from heat3d_watch.watcher import Watcher
from test_games import folder, say  # noqa: F401


@pytest.fixture
def world(folder, tmp_path, monkeypatch):  # noqa: F811
    """A watcher with a folder of replays for CS2 and War Thunder, one old replay in each; `made`: what was converted."""
    made: list[str] = []
    dirs = {"cs2-demos": tmp_path / "cs2", "warthunder-replays": tmp_path / "wt"}
    for a in load().values():
        monkeypatch.setattr(type(a), "missing", lambda self: None)
    for d in dirs.values():
        d.mkdir()
    replay(dirs["cs2-demos"] / "old.dem", 9000)
    replay(dirs["warthunder-replays"] / "old.wrpl", 9000)
    w = Watcher(config.Settings())
    for id, a in w.adapters.items():
        if id in games.QUEUED:
            monkeypatch.setattr(type(a), "folders", lambda self, ctx: [dirs[self.id]] if self.id in dirs else [])
            monkeypatch.setattr(type(a), "convert", lambda self, path, ctx: made.append(path.name))
    monkeypatch.setattr("heat3d_watch.adapters.replays.SETTLE_SECONDS", 0.0)
    monkeypatch.setattr(held, "EVERY", 0.0)
    w.made, w.dirs = made, dirs
    yield w
    for r in w.active.values():
        r.stop()


def replay(p: Path, age: float) -> Path:
    p.write_bytes(b"replay " + p.name.encode())
    t = time.time() - age
    os.utime(p, (t, t))
    return p


def look(w: Watcher) -> dict:
    w.library({}, once=True)
    return {g: h["count"] for g, h in held.report().items()}


def converted(w: Watcher, n: int) -> list[str]:
    """The adapters the watcher runs now, let run until `n` replays came out (or a while passed)."""
    from heat3d_watch.adapters import Context

    ctx = Context(w.settings, w.settings.data_dir)
    on = [w.adapters[i] for i in w.wanted({}) if i in w.dirs]
    for a in on:
        a.start(ctx)
    end = time.time() + 8
    while time.time() < end and (len(w.made) < n or n == 0):
        for a in on:
            a.poll(ctx)
        time.sleep(0.02)
        if n == 0 and time.time() > end - 7.5:
            break
    for a in on:
        a.stop(ctx)
    return sorted(w.made)


def test_off_converts_nothing_and_says_what_waits(world):
    assert look(world) == {}  # the first look notes what is there: old replays are not new
    replay(world.dirs["cs2-demos"] / "a.dem", 60)
    replay(world.dirs["cs2-demos"] / "b.dem", 30)
    replay(world.dirs["warthunder-replays"] / "c.wrpl", 20)
    assert look(world) == {"cs2": 2, "warthunder": 1}
    assert converted(world, 0) == []
    words = page.waiting_words(held.report(), {"cs2": "Counter-Strike 2", "warthunder": "War Thunder"})
    assert words == ("3 new replays are not converted, because converting is switched off: "
                     "Counter-Strike 2 (2), War Thunder (1).")


@pytest.mark.parametrize("answered", (False, True))
def test_on_for_every_game_takes_in_what_waited(world, answered):
    if answered:
        library.change({"setupDone": True})
    look(world)
    replay(world.dirs["cs2-demos"] / "a.dem", 60)
    replay(world.dirs["warthunder-replays"] / "c.wrpl", 20)
    look(world)
    held.switch(True, every=True)
    assert games.Rules().rule("wows")["convert"] and look(world) == {}
    assert converted(world, 2) == ["a.dem", "c.wrpl"]
    assert held.where() == str(config.load().data_dir / "sessions")
    # The games follow the default again, nothing is left as a game's own setting.
    assert not games.Rules().rule("cs2")["own"]
    held.switch(False)
    replay(world.dirs["cs2-demos"] / "d.dem", 10)
    assert look(world) == {"cs2": 1} and converted(world, 0) == ["a.dem", "c.wrpl"]


def test_on_for_one_game(world):
    look(world)
    replay(world.dirs["cs2-demos"] / "a.dem", 60)
    replay(world.dirs["warthunder-replays"] / "c.wrpl", 20)
    look(world)
    held.switch(True, "cs2")
    assert look(world) == {"warthunder": 1}
    assert converted(world, 1) == ["a.dem"]
    assert not library.read().get("setupDone")  # the question about the folder stays open
    # A game somebody switched off itself stays off with the default, and comes on with "every game".
    held.switch(False, "warthunder")
    held.switch(True)
    assert held.report().keys() == {"warthunder"} and games.Rules().game("cs2")["convert"] is True
    held.switch(True, every=True)
    assert converted(world, 2) == ["a.dem", "c.wrpl"]


def test_what_the_app_s_queue_took_does_not_wait_afterwards(world, folder, monkeypatch):  # noqa: F811
    look(world)
    say(folder)
    library.change({"setupDone": True, "replays": {"default": {"convert": True}}})
    look(world)
    replay(world.dirs["cs2-demos"] / "by-the-app.dem", 5)
    look(world)
    held.switch(False)
    assert look(world) == {}
    time.sleep(0.05)
    replay(world.dirs["cs2-demos"] / "later.dem", -1)
    monkeypatch.setattr(replays, "SETTLE_SECONDS", -5.0)  # (its date lies ahead, so nothing here waits a second)
    assert look(world) == {"cs2": 1}
    library.change({"replays": {"default": {"convert": True}}})
    assert held.where("cs2") == held.where() == str(config.load().data_dir / "sessions")  # no library folder was given
    library.change({"outputDir": str(folder / "Matches")})
    assert held.where() == str(folder / "Matches")


def test_nothing_is_said_without_a_converter_or_for_a_game_not_watched(world, monkeypatch):
    look(world)
    replay(world.dirs["cs2-demos"] / "a.dem", 60)
    assert look(world) == {"cs2": 1}
    library.change({"replays": {"games": {"cs2": {"watch": False}}}})
    assert held.report() == {} and look(world) == {}
    library.change({"replays": {"games": {"cs2": {"watch": None}}}})
    for a in load().values():
        monkeypatch.setattr(type(a), "missing", lambda self: "not installed")
    replay(world.dirs["warthunder-replays"] / "c.wrpl", 5)
    assert look(world) == {}


def test_the_answer_to_the_question_takes_in_what_waited(world, tmp_path):
    look(world)
    replay(world.dirs["cs2-demos"] / "a.dem", 60)
    look(world)
    page.choose(None, True)
    assert library.read()["setupDone"] and converted(world, 1) == ["a.dem"]


def test_the_command(world, capsys):
    look(world)
    replay(world.dirs["cs2-demos"] / "a.dem", 60)
    look(world)
    assert cli.main(["convert"]) == 0
    out = capsys.readouterr().out
    assert "convert cs2 --on" in out and "wot" in out
    assert cli.main(["convert", "cs2", "--on"]) == 0
    assert "sessions" in capsys.readouterr().out
    assert cli.main(["convert", "chess"]) == 2
    assert converted(world, 1) == ["a.dem"]
    assert cli.main(["convert", "--off"]) == 0 and not games.Rules().rule("cs2")["convert"]


def test_the_window_offers_it_with_the_question_open_and_put_off(world):
    tk = pytest.importorskip("tkinter")
    from heat3d_watch.app import gui, update
    from heat3d_watch.standalone_spec import SPEC

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()

    def widgets(w):
        yield w
        for c in w.winfo_children():
            yield from widgets(c)

    def texts(v):
        return [str(w.cget("text")) for w in widgets(v.box) if "text" in w.keys()]

    def press(v, text):
        next(w for w in widgets(v.box) if "text" in w.keys() and str(w.cget("text")) == text).invoke()

    try:
        look(world)
        replay(world.dirs["cs2-demos"] / "a.dem", 60)
        replay(world.dirs["warthunder-replays"] / "c.wrpl", 5)
        look(world)
        app = gui.App(root, SPEC, update.Target(SPEC.repo, SPEC.id, SPEC.name, SPEC.version), gui.Model(SPEC), check_updates=False)
        assert isinstance(app.own_view, page.Question) and any("switched off" in t for t in texts(app.own_view))
        press(app.own_view, "Not now")
        app.show("own:games")
        v = app.own_view
        sessions = str(config.load().data_dir / "sessions")
        assert isinstance(v, page.Games) and any("switched off" in t for t in texts(v)) and any(sessions in t for t in texts(v))
        press(v, "Switch on")  # the first row's own button: one game
        assert len(held.report()) == 1 and not library.read().get("setupDone")
        assert sessions in app.flash_label.cget("text")
        press(v, "Switch on for every game")
        assert held.report() == {} and not any("switched off" in t for t in texts(v))
        assert converted(world, 2) == ["a.dem", "c.wrpl"]
        press(v, "Choose a folder")
        assert isinstance(app.own_view, page.Question)
    finally:
        root.destroy()
