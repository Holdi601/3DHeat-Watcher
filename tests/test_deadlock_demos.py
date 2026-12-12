"""Deadlock demos: the adapter, which runs the external reader - on made-up data.

Reading a demo is heat3d-deadlock's (exporters/ext/deadlock, repository 3DHeat-Ext-Deadlock), tested there."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from heat3d_watch.adapters import load, replays
from heat3d_watch.adapters.base import Context
from heat3d_watch.adapters.replays import DeadlockDemos, record_deadlock_match
from heat3d_watch.config import Settings

DEMO = b"PBDEMS2\x00" + b"\x00" * 64


def _adapter():
    return DeadlockDemos(id="deadlock-demos", game="Deadlock", patterns=("*.dem",))


def _match():
    return {
        "format": "heat3d-deadlock-match", "match": 42, "map": "dl_midtown", "winner": "Sapphire",
        "durationSeconds": 1518.2, "gameBuild": "6895",
        "teams": {"Amber": "The Hidden King (team 2)", "Sapphire": "The Archmother (team 3)"},
        "players": [
            {"slot": 0, "name": "Ann", "steamId": "76561190000000001", "heroName": "Haze", "team": "Amber", "kills": 2,
             "deaths": 5, "assists": 3, "souls": 30123, "lastHits": 150, "denies": 9, "heroDamage": 21000},
            {"slot": 6, "name": "Bob", "steamId": "76561190000000002", "heroName": "Seven", "team": "Sapphire", "kills": 9},
        ],
        "selfCheck": {"crossCheck": {"deaths": {"stream": 12, "scoreboard": 12}}},
    }


def test_the_signed_in_players_line_becomes_the_statistics():
    stats, meta = {}, {}
    session = SimpleNamespace(meta=meta, stat=lambda k, v: stats.__setitem__(k, v))
    record_deadlock_match(session, _match(), {"76561190000000001"})
    assert stats["kills"] == 2 and stats["deaths"] == 5 and stats["souls"] == 30123 and stats["hero_damage"] == 21000
    assert stats["hero"] == "Haze" and stats["team"] == "Amber" and stats["won"] == 0 and stats["duration"] == 1518.2
    assert meta["player"] == "Ann" and meta["match"]["winner"] == "Sapphire" and meta["match"]["map"] == "dl_midtown"
    assert meta["selfCheck"]["crossCheck"]["deaths"]["scoreboard"] == 12


def test_adapter_converts_in_a_process_of_its_own(tmp_path, monkeypatch):
    demo = tmp_path / "replays" / "42.dem"
    demo.parent.mkdir()
    demo.write_bytes(DEMO)
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        out = Path(cmd[cmd.index("-o") + 1])
        out.mkdir(parents=True)
        (out / "42.match.json").write_text(json.dumps(_match()), encoding="utf-8")
        pq.write_table(pa.table({"event": ["position", "position", "death", "kill"]}), out / "42.parquet")
        # The units table and the sidecars sort beside the match's own: not counted.
        pq.write_table(pa.table({"unit": ["a"]}), out / "42.units.parquet")
        pq.write_table(pa.table({"tick": [1, 2]}), out / "42.entities.parquet")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("heat3d_watch.adapters.replays.subprocess.run", run)
    monkeypatch.setattr("heat3d_watch.adapters.replays.signed_in_steam_ids", lambda: {"76561190000000002"})
    monkeypatch.setattr(replays.DEADLOCK, "command_line", lambda: ["heat3d-deadlock"])
    ctx = Context(Settings(data=str(tmp_path / "data")), tmp_path / "data")
    _adapter().convert(demo, ctx)
    assert calls and calls[0][:2] == ["heat3d-deadlock", "convert"]
    assert Path(calls[0][2]) == demo.resolve() and Path(calls[0][4]).is_absolute()
    assert Path(calls[0][4]).name == "deadlock"
    folders = list((tmp_path / "data" / "sessions").glob("*/*"))
    assert len(folders) == 1
    meta = json.loads((folders[0] / "meta.json").read_text(encoding="utf-8"))
    assert meta["stats"]["kills"] == 9 and meta["stats"]["won"] == 1
    assert meta["events"]["death"] == 1 and meta["positions"] == 4


def test_a_demo_the_reader_cannot_read_is_marked_failed(tmp_path, monkeypatch):
    demo = tmp_path / "42.dem"
    demo.write_bytes(DEMO)
    monkeypatch.setattr("heat3d_watch.adapters.replays.subprocess.run",
                        lambda cmd, **kw: SimpleNamespace(returncode=1, stdout="", stderr="not a Source 2 demo"))
    monkeypatch.setattr(replays.DEADLOCK, "command_line", lambda: ["heat3d-deadlock"])
    ctx = Context(Settings(data=str(tmp_path / "data")), tmp_path / "data")
    _adapter().convert(demo, ctx)
    meta = json.loads(next((tmp_path / "data" / "sessions").glob("*/*/meta.json")).read_text(encoding="utf-8"))
    assert meta["events"].get("replay_failed") == 1 and "not a Source 2 demo" in meta["converter"]


def test_adapter_looks_in_the_deadlock_install(tmp_path, monkeypatch):
    common = tmp_path / "steamapps" / "common"
    (common / "Deadlock" / "game" / "citadel").mkdir(parents=True)
    monkeypatch.setattr("heat3d_watch.adapters.replays.steam_libraries", lambda: [common])
    ctx = Context(Settings(data=str(tmp_path / "data")), tmp_path / "data")
    assert _adapter().folders(ctx) == [common / "Deadlock" / "game" / "citadel" / "replays"]


def test_without_the_reader_it_says_where_to_get_it(tmp_path, monkeypatch):
    monkeypatch.setattr(replays.DEADLOCK, "command_line", lambda: None)
    a = _adapter()
    assert "3DHeat-Ext-Deadlock" in a.missing() and "heat3d-deadlock" in a.missing()
    demo = tmp_path / "42.dem"
    demo.write_bytes(DEMO)
    with pytest.raises(FileNotFoundError, match="pip install -e"):
        a.convert(demo, Context(Settings(data=str(tmp_path / "data")), tmp_path / "data"))
    assert not (tmp_path / "data" / "sessions").exists()


def test_the_reader_is_run_from_its_folder_beside_the_watcher(tmp_path, monkeypatch):
    """Not installed: `python -m heat3d_ext_deadlock` with its folder on PYTHONPATH, and gem-dota asked for."""
    folder = tmp_path / "ext" / "deadlock"
    (folder / "heat3d_ext_deadlock").mkdir(parents=True)
    (folder / "heat3d_ext_deadlock" / "__init__.py").write_text("")
    monkeypatch.setattr(replays, "ROOT", tmp_path / "watcher")
    monkeypatch.setattr("shutil.which", lambda name: None)
    monkeypatch.delenv("HEAT3D_DEADLOCK", raising=False)
    assert replays.DEADLOCK.command_line() == [sys.executable, "-m", "heat3d_ext_deadlock"]
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None if name == "gem" else object())
    assert "gem-dota" in _adapter().missing()


def test_the_adapter_is_loaded():
    a = load().get("deadlock-demos")
    assert a is not None and a.game == "Deadlock" and a.multiplayer and a.kind == "replay"
