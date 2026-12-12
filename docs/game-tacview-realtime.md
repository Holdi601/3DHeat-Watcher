---
title: "DCS World (live data)"
parent: Games
nav_order: 11
---

# DCS World (live data)

While you play DCS World, the watcher saves the data the game itself sends out, so you can look at it later on a map in the 3DHeat viewer.

*Technical details: adapter `tacview-realtime`, kind [`telemetry`](sources-and-rules.md); it runs while `DCS.exe` or `DCS_server.exe` is running and looks for new data every 0.05 s.*

## What is recorded

- every object the exporter sends - aircraft, helicopters, ground units, ships, weapons - spawned, five positions a second each (lat/lon/alt as columns, metres east/up/north of the recording's reference point as x/y/z), attitude and heading, name, pilot, coalition, colour, country, group
- takeoffs and landings, objects destroyed or removed, messages and bookmarks
- objects, destroyed, takeoffs, landings
- every line of the stream kept whole in heat.raw.parquet

## Where it comes from

Tacview's real-time telemetry (the game's Tacview exporter), TCP 127.0.0.1:42674

## How to switch it on

in DCS: Options > Special > Tacview > Real-time telemetry: on, port 42674, password empty (Tacview's exporter must be installed)

## How it works

Tacview real-time telemetry: every object of a flight, as the simulator's Tacview exporter streams it.

Tacview's exporter inside DCS World (and DCS2ACMI, Falcon BMS, other sims with
a Tacview exporter) serves a recording while it is made, on TCP port 42674
("Real-time telemetry" in the game's Tacview settings). Any number of clients
may connect; this adapter is one, as the Tacview program itself is. The
protocol is Tacview's public one
(<https://raia-software-inc.gitbook.io/tacview/technical-documentation/real-time-telemetry-public-protocol>):

```text
host   -> "XtraLib.Stream.0\n" "Tacview.RealTimeTelemetry.0\n" <host name> "\n" "\0"
client -> "XtraLib.Stream.0\n" "Tacview.RealTimeTelemetry.0\n" <client name> "\n" <password hash> "\0"
```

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

## Positions and axes

| | |
|---|---|
| Positions recorded | yes |
| Up axis | `y` |
| Units | metres (east, altitude, north from the recording's reference point) |
| Mirrored for the viewer | `z` |
| Unit scale (`scale`: the viewer multiplies positions by it) | 1 |

These go into each session's `meta.json` (`axes`) and, when the session has positions, into `heat.parquet`'s footer, so the 3DHeat viewer turns and scales the rows by itself - see [The data](the-data.md).

## Multiplayer

- Marked as played online (`multiplayer`): **yes**. `games --markdown` shows this as "allowed (reads only what the game publishes)".
- Kind `telemetry`: it reads only what the game or platform hands out (a UDP port or shared memory the game publishes), so it records in online play as well as offline; the flag decides only whether memory may ever be read.
- Memory: **never** read by this adapter. Only `memory` adapters read memory, and never for a game marked as played online - see [Sources and rules](sources-and-rules.md).

## Statistics recorded

Statistic keys this adapter's code sets by name (each session's `stats` in `meta.json` and the `stats` table of `watcher.sqlite`):

`destroyed`, `objects`, `{r.event}s`

A key in braces is completed at run time (`score.{team}` is one key per team). Keys the code takes from a table of the game's fields or from the game's own stat names are not in this list; "What is recorded" above names them.

## Completeness

The watcher follows 3DHeat's [converter rule](https://github.com/Holdi601/3DHeat/blob/main/docs/converters.md): what the source holds is read or kept, never dropped. Besides the rows, every packet, page, line or reply the adapter receives is kept whole in the session's `heat.raw.parquet` (columns `time`, `ms`, `type`, `used`, `payload`, `text`, then any field kept by name; `used` marks what also became rows), and `meta.json`'s `selfCheck.completeness` counts each `type` - `lost` is 0.

**Read**

- object lines: T (position, attitude), Name, Type, Pilot, Coalition, Color, Country, Group, Parent into rows (positions thinned to 5 a second per object)
- events: TakenOff, Landed, Destroyed, Message, Bookmark; removals (-id) as death or left
- globals: ReferenceLongitude/Latitude, ReferenceTime, RecordingTime, DataSource, DataRecorder, Title into meta.json

**Kept raw**

- every line of the stream, whole, as `text` under its kind: header, comment, time, remove, global, event, object

**Not available**

- nothing the stream holds is dropped; what the exporter does not send (a server's restrictions) is not there

**Size**: the stream's own size: a busy server mission 50-300 MB of text an hour before zstd

## Verified

handshake from Tacview's public protocol page; the stream tested by replaying real DCS Tacview recordings through tools/live_replay.py's real-time host, not yet against DCS itself

## Source

[heat3d_watch/adapters/tacview.py](https://github.com/Holdi601/3DHeat-Watcher/blob/main/heat3d_watch/adapters/tacview.py)

<!-- Generated from the adapter by tools/gen_game_pages.py; change the adapter and run it again rather than editing this page. -->
