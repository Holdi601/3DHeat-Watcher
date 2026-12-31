"""The window's start page: whether it watches, what it caught last, what needs the user."""

from __future__ import annotations

import time

import pytest

from heat3d_watch import config, db, games_page, home_page
from heat3d_watch.app import library


def caught(id: str, game: str, adapter: str, started: float, seconds: float = 600, positions: int = 0):
    d = config.load().data_dir
    con = db.connect(d)
    con.execute("INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?)", (id, game, adapter, started, started + seconds, seconds, str(d), 1, positions, 0, None))
    con.commit()
    con.close()


def test_the_last_recording_is_a_game_s_and_the_newest():
    d = config.load().data_dir
    assert home_page.last(d) is None
    caught("a", "Counter-Strike 2", "cs2-demos", 1000)
    caught("b", "Dota 2", "dota-replays", 5000, positions=26413)
    caught("c", "Steam", "steam-stats", 9000)
    r = home_page.last(d)
    assert r["game"] == "Dota 2" and r["positions"] == 26413
    now = time.mktime((2026, 3, 1, 12, 0, 0, 0, 0, -1))
    at = lambda *t: home_page.when(time.mktime((*t, 0, 0, 0, -1)), now)  # noqa: E731
    assert at(2026, 3, 1, 9, 5) == "today, 09:05" and at(2026, 2, 28, 23, 0) == "yesterday, 23:00" and at(2026, 2, 27, 8, 0) == "2026-02-27, 08:00"
    assert home_page.what({"started": now, "seconds": 2040, "positions": 1200}, now) == "today, 12:00  ·  34 min  ·  1,200 positions"
    assert home_page.what({"started": now, "seconds": 5, "positions": 0}, now) == "today, 12:00"


def test_the_start_page_says_how_it_stands(monkeypatch):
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

    def texts():
        return [str(w.cget("text")) for w in widgets(app.body) if "text" in w.keys() and str(w.cget("text"))]

    def named(text):
        return next(w for w in widgets(app.body) if "text" in w.keys() and str(w.cget("text")) == text)

    def press(text):
        named(text).invoke()

    def click(text):
        root.deiconify()  # Tk gives no event to a window that is not there
        root.update()
        named(text).event_generate("<Button-1>")

    try:
        app = gui.App(root, SPEC, update.Target(SPEC.repo, SPEC.id, SPEC.name, SPEC.version), gui.Model(SPEC), check_updates=False)
        assert isinstance(app.own_view, games_page.Question)
        app.own_view.later()
        assert "Not watching" in texts() and "Start watching" in texts() and "Choose a folder" in texts() and "Nothing. Just play." not in texts() and "Pause" not in texts()
        assert any(t.startswith("Nothing yet") for t in texts()) and "A watcher started elsewhere" not in texts()
        library.change({"setupDone": True})
        caught("a", "Counter-Strike 2", "cs2-demos", time.time() - 900)
        v = app.own_view
        assert v.stamp() != v.seen  # its next look shows it
        v.redraw()
        # Converting is off: the one thing that needs the user, with its switch, until they say it is meant so.
        assert "New matches are not converted." in texts() and "Counter-Strike 2" in texts()
        click("Leave it so")
        assert "New matches are not converted." not in texts() and home_page.load_settings(SPEC.id)[home_page.OFF_IS_FINE]
        # Nothing is asked and nothing watches: "just play" would be wrong.
        assert "WHAT NEEDS YOU" not in texts() and "Nothing. Just play." not in texts()
        home_page.save_settings(SPEC.id, {})
        v.redraw()
        press("Switch on")
        assert "New matches are not converted." not in texts() and games_page.games.Rules().converting() is True
        app.flash("")
        # No walk through steps here; the page has its own row on the left instead, the way back from the others.
        assert not app.steps_box.winfo_manager() and app.page_rows[""][1].cget("bg") == app.c("accent_fill")
        app.show("own:games")
        assert not app.steps_box.winfo_manager() and app.page_rows[""][1].cget("bg") == app.c("panel")
        app.run = {"kind": "task", "title": "x", "ended": 1.0}
        app.page = "done"
        assert app._steps_wanted()
        app.run = {}
        app.show("choose")
        v = app.own_view
        # The word of the moment stands inside the page, not under the window's frame.
        app.flash("It is done.", "good")
        assert "It is done." in texts() and not app.flash_label.cget("text")
        app.show("own:games")
        assert app.flash_label.cget("text") == "It is done."
        app.flash("")
        # Another watcher runs, without this window: it says so and can stop it.
        monkeypatch.setattr(home_page, "running", lambda data: 4711)
        started = []
        monkeypatch.setattr(app, "start_task", lambda t: started.append(t.id))
        app.show("choose")
        assert "Watching your games" in texts() and "Start watching" not in texts() and "Nothing. Just play." in texts()
        press("Pause")
        assert started == ["stop"] and app.paused()
        # Paused: it says so, and that it stays so.
        monkeypatch.setattr(home_page, "running", lambda data: 0)
        v = app.own_view
        assert v.stamp() != v.seen
        v.redraw()
        assert "Paused" in texts() and "Watch again" in texts() and "Nothing. Just play." not in texts() and any(t.startswith("Nothing is recorded. It stays paused") for t in texts())
        press("Watch again")
        assert started.pop() == "run"
        # Watching in this window: it began by itself, which is said beside the button that pauses it.
        app.proc, app.run = object(), {"kind": "live"}
        app.show("choose")
        assert any(t.startswith("It begins by itself when you open this window. Press Pause") for t in texts()) and "Pause" in texts()
        app.proc, app.run = None, {}
        app.show("choose")
        # A job with something to say first asks.
        asked = []
        monkeypatch.setattr(app, "ask", lambda title, *a: asked.append(title))  # no answer is a no
        job = next(t for t in SPEC.tasks if t.id == "ghpc-install")
        app.more_jobs(app.body, [job])
        click(job.label)
        assert started == ["stop"] and asked == [job.label]
    finally:
        root.destroy()


def test_the_dot_of_converting_is_green_only_when_it_is_on():
    from heat3d_watch import games, held
    from heat3d_watch.app import gui
    from heat3d_watch.standalone_spec import _converting

    def now():
        c = _converting(config.load())
        return c.label, gui.App._tone(c), c.ok

    assert games.Rules().converting() is False and now() == ("New replays are not converted", "faint", True)
    held.switch(True, "wot")
    assert games.Rules().converting() is None and now() == ("Some new replays are converted", "faint", True)
    held.switch(True, every=True)
    assert games.Rules().converting() is True and now() == ("New replays are converted", "good", True)
