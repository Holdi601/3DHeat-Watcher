"""
Tacview real-time telemetry: every object of a flight, as the simulator's Tacview exporter streams it.

Tacview's exporter inside DCS World (and DCS2ACMI, Falcon BMS, other sims with
a Tacview exporter) serves a recording while it is made, on TCP port 42674
("Real-time telemetry" in the game's Tacview settings). Any number of clients
may connect; this adapter is one, as the Tacview program itself is. The
protocol is Tacview's public one
(https://raia-software-inc.gitbook.io/tacview/technical-documentation/real-time-telemetry-public-protocol):

    host   -> "XtraLib.Stream.0\\n" "Tacview.RealTimeTelemetry.0\\n" <host name> "\\n" "\\0"
    client -> "XtraLib.Stream.0\\n" "Tacview.RealTimeTelemetry.0\\n" <client name> "\\n" <password hash> "\\0"

then the host streams an uncompressed ACMI 2.x text recording: the header,
the globals (`0,ReferenceTime=...`), frames that start with `#<seconds>`.
The password hash is CRC-64/WE of the password as UTF-16LE, in hex; with no
password set on the exporter the host ignores it (this sends the hash of "").

Rows are what the IL-2 Tacview adapter makes of a finished recording
(`AcmiReader`): spawns, positions (thinned to `sample_seconds` per object,
5 a second by default, so a live view moves smoothly), takeoffs and landings,
removals and deaths, messages - each placed on the flat map around the
recording's reference point (`Tangent`), so the viewer lays the real world
and the theatre under it. Every line the host sends is kept whole in the raw
sidecar. A mission ends the stream (the host closes it); the next mission is
a new session.

What it sees is what the exporter sends: in multiplayer the server's settings
decide (a server can restrict real-time telemetry to its own coalition or
switch it off).
"""

from __future__ import annotations

import logging
import socket
import time
from dataclasses import dataclass, field, replace
from typing import Any

from ..session import Session
from .base import Adapter, Context
from .il2 import GLOBALS_READ, AcmiReader, _float, _when, acmi_kind
from .xplane import TANGENT_AXES, Tangent

log = logging.getLogger("heat3d_watch.tacview")

PORT = 42674
MAGIC = ("XtraLib.Stream.0", "Tacview.RealTimeTelemetry.0")
#: Seconds between attempts to reach the exporter while the game runs.
RETRY_SECONDS = 5.0
#: A handshake that does not complete in this long is given up (the port may be someone else's).
HANDSHAKE_SECONDS = 5.0

_CRC64_WE_POLY = 0x42F0E1EBA9EA3693
_MASK = (1 << 64) - 1


def crc64_we(data: bytes) -> int:
    """CRC-64/WE: poly 0x42F0E1EBA9EA3693, init and xorout all ones, not reflected ("123456789" -> 0x62EC59E3F1A4F00A)."""
    crc = _MASK
    for byte in data:
        crc ^= byte << 56
        for _ in range(8):
            crc = ((crc << 1) ^ _CRC64_WE_POLY) & _MASK if crc & (1 << 63) else (crc << 1) & _MASK
    return crc ^ _MASK


def password_hash(password: str) -> str:
    """The handshake's last field: CRC-64/WE of the password's UTF-16 text, in hex."""
    return format(crc64_we(password.encode("utf-16-le")), "x") if password else "0"


def client_handshake(name: str = "3DHeat Watcher", password: str = "") -> bytes:
    return ("\n".join((*MAGIC, name, password_hash(password))) + "\0").encode("utf-8")


class LineSplitter:
    """Bytes as they arrive -> logical ACMI lines ("\\"-continued lines joined, BOM and CR dropped)."""

    def __init__(self) -> None:
        self._buf = b""
        self._pending = ""
        self._first = True

    def feed(self, data: bytes) -> list[str]:
        self._buf += data
        out: list[str] = []
        while True:
            i = self._buf.find(b"\n")
            if i < 0:
                break
            raw, self._buf = self._buf[:i], self._buf[i + 1 :]
            line = raw.decode("utf-8", errors="replace").rstrip("\r")
            if self._first:
                line = line.lstrip("﻿")
                self._first = False
            if line.endswith("\\") and not line.endswith("\\\\"):
                self._pending += line[:-1] + "\n"
                continue
            out.append(self._pending + line)
            self._pending = ""
        return out


@dataclass
class TacviewRealtimeAdapter(Adapter):
    host: str = "127.0.0.1"
    port: int = PORT
    #: The exporter's real-time password, when one is set in the game's Tacview settings.
    password: str = ""
    #: Seconds between two position rows of one object (the stream may be denser).
    sample_seconds: float = 0.2
    _sock: socket.socket | None = None
    _shaken: bool = False
    _hello: bytes = b""
    _since: float = 0.0
    _next_try: float = 0.0
    _lines: LineSplitter = field(default_factory=LineSplitter)
    _reader: AcmiReader | None = None
    _session: Session | None = None
    _tangent: Tangent | None = None
    _t0: float | None = None
    _when: float = 0.0
    _pending_raw: list[tuple[str, str, bool, float]] = field(default_factory=list)
    _objects: set[str] = field(default_factory=set)
    _host_name: str = ""

    def start(self, ctx: Context) -> None:
        self._next_try = 0.0

    # -- the connection --------------------------------------------------------------

    def _connect(self) -> None:
        now = time.monotonic()
        if now < self._next_try:
            return
        self._next_try = now + RETRY_SECONDS
        try:
            s = socket.create_connection((self.host, self.port), timeout=0.5)
        except OSError:
            return
        s.setblocking(False)
        try:
            s.sendall(client_handshake(password=self.password))
        except OSError:
            s.close()
            return
        self._sock, self._shaken, self._hello, self._since = s, False, b"", now
        self._lines = LineSplitter()
        self._reader = AcmiReader(sample_seconds=self.sample_seconds)
        self._tangent, self._t0 = None, None
        log.info("%s: connected to the Tacview exporter on %s:%d", self.id, self.host, self.port)

    def _drop(self, ctx: Context, why: str) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
            log.info("%s: %s", self.id, why)
        self._end(ctx)

    def poll(self, ctx: Context) -> None:
        if self._sock is None:
            self._connect()
            if self._sock is None:
                return
        chunks: list[bytes] = []
        while True:
            try:
                data = self._sock.recv(1 << 16)
            except (BlockingIOError, InterruptedError):
                break
            except OSError as e:
                self._take(ctx, b"".join(chunks))
                self._drop(ctx, f"the exporter closed the stream ({e})")
                return
            if not data:
                self._take(ctx, b"".join(chunks))
                self._drop(ctx, "the exporter ended the stream (mission over)")
                return
            chunks.append(data)
            if sum(len(c) for c in chunks) > (4 << 20):
                break
        self._take(ctx, b"".join(chunks))
        if not self._shaken and time.monotonic() - self._since > HANDSHAKE_SECONDS:
            self._drop(ctx, "no Tacview handshake on the port; trying again later")

    def _take(self, ctx: Context, data: bytes) -> None:
        if not data:
            return
        if not self._shaken:
            self._hello += data
            end = self._hello.find(b"\0")
            if end < 0:
                if len(self._hello) > 4096:
                    self._drop(ctx, "not a Tacview exporter on the port")
                return
            head = self._hello[:end].decode("utf-8", errors="replace").split("\n")
            if tuple(head[:2]) != MAGIC:
                self._drop(ctx, "not a Tacview exporter on the port")
                return
            self._host_name = head[2] if len(head) > 2 else ""
            self._shaken = True
            data, self._hello = self._hello[end + 1 :], b""
        for line in self._lines.feed(data):
            self._line(ctx, line)

    # -- the recording ---------------------------------------------------------------

    def _line(self, ctx: Context, line: str) -> None:
        r = self._reader
        assert r is not None
        if not line:
            return
        kind = acmi_kind(line)
        made = len(r.rows)
        used = r.feed(line)
        if kind == "time" and self._t0 is None:
            self._t0 = r.now
        t = r.now - (self._t0 or 0.0)
        if self._session is None:
            # The globals come before the first frame: the session opens with its place once an object has one.
            self._pending_raw.append((kind, line, used, t))
            if len(r.rows) > made and any(x.lat is not None for x in r.rows[made:]):
                # Opens the session with this line's raw and rows too.
                self._open(ctx)
                return
            else:
                del r.rows[made:]
                if len(self._pending_raw) > 20000:
                    del self._pending_raw[:10000]
                return
        s = self._session
        assert s is not None
        s.raw(kind, text=line, used=used, t=t, ms=(self._when + t) * 1000.0)
        if kind == "global" and any(line.startswith(f"0,{k}=") for k in GLOBALS_READ):
            self._meta(s)
        rows = r.rows[made:]
        del r.rows[made:]
        for row in rows:
            self._row(s, row)

    def _open(self, ctx: Context) -> None:
        r = self._reader
        assert r is not None
        lat0 = _float(r.glob.get("ReferenceLatitude", ""), None)
        lon0 = _float(r.glob.get("ReferenceLongitude", ""), None)
        if lat0 is None or lon0 is None:
            first = next((x for x in r.rows if x.lat is not None), None)
            lat0, lon0 = (first.lat, first.lon) if first else (0.0, 0.0)
        self._tangent = Tangent(lat0, lon0)
        self._when = _when(r.glob) or time.time()
        if self._t0:
            self._when += self._t0
        source = r.glob.get("DataSource", "")
        game = "DCS World" if source.upper().startswith("DCS") or not source else source.split(" ")[0]
        meta: dict[str, Any] = {"origin": self._tangent.meta(), "live_host": self._host_name or None}
        s = ctx.open(self, game=game, when=time.time(), meta={k: v for k, v in meta.items() if v},
                     geo=self._tangent.geo())
        self._session = s
        self._objects = set()
        self._meta(s)
        for kind, line, used, t in self._pending_raw:
            s.raw(kind, text=line, used=used, t=t, ms=(self._when + t) * 1000.0)
        self._pending_raw.clear()
        rows = list(r.rows)
        r.rows.clear()
        for row in rows:
            self._row(s, row)

    def _meta(self, s: Session) -> None:
        r = self._reader
        assert r is not None
        for k in ("DataSource", "DataRecorder", "Title", "ReferenceTime", "RecordingTime"):
            if r.glob.get(k):
                s.meta[k[0].lower() + k[1:]] = r.glob[k]

    def _row(self, s: Session, r: Any) -> None:
        t = r.t - (self._t0 or 0.0)
        a = dict(r.attrs)
        player, team = a.pop("player", None), a.pop("team", None)
        pos: dict[str, float] = {}
        if self._tangent is not None and r.lat is not None and r.lon is not None and r.alt is not None:
            x, y, z = self._tangent.local(r.lat, r.lon, r.alt)
            pos = {"x": x, "y": y, "z": z}
            a.update(lat=round(r.lat, 7), lon=round(r.lon, 7), alt=round(r.alt, 2))
        s.event(r.event, t=t, ms=(self._when + t) * 1000.0, player=player, team=team, **pos, **a)
        if r.event == "spawn" and a.get("object"):
            self._objects.add(a["object"])
            s.stat("objects", len(self._objects))
        elif r.event in ("takeoff", "landing"):
            s.stat(f"{r.event}s", 1, "add")
        elif r.event == "death":
            s.stat("destroyed", 1, "add")

    def _end(self, ctx: Context) -> None:
        if self._session is not None and self._reader is not None:
            self._reader.finish()
            for row in self._reader.rows:
                self._row(self._session, row)
            self._reader.rows.clear()
        ctx.close(self._session)
        self._session = None
        self._pending_raw.clear()

    def stop(self, ctx: Context) -> None:
        self._drop(ctx, "stopped")
        self._end(ctx)


ADAPTERS = [
    TacviewRealtimeAdapter(
        id="tacview-realtime",
        game="DCS World",
        kind="telemetry",
        exes=("DCS.exe", "DCS_server.exe"),
        multiplayer=True,
        source=f"Tacview's real-time telemetry (the game's Tacview exporter), TCP 127.0.0.1:{PORT}",
        records=(
            "every object the exporter sends - aircraft, helicopters, ground units, ships, weapons - spawned, "
            "five positions a second each (lat/lon/alt as columns, metres east/up/north of the recording's "
            "reference point as x/y/z), attitude and heading, name, pilot, coalition, colour, country, group",
            "takeoffs and landings, objects destroyed or removed, messages and bookmarks",
            "objects, destroyed, takeoffs, landings",
            "every line of the stream kept whole in heat.raw.parquet",
        ),
        enable=(
            "in DCS: Options > Special > Tacview > Real-time telemetry: on, port 42674, password empty "
            "(Tacview's exporter must be installed)"
        ),
        interval=0.05,
        axes=replace(TANGENT_AXES, units="metres (east, altitude, north from the recording's reference point)"),
        verified=(
            "handshake from Tacview's public protocol page; the stream tested by replaying real DCS Tacview "
            "recordings through tools/live_replay.py's real-time host, not yet against DCS itself"
        ),
        completeness={
            "read": (
                "object lines: T (position, attitude), Name, Type, Pilot, Coalition, Color, Country, Group, Parent "
                "into rows (positions thinned to 5 a second per object)",
                "events: TakenOff, Landed, Destroyed, Message, Bookmark; removals (-id) as death or left",
                "globals: ReferenceLongitude/Latitude, ReferenceTime, RecordingTime, DataSource, DataRecorder, "
                "Title into meta.json",
            ),
            "raw": ("every line of the stream, whole, as `text` under its kind: header, comment, time, remove, "
                    "global, event, object",),
            "missing": ("nothing the stream holds is dropped; what the exporter does not send (a server's "
                        "restrictions) is not there",),
            "size": "the stream's own size: a busy server mission 50-300 MB of text an hour before zstd",
        },
    )
]
