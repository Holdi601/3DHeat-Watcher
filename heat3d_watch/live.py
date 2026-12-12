"""
Live: what the watcher records, handed to 3DHeat the moment it is recorded.

Every row a session records (`Session.event`) goes into `events.jsonl` first,
then here. A viewer on this machine connects to a small web server on
127.0.0.1 (port 41980 by default, `live_port`) and reads the open sessions as
a stream of Server-Sent Events:

    GET /live/stream          the stream (text/event-stream), see below
    GET /live/sessions        the open sessions now, as JSON
    GET /live/map.img?id=..   a session's map picture, where the game gave one
                              (War Thunder's web map)

The stream's events, each `data` one JSON object:

    hello    {"v": 1, "watcher": "<version>"}
    session  {"id", "game", "adapter", "source", "multiplayer", "started" (Unix s),
              "axes", "hints" (the reading instructions heat.parquet's footer will
              carry), "meta" (meta.json's extra keys: map, mission, ...), "mapImage"}
             - when a session opens, when a viewer connects, and when its meta changes
    rows     {"id", "from": <index of the first row>, "rows": [<events.jsonl lines>]}
    end      {"id"} - the session closed; its heat.parquet is on disk
    (and a ": ping" comment every few seconds, so a dead connection is noticed)

A viewer that connects in the middle of a session first gets every row the
session recorded so far (read back from its `events.jsonl`), then the new
ones as they come: `from` counts rows from the session's first, so a gap or a
repeat is seen at once.

Nothing leaves the machine: the server listens on 127.0.0.1 only, and answers
pages from this machine's own addresses (localhost, 127.0.0.1, the desktop
app) - a web page from anywhere else gets no CORS permission to read it.
Rows cost nothing while no viewer is connected beyond a bounded buffer.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlparse

if TYPE_CHECKING:
    from .session import Session

log = logging.getLogger("heat3d_watch.live")

#: The stream's protocol version (the viewer refuses another major).
PROTOCOL = 1
DEFAULT_PORT = 41980
#: Rows kept in memory per session for viewers that are a little behind; older rows are read back from disk.
RECENT = 50_000
#: How long rows gather before they go out as one `rows` event, seconds.
BATCH_SECONDS = 0.05
#: Rows in one `rows` event at most.
BATCH_ROWS = 4000
#: A comment line this often keeps the connection and shows the viewer the watcher is alive, seconds.
PING_SECONDS = 2.0
#: A viewer this far behind (queued rows) is cut off; it reconnects and catches up from the files.
MAX_QUEUE = 400_000
#: Pages allowed to read the stream: this machine's own (any port), the desktop app.
ORIGIN = re.compile(r"^(https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?|tauri://localhost|https?://tauri\.localhost)$")


class _Live:
    """One open session, as the hub knows it."""

    def __init__(self, s: "Session") -> None:
        self.session = s
        self.id = s.id
        #: Rows recorded so far: the index the next row gets.
        self.count = 0
        self.recent: deque[tuple[int, str]] = deque(maxlen=RECENT)
        self.map_img: bytes | None = None
        self.meta_key = ""

    def describe(self) -> dict[str, Any]:
        from .session import table_hints

        s = self.session
        return {
            "id": self.id,
            "game": s.game,
            "adapter": s.adapter,
            "source": s.source,
            "multiplayer": s.multiplayer,
            "started": s.started,
            "axes": dict(s.axes.__dict__),
            "hints": table_hints(s.axes, s.game, s.geo),
            "meta": _plain(s.meta),
            "geo": s.geo,
            "mapImage": self.map_img is not None,
        }


def _plain(v: Any) -> Any:
    """Meta as JSON can carry it (a value it cannot is said as text)."""
    try:
        return json.loads(json.dumps(v, default=str))
    except (TypeError, ValueError):
        return {}


class _Viewer:
    """One connected viewer: what is waiting to be sent to it."""

    def __init__(self) -> None:
        self.cond = threading.Condition()
        #: ("session", dict) | ("rows", id, first, [lines]) | ("backlog", id, upto) | ("end", id)
        self.queue: deque[tuple] = deque()
        self.queued_rows = 0
        self.closed = False
        #: Sessions whose rows so far are not queued yet (`LiveHub.attach`): their rows wait for that.
        self.waiting: set[str] = set()

    def put(self, item: tuple, rows: int = 0) -> None:
        with self.cond:
            if self.closed:
                return
            self.queue.append(item)
            self.queued_rows += rows
            if self.queued_rows > MAX_QUEUE:
                self.closed = True
            self.cond.notify()


class LiveHub:
    """The sessions open now and the viewers connected; one per watcher process."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, _Live] = {}
        self._viewers: list[_Viewer] = []
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port = 0

    # -- from the sessions ----------------------------------------------------------

    def opened(self, s: "Session") -> None:
        live = _Live(s)
        with self._lock:
            self._sessions[live.id] = live
            viewers = list(self._viewers)
        d = live.describe()
        live.meta_key = json.dumps(d["meta"], sort_keys=True)
        for v in viewers:
            v.put(("session", d))

    def row(self, s: "Session", line: str) -> None:
        """One row, as written to events.jsonl. Called under the session's lock, right after the write."""
        live = self._sessions.get(s.id)
        if live is None:
            return
        i = live.count
        live.count = i + 1
        live.recent.append((i, line))
        if self._viewers:
            for v in list(self._viewers):
                if live.id not in v.waiting:
                    v.put(("row", live.id, i, line), 1)

    def picture(self, s: "Session", payload: bytes) -> None:
        """The map's picture the game handed out (War Thunder's /map.img)."""
        live = self._sessions.get(s.id)
        if live is None or not payload:
            return
        first = live.map_img is None
        live.map_img = bytes(payload)
        if first:
            self.meta_changed(s, force=True)

    def meta_changed(self, s: "Session", force: bool = False) -> None:
        live = self._sessions.get(s.id)
        if live is None:
            return
        d = live.describe()
        key = json.dumps([d["meta"], d["geo"], d["mapImage"]], sort_keys=True, default=str)
        if key == live.meta_key and not force:
            return
        live.meta_key = key
        for v in list(self._viewers):
            v.put(("session", d))

    def closed(self, s: "Session") -> None:
        with self._lock:
            live = self._sessions.pop(s.id, None)
            viewers = list(self._viewers)
        if live is None:
            return
        for v in viewers:
            v.put(("end", live.id))

    # -- to the viewers -------------------------------------------------------------

    def sessions(self) -> list[dict[str, Any]]:
        with self._lock:
            lives = list(self._sessions.values())
        return [{**lv.describe(), "rows": lv.count} for lv in lives]

    def attach(self) -> _Viewer:
        """A new viewer: every open session and its rows so far, then what comes."""
        v = _Viewer()
        with self._lock:
            lives = list(self._sessions.values())
            v.waiting = {lv.id for lv in lives}
            self._viewers.append(v)
        for live in lives:
            # Under the session's lock, as rows are counted: the rows before `upto` come from the backlog,
            # every later one from `row` (a row before it, seen while waiting, was dropped: it is in the backlog).
            with live.session._lock:
                upto = live.count
                v.put(("session", live.describe()))
                v.put(("backlog", live.id, upto))
                v.waiting.discard(live.id)
        return v

    def detach(self, v: _Viewer) -> None:
        with self._lock:
            if v in self._viewers:
                self._viewers.remove(v)
        with v.cond:
            v.closed = True
            v.cond.notify()

    def backlog(self, sid: str, upto: int) -> list[str]:
        """The first `upto` rows of an open session: from memory when they are all there, else from events.jsonl."""
        live = self._sessions.get(sid)
        if live is None or upto <= 0:
            return []
        recent = list(live.recent)
        if recent and recent[0][0] == 0 and len(recent) >= upto:
            return [line for _, line in recent[:upto]]
        out: list[str] = []
        try:
            with (live.session.folder / "events.jsonl").open("r", encoding="utf-8") as f:
                for line in f:
                    if len(out) >= upto:
                        break
                    line = line.rstrip("\n")
                    if line:
                        out.append(line)
        except OSError:
            pass
        return out

    def map_img(self, sid: str) -> bytes | None:
        live = self._sessions.get(sid)
        return live.map_img if live else None

    # -- the server -----------------------------------------------------------------

    def start(self, port: int = DEFAULT_PORT) -> bool:
        """Listen on 127.0.0.1:`port`. False (and a line in the log) when the port is taken."""
        if self._server is not None:
            return True
        hub = self

        class Handler(_Handler):
            pass

        Handler.hub = hub
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        except OSError as e:
            log.warning("live: port %d not free (%s); 3DHeat's live view is off", port, e)
            return False
        server.daemon_threads = True
        self._server = server
        self.port = server.server_address[1]
        self._thread = threading.Thread(target=server.serve_forever, name="heat3d-live", daemon=True)
        self._thread.start()
        log.info("live: 3DHeat can watch on http://127.0.0.1:%d/live/stream", self.port)
        return True

    def stop(self) -> None:
        server, self._server = self._server, None
        for v in list(self._viewers):
            self.detach(v)
        if server is not None:
            server.shutdown()
            server.server_close()


class _Handler(BaseHTTPRequestHandler):
    hub: LiveHub
    protocol_version = "HTTP/1.1"
    server_version = "heat3d-live/1"

    def log_message(self, fmt: str, *args: Any) -> None:  # quiet: the watcher's log is for games
        log.debug("live: " + fmt, *args)

    def _cors(self) -> None:
        origin = self.headers.get("Origin")
        if origin and ORIGIN.match(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            # Chrome's Private Network Access asks before a page reaches a local address.
            self.send_header("Access-Control-Allow-Private-Network", "true")

    def _refused(self) -> bool:
        """A page from elsewhere (an Origin that is not this machine's) gets nothing."""
        origin = self.headers.get("Origin")
        if origin and not ORIGIN.match(origin):
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return True
        return False

    def do_OPTIONS(self) -> None:  # noqa: N802
        if self._refused():
            return
        self.send_response(204)
        self._cors()
        self.send_header("Access-Control-Allow-Methods", "GET")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _json(self, doc: Any, status: int = 200) -> None:
        body = json.dumps(doc, default=str).encode("utf-8")
        self.send_response(status)
        self._cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        if self._refused():
            return
        url = urlparse(self.path)
        if url.path == "/live/sessions":
            from . import __version__

            self._json({"v": PROTOCOL, "watcher": __version__, "sessions": self.hub.sessions()})
        elif url.path == "/live/map.img":
            sid = (parse_qs(url.query).get("id") or [""])[0]
            img = self.hub.map_img(sid)
            if img is None:
                self._json({"error": "no picture"}, 404)
                return
            self.send_response(200)
            self._cors()
            kind = "image/png" if img[:4] == b"\x89PNG" else "image/jpeg"
            self.send_header("Content-Type", kind)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(img)))
            self.end_headers()
            self.wfile.write(img)
        elif url.path == "/live/stream":
            self._stream()
        else:
            self._json({"error": "not found"}, 404)

    def _send(self, event: str, data: str) -> None:
        self.wfile.write(f"event: {event}\ndata: {data}\n\n".encode("utf-8"))

    def _stream(self) -> None:
        from . import __version__

        self.close_connection = True
        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        hub = self.hub
        v = hub.attach()
        try:
            self._send("hello", json.dumps({"v": PROTOCOL, "watcher": __version__}))
            self.wfile.flush()
            pinged = time.monotonic()
            while True:
                with v.cond:
                    if not v.queue and not v.closed:
                        v.cond.wait(PING_SECONDS)
                    if v.closed:
                        break
                    items = list(v.queue)
                    v.queue.clear()
                    v.queued_rows = 0
                if items:
                    self._write(items)
                    # Rows that come right after these go out with the next ones.
                    time.sleep(BATCH_SECONDS)
                if time.monotonic() - pinged >= PING_SECONDS:
                    pinged = time.monotonic()
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionError, OSError):
            pass
        finally:
            hub.detach(v)

    def _write(self, items: list[tuple]) -> None:
        run: list[str] = []
        run_id: str | None = None
        run_from = 0

        def flush() -> None:
            nonlocal run, run_id
            if run and run_id is not None:
                self._send("rows", f'{{"id":{json.dumps(run_id)},"from":{run_from},"rows":[{",".join(run)}]}}')
            run, run_id = [], None

        for item in items:
            kind = item[0]
            if kind == "row":
                _, sid, i, line = item
                if run_id != sid or run_from + len(run) != i or len(run) >= BATCH_ROWS:
                    flush()
                    run_id, run_from = sid, i
                run.append(line)
                continue
            flush()
            if kind == "session":
                self._send("session", json.dumps(item[1], default=str))
            elif kind == "end":
                self._send("end", json.dumps({"id": item[1]}))
            elif kind == "backlog":
                _, sid, upto = item
                lines = self.hub.backlog(sid, upto)
                for at in range(0, len(lines), BATCH_ROWS):
                    part = lines[at : at + BATCH_ROWS]
                    self._send("rows", f'{{"id":{json.dumps(sid)},"from":{at},"rows":[{",".join(part)}]}}')
        flush()


#: The watcher's one hub. Sessions report to it whether or not its server runs.
hub = LiveHub()
