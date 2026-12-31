# Changelog

## 1.7.0

- **A clear start page.** It says whether your games are being watched, what was caught last and what needs you;
  everything else is small below.
- **Start with Windows.** A new switch, off at first: the Watcher then starts when you sign in, without a window, only as
  the icon by the clock.
- **Opening it is enough.** Once you have said what to watch, the Watcher begins by itself when it is opened. The start
  page says so. **Pause** stops it, and it stays paused until you start it again.
- **In German too.** The window speaks German or English; one click on the left changes it.
- **A new window for new versions** says what is new in plain words and shows how far the update is.

### Details

- The question before originals are deleted has the look of the window.
- When converting is off, the start page says so once, with the button that switches it on. **Leave it so** makes the line
  go for good.
- `heat3d-watcher --background` starts it without its window.
- A command whose caller was closed meanwhile ends by itself; it no longer leaves an error window behind.

## 1.6.2

- **Your matches count again.** Replays that the Watcher turns into matches show up with their map, score and events.
  What went wrong before is put right at the next start.
- **You decide whether replays become matches.** Off now means off. When new replays wait, **Games and replays** says
  so and has a button to switch it on, for one game or for all. What waited is converted too.
- **Converters from the 3DHeat app are found by themselves.** Nothing has to be set up twice.
- **Coming from 1.6.0 or older:** download this version once by hand and replace the folder; your recordings and
  settings stay. After that, updates install themselves.

### Details

- Counter-Strike 2 and War Thunder matches were reported as failed, World of Tanks, World of Warships and Squad left
  nothing at all. The first two are finished from the files that are there; replays of the other three are tried once
  more, if they still exist.
- Up to 1.6.1 the Watcher converted new replays even with the switch off, as long as the library question was not
  answered. If you never touched the switch, it is off: press **Switch on for every game** once.
- You do not have to choose a library folder first. Until you do, the matches go to the Watcher's own folder, and the
  page says where that is.
- New command `convert`: shows per game whether new replays are converted; `convert --on`, `convert cs2 --off`.
- A converted match is read as loose files or as one `.3dheat` file, and its own table is never mixed up with the extra
  tables beside it.
- An older 3DHeat app that cannot convert without its window is no longer started for new replays.
- Everything of 1.6.1 (below) is in this version too.

## 1.6.1

- **Updates now really install themselves.** Coming from 1.6.0 or older: download this version once by hand and
  replace the folder; your recordings and settings stay.
- **An update can no longer leave you without a Watcher.** The new version is tried first. If something goes wrong, the
  old one comes back by itself and tells you.
- **Your own files stay.** What you keep in the program's folder is still there after an update.
- **Copies of replays are safer.** A replay that cannot be read just now is copied later and no longer holds up the
  others, and no copy is ever written over another file.

### Details

- Windows: `update` and `--update` replace the whole program with the release's package, checked against its checksums
  and started once before it takes the old one's place. The same version is not tried again by itself for a day after
  it failed.
- A program in the 3DHeat app's folder gets the new version beside the old one, as the app does it.
- The release's source archive carries no `VERSION` file any more. A source folder downloaded as an archive (1.6.0 or
  older) is replaced once by hand too; a git clone updates as before.
- The game's own folder, named as a folder with copies, does not count as one.

## 1.6.0

- **Copies of replays a game deletes by itself:** World of Warships keeps its newest 30 replays, Rainbow Six Siege 12
  matches, War Thunder and World of Tanks replace older ones too. With the new switch (off at first; on the page
  **Games and replays**, in the app, or `heat3d_watch copies --on`) every finished replay is copied into the
  library's Originals folder. The game's own file is never touched, and no battle is kept twice.
- The question where your library should be says why it suggests a drive (it has the most room), and when the drive
  of the folders you already have is nearly full; then the new folder is ticked.
- Every session's table checks itself: are the units there, inside the map, moving at a plausible speed,
  for the whole length, with their kills? The answer, `good` or `incomplete` with the reason, is in the
  table's footer (`heat3d_check`), in the match document (`selfCheck.check`) and on one `HEAT3D_CHECK` line per file
  (https://github.com/Holdi601/3DHeat/blob/main/docs/converters.md#the-verdict).
- Every recorded lap says whether it is whole (`selfCheck.check` in the lap, or in each lap of a session): positions
  there, the way driven fits the speed, no stretch missing in the middle, the length fits the game's lap time. A lap
  not driven or recorded from line to line is said to be a part, not blamed.
- **Games and replays**, a page of the window: every game with its own switches - watch it or not, turn new
  replays into matches right away or not, and what becomes of the original afterwards (it stays, moves into
  the library, or goes to the recycle bin) - over one default. The 3DHeat app shows and changes the same
  settings. The first start asks where your library should be.
- With the 3DHeat app installed, its Library turns the new replays of Counter-Strike 2, Dota 2, Deadlock, War
  Thunder, World of Tanks, World of Warships and Squad into matches in your library, also while the app is closed (the
  watcher starts it without a window); the player's statistics are kept as before. Without the app the watcher
  converts them into its sessions folder as it did, and never moves or deletes an original.
- The extractors' levels and matches folders follow the library's folder.

## 1.5.0

- Deadlock demos (`deadlock-demos`): each demo Deadlock downloads to `<Deadlock>/game/citadel/replays`
  becomes a session, read by the separate reader `heat3d-deadlock` (3DHeat-Ext-Deadlock): every hero's
  track, kills, objectives, abilities and shots; the signed-in player's line as statistics.
- Live view: every row a session records goes at once to 3DHeat's Live view, over a small web server on
  127.0.0.1:41980 (Server-Sent Events: the open sessions, their rows so far, then the new ones; the map
  picture where the game gives one). Only pages of this machine may read it. Settings `live`, `live_port`.
  See docs/live.md.
- Tacview real-time telemetry (`tacview-realtime`): every object DCS's Tacview exporter streams on port
  42674, five positions a second each, with takeoffs, landings, deaths and messages; every line kept raw.
- `tools/live_replay.py`: plays a Tacview recording as a real-time exporter, a table of positions as War
  Thunder's web map, or a recorded session, through the live path - for testing without a game.

## 1.4.0

- `plugin.json`: the manifest 3DHeat's Games page reads to know what this tool does, which games it is
  for and how to call it. The release archive carries it and the tool's icon (`icon-64.png`) beside the
  program.
- The shared app (3DHeat extractor kit) with new-content detection: `status --json` reports content
  entries and the install's new items beside the maps, and `check-new [--json] [--auto-extract]` is the
  unattended check that skips the game while it runs or updates and extracts only what is new (never
  replaces files).
- Outputs made before the extract record (`.heat3d-extract.json`) existed are no longer all called
  outdated: when every output is newer than the game files it was made from it counts as current
  (`"untracked": true` in `status --json`), otherwise outdated.

## 1.3.0

- An icon by the clock while it records (Windows): its tooltip and the first line of its menu say what is
  being recorded and for how long; Open brings the window back, Pause stops the recording (what was
  recorded is saved) and Resume starts the same one again, Quit stops it and ends the program. Closing
  the window during a recording keeps recording in the background instead of asking.

## 1.2.0

- Gunner, HEAT, PC!: a recorder mod for MelonLoader ([mods/ghpc](mods/ghpc/README.md)).
  - It writes each mission into one `.3dheat` file the 3DHeat viewer opens directly: every unit's track,
    turret and gun, every round fired, hits with the point on the vehicle struck, the plate, the impact
    angle and speed and whether it penetrated, what each hit did, kills, and the mission's result.
  - It reads the game and changes nothing in play. Its file is written on a thread of its own.
  - `ghpc status|install|remove` (and the window's *Install or update the GHPC recorder*) finds the game,
    checks MelonLoader, and installs or updates the mod after asking. `setup ghpc --apply` does the same.
  - The new `ghpc` adapter files each mission as a session.
  - Not yet run in the game: the file format is tested with a made-up mission; the first run writes a probe
    of what the mod found in the game.
- Its own icon: the 3DHeat cube with a text badge for its game (letters in 3DHeat's colours), as the
  program, window, taskbar and docs icon.
- A new window: the 3DHeat look in dark and light (follows the system, switchable), the logo and
  icon, sharp at any display scaling. Four steps: find the game (each requirement with its fix),
  choose (maps ticked when there is something to do, filters, search; jobs with their fields
  inline), work (progress, time left, cancel), done (open in 3DHeat, open the output folder, and
  for a failure what went wrong and what to do, copy details, report a problem).
- No console window on Windows: the program is a window program. From a terminal it still prints
  as before; `heat3d-watcher-cli.cmd` beside it waits for it in a terminal and passes its exit code.
- The update offer in the same look: Update now / Later / Skip this version, and "Update
  automatically" from the dialog.
- CI draws every page and dialog of the window (on Linux under a virtual display) and checks the
  Windows build is a window program.
- Watching runs until you press Stop, with its running time and last line; "Which games are
  running now" and "What each game gives" open in a window of their own.

## 1.1.0

- A standalone program for Windows, Linux and macOS (no Python needed), built by CI with a `SHA256SUMS` file.
  Without arguments it opens a window: start and stop watching, open the sessions folder, which games are
  running and what each gives, and updates. `heat3d-watcher <command>` runs every command unchanged.
- Updates ask first. The background loop announces a newer release once (log and notification) and installs
  it only when automatic updates were chosen (`--auto-update`, the window's *Update automatically*, or `HEAT3D_AUTO_UPDATE=1`); other commands show the release's notes and ask
  (update now / later / skip this version).
- `stop` asks a running watcher to end cleanly (it closes its sessions first); `open` opens the sessions folder.
- A `pyproject.toml` with the watcher's needs and the `heat3d-watch` command.

## 1.0.3

- osu! replays removed: out of scope (2D game).
- Dota 2, League of Legends and VALORANT replays are read by tools of their own, each its own
  project: [3DHeat-Ext-DotaReplay](https://github.com/Holdi601/3DHeat-Ext-DotaReplay)
  (`heat3d-dota-replay`, which brings gem-dota) and [3DHeat-Ext-Riot](https://github.com/Holdi601/3DHeat-Ext-Riot)
  (`heat3d-riot-replays`). The `dota-replays`, `lol-replays` and `valorant-replays` adapters,
  `replays <adapter>` and `dota-replay --convert` run them when they are on PATH, installed, or beside the
  watcher (`HEAT3D_DOTA_REPLAY`, `HEAT3D_RIOT_REPLAYS` name a source folder), and
  record the same sessions as before; without one they say where to get it. The `dota-replay` download and
  the League timeline from Riot's API stay in the watcher. gem-dota leaves the watcher's optional
  requirements ([Replays](docs/commands.md#replays)).
- `dota-map`: the Dota 2 map from your own install as a 3D level for the viewer - ground, cliffs,
  water, trees and buildings in the Dota replay tables' frame. The reader of the game's files lives in
  its own tool, [3DHeat-Ext-Dota](https://github.com/Holdi601/3DHeat-Ext-Dota) (`heat3d-dota-maps`);
  `dota-map` runs it when it is installed and says where to get it when not
  ([Dota 2 map](docs/dota-map.md)).
- Game pages open with a plain sentence, show only their own game's part of a shared module, and list
  the environment variables the adapter reads; `tools/gen_game_pages.py --check` finds stale pages and
  also refreshes the games table of `docs/watcher.md`.
- Documentation: a "Before you start" page for newcomers, a generated command and column reference
  (`tools/gen_docs_reference.py`), the release checklist (`docs/maintaining.md`).
- README: a quick start for new users.

## Docs

Where each feature is documented (<https://holdi601.github.io/3DHeat-Watcher/>):

| Feature | Page |
|---|---|
| Installing, first run | [Before you start](docs/before-you-start.md), [Installing and running](docs/installing-and-running.md) |
| Every game, what it records and how to switch it on | [Games](docs/games.md), a page per game, [All games in one table](docs/watcher.md) |
| Session folders, `events.jsonl`, `heat.parquet`, `meta.json`, `watcher.sqlite`, CSV | [The data](docs/the-data.md) |
| `run`, `games`, `setup`, `status`, `sessions`, `stats`, `table`, `replays`, `dota-replay`, `dota-map`, `update`, `config` | [Commands](docs/commands.md) |
| The Dota 2 map as a 3D level (made by 3DHeat-Ext-Dota) | [Dota 2 map](docs/dota-map.md) |
| Kinds of source, multiplayer rules, declined games | [Sources and rules](docs/sources-and-rules.md) |
| NVIDIA highlights and their positions | [NVIDIA Highlights](docs/nvidia-highlights.md) |
| Arma 3 and Arma Reforger server recorders | [Server recorder mods](docs/server-mods.md) |
| Single-player memory profiles | [Reading memory](docs/memory-reading.md) |
| Release check and self-update | [Updates](docs/updates.md) |
| Writing an adapter, regenerating pages | [Development](docs/development.md) |
| Every option and column, generated | [Reference](docs/cli-reference.md) |
| Release checks for the docs | [Maintaining](docs/maintaining.md) |
