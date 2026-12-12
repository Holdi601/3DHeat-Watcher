---
title: Live view
nav_order: 5.5
---

# Live view

While a game runs, the watcher hands every row it records to 3DHeat at once, so 3DHeat's **Watch a game live**
button shows the match as it happens: positions, trails, events and the heat building up, on the
game's level. Afterwards the same session is an ordinary recording (`heat.parquet`).

## How it works

- The watcher runs a small web server on **127.0.0.1:41980** (only this machine; setting `live_port`).
  Switch it off with `config --set live=false`.
- `GET /live/stream` is a stream of Server-Sent Events: `hello`, then for every open session a
  `session` event (game, adapter, axes, the reading instructions `heat.parquet`'s footer will carry,
  meta such as the map) and `rows` events with the session's rows exactly as `events.jsonl` holds them
  (`from` numbers the first row, so gaps and repeats are seen). A viewer that connects mid-match gets
  every row so far first. `end` says a session closed. A `: ping` line comes every 2 seconds.
- `GET /live/sessions` lists the open sessions; `GET /live/map.img?id=<session>` is the map picture where
  the game gives one (War Thunder's web map).
- Pages from other machines or websites are refused: only `localhost`, `127.0.0.1` and the 3DHeat desktop
  app may read it.

Every adapter that records positions is live this way: War Thunder's web map, DCS (the hook and
Tacview's real-time telemetry), Forza, F1, the Kunos and other racing sims, X-Plane, MSFS, ... - it is
the same row stream the session files are written from.

## Tacview real-time telemetry (DCS)

The `tacview-realtime` adapter connects to Tacview's exporter inside DCS (TCP 42674, Tacview's public
real-time protocol) and records every object it sends: aircraft, ground units, ships, weapons. Switch it
on in DCS: Options > Special > Tacview > Real-time telemetry, port 42674, no password. On a multiplayer
server, the server's settings decide what the exporter sends.

## Testing without a game

`tools/live_replay.py` plays a recording through the same path, at the pace it was recorded:

```text
python tools/live_replay.py acmi <recording.acmi> --watch     a Tacview recording, as DCS's exporter
python tools/live_replay.py wt <table.parquet> --watch        positions as War Thunder's web map
python tools/live_replay.py session <session folder>          a session the watcher recorded
```

`--speed 4` plays four times faster, `--start 600` skips ten minutes, `--loop` starts over. With
`--watch` the watcher's own adapter reads the replayed source and serves 3DHeat on 127.0.0.1:41980 (stop
a running watcher first, or give `--live-port`). Then press **Watch a game live** in 3DHeat.
