"""
`python -m heat3d_watch <command>`

    run        watch in the background: record every game that is running
    games      what each game gives and from where (--markdown for the docs)
    setup      switch a game's own output on (--apply to change files)
    status     which games are running now and what would be recorded
    sessions   the recordings so far
    stats      totals per game; --game for one, --csv DIR to write the tables out
    table      rebuild a session's heat.parquet from its events.jsonl
    replays    convert the replays already on disk for one adapter (or a folder of them)
    convert    whether new replays are converted by themselves, per game (--on, --off)
    dota-replay  download a public Dota 2 match's replay by its id (--convert to convert it now)
    dota-map   the Dota 2 map as a level (.glb), made by the 3DHeat-Ext-Dota converter when installed
    update     update the tools to the newest release (--check to only ask)
    config     show the settings, or change them (--set key=value ...)
"""

from __future__ import annotations

import argparse
import csv
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

from . import __version__, db
from .adapters import Context, broken, load
from .config import Settings, load as load_settings, parse, parse_item, save as save_settings
from .session import Axes, write_table


def _logging(settings: Settings, verbose: bool) -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [logging.FileHandler(settings.data_dir / "watcher.log", encoding="utf-8")]
    handlers.append(logging.StreamHandler(sys.stderr))
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=handlers,
    )


def running(data_dir: Path) -> int:
    """The process of the watcher that runs for a data folder, or 0."""
    import os

    import psutil

    try:
        pid = int((data_dir / "watcher.lock").read_text(encoding="utf-8").strip())
        name = psutil.Process(pid).name().lower() if pid != os.getpid() and psutil.pid_exists(pid) else ""
        return pid if "python" in name or "heat3d" in name else 0
    except (OSError, ValueError, psutil.Error):
        return 0


def cmd_run(args: argparse.Namespace, s: Settings) -> int:
    import os

    from .watcher import Watcher

    _logging(s, args.verbose)
    # One watcher per data folder: two would record every game twice, and the
    # second would take the first's open sessions for ones left by a crash.
    lock = s.data_dir / "watcher.lock"
    pid = running(s.data_dir)
    if pid:
        print(f"A watcher is already running (process {pid}) for {s.data_dir}.", file=sys.stderr)
        return 1
    lock.write_text(str(os.getpid()), encoding="utf-8")
    from .watcher import STOP_FILE

    try:
        (s.data_dir / STOP_FILE).unlink()  # a stop asked of a watcher that is gone
    except OSError:
        pass
    try:
        Watcher(s).run(once=args.once)
    finally:
        try:
            if lock.read_text(encoding="utf-8").strip() == str(os.getpid()):
                lock.unlink()
        except OSError:
            pass
    return 0


def markdown_cell(text: str) -> str:
    """
    Text for one cell of a Markdown table, safe for kramdown and GitHub alike:
    code spans kept (their pipes escaped), and outside them everything Markdown
    or HTML would take for markup - `<CS2>` would vanish as a tag, `*` start an
    emphasis, `|` end the cell, a path's backslash escape the next character -
    written so it shows as typed.
    """
    pieces = text.split("`")
    if len(pieces) % 2 == 0:
        pieces[-2:] = ["`".join(pieces[-2:])]  # an unclosed span is plain text
    out = []
    for i, piece in enumerate(pieces):
        if i % 2:
            out.append(piece.replace("|", "\\|"))
            continue
        piece = re.sub(r"\\(?=[!-/:-@\[-`{-~])", r"\\\\", piece)
        piece = piece.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        piece = piece.replace("*", "\\*").replace("|", "\\|")
        out.append(piece)
    return "`".join(out)


def cmd_games(args: argparse.Namespace, s: Settings) -> int:
    adapters = sorted(load().values(), key=lambda a: (a.game.lower(), a.id))
    if args.markdown:
        print("| Game | What is recorded | From where | To switch it on | Online play | Checked |")
        print("|---|---|---|---|---|---|")
        for a in adapters:
            # One item a line: the only HTML in the table is the break between them.
            records = "<br>".join(markdown_cell(r) for r in a.records)
            online = "allowed (reads only what the game publishes)" if a.multiplayer and a.kind != "memory" else (
                "never read while online" if a.kind == "memory" else "single-player"
            )
            cells = (markdown_cell(a.game), records, markdown_cell(a.source), markdown_cell(a.enable or "-"), online,
                     markdown_cell(a.verified or "-"))
            print("| " + " | ".join(cells) + " |")
        return 0
    for a in adapters:
        missing = a.missing()
        state = f"  [unavailable: {missing}]" if missing else ""
        print(f"{a.game}  ({a.id}, {a.kind}){state}")
        print(f"    from: {a.source}")
        for r in a.records:
            print(f"    - {r}")
        if a.enable:
            print(f"    switch on: {a.enable}")
    for module, why in broken.items():
        print(f"(adapter module {module} not loaded: {why})")
    return 0


def cmd_setup(args: argparse.Namespace, s: Settings) -> int:
    adapters = load()
    targets = list(adapters.values()) if args.adapter == "all" else [adapters[args.adapter]] if args.adapter in adapters else []
    if not targets:
        print(f"no adapter {args.adapter!r}; `games` lists them", file=sys.stderr)
        return 2
    ctx = Context(s, s.data_dir)
    changed = False
    for a in targets:
        if not a.can_setup:
            # Nothing setup could switch on; asked for by name, it says what is needed instead.
            if args.adapter != "all":
                print(f"{a.id}: nothing for setup to change; {a.enable or 'it needs nothing switched on'}")
            continue
        changes = a.setup(ctx, apply=args.apply)
        changed = changed or bool(changes)
        for c in changes:
            print(f"{a.id}: {'changed' if args.apply else 'would change'}: {c}")
        if not changes and args.adapter != "all":
            print(f"{a.id}: nothing to change")
    if not changed:
        if args.adapter == "all":
            print("Nothing to change.")
    elif not args.apply:
        print("Nothing was changed. Run again with --apply to make these changes.")
    return 0


def cmd_status(args: argparse.Namespace, s: Settings) -> int:
    from .watcher import Watcher, running_processes

    w = Watcher(s)
    want = w.wanted(running_processes())
    print(f"3DHeat Watcher {__version__}; data in {s.data_dir}")
    games = [w.adapters[a] for a in want if not w.adapters[a].always]
    print("Games running: " + (", ".join(f"{a.game} ({a.id})" for a in games) if games else "none"))
    print("Always on: " + ", ".join(a for a in want if w.adapters[a].always))
    return 0


def cmd_sessions(args: argparse.Namespace, s: Settings) -> int:
    con = db.connect(s.data_dir)
    q = "SELECT game, adapter, datetime(started,'unixepoch','localtime'), ROUND(seconds/60.0,1), events, positions, folder FROM sessions"
    params: tuple = ()
    if args.game:
        q += " WHERE game = ?"
        params = (args.game,)
    q += " ORDER BY started DESC LIMIT ?"
    for row in con.execute(q, (*params, args.limit)):
        game, adapter, start, minutes, events, positions, folder = row
        print(f"{start}  {game:28.28}  {minutes:7} min  {events:7} events  {positions:7} positions  {folder}")
    return 0


def cmd_stats(args: argparse.Namespace, s: Settings) -> int:
    con = db.connect(s.data_dir)
    if args.csv:
        out = Path(args.csv)
        out.mkdir(parents=True, exist_ok=True)
        for table in ("sessions", "events", "stats"):
            cols, rows = db.rows(con, table)
            with (out / f"{table}.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(cols)
                w.writerows(rows)
        print(f"wrote sessions.csv, events.csv and stats.csv to {out}")
        return 0
    games = [args.game] if args.game else [g[0] for g in db.per_game(con)]
    if not args.game:
        print(f"{'game':30} {'sessions':>8} {'hours':>8} {'events':>10} {'positions':>10}  last played")
        for g, n, hours, events, positions, last in db.per_game(con):
            print(f"{g:30.30} {n:8} {hours:8} {events or 0:10} {positions or 0:10}  {last}")
        print()
    for g in games:
        print(f"== {g}")
        for event, count in db.event_totals(con, g)[:25]:
            print(f"   {event:32} {count:10}")
        stats = db.stat_totals(con, g)
        if stats:
            # "best": the lowest for times and places (a best lap, a finishing position), else the highest.
            print(f"   {'stat':32} {'sessions':>8} {'total':>12} {'best':>12} {'average':>12}")
            for key, n, total, best, avg in stats:
                print(f"   {key:32} {n:8} {total:12.6g} {best:12.6g} {avg:12.6g}")
    return 0


def cmd_table(args: argparse.Namespace, s: Settings) -> int:
    import json

    folder = Path(args.folder)
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    a = meta.get("axes", {})
    axes = Axes(**{k: v for k, v in a.items() if k in Axes.__dataclass_fields__})
    geo = meta.get("geo") if isinstance(meta.get("geo"), dict) else None
    out = write_table(folder, axes, meta.get("game", ""), geo=geo)
    print(out or "no positions in this session")
    return 0


def cmd_replays(args: argparse.Namespace, s: Settings) -> int:
    from .adapters.replays import ReplayAdapter

    adapters = load()
    a = adapters.get(args.adapter)
    if not isinstance(a, ReplayAdapter):
        ids = ", ".join(sorted(i for i, x in adapters.items() if isinstance(x, ReplayAdapter)))
        print(f"no replay adapter {args.adapter!r}; these convert replays: {ids}", file=sys.stderr)
        return 2
    missing = a.missing()
    if missing:
        print(f"{a.id}: {missing}", file=sys.stderr)
        return 1
    folder = Path(args.folder) if args.folder else None
    if folder is not None and not folder.is_dir():
        print(f"no folder {folder}", file=sys.stderr)
        return 2
    _logging(s, args.verbose)
    n = a.convert_existing(Context(s, s.data_dir), folder)
    print(f"{a.id}: converted {n} replay(s); `sessions --game` lists them")
    return 0


def cmd_convert(args: argparse.Namespace, s: Settings) -> int:
    """Whether new replays are converted by themselves: how it stands per game, on, or off."""
    from . import games, held

    known = sorted({games.GAME_OF[a] for a in games.QUEUED})
    if args.game and args.game not in known:
        print(f"no such game {args.game!r}; these have replays to convert: {', '.join(known)}", file=sys.stderr)
        return 2
    if args.on or args.off:
        held.switch(bool(args.on), args.game, every=True)
    rules = games.Rules()
    waiting = held.report(rules, s.data_dir)
    for g in known:
        if args.game and g != args.game:
            continue
        r = rules.rule(g)
        if r["watch"] and r["convert"]:
            print(f"{g:<11} on   matches go to {held.where(g)}")
        else:
            n = waiting.get(g, {}).get("count", 0)
            print(f"{g:<11} off" + (f"  {n} new replay(s) wait; `convert {g} --on` converts them" if n else ""))
    return 0


def cmd_copies(args: argparse.Namespace, s: Settings) -> int:
    """The safety copies of games that delete their own replays: how it stands, on, off, or one look now."""
    from . import copies, games
    from .app import library

    if args.game and args.game not in copies.SOURCES:
        print(f"no such game {args.game!r}; these delete their own replays: {', '.join(copies.SOURCES)}", file=sys.stderr)
        return 2
    patch: dict = {}
    if args.on or args.off:
        patch["copy"] = bool(args.on)
    if args.have:
        if not args.game:
            print("--have needs a game", file=sys.stderr)
            return 2
        folders = [Path(p).resolve() for p in args.have]
        bad = next((p for p in folders if not p.is_dir()), None)
        if bad:
            print(f"no folder {bad}", file=sys.stderr)
            return 2
        old = games.Rules().game(args.game).get("have") or []
        patch["have"] = [*old, *(str(p) for p in folders if str(p) not in old)]
    if patch:
        library.change({"replays": {"games": {args.game: patch}} if args.game else {"default": patch}})
    rules = games.Rules()
    if args.now:
        _logging(s, False)
        copies.Copies(s.data_dir).step(rules, set(), wait=True)
    for g, src in copies.SOURCES.items():
        if args.game and g != args.game:
            continue
        r, c = rules.rule(g), copies.report(g)
        keeps = f"keeps {src.keeps}" if src.keeps else "replaces older ones"
        print(f"{g:<11} {'on ' if r['watch'] and r['copy'] else 'off'}  the game {keeps}: {c['files']} there, {c['bytes'] / 1e6:,.0f} MB; "
              f"{c['copies']} kept, {c['copiesBytes'] / 1e6:,.0f} MB in {c['folder']}")
    return 0


def cmd_dota_replay(args: argparse.Namespace, s: Settings) -> int:
    """
    A public match's replay from Valve, by match id, through OpenDota's record of
    it: into the Dota client's replays folder when Dota 2 is installed (where a
    running watcher converts it), else `<data>/replays/dota`, or `--out`.
    """
    from .adapters.replays import dota_replay_folders
    from .decoders.dota_replay import fetch_replay

    if args.out:
        folder = Path(args.out)
    else:
        folders = dota_replay_folders()
        folder = folders[0] if folders else s.data_dir / "replays" / "dota"
    _logging(s, args.verbose)
    adapter = load().get("dota-replays")
    if args.convert:
        missing = adapter.missing() if adapter else "no dota-replays adapter"
        if missing:
            print(f"dota-replays: {missing}", file=sys.stderr)
            return 1
    paths = []
    for match_id in args.match:
        try:
            path = fetch_replay(match_id, folder)
        except (LookupError, ValueError, OSError) as e:
            print(f"match {match_id}: {e}", file=sys.stderr)
            return 1
        print(f"match {match_id}: {path}")
        paths.append(path)
    if args.convert:
        import json

        ctx = Context(s, s.data_dir)
        state = adapter._state_path(ctx)
        try:
            seen = json.loads(state.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            seen = {}
        if not state.exists():
            # The folder watch's first look, taken now, as `replays` does: what is there counts as noted.
            for f in adapter._files(ctx):
                seen[str(f)] = [f.stat().st_size, f.stat().st_mtime]
        for path in paths:
            adapter.convert(path, ctx)
            st = path.stat()
            seen[str(path)] = [st.st_size, st.st_mtime]  # so the folder watch does not convert it again
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps(seen), encoding="utf-8")
        print(f"dota-replays: converted {len(paths)} replay(s); `sessions --game \"Dota 2\"` lists them")
    return 0


#: The command the Dota 2 map converter installs (exporters/ext/dota-maps, repository 3DHeat-Ext-Dota).
DOTA_MAPS_COMMAND = "heat3d-dota-maps"
DOTA_MAPS_INSTALL = (
    "the Dota 2 map converter is not installed: get it from https://github.com/Holdi601/3DHeat-Ext-Dota "
    "and run `python -m pip install -e .` in its folder (it installs the `heat3d-dota-maps` command); "
    "its docs: https://holdi601.github.io/3DHeat-Ext-Dota/"
)


def dota_maps_folder() -> Path | None:
    """The converter's source folder, when it is not installed: `HEAT3D_DOTA_MAPS`, or beside the watcher."""
    import os

    root = Path(__file__).resolve().parents[1]
    candidates = [Path(os.environ["HEAT3D_DOTA_MAPS"])] if os.environ.get("HEAT3D_DOTA_MAPS") else []
    candidates += [root.parent / "ext" / "dota-maps", root.parent / "3DHeat-Ext-Dota"]
    return next((c for c in candidates if (c / "heat3d_ext_dota" / "__init__.py").is_file()), None)


def dota_maps_converter() -> list[str] | None:
    """
    How to run the Dota 2 map converter, an extension kept outside the watcher:
    its `heat3d-dota-maps` command when it is
    on PATH, else `python -m heat3d_ext_dota` when the package is installed or
    its folder is found. None when it is nowhere. Nothing of it is imported
    here; it is only run.
    """
    from . import converters

    return converters.command(DOTA_MAPS_COMMAND, "heat3d_ext_dota", dota_maps_folder(), "heat3d-dota", "HEAT3D_DOTA_MAPS")


def cmd_dota_map(args: argparse.Namespace, s: Settings) -> int:
    """
    The Dota 2 map as a level, made by the external converter (3DHeat-Ext-Dota,
    `heat3d-dota-maps level`) from the installed game's own files. Its output
    and exit status are passed through.
    """
    import os
    import subprocess

    command = dota_maps_converter()
    if command is None:
        print(f"dota-map: {DOTA_MAPS_INSTALL}", file=sys.stderr)
        return 2
    run = [*command, "level", args.map, "-o", str(Path(args.out).resolve()), "--detail", str(args.detail)]
    if args.game:
        run += ["--game", str(Path(args.game).resolve())]
    if args.source2viewer:
        run += ["--source2viewer", str(Path(args.source2viewer).resolve())]
    env = dict(os.environ)
    folder = dota_maps_folder()
    if folder is not None and command[0] == sys.executable:
        env["PYTHONPATH"] = os.pathsep.join(p for p in (str(folder), env.get("PYTHONPATH", "")) if p)
    try:
        return subprocess.run(run, env=env).returncode
    except OSError as e:
        print(f"dota-map: could not run {run[0]}: {e}", file=sys.stderr)
        return 1


def cmd_ghpc(args: argparse.Namespace, s: Settings) -> int:
    from . import ghpc

    return ghpc.main([args.action, *(["--game-dir", args.game_dir] if args.game_dir else []),
                      *(["--yes"] if args.yes else []), *(["--build"] if args.build else []), *(["--json"] if args.json else [])])


def cmd_stop(args: argparse.Namespace, s: Settings) -> int:
    """Ask the running watcher to end: it closes its sessions at its next look (a few seconds)."""
    from .watcher import STOP_FILE

    lock = s.data_dir / "watcher.lock"
    if not lock.exists():
        print(f"No watcher is running for {s.data_dir}.")
        return 0
    s.data_dir.mkdir(parents=True, exist_ok=True)
    (s.data_dir / STOP_FILE).write_text("stop\n", encoding="utf-8")
    print(f"Asked the watcher for {s.data_dir} to stop; it ends within a few seconds.")
    return 0


def cmd_open(args: argparse.Namespace, s: Settings) -> int:
    """Open the folder the sessions are recorded in, in the system's file manager."""
    folder = s.data_dir
    folder.mkdir(parents=True, exist_ok=True)
    print(folder)
    try:
        if sys.platform == "win32":
            os.startfile(folder)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(folder)])
    except OSError as e:
        print(f"could not open it: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_update(args: argparse.Namespace, s: Settings) -> int:
    from .app import update as app_update

    if app_update.frozen():
        return update_program(args.check)
    import heat3d_update.__main__ as up

    return up.main(["--check"] if args.check else [])


def update_program(check: bool) -> int:
    """The standalone program: replaced as a whole by the release's package for this system (app/update.py)."""
    import heat3d_update

    from .app import update as app_update

    t = heat3d_update.target()
    release = app_update.latest(t, use_cache=False)
    if release is None:
        print(f"No release found (this is {t.version}); offline, or nothing published yet.")
        return 0
    if not app_update.is_newer(release.version, t.version):
        print(f"Up to date: {t.version}.")
        return 0
    print(f"{release.version} is out (this is {t.version}): {release.url}")
    if check:
        return 0
    try:
        print(app_update.apply(t, release))
    except RuntimeError as e:
        print(f"Not updated: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_config(args: argparse.Namespace, s: Settings) -> int:
    if args.set:
        for item in args.set:
            key, _, value = item.partition("=")
            # `replay_folders.cs2-demos=D:\Demos` sets one entry of a dictionary; an empty value removes it.
            key, dot, entry = key.partition(".")
            if key not in Settings.__dataclass_fields__:
                print(f"no setting {key!r}", file=sys.stderr)
                return 2
            try:
                if dot:
                    if not isinstance(getattr(s, key), dict) or not entry:
                        print(f"{key} has no entries; set it as {key}=value", file=sys.stderr)
                        return 2
                    entries = dict(getattr(s, key))
                    if value.strip():
                        entries[entry] = parse_item(key, value)
                    else:
                        entries.pop(entry, None)
                    setattr(s, key, entries)
                else:
                    setattr(s, key, parse(key, value))
            except ValueError as e:
                print(f"not saved: {e}", file=sys.stderr)
                return 2
        print(f"saved {save_settings(s)}")
    for k in Settings.__dataclass_fields__:
        print(f"{k} = {getattr(s, k)!r}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="heat3d_watch", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run", help="watch in the background")
    r.add_argument("--once", action="store_true", help="one look at the running games, then stop")
    r.add_argument("-v", "--verbose", action="store_true")
    g = sub.add_parser("games", help="what each game gives and from where")
    g.add_argument("--markdown", action="store_true")
    st = sub.add_parser("setup", help="switch a game's own output on")
    st.add_argument("adapter", help="an adapter id from `games`, or all")
    st.add_argument("--apply", action="store_true", help="make the changes (backups are kept)")
    sub.add_parser("status", help="which games are running now")
    se = sub.add_parser("sessions", help="the recordings so far")
    se.add_argument("--game")
    se.add_argument("--limit", type=int, default=40)
    sa = sub.add_parser("stats", help="totals per game")
    sa.add_argument("--game")
    sa.add_argument("--csv", metavar="DIR", help="write sessions, events and stats as CSV files")
    t = sub.add_parser("table", help="rebuild a session's heat.parquet")
    t.add_argument("folder")
    rp = sub.add_parser("replays", help="convert the replays already on disk")
    rp.add_argument("adapter", help="a replay adapter's id from `games` (cs2-demos, lol-replays, ...)")
    rp.add_argument("folder", nargs="?", help="convert the replays in this folder instead of the game's own")
    rp.add_argument("-v", "--verbose", action="store_true")
    cv = sub.add_parser("convert", help="whether new replays are converted by themselves, per game")
    cv.add_argument("game", nargs="?", help="cs2, dota2, deadlock, warthunder, wot, wows or squad; without it, all of them")
    onoff = cv.add_mutually_exclusive_group()
    onoff.add_argument("--on", action="store_true", help="switch it on (the same switch as in the window and the app); replays that waited are converted too")
    onoff.add_argument("--off", action="store_true", help="switch it off; matches made stay")
    cp = sub.add_parser("copies", help="keep copies of replays a game deletes by itself (World of Warships, Rainbow Six, ...)")
    cp.add_argument("game", nargs="?", help="wows, wot, warthunder or r6; without it, all of them")
    onoff = cp.add_mutually_exclusive_group()
    onoff.add_argument("--on", action="store_true", help="switch it on (the same switch as in the window and the app)")
    onoff.add_argument("--off", action="store_true", help="switch it off; copies made stay")
    cp.add_argument("--have", action="append", metavar="FOLDER", help="a folder with copies you made yourself: they are not copied again")
    cp.add_argument("--now", action="store_true", help="look once now, for the games that are on")
    dr = sub.add_parser("dota-replay", help="download a public Dota 2 match's replay")
    dr.add_argument("match", type=int, nargs="+", help="match ids (from the client, OpenDota or Dotabuff)")
    dr.add_argument("-o", "--out", help="the folder to save to (default: Dota's own replays folder)")
    dr.add_argument("--convert", action="store_true", help="convert the folder's replays now")
    dr.add_argument("-v", "--verbose", action="store_true")
    dm = sub.add_parser("dota-map", help="the Dota 2 map as a level (.glb), by 3DHeat-Ext-Dota")
    dm.add_argument("map", nargs="?", default="dota", help="the map's name (default: dota) or the path to its .vpk")
    dm.add_argument("-o", "--out", required=True, help="the .glb to write")
    dm.add_argument("--game", help="the Dota 2 folder (default: found in your Steam libraries)")
    dm.add_argument("--source2viewer", help="Source2Viewer-CLI's path (default: where heat3d-dota-maps finds it)")
    dm.add_argument("--detail", type=float, default=8.0,
                    help="buildings' vertex clustering cell in game units (default 8; 0 keeps every triangle)")
    gh = sub.add_parser("ghpc", help="the recorder mod for Gunner, HEAT, PC!: status, install, update, remove")
    gh.add_argument("action", nargs="?", default="status", choices=("status", "install", "update", "remove"))
    gh.add_argument("--game-dir", help="the game's folder (the one with Bin/GHPC.exe), when it is not in a Steam library")
    gh.add_argument("--yes", action="store_true", help="do it without asking")
    gh.add_argument("--build", action="store_true", help="build the mod from mods/ghpc first (needs the .NET SDK)")
    gh.add_argument("--json", action="store_true", help="status as JSON")
    sub.add_parser("stop", help="ask the running watcher to stop (it closes its sessions first)")
    sub.add_parser("open", help="open the folder the sessions are recorded in")
    u = sub.add_parser("update", help="update to the newest release")
    u.add_argument("--check", action="store_true")
    c = sub.add_parser("config", help="show or change the settings")
    c.add_argument("--set", nargs="*", metavar="KEY=VALUE", help="read by the setting's type: true/false, a number, "
                   "a list (a,b or JSON), a dictionary as JSON; KEY.ID=VALUE sets one entry of a dictionary")
    args = p.parse_args(argv)
    # Game names come in every script; a console or pipe in the Windows code page
    # would stop at the first one it cannot spell.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass
    settings = load_settings()
    # `run` looks for updates in its loop, while no game is running (watcher.py).
    if args.command not in ("update", "run", "stop", "open"):
        try:
            import heat3d_update

            heat3d_update.startup("heat3d_watch")
        except ImportError:
            pass
    handler = {
        "run": cmd_run,
        "games": cmd_games,
        "setup": cmd_setup,
        "status": cmd_status,
        "sessions": cmd_sessions,
        "stats": cmd_stats,
        "table": cmd_table,
        "replays": cmd_replays,
        "convert": cmd_convert,
        "copies": cmd_copies,
        "dota-replay": cmd_dota_replay,
        "dota-map": cmd_dota_map,
        "ghpc": cmd_ghpc,
        "update": cmd_update,
        "stop": cmd_stop,
        "open": cmd_open,
        "config": cmd_config,
    }[args.command]
    return handler(args, settings)
