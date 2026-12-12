"""
Feed a recorded flight or session through the live path, as if the game were running now.

    python tools/live_replay.py acmi <recording.acmi> [--speed 1] [--watch]
        A Tacview real-time host on 127.0.0.1:42674 that streams a real Tacview
        recording (.acmi, text or zip) frame by frame at the pace it was
        recorded - what DCS's Tacview exporter does during a mission. With
        --watch, the watcher's own Tacview adapter reads it here and 3DHeat's
        Live view gets it on 127.0.0.1:41980 (no watcher needs to run, no game).

    python tools/live_replay.py session <watcher session folder> [--speed 1]
        A session the watcher recorded (its events.jsonl), its rows handed to
        3DHeat's Live view again at the pace they were recorded.

    python tools/live_replay.py wt <table.parquet|.csv> [--speed 1] [--watch]
        War Thunder's local web map (127.0.0.1:8111 by default, --wt-port to
        move it) served from a table of positions (a converted replay: time,
        x, z, player, team columns); with --watch the watcher's War Thunder
        adapter polls it as it polls the game.

Options: --speed N plays N times faster; --start S skips the first S seconds;
--loop starts over at the end; --live-port moves 3DHeat's live server;
--data DIR keeps the sessions made (default: a temporary folder).

Nothing here touches a game: the hosts it starts are on 127.0.0.1 only.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import socket
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from heat3d_watch.adapters.tacview import MAGIC, PORT as TACVIEW_PORT  # noqa: E402

log = logging.getLogger("live_replay")


# ------------------------------------------------------------------ Tacview real-time host


def acmi_frames(path: Path) -> tuple[list[str], list[tuple[float, list[str]]]]:
    """A recording as its head (header and lines before the first frame) and its frames: (seconds, lines)."""
    from heat3d_watch.adapters.il2 import open_acmi

    head: list[str] = []
    frames: list[tuple[float, list[str]]] = []
    for line in open_acmi(path):
        if not line:
            continue
        if line.startswith("#"):
            try:
                t = float(line[1:].strip())
            except ValueError:
                continue
            frames.append((t, [line]))
        elif frames:
            frames[-1][1].append(line)
        else:
            head.append(line)
    return head, frames


def _escape(line: str) -> str:
    """A logical line as the stream carries it: an embedded line break continued with a backslash."""
    return line.replace("\n", "\\\n")


class TacviewHost:
    """Tacview's real-time protocol, host side: every client gets the recording from the start, paced."""

    def __init__(self, path: Path, *, port: int = TACVIEW_PORT, speed: float = 1.0, start: float = 0.0,
                 loop: bool = False) -> None:
        self.head, self.frames = acmi_frames(path)
        if not self.frames:
            raise SystemExit(f"{path}: no frames")
        self.speed, self.start_at, self.loop = max(0.01, speed), start, loop
        self.sock = socket.create_server(("127.0.0.1", port))
        self.port = self.sock.getsockname()[1]
        self.stop = threading.Event()

    def serve(self) -> None:
        self.sock.settimeout(0.5)
        while not self.stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            threading.Thread(target=self._client, args=(conn,), daemon=True).start()

    def _client(self, conn: socket.socket) -> None:
        try:
            conn.sendall(("\n".join((*MAGIC, "3DHeat live replay")) + "\n\0").encode("utf-8"))
            got = b""
            conn.settimeout(5.0)
            while b"\0" not in got:
                part = conn.recv(4096)
                if not part:
                    return
                got += part
            hello = got.split(b"\0", 1)[0].decode("utf-8", "replace").split("\n")
            if tuple(hello[:2]) != MAGIC:
                return
            log.info("tacview client %r connected", hello[2] if len(hello) > 2 else "")
            conn.settimeout(None)
            while not self.stop.is_set():
                conn.sendall(("\n".join(_escape(x) for x in self.head) + "\n").encode("utf-8"))
                t_first = self.frames[0][0] + self.start_at
                began = time.monotonic()
                for t, lines in self.frames:
                    if t < t_first and not lines[1:]:
                        continue
                    due = began + max(0.0, t - t_first) / self.speed
                    wait = due - time.monotonic()
                    if wait > 0:
                        if self.stop.wait(wait):
                            return
                    conn.sendall(("\n".join(_escape(x) for x in lines) + "\n").encode("utf-8"))
                if not self.loop:
                    break
        except OSError:
            pass
        finally:
            conn.close()


# ------------------------------------------------------------------ War Thunder web map


def load_table(path: Path) -> list[dict]:
    """Rows with time, x, z, player, team from a Parquet or CSV table."""
    if path.suffix.lower() == ".parquet":
        import pyarrow.parquet as pq

        t = pq.read_table(path)
        cols = {c.lower(): c for c in t.column_names}
        want = [cols[k] for k in ("time", "x", "z") if k in cols]
        if len(want) < 3:
            raise SystemExit(f"{path}: needs time, x and z columns")
        names = want + [cols[k] for k in ("player", "team", "type", "vehicle") if k in cols]
        d = t.select(names).to_pydict()
        rows = [{k.lower(): d[k][i] for k in names} for i in range(t.num_rows)]
    else:
        import csv

        with path.open(encoding="utf-8") as f:
            rows = [{k.lower(): v for k, v in r.items()} for r in csv.DictReader(f)]
    out = []
    for r in rows:
        try:
            out.append({"time": float(r["time"]), "x": float(r["x"]), "z": float(r["z"]),
                        "player": str(r.get("player") or ""), "team": str(r.get("team") or ""),
                        "kind": str(r.get("type") or r.get("vehicle") or "")})
        except (TypeError, ValueError, KeyError):
            continue
    out.sort(key=lambda r: r["time"])
    return out


class WebMap:
    """127.0.0.1:8111 as War Thunder serves it, from a table: each player's latest position at the replay's time."""

    COLORS = ("#174DFF", "#f40C00")

    def __init__(self, rows: list[dict], *, speed: float = 1.0, start: float = 0.0, loop: bool = False) -> None:
        if not rows:
            raise SystemExit("no rows with time, x and z")
        self.rows, self.speed, self.loop = rows, max(0.01, speed), loop
        xs, zs = [r["x"] for r in rows], [r["z"] for r in rows]
        pad = 0.05 * max(max(xs) - min(xs), max(zs) - min(zs), 1.0)
        side = max(max(xs) - min(xs), max(zs) - min(zs)) + 2 * pad
        self.min_x, self.min_y = min(xs) - pad, min(zs) - pad
        self.max_x, self.max_y = self.min_x + side, self.min_y + side
        self.t0 = rows[0]["time"] + start
        self.t1 = rows[-1]["time"]
        self.began = time.monotonic()
        teams = sorted({r["team"] for r in rows})
        self.team_color = {t: self.COLORS[i % 2] for i, t in enumerate(teams)}
        self.me = rows[0]["player"]

    def now(self) -> float:
        t = self.t0 + (time.monotonic() - self.began) * self.speed
        if self.loop and t > self.t1:
            self.began = time.monotonic()
            t = self.t0
        return t

    def objects(self) -> list[dict]:
        t = self.now()
        last: dict[str, dict] = {}
        prev: dict[str, dict] = {}
        for r in self.rows:
            if r["time"] > t:
                break
            if t - r["time"] > 10:
                continue
            if r["player"] in last:
                prev[r["player"]] = last[r["player"]]
            last[r["player"]] = r
        out = []
        for p, r in last.items():
            u = (r["x"] - self.min_x) / (self.max_x - self.min_x)
            v = (self.max_y - r["z"]) / (self.max_y - self.min_y)
            q = prev.get(p, r)
            dx, dy = r["x"] - q["x"], q["z"] - r["z"]
            n = max(1e-6, (dx * dx + dy * dy) ** 0.5)
            out.append({"type": "ground_model", "icon": "Player" if p == self.me else "MediumTank",
                        "color": "#faC81E" if p == self.me else self.team_color.get(r["team"], "#f40C00"),
                        "x": round(u, 5), "y": round(v, 5), "dx": round(dx / n, 4), "dy": round(dy / n, 4)})
        return out

    def serve(self, port: int) -> ThreadingHTTPServer:
        web = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):  # noqa: ANN002
                pass

            def do_GET(self) -> None:  # noqa: N802
                p = self.path.split("?")[0]
                if p == "/map_info.json":
                    doc = {"valid": True, "map_min": [web.min_x, web.min_y], "map_max": [web.max_x, web.max_y],
                           "grid_steps": [200.0, 200.0], "grid_zero": [web.min_x, web.max_y],
                           "map_generation": 1, "hud_type": 0}
                elif p == "/map_obj.json":
                    doc = web.objects()
                elif p == "/indicators":
                    doc = {"valid": True, "army": "tank", "type": "replay"}
                elif p == "/state":
                    doc = {"valid": False}
                elif p == "/hudmsg":
                    doc = {"events": [], "damage": []}
                elif p == "/gamechat":
                    doc = []
                elif p == "/mission.json":
                    doc = {"objectives": [], "status": "running"}
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = json.dumps(doc).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", port), H)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server


# ------------------------------------------------------------------ in-process watcher


def run_adapter(adapter, data: Path, stop: threading.Event) -> None:
    """One adapter polled here as the watcher would poll it while its game runs."""
    from heat3d_watch.adapters.base import Context
    from heat3d_watch.config import Settings

    ctx = Context(Settings(data=str(data)), data)
    adapter.start(ctx)
    try:
        while not stop.is_set():
            adapter.poll(ctx)
            stop.wait(adapter.interval)
    finally:
        adapter.stop(ctx)


def replay_session(folder: Path, data: Path, *, speed: float, start: float, stop: threading.Event) -> None:
    """A recorded session's rows into a new session, at their own pace."""
    from heat3d_watch.session import Axes, Session

    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    rows = [json.loads(x) for x in (folder / "events.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    rows.sort(key=lambda r: float(r.get("time", 0)))
    axes = Axes(**{k: v for k, v in (meta.get("axes") or {}).items() if k in Axes.__dataclass_fields__})
    extra = {k: v for k, v in meta.items() if k in ("map", "map_id", "map_min", "map_max", "mission", "origin")}
    s = Session.open(data, meta.get("game") or "replay", (meta.get("adapter") or "replay") + "-replay", axes=axes,
                     source=f"live replay of {folder.name}", multiplayer=bool(meta.get("multiplayer")), meta=extra,
                     geo=meta.get("geo"))
    t0 = (float(rows[0].get("time", 0)) if rows else 0.0) + start
    began = time.monotonic()
    try:
        for r in rows:
            t = float(r.get("time", 0))
            if t < t0:
                continue
            wait = began + (t - t0) / speed - time.monotonic()
            if wait > 0 and stop.wait(wait):
                return
            r = dict(r)
            event = r.pop("event", "position")
            r.pop("ms", None)
            r.pop("time", None)
            s.event(event, t=t - t0, **r)
    finally:
        s.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("what", choices=("acmi", "session", "wt"))
    ap.add_argument("path", type=Path)
    ap.add_argument("--speed", type=float, default=1.0)
    ap.add_argument("--start", type=float, default=0.0)
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--watch", action="store_true", help="read it with the watcher's adapter here and serve 3DHeat's live view")
    ap.add_argument("--port", type=int, default=TACVIEW_PORT, help="the Tacview host's port")
    ap.add_argument("--wt-port", type=int, default=8111)
    ap.add_argument("--live-port", type=int, default=41980)
    ap.add_argument("--data", type=Path, default=None)
    ap.add_argument("--seconds", type=float, default=0.0, help="stop after this long (0: at the end, or Ctrl+C)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s")
    data = args.data or Path(tempfile.mkdtemp(prefix="heat3d-live-replay-"))
    os.environ.setdefault("HEAT3D_WATCH_HOME", str(data))
    stop = threading.Event()
    threads: list[threading.Thread] = []
    from heat3d_watch.live import hub

    if args.what == "session" or args.watch:
        if not hub.start(args.live_port):
            print(f"Port {args.live_port} is taken (a watcher running?): stop it or give --live-port.", file=sys.stderr)
            return 1
        print(f"3DHeat Live: http://127.0.0.1:{hub.port}/live/stream (sessions in {data})")
    if args.what == "acmi":
        host = TacviewHost(args.path, port=args.port, speed=args.speed, start=args.start, loop=args.loop)
        threads.append(threading.Thread(target=host.serve, daemon=True))
        print(f"Tacview real-time host on 127.0.0.1:{host.port}: {len(host.frames)} frames, "
              f"{host.frames[-1][0] - host.frames[0][0]:.0f} s")
        if args.watch:
            from dataclasses import replace

            from heat3d_watch.adapters.tacview import ADAPTERS

            adapter = replace(ADAPTERS[0], port=host.port)
            threads.append(threading.Thread(target=run_adapter, args=(adapter, data, stop), daemon=True))
    elif args.what == "wt":
        web = WebMap(load_table(args.path), speed=args.speed, start=args.start, loop=args.loop)
        web.serve(args.wt_port)
        print(f"War Thunder web map on 127.0.0.1:{args.wt_port}: {len(web.rows)} rows, {web.t1 - web.t0:.0f} s")
        if args.watch:
            from dataclasses import replace

            from heat3d_watch.adapters.warthunder import ADAPTERS as WT

            adapter = replace(next(a for a in WT if a.id == "warthunder-webmap"), url=f"http://127.0.0.1:{args.wt_port}")
            threads.append(threading.Thread(target=run_adapter, args=(adapter, data, stop), daemon=True))
    else:
        threads.append(threading.Thread(target=replay_session, args=(args.path, data),
                                        kwargs={"speed": args.speed, "start": args.start, "stop": stop}, daemon=True))
    for t in threads:
        t.start()
    try:
        end = time.monotonic() + args.seconds if args.seconds else None
        while any(t.is_alive() for t in threads) and (end is None or time.monotonic() < end):
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        if args.what == "acmi":
            host.stop.set()
            host.sock.close()
        for t in threads:
            t.join(5)
        hub.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
