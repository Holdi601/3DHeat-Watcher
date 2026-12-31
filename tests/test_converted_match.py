"""
What converters leave behind, in every form: loose files, loose files with extra tables beside the match's own, and
one `.3dheat` file; and the replays that did not work before 1.6.2 because of it.
"""

import json
import sys
import textwrap
import zipfile

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from heat3d_watch import converters, db
from heat3d_watch.adapters import load, replays
from heat3d_watch.adapters.base import Context
from heat3d_watch.config import Settings
from heat3d_watch.session import Session
from heat3d_watch.watcher import Watcher

DOC = {"match": "m", "map": "testmap", "players": []}
ROWS = {"event": ["position", "position", "death"], "x": [0.0, 1.0, 1.0]}

#: A stand-in converter writing one match in the form its first argument names.
FAKE = textwrap.dedent(
    """
    import json, sys, zipfile
    from pathlib import Path
    import pyarrow as pa, pyarrow.parquet as pq
    form = sys.argv[1]
    out = Path(sys.argv[sys.argv.index("-o") + 1])
    out = out if "convert" in sys.argv else out / "testmap"
    out.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table({"event": ["position", "position", "death"], "x": [0.0, 1.0, 1.0]}), out / "m.parquet")
    (out / "m.match.json").write_text(json.dumps({"match": "m", "map": "testmap", "players": []}), encoding="utf-8")
    if form != "loose":
        for side in ("a", "entities", "messages", "units"):  # each before or after the match's own table by name
            pq.write_table(pa.table({"id": [1]}), out / f"m.{side}.parquet")
    if form == "one":
        files = sorted(out.glob("m.*"))
        role = lambda n: {"m.parquet": "table", "m.match.json": "match"}.get(n, "sidecar")
        with zipfile.ZipFile(out / "m.3dheat", "w") as z:
            z.writestr("manifest.json", json.dumps({"members": [{"name": f.name, "role": role(f.name)} for f in files]}))
            for f in files:
                z.write(f, f.name)
        for f in files:
            f.unlink()
    print("ok")
    """
)
GAMES = {"cs2-demos": ".dem", "warthunder-replays": ".wrpl", "wot-replays": ".wotreplay", "wows-replays": ".wowsreplay",
         "squad-demos": ".replay", "dota-replays": ".dem", "deadlock-demos": ".dem"}


def container(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    table = pa.BufferOutputStream()
    pq.write_table(pa.table(ROWS), table)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("manifest.json", json.dumps({"members": [{"name": "m.units.parquet", "role": "units"}, {"name": "m.parquet", "role": "table"},
                                                            {"name": "m.match.json", "role": "match"}]}))
        z.writestr("m.parquet", table.getvalue().to_pybytes())
        z.writestr("m.match.json", json.dumps(DOC))


def only_meta(data):
    metas = list((data / "sessions").glob("*/*/meta.json"))
    assert len(metas) == 1
    return metas[0], json.loads(metas[0].read_text(encoding="utf-8"))


@pytest.mark.parametrize("form", ["loose", "extra", "one"])
@pytest.mark.parametrize("id", GAMES)
def test_every_game_reads_every_form_of_a_match(id, form, monkeypatch, tmp_path):
    script = tmp_path / "fake.py"
    script.write_text(FAKE, encoding="utf-8")
    a = load()[id]
    run = [sys.executable, str(script), form]
    if id == "cs2-demos":
        (tmp_path / "heat3d_cs2").mkdir()
        (tmp_path / "heat3d_cs2" / "__init__.py").write_text("", encoding="utf-8")
        (tmp_path / "heat3d_cs2" / "__main__.py").write_text(f"import sys\nsys.argv.insert(1, {form!r})\n" + FAKE, encoding="utf-8")
        monkeypatch.setattr(replays, "cs2_tool", lambda: tmp_path)
    elif id == "warthunder-replays":
        monkeypatch.setattr(replays, "wt_converter", lambda: run)
    elif id == "squad-demos":
        monkeypatch.setattr(replays, "squad_converter", lambda: run)
    elif id in ("dota-replays", "deadlock-demos"):
        monkeypatch.setattr(replays.ExtReader, "command_line", lambda self: run)
    else:
        monkeypatch.setattr(a, "converter", lambda: run)
    replay = tmp_path / f"r{GAMES[id]}"
    replay.write_bytes(b"x")
    a.convert(replay, Context(Settings(data=str(tmp_path / "data")), tmp_path / "data"))
    _, meta = only_meta(tmp_path / "data")
    assert meta["events"] == {"position": 2, "death": 1} and meta["positions"] == 3


def test_a_match_is_found_or_there_is_none(tmp_path):
    assert converters.match_in(tmp_path) is None
    (tmp_path / "broken.3dheat").write_bytes(b"no zip")
    assert converters.match_in(tmp_path) is None
    container(tmp_path / "map" / "m.3dheat")
    doc, table = converters.match_in(tmp_path)
    assert doc == DOC and pq.read_table(table).num_rows == 3


def failed(data, id="warthunder-replays", when=1_700_000_000.0):
    s = Session.open(data, load()[id].game, id, when=when, meta={"replay": "gone.wrpl"})
    s.event("replay_failed", file="gone.wrpl")
    s.close()
    con = db.connect(data)
    db.record(con, s)
    con.close()
    return s


def test_a_session_whose_converted_match_was_not_found_is_finished_at_the_next_start(tmp_path):
    data = tmp_path / "data"
    good, bad, loose = failed(data), failed(data, when=1_700_000_100.0), failed(data, when=1_700_000_200.0)
    container(good.folder / "testmap" / "m.3dheat")
    (loose.folder / "testmap").mkdir()  # its converter said that it failed: it stays as it is
    (loose.folder / "testmap" / "m.match.json").write_text(json.dumps(DOC), encoding="utf-8")
    before = json.loads((good.folder / "meta.json").read_text(encoding="utf-8"))
    w = Watcher(Settings(data=str(data)))
    w.recover()
    meta = json.loads((good.folder / "meta.json").read_text(encoding="utf-8"))
    assert meta["events"] == {"position": 2, "death": 1} and meta["positions"] == 3
    assert meta["stats"]["map"] == "testmap" and meta["replay"] == "gone.wrpl"
    assert (meta["started"], meta["ended"]) == (before["started"], before["ended"])
    assert "replay_failed" not in (good.folder / "events.jsonl").read_text(encoding="utf-8")
    for s in (bad, loose):
        assert json.loads((s.folder / "meta.json").read_text(encoding="utf-8"))["events"] == {"replay_failed": 1}
    con = db.connect(data)
    assert con.execute("SELECT events, positions FROM sessions WHERE id = ?", (good.id,)).fetchall() == [(3, 3)]
    assert con.execute("SELECT COUNT(*) FROM sessions").fetchone() == (3,)
    con.close()
    assert replays.mend(data) == []  # once only


def test_a_replay_that_could_not_be_read_after_converting_is_tried_again_once(monkeypatch, tmp_path):
    a, data, folder = load()["wot-replays"], tmp_path / "data", tmp_path / "replays"
    folder.mkdir()
    files = [folder / f"{n}.wotreplay" for n in ("failed", "fine")]
    for f in files:
        f.write_bytes(b"x")
    monkeypatch.setattr(type(a), "folders", lambda self, ctx: [folder])
    ctx = Context(Settings(data=str(data)), data)
    (data / "state").mkdir(parents=True)
    noted = {str(f): [f.stat().st_size, f.stat().st_mtime] for f in files}
    a._state_path(ctx).write_text(json.dumps(noted), encoding="utf-8")
    (data / "watcher.log").write_text("2026 INFO wot-replays: converting fine.wotreplay\n2026 ERROR wot-replays: could not convert failed.wotreplay\n"
                                      "2026 ERROR wows-replays: could not convert fine.wotreplay\n", encoding="utf-8")
    for expected in ([str(files[1])], sorted(noted)):
        a.start(ctx)
        a.stop(ctx)
        assert sorted(a._seen) == expected
        a._state_path(ctx).write_text(json.dumps(noted), encoding="utf-8")  # it failed again


# ---------------------------------------------------------------- the converters the 3DHeat app installed

APPS = {"cs2-demos": ("heat3d-cs2", "heat3d_cs2"), "warthunder-replays": ("heat3d-warthunder", "heat3d-wt-replay"),
        "wot-replays": ("heat3d-wot", "heat3d-wot-replay"), "wows-replays": ("heat3d-wows", "heat3d-wows-replay"),
        "squad-demos": ("heat3d-squad", "heat3d-squad-demo"), "dota-replays": ("heat3d-dota", "heat3d-dota-replay"),
        "deadlock-demos": ("heat3d-deadlock", "heat3d-deadlock"), "lol-replays": ("heat3d-riot", "heat3d-riot-replays")}


def in_app(app, version="1.2.3"):
    from heat3d_watch.app import library

    root = library.data_dir() / "extractors" / app
    exe = root / version / app / (f"{app}.exe" if sys.platform == "win32" else app)
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"x")
    (root / "current").write_text(version + "\n", encoding="utf-8")
    return exe


def command_of(id):
    if id == "warthunder-replays":
        return replays.wt_converter()
    if id == "squad-demos":
        return replays.squad_converter()
    if id in ("dota-replays", "deadlock-demos"):
        return {"dota-replays": replays.DOTA_REPLAY, "deadlock-demos": replays.DEADLOCK}[id].command_line()
    if id == "lol-replays":
        from heat3d_watch.adapters.riot_replays import RIOT_REPLAY

        return RIOT_REPLAY.command_line()
    a = load()[id]
    return a.command() if id == "cs2-demos" else a.converter()


@pytest.mark.parametrize("id", APPS)
def test_the_packaged_watcher_uses_the_converter_the_app_installed(id, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: None)
    for v in ("HEAT3D_CS2", "HEAT3D_WT_REPLAY", "HEAT3D_WOT_REPLAY", "HEAT3D_WOWS_REPLAY", "HEAT3D_SQUAD_DEMO",
              "HEAT3D_DOTA_REPLAY", "HEAT3D_DEADLOCK", "HEAT3D_RIOT_REPLAYS"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert command_of(id) is None  # a packaged program is no Python: it never runs a source folder
    app, tool = APPS[id]
    exe = in_app(app)
    assert command_of(id) == [str(exe), tool]
    assert load()[id].missing() is None


def test_an_app_folder_that_names_no_version_or_a_strange_one_is_no_converter():
    exe = in_app("heat3d-wot")
    current = exe.parents[2] / "current"
    for bad in ("", "9.9.9", "..", "1.2.3/../1.2.3", "C:x"):
        current.write_text(bad, encoding="utf-8")
        assert converters.installed("heat3d-wot", "heat3d-wot-replay") is None
