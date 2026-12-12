---
title: "Deadlock (replays)"
parent: Games
nav_order: 12
---

# Deadlock (replays)

After a match of Deadlock, the watcher turns the replay the game saved into files you can look at on a map in the 3DHeat viewer.

*Technical details: adapter `deadlock-demos`, kind [`replay`](sources-and-rules.md); it runs all the time (it does not wait for a game to start) and looks for new data every 5 s.*

## What is recorded

- every hero's position, facing, health, level, souls and score, 8 times a second
- kills, deaths and assists where they happened; Guardians, Walkers, Base Guardians, Shrines, the Patron and the Mid-Boss where they fell
- every ability cast, every shot (with its direction), damage between heroes, souls, item buys, chat, map pings and map lines
- every other unit (troopers, neutrals, objectives, summons) once a second
- the result and every player's line; the signed-in player's as statistics
- everything else the demo holds, kept whole beside the table: every network message, every entity property change, every string table entry

## Where it comes from

demos Deadlock saves: &lt;Deadlock>/game/citadel/replays/&lt;match id>.dem (match history -> the match -> Download Replay)

## How to switch it on

download a match's replay in Deadlock (match history -> the match -> Download Replay); install the reader: github.com/Holdi601/3DHeat-Ext-Deadlock (`heat3d-deadlock`, brings gem-dota)

## How it works

Replays and demos: what a game saves of a match, converted once the match is over.

A replay holds everything a live interface keeps back in multiplayer games -
every player's position, every kill where it happened - and it is a file the
game writes for its players, so reading it touches nothing in the game. The
watcher looks at the folders games save them to, waits until a new file has
stopped growing (the game is still writing it otherwise), and converts it in a
worker thread, so a long conversion never holds up the rest of the watcher.

The first time a folder is seen, the replays already in it are only noted, not
converted: a player with years of demos would otherwise find the watcher busy
for a day. `python -m heat3d_watch replays <adapter> [folder]` converts the
existing ones on request.

The same module also serves: [Counter-Strike 2 (replays)](game-cs2-demos.md), [Dota 2 (replays)](game-dota-replays.md), [Squad (replays)](game-squad-demos.md), [War Thunder (replays)](game-warthunder-replays.md), [World of Tanks (replays)](game-wot-replays.md), [World of Warships (replays)](game-wows-replays.md).

## Positions and axes

| | |
|---|---|
| Positions recorded | yes |
| Up axis | `z` |
| Units | Deadlock world units (an inch; the minimap spans -10752..10752) |
| Mirrored for the viewer | `y` |
| Unit scale (`scale`: the viewer multiplies positions by it) | 1 |

These go into each session's `meta.json` (`axes`) and, when the session has positions, into `heat.parquet`'s footer, so the 3DHeat viewer turns and scales the rows by itself - see [The data](the-data.md).

## Multiplayer

- Marked as played online (`multiplayer`): **yes**. `games --markdown` shows this as "allowed (reads only what the game publishes)".
- Kind `replay`: it reads only what the game or platform hands out (replays and demos the game saves), so it records in online play as well as offline; the flag decides only whether memory may ever be read.
- Memory: **never** read by this adapter. Only `memory` adapters read memory, and never for a game marked as played online - see [Sources and rules](sources-and-rules.md).

## Statistics recorded

Statistic keys this adapter's code sets by name (each session's `stats` in `meta.json` and the `stats` table of `watcher.sqlite`):

`duration`, `hero`, `team`, `won`

A key in braces is completed at run time (`score.{team}` is one key per team). Keys the code takes from a table of the game's fields or from the game's own stat names are not in this list; "What is recorded" above names them.

## Completeness

The converter this adapter runs follows 3DHeat's [converter rule](https://github.com/Holdi601/3DHeat/blob/main/docs/converters.md): what the replay holds is read or kept, never dropped - read into the table and the match document, everything else kept whole in sidecars beside them, counted in the match document's `selfCheck.completeness`. The converter's own documentation lists what it reads, keeps raw and cannot read.

## Verified

checked on a real match's demo: deaths and kills match the game's own scoreboard for all twelve players, and the heroes stand on the level the reader builds from the install; the folder watch and statistics by tests on synthetic data

## Source

[heat3d_watch/adapters/replays.py](https://github.com/Holdi601/3DHeat-Watcher/blob/main/heat3d_watch/adapters/replays.py)

<!-- Generated from the adapter by tools/gen_game_pages.py; change the adapter and run it again rather than editing this page. -->
