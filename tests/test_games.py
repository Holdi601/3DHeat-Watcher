"""The rules per game in the watcher: what runs, who converts, and that a converted match still counts."""

import json
import os
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

from heat3d_watch import config, db, games
from heat3d_watch.adapters import Context, load
from heat3d_watch.app import library
from heat3d_watch.watcher import Watcher

FAKE_APP = """
import json, sys, pathlib
log = pathlib.Path(sys.argv[1])
log.write_text("started")
sys.stdin.read()
log.write_text("ended")
"""


@pytest.fixture
def folder(monkeypatch):
    monkeypatch.setattr("heat3d_watch.adapters.replays.steam_libraries", lambda: [])
    d = library.data_dir() / "library"
    d.mkdir(parents=True)
    return d


def say(folder: Path, installed: bool = True) -> Path:
    """The app as it leaves its word on this machine: where it is, and the games it can convert."""
    exe = folder / "3dheat-app"
    exe.write_bytes(b"app")
    (folder / "app.json").write_text(json.dumps({"exe": str(exe), "version": "1.0.0"}), encoding="utf-8")
    rows = [{"id": g, "name": n, "found": g == "cs2", "files": True, "folders": [], "waiting": 2 if g == "cs2" else 0,
             "converter": {"installed": installed}} for g, n in (("cs2", "Counter-Strike 2"), ("warthunder", "War Thunder"))]
    (folder / "games.json").write_text(json.dumps({"games": rows}), encoding="utf-8")
    return exe


def watcher(monkeypatch) -> Watcher:
    for a in load().values():  # no converter of this machine decides a test
        monkeypatch.setattr(type(a), "missing", lambda self: None)
    return Watcher(config.Settings())


def test_every_adapter_has_a_game_or_is_none():
    ids = set(load())
    assert set(games.GAME_OF) <= ids and set(games.NO_GAME) <= ids and set(games.QUEUED) <= ids
    from heat3d_watch.adapters.replays import RECORD

    assert set(RECORD) == set(games.QUEUED)


def test_a_game_switched_off_is_not_watched_and_the_others_are(folder, monkeypatch):
    w = watcher(monkeypatch)
    library.change({"replays": {"default": {"convert": True}}})
    procs = {"cs2.exe": (1, None), "dcs.exe": (2, None)}
    assert {"cs2-gsi", "dcs", "tacview-realtime", "cs2-demos"} <= set(w.wanted(procs))
    library.change({"replays": {"games": {"cs2": {"watch": False}}}})
    now = set(w.wanted(procs))
    assert not {"cs2-gsi", "cs2-demos"} & now and {"dcs", "steam-stats"} <= now
    # Everything off but one game.
    library.change({"replays": {"default": {"watch": False}, "games": {"cs2": {"watch": True}}}})
    now = set(w.wanted(procs))
    assert {"cs2-gsi", "steam-stats"} <= now and "dcs" not in now


def test_who_converts(folder, monkeypatch):
    w = watcher(monkeypatch)
    # Off is off, also while nobody answered the library question; League's own reader converts nothing and runs.
    now = set(w.wanted({}))
    assert not set(games.QUEUED) & now and "lol-replays" in now
    # On without the answer: the app's queue does not run yet, so the watcher converts everything itself.
    library.change({"replays": {"default": {"convert": True}}})
    say(folder)
    w.queued = games.queue_reads()
    assert w.queued == {"cs2", "warthunder"}
    assert {"cs2-demos", "warthunder-replays"} <= set(w.wanted({}))
    assert not w.rules.queue_wanted(w.queued)
    # Answered, converting on: the app's queue has them; a game it cannot read stays with the watcher.
    library.change({"setupDone": True, "replays": {"default": {"convert": True}}})
    now = set(w.wanted({}))
    assert not {"cs2-demos", "warthunder-replays"} & now and {"squad-demos", "lol-replays"} <= now
    assert w.rules.queue_wanted(w.queued)
    # Off: nobody converts, League's own reader (it converts nothing) goes on.
    library.change({"replays": {"default": {"convert": False}}})
    now = set(w.wanted({}))
    assert not set(games.QUEUED) & now and "lol-replays" in now
    assert not w.rules.queue_wanted(w.queued)
    # Without the app the watcher converts itself.
    library.change({"replays": {"default": {"convert": True}}})
    (folder / "app.json").unlink()
    w.queued = games.queue_reads()
    assert set(games.QUEUED) <= set(w.wanted({}))


def test_an_open_app_needs_no_companion(folder):
    (folder / "run").mkdir()
    assert not games.app_is_open()
    p = folder / "run" / "app.lock"
    p.write_bytes(b"")
    assert not games.app_is_open()
    hold = subprocess.Popen([sys.executable, "-c", (
        "import sys\nf = open(sys.argv[1], 'r+b')\n"
        "if sys.platform == 'win32':\n    import msvcrt; msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)\n"
        "else:\n    import fcntl; fcntl.flock(f, fcntl.LOCK_EX)\n"
        "print('held', flush=True); sys.stdin.read()"), str(p)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert hold.stdout.readline().strip() == b"held"
    assert games.app_is_open()
    hold.communicate()
    assert not games.app_is_open()


def test_the_companion_ends_with_the_watcher(folder, tmp_path, monkeypatch):
    say(folder)
    log = tmp_path / "log"
    c = games.Companion()
    monkeypatch.setattr(c, "command", lambda: [sys.executable, "-c", FAKE_APP, str(log)])
    c.step(True)
    first = c.proc
    c.step(True)
    assert c.proc is first and c.running(), "one is enough"

    def until(text):
        end = time.monotonic() + 20
        while time.monotonic() < end and (not log.exists() or log.read_text() != text):
            time.sleep(0.05)
        return log.read_text()

    assert until("started") == "started"
    c.step(False)
    assert until("ended") == "ended"
    first.wait(20)
    assert c.proc is None


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows keeps a running program's file")
def test_a_copy_runs_so_the_app_can_be_updated(folder):
    exe = say(folder)
    app = exe.with_suffix(".exe")
    exe.rename(app)
    (folder / "app.json").write_text(json.dumps({"exe": str(app), "version": "0.3.0"}), encoding="utf-8")
    cmd = games.Companion().command()
    assert cmd == [str(folder / "run" / "3dheat-library.exe"), "--library-intake"] and Path(cmd[0]).read_bytes() == b"app"
    app.write_bytes(b"a newer app")
    os.utime(app, (1, 1_700_000_000))
    assert Path(games.Companion().command()[0]).read_bytes() == b"a newer app"


def container(p: Path) -> Path:
    import pyarrow as pa
    import pyarrow.parquet as pq

    t = p.parent / "t.parquet"
    pq.write_table(pa.table({"event": ["position", "position", "kill"]}), t)
    doc = {"match": "m", "map": "fake_map", "teams": ["A", "B"], "score": {"A": 13, "B": 7}, "rounds": [{}] * 20,
           "players": [{"steamid": "1", "name": "me", "team": "A", "kills": 21, "deaths": 9}]}
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("manifest.json", json.dumps({"format": "3dheat", "members": [
            {"name": "m.parquet", "role": "table"}, {"name": "m.match.json", "role": "match"}]}))
        z.write(t, "m.parquet")
        z.writestr("m.match.json", json.dumps(doc))
    t.unlink()
    return p


def test_a_match_the_app_converted_counts_once(folder, tmp_path, monkeypatch):
    monkeypatch.setattr("heat3d_watch.adapters.replays.signed_in_steam_ids", lambda: {"1"})
    m = container(tmp_path / "fake_map.3dheat")
    log = folder / "originals.jsonl"
    line = {"what": "kept", "game": "cs2", "replay": str(tmp_path / "gone.dem"), "matches": [str(m)], "job": 1}
    log.write_text(json.dumps(line) + "\n", encoding="utf-8")
    s = config.Settings()
    ctx, tail, rules = Context(s, s.data_dir), games.Tail(load()), games.Rules()
    assert tail.step(ctx, rules) == 0, "what was there before is not counted"
    with open(log, "a", encoding="utf-8") as f:
        for v in ({**line, "what": "deleting", "job": 2}, {**line, "what": "deleted", "job": 2}, {**line, "what": "failed", "job": 3},
                  {**line, "what": "moved", "picked": True, "job": None}):
            f.write(json.dumps(v) + "\n")
        f.write('{"what": "kept", "game": "cs2"')  # a line that is still being written
    assert tail.step(ctx, rules) == 1
    assert games.Tail(load()).step(ctx, rules) == 0
    con = db.connect(s.data_dir)
    try:
        rows = con.execute("SELECT key, value FROM stats").fetchall()
    finally:
        con.close()
    assert dict((r[0], r[1]) for r in rows)["kills"] in (21, 21.0, "21", "21.0")


def test_the_list_for_the_app(folder):
    games.tell(load().values(), {"iracingsim64dx11.exe": (1, None)})
    rows = {g["id"]: g for g in json.loads((folder / "watcher-games.json").read_text(encoding="utf-8"))["games"]}
    assert rows["iracing"]["found"] and not rows["elite"]["found"] and "steam-stats" not in rows
    assert rows["forza"]["name"] == "Forza Horizon and Forza Motorsport"
    games.tell(load().values(), {})
    rows = {g["id"]: g for g in json.loads((folder / "watcher-games.json").read_text(encoding="utf-8"))["games"]}
    assert rows["iracing"]["found"], "a game seen running once is on this computer"
    say(folder)
    first = games.rows(load().values())
    assert first[0]["id"] == "cs2" and first[0]["waiting"] == 2 and len(first) > 25


def test_replays_from_before_the_switch_are_left_alone(folder, tmp_path):
    """Converting switched on later: what the game wrote while it was off is not new."""
    a = load()["squad-demos"]
    d = tmp_path / "demos"
    d.mkdir()
    s = config.Settings(replay_folders={a.id: [str(d)]})
    ctx = Context(s, s.data_dir)
    a.start(ctx)
    try:
        old = d / "old.replay"
        old.write_bytes(b"x")
        os.utime(old, (time.time() - 3600,) * 2)
        library.change({"setupDone": True, "replays": {"games": {"squad": {"convert": True}}}})
        a.poll(ctx)
        assert str(old) in a._seen and not a._pending
    finally:
        a.stop(ctx)


# ---------------------------------------------------------------------- the page


def test_the_answer_and_the_words(folder, tmp_path):
    from heat3d_watch import games_page as page

    assert page.first()
    assert page.problem("library") and page.problem(tmp_path.anchor) and page.problem(str(tmp_path / "steamapps" / "x"))
    assert page.problem(str(tmp_path / "New")) is None and "GB free" in page.about(str(tmp_path / "New"))
    library.change({"outputDir": str(tmp_path / "old")})
    page.choose(str(tmp_path / "My library"), True)
    s = library.read()
    assert not page.first() and s["root"] == str(tmp_path / "My library") and (tmp_path / "My library" / "Levels").is_dir()
    assert s["previous"] == {"folders": {"outputDir": str(tmp_path / "old")}, "byId": True}
    r = library.rule(s["replays"], "cs2")
    assert r["convert"] and r["after"] == "keep" and r["since"]
    assert page.words(r, True) == "new replays converted, originals stay"
    library.change(page.patch_of("cs2", "after", "delete"))
    assert library.rule(library.read()["replays"], "cs2")["deleteSince"]
    library.change(page.patch_of(None, "after", "delete"))
    assert library.rule(library.read()["replays"], "dota2")["after"] == "keep", "deleting is never a default"
    library.change(page.back_to_default("cs2"))
    assert library.rule(library.read()["replays"], "cs2")["after"] == "keep"


def test_a_game_without_its_converter_says_so(folder, monkeypatch):
    """Without the app and without a converter nothing is converted, and the page must not say it is."""
    from heat3d_watch import games_page as page

    adapters = list(load().values())
    lacks = {"wows-replays", "cs2-demos"}
    for a in adapters:
        monkeypatch.setattr(type(a), "missing", lambda self: "not installed" if self.id in lacks else None)
    library.change({"setupDone": True, "replays": {"default": {"convert": True}}})
    rule = library.rule(library.read()["replays"], "wows")
    said = {g["id"]: page.words(rule, g["files"], g["ready"]) for g in games.rows(adapters)}
    assert said["wows"] == said["cs2"] == "converter not installed, new replays are not converted"
    assert said["wot"] == "new replays converted, originals stay" and said["iracing"] == "recorded while you play"
    assert set(page.CONVERTERS) == {games.game_of(a) for a in adapters if a.id in games.QUEUED}, "each says where to get it"
    say(folder)  # the app has Counter-Strike's
    assert {g["id"]: g["ready"] for g in games.rows(adapters)}["cs2"]
    say(folder, installed=False)
    assert not {g["id"]: g["ready"] for g in games.rows(adapters)}["cs2"]


def test_a_nearly_full_drive_and_the_one_with_room(folder, tmp_path, monkeypatch):
    from collections import namedtuple

    from heat3d_watch import games_page as page

    use, gb = namedtuple("use", "total used free"), 1 << 30
    old = tmp_path / "old"
    old.mkdir()
    library.change({"levelsDir": str(old)})
    monkeypatch.setattr(page.shutil, "disk_usage", lambda p: use(894 * gb, 838 * gb, 56 * gb) if Path(p) == old else use(3700 * gb, 2964 * gb, 736 * gb))
    assert page.full_folders() == [old] and not page.nearly_full(tmp_path)
    assert "because it has the most room: 736 GB free" in page.about(str(tmp_path / "x"), True)
    assert "most room" not in page.about(str(tmp_path / "x"))

    tk = pytest.importorskip("tkinter")
    from heat3d_watch.app import gui, update
    from heat3d_watch.standalone_spec import SPEC

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    try:
        (folder / "library.sqlite").write_bytes(b"")
        monkeypatch.setattr(page, "suggestion", lambda: (tmp_path / "3DHeat Library", True))
        app = gui.App(root, SPEC, update.Target(SPEC.repo, SPEC.id, SPEC.name, SPEC.version), gui.Model(SPEC), check_updates=False)
        assert app.own_view.kind.get() == "root", "the drive with room is ticked"
        monkeypatch.setattr(page, "full_folders", list)
        assert page.Question(app).kind.get() == "existing"
    finally:
        root.destroy()


def test_keeping_the_old_folders(folder):
    from heat3d_watch import games_page as page

    page.choose(None, False)
    s = library.read()
    assert s["setupDone"] and "root" not in s and not library.rule(s["replays"], "cs2")["convert"]


def test_the_page_draws_and_follows_the_other_window(folder, tmp_path, monkeypatch):
    tk = pytest.importorskip("tkinter")
    from heat3d_watch import games_page as page
    from heat3d_watch.app import gui, update
    from heat3d_watch.standalone_spec import SPEC

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    try:
        say(folder)
        app = gui.App(root, SPEC, update.Target(SPEC.repo, SPEC.id, SPEC.name, SPEC.version), gui.Model(SPEC), check_updates=False)
        assert app.page == "own:games" and isinstance(app.own_view, page.Question)
        app.own_view.kind.set("existing")
        app.own_view.done()
        v = app.own_view
        assert isinstance(v, page.Games)
        for g in ("cs2", "iracing", "wows"):
            v.open_row = g
            v.redraw()
        # The app's window changes a rule; this one shows it at its next look.
        library.change({"replays": {"games": {"cs2": {"watch": False}}}})
        assert v.stamp() != v.seen
        v.redraw()
        assert not v.rules.rule("cs2")["watch"]
        app.show("choose")
        app.show("own:games")
        app.toggle_theme()
        # No app, no converter: the open row says where to get it.
        (folder / "app.json").unlink()
        for a in load().values():
            monkeypatch.setattr(type(a), "missing", lambda self: "not installed")
        v = app.own_view
        v.open_row = "wows"
        v.redraw()

        def texts(w):
            yield from ([str(w.cget("text"))] if "text" in w.keys() else [])
            for c in w.winfo_children():
                yield from texts(c)

        shown = list(texts(v.box))
        assert "https://github.com/Holdi601/3DHeat-Ext-WoWs" in shown and not [t for t in shown if t.startswith("new replays converted")]
    finally:
        root.destroy()


def test_an_app_from_before_the_queue_is_as_none(folder, monkeypatch):
    exe = say(folder)
    assert games.app() == exe and games.queue_reads()
    for told in ({"version": "0.2.0"}, {}, {"version": None}):
        (folder / "app.json").write_text(json.dumps({"exe": str(exe), **told}), encoding="utf-8")
        assert games.app() is None and games.Companion().command() is None and games.queue_reads() == set()
    (folder / "app.json").write_text(json.dumps({"exe": str(exe), "version": "0.3.0"}), encoding="utf-8")
    assert games.app() == exe
    monkeypatch.setattr(games, "file_version", lambda p: "0.2.0")  # an older app was put back since
    assert games.app() is None


def test_opening_the_window_begins_once_the_user_has_answered(folder, monkeypatch):
    from heat3d_watch import cli
    from heat3d_watch.standalone_spec import SPEC

    assert SPEC.begin() == ""
    library.change({"setupDone": True})
    assert SPEC.begin() == "run"
    monkeypatch.setattr(cli, "running", lambda data: 4711)
    assert SPEC.begin() == ""  # a watcher runs already
    monkeypatch.setattr(cli, "running", lambda data: 0)
    library.change({"replays": {"default": {"watch": False}}})
    assert SPEC.begin() == ""


def test_a_test_writes_never_the_user_s_own_settings(tmp_path):
    from heat3d_watch.app import paths
    from heat3d_watch.config import load as settings

    for p in (paths.settings_file("heat3d-watcher"), paths.data_dir(), library.data_dir(), settings().data_dir):
        assert p.is_relative_to(tmp_path)
