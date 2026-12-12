"""The live stream (live.py) and the Tacview real-time adapter (adapters/tacview.py), with synthetic data only."""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
import urllib.request
from dataclasses import replace
from pathlib import Path

import pytest

from heat3d_watch.adapters.base import Context
from heat3d_watch.adapters.tacview import (
    ADAPTERS as TACVIEW,
    MAGIC,
    LineSplitter,
    client_handshake,
    crc64_we,
    password_hash,
)
from heat3d_watch.config import Settings
from heat3d_watch.live import LiveHub, hub
from heat3d_watch.session import Axes, Session, table_hints

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))


def read_stream(port: int, seconds: float, origin: str | None = None) -> list[tuple[str, dict]]:
    """The stream's events for `seconds`: (event, data)."""
    req = urllib.request.Request(f"http://127.0.0.1:{port}/live/stream")
    if origin:
        req.add_header("Origin", origin)
    out: list[tuple[str, dict]] = []
    end = time.monotonic() + seconds
    with urllib.request.urlopen(req, timeout=seconds + 2) as r:
        event = ""
        while time.monotonic() < end:
            line = r.readline().decode("utf-8")
            if not line:
                break
            line = line.rstrip("\n")
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                out.append((event, json.loads(line[6:])))
    return out


def rows_of(events: list[tuple[str, dict]], sid: str) -> list[dict]:
    """Every row of a session, checked to come in order without gaps or repeats."""
    got: list[dict] = []
    for ev, d in events:
        if ev == "rows" and d["id"] == sid:
            assert d["from"] == len(got), f"gap or repeat: from {d['from']} after {len(got)}"
            got.extend(d["rows"])
    return got


@pytest.fixture()
def live(tmp_path):
    h = LiveHub()
    assert h.start(0)
    import heat3d_watch.session as session_mod

    old = session_mod._live
    session_mod._live = h
    yield h
    session_mod._live = old
    h.stop()


def test_rows_before_and_after_connecting_arrive_once_in_order(live, tmp_path):
    s = Session.open(tmp_path, "Test Game", "test", axes=Axes(up="y", flip_z=True))
    for i in range(30):
        s.position(float(i), 0.0, float(-i), player="me", t=i * 0.1)
    box: list = []
    reader = threading.Thread(target=lambda: box.append(read_stream(live.port, 2.5)))
    reader.start()
    time.sleep(0.6)
    for i in range(30, 75):
        s.position(float(i), 1.0, float(-i), player="me", t=i * 0.1)
        if i % 10 == 0:
            time.sleep(0.05)
    time.sleep(0.5)
    s.close()
    reader.join()
    events = box[0]
    assert events[0][0] == "hello" and events[0][1]["v"] == 1
    sessions = [d for e, d in events if e == "session"]
    assert sessions and sessions[0]["game"] == "Test Game"
    assert sessions[0]["hints"]["columns"]["personId"] == "player"
    assert sessions[0]["hints"]["axes"]["flipZ"] is True
    rows = rows_of(events, s.id)
    assert [r["x"] for r in rows] == [float(i) for i in range(75)]
    # The stream's rows are events.jsonl's, line for line.
    on_disk = [json.loads(x) for x in (s.folder / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rows == on_disk
    assert any(e == "end" and d["id"] == s.id for e, d in events)


def test_a_viewer_far_behind_reads_the_backlog_from_disk(live, tmp_path, monkeypatch):
    import heat3d_watch.live as live_mod

    s = Session.open(tmp_path, "Test Game", "test")
    live._sessions[s.id].recent = live_mod.deque(maxlen=10)
    for i in range(50):
        s.event("tick", t=float(i), x=float(i), y=0.0, z=0.0, player="a")
    events = read_stream(live.port, 0.8)
    s.close()
    assert [r["time"] for r in rows_of(events, s.id)] == [float(i) for i in range(50)]


def test_pages_from_elsewhere_are_refused_and_local_ones_allowed(live):
    req = urllib.request.Request(f"http://127.0.0.1:{live.port}/live/sessions", headers={"Origin": "https://example.com"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req, timeout=3)
    assert e.value.code == 403
    for origin in ("http://localhost:5280", "http://127.0.0.1:5273", "tauri://localhost", "http://tauri.localhost"):
        req = urllib.request.Request(f"http://127.0.0.1:{live.port}/live/sessions", headers={"Origin": origin})
        with urllib.request.urlopen(req, timeout=3) as r:
            assert r.headers["Access-Control-Allow-Origin"] == origin
            assert json.loads(r.read())["v"] == 1


def test_map_picture_is_served(live, tmp_path):
    s = Session.open(tmp_path, "War Thunder", "warthunder-webmap")
    png = b"\x89PNG\r\n\x1a\n" + b"x" * 100
    s.raw("map_img", png)
    with urllib.request.urlopen(f"http://127.0.0.1:{live.port}/live/map.img?id={s.id}", timeout=3) as r:
        assert r.headers["Content-Type"] == "image/png"
        assert r.read() == png
    doc = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{live.port}/live/sessions", timeout=3).read())
    assert doc["sessions"][0]["mapImage"] is True
    s.close()


def test_table_hints_match_the_footer(tmp_path):
    pytest.importorskip("pyarrow")
    import pyarrow.parquet as pq

    from heat3d_watch.session import write_table

    s = Session.open(tmp_path, "G", "a", axes=Axes(up="z", flip_x=True, scale=0.01), geo={"lat0": 41.0, "lon0": 42.0})
    s.position(1.0, 2.0, 3.0, player="me", speed=4.0)
    s.close()
    footer = json.loads(pq.read_schema(s.folder / "heat.parquet").metadata[b"heat3d"])
    assert footer == table_hints(s.axes, "G", s.geo, ["speed"])


def test_crc64_we_and_handshake():
    assert crc64_we(b"123456789") == 0x62EC59E3F1A4F00A
    assert password_hash("") == "0"
    assert password_hash("abc") == format(crc64_we("abc".encode("utf-16-le")), "x")
    assert client_handshake("c") == b"XtraLib.Stream.0\nTacview.RealTimeTelemetry.0\nc\n0\0"


def test_line_splitter_joins_continued_lines_across_packets():
    sp = LineSplitter()
    assert sp.feed(b"\xef\xbb\xbfFileType=text/acmi/tacview\r\nFileVer") == ["FileType=text/acmi/tacview"]
    assert sp.feed(b"sion=2.2\n0,Comment=a\\\nb\n#1") == ["FileVersion=2.2", "0,Comment=a\nb"]
    assert sp.feed(b".5\n") == ["#1.5"]


ACMI = """FileType=text/acmi/tacview
FileVersion=2.2
0,ReferenceTime=2026-10-20T20:00:00Z
0,ReferenceLongitude=41
0,ReferenceLatitude=42
0,DataSource=DCS 2.9
#0
a1,T=0.10|0.20|1000|0|0|90,Name=F-16C,Type=Air+FixedWing,Coalition=Enemies,Pilot=Red 1
b2,T=0.30|0.40|500,Name=T-72,Type=Ground+Heavy+Armor+Vehicle+Tank,Coalition=Allies
#0.5
a1,T=0.11|0.21|1010
#1
a1,T=0.12|0.22|1020
0,Event=TakenOff|a1|
#1.5
a1,T=0.13|0.23|1030
#2
-b2
"""


def test_tacview_replay_through_adapter_and_hub(live, tmp_path):
    """The replay tool's real-time host -> the Tacview adapter -> a session -> the live stream."""
    import live_replay

    rec = tmp_path / "flight.acmi"
    rec.write_text(ACMI, encoding="utf-8")
    host = live_replay.TacviewHost(rec, port=0, speed=4.0)
    threading.Thread(target=host.serve, daemon=True).start()
    adapter = replace(TACVIEW[0], port=host.port)
    stop = threading.Event()
    data = tmp_path / "data"
    data.mkdir()
    runner = threading.Thread(target=live_replay.run_adapter, args=(adapter, data, stop), daemon=True)
    box: list = []
    reader = threading.Thread(target=lambda: box.append(read_stream(live.port, 2.5)))
    reader.start()
    time.sleep(0.2)
    runner.start()
    time.sleep(2.0)
    stop.set()
    runner.join(5)
    host.stop.set()
    host.sock.close()
    reader.join()
    sessions = [d for e, d in box[0] if e == "session"]
    assert sessions and sessions[0]["adapter"] == "tacview-realtime" and sessions[0]["game"] == "DCS World"
    assert sessions[0]["geo"] == {"lat0": 42.0, "lon0": 41.0}
    rows = rows_of(box[0], sessions[0]["id"])
    kinds = [r["event"] for r in rows]
    assert kinds[:2] == ["spawn", "spawn"]
    assert "takeoff" in kinds and "left" in kinds
    f16 = [r for r in rows if r.get("player") == "Red 1"]
    assert f16[0]["lat"] == pytest.approx(42.2) and f16[0]["lon"] == pytest.approx(41.1)
    assert f16[0]["team"] == "Enemies" and f16[0]["x"] > 0 and f16[0]["z"] > 0
    # positions thinned to 0.2 s: every frame of a1 here is 0.5 s apart, so each one is a row
    assert [r["time"] for r in f16 if r["event"] in ("spawn", "position")] == [0.0, 0.5, 1.0, 1.5]


def test_handshake_with_a_wrong_host_gives_up(tmp_path):
    srv = socket.create_server(("127.0.0.1", 0))
    port = srv.getsockname()[1]

    def answer():
        c, _ = srv.accept()
        c.sendall(b"HTTP/1.1 400 Bad\r\n\r\n\0")
        time.sleep(0.5)
        c.close()

    threading.Thread(target=answer, daemon=True).start()
    a = replace(TACVIEW[0], port=port)
    ctx = Context(Settings(data=str(tmp_path)), tmp_path)
    a.start(ctx)
    for _ in range(20):
        a.poll(ctx)
        time.sleep(0.05)
    assert a._sock is None and a._session is None
    srv.close()


def test_hub_default_is_shared():
    assert isinstance(hub, LiveHub)
    assert MAGIC[1] == "Tacview.RealTimeTelemetry.0"
