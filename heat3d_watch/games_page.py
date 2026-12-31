"""
The window's page "Games and replays": which games are watched and what becomes of
their new replays, one row per game over a default, and the first question (where the
library should be). It shows and changes the same settings as the 3DHeat app's
Library; what another window changes shows here within two seconds.
"""

from __future__ import annotations

import os
import shutil
import string
import sys
import webbrowser
from pathlib import Path

from . import config, games, held
from .app import library
from .app.lang import num, tr

ID = "games"
AFTER = (("keep", "Leave them there"), ("move", "Move into the library"), ("delete", "Recycle bin"))
AFTER_SHORT = {"keep": "new replays converted, originals stay", "move": "new replays converted, originals moved to the library",
               "delete": "new replays converted, originals to the recycle bin"}
DELETE_TEXT = ("After a new replay of {name} was converted and checked, the original goes to the recycle bin.\n\n"
               "If a later version of 3DHeat can read more out of a replay, it cannot do that for these matches any more.\n\n"
               "Replays you already have stay. A match that may not be complete keeps its original.")
#: Where each game's converter is to be had, for a computer without one.
CONVERTERS = {"cs2": "3DHeat-CS2", "dota2": "3DHeat-Ext-DotaReplay", "deadlock": "3DHeat-Ext-Deadlock", "warthunder": "3DHeat-Ext-WarThunder",
              "wot": "3DHeat-Ext-WoT", "wows": "3DHeat-Ext-WoWs", "squad": "3DHeat-Ext-Squad"}
LITTLE = 50 << 30  # as the app


def first() -> bool:
    """The window starts with the question while nobody has answered it, here or in the app."""
    return not games.Rules().answered()


# ---------------------------------------------------------------------- where the library could be


def _usage(p: Path):
    while not p.exists() and p != p.parent:
        p = p.parent
    try:
        return shutil.disk_usage(p)
    except OSError:
        return None


def _free(p: Path) -> int | None:
    u = _usage(p)
    return u.free if u else None


def nearly_full(p: Path) -> bool:
    """Too little left there for a library: little room, or a drive almost full (the app's rule)."""
    u = _usage(p)
    return u is not None and (u.free < LITTLE or (u.free < 4 * LITTLE and u.free < u.total // 10))


def full_folders() -> list[Path]:
    """The folders in use whose drive is nearly full."""
    s = library.read()
    return [p for k in ("outputDir", "levelsDir", "libraryDir") if s.get(k) and (p := Path(s[k])).is_dir() and nearly_full(p)]


def suggestion() -> tuple[Path, bool]:
    """A folder on the disk with the most room that is not the system's (True), else in the user's own folder (False)."""
    best: tuple[int, Path] | None = None
    if sys.platform == "win32":
        import ctypes

        system = os.environ.get("SystemDrive", "C:").upper()
        for c in string.ascii_uppercase:
            d = f"{c}:\\"
            if d.startswith(system) or ctypes.windll.kernel32.GetDriveTypeW(d) != 3:  # 3: a fixed disk
                continue
            free = _free(Path(d)) or 0
            if free > LITTLE and (best is None or free > best[0]):
                best = (free, Path(d))
    return (best[1] if best else Path.home()) / "3DHeat Library", best is not None


def problem(text: str) -> str | None:
    """Why a folder cannot be the library, or None."""
    p = Path(text.strip().strip('"'))
    if not text.strip() or not p.is_absolute():
        return "Please give the whole path of a folder."
    if p.is_file():
        return "That is a file. Please choose a folder."
    if not any(a.is_dir() for a in p.parents) and not p.is_dir():
        return "That drive or folder cannot be reached now."
    if p == p.parent:
        return "Please choose a folder on the drive, not the whole drive."
    if {x.lower() for x in p.parts} & {"$recycle.bin", "windows", "steamapps", "windowsapps"}:
        return "That folder belongs to the system or to Steam. Please choose another one."
    return None


def about(text: str, suggested: bool = False) -> str:
    """What to know of a folder before choosing it: its room, and whether it is the system's drive."""
    p = Path(text.strip().strip('"'))
    free = _free(p)
    if free is None:
        return ""
    gb = f"{num(free / (1 << 30))} GB"
    out = tr("Only {size} free there. Maps and matches can get large: a bigger drive is better." if free < LITTLE else "{size} free there.", size=gb)
    if suggested and free >= LITTLE:
        out = tr("3DHeat suggests drive {drive} because it has the most room: {size} free. (The drive your system is on is left out.)",
                 drive=p.drive, size=gb)
    if sys.platform == "win32" and p.drive.upper() == os.environ.get("SystemDrive", "C:").upper():
        out += tr(" This is the drive your system is on. If it gets full, the whole computer slows down.")
    if text.strip().startswith("\\\\"):
        out += tr(" This is a network folder. It works, but it must be reachable.")
    return out


def choose(root: str | None, convert: bool) -> None:
    """The answer to the question, into the settings; `root` None: the folders as they are."""
    patch: dict = {"setupDone": True}
    if root is not None:
        why = problem(root)
        if why:
            raise OSError(why)
        r = Path(root.strip().strip('"'))
        for d in ("Matches", "Levels", "Originals"):
            (r / d).mkdir(parents=True, exist_ok=True)
        probe = r / "Matches" / ".3dheat-write-test"
        probe.write_bytes(b"3DHeat")
        probe.unlink()
        old = library.read()
        patch = library.merge(patch, library.root_patch(r))
        if old.get("root") != str(r):
            # The app offers to move what lies there; the watcher moves nothing.
            before = {k: old[k] for k in ("outputDir", "levelsDir", "libraryDir") if old.get(k)}
            if before and not old.get("previous"):
                patch["previous"] = {"folders": before, "byId": not old.get("root")}
    library.change(patch)
    held.switch(convert)


# ---------------------------------------------------------------------- what a row says


def words(rule: dict, files: bool, ready: bool = True) -> str:
    """`ready`: a converter for the game was found."""
    if not rule["watch"]:
        return tr("off")
    if not files:
        return tr("recorded while you play")
    if not rule["convert"]:
        return tr("watched, new replays are not converted")
    if not ready:
        return tr("converter not installed, new replays are not converted")
    return tr(AFTER_SHORT[rule["after"]])


def copy_words(c: dict) -> tuple[str, str]:
    """The switch of a game that deletes its own replays, and what it uses."""
    now = tr("{n} kept, {size}, in {folder}", n=c["copies"], size=_mb(c["copiesBytes"]), folder=c["folder"]) if c["copies"] else \
        tr("Nothing kept yet. The game has {n} now ({size}).", n=c["files"], size=_mb(c["bytes"]))
    why = tr("This game keeps only its newest {n} and deletes the older ones.", n=c["keeps"]) if c.get("keeps") else \
        tr("This game deletes or replaces older replays by itself.")
    return tr("Keep a copy of every replay in the library"), f"{why} {now}"


def _mb(n: int) -> str:
    return f"{num(n / (1 << 30), 1)} GB" if n >= 1 << 30 else f"{num(n / (1 << 20))} MB"


def patch_of(game: str | None, key: str, value) -> dict:
    """The change of one switch: of a game's own rule, or of the default (`game` None)."""
    return {"replays": {"default": {key: value}} if game is None else {"games": {game: {key: value}}}}


def waiting_words(waiting: dict[str, dict], names: dict[str, str]) -> str:
    """The line about replays that came while converting is off."""
    n = sum(h["count"] for h in waiting.values())
    some = ", ".join(f"{names.get(g, g)} ({num(h['count'])})" for g, h in sorted(waiting.items(), key=lambda x: -x[1]["count"]))
    if n == 1:
        return tr("1 new replay is not converted, because converting is switched off: {games}.", games=some)
    return tr("{n} new replays are not converted, because converting is switched off: {games}.", n=num(n), games=some)


def back_to_default(game: str) -> dict:
    """A game follows the default again; the folders the user gave it stay."""
    return {"replays": {"games": {game: {"watch": None, "convert": None, "after": None, "output": None, "copy": None}}}}


# ---------------------------------------------------------------------- drawing


class View:
    def __init__(self, app) -> None:
        from .adapters import load

        self.app = app
        self.adapters = list(load().values())
        self.rules = games.Rules()
        self.data = config.load().data_dir
        self.box = app.frame(app.body)
        self.box.pack(fill="both", expand=True)
        self.watch()

    def alive(self) -> bool:
        try:
            return bool(self.box.winfo_exists())
        except Exception:  # noqa: BLE001 - the window is gone
            return False

    def stamp(self) -> tuple:
        out = []
        for f in (library.file(), games.folder() / "games.json", held._file(self.data)):
            try:
                st = f.stat()
                out.append((st.st_mtime_ns, st.st_size))
            except OSError:
                out.append(None)
        return tuple(out)

    def watch(self) -> None:
        self.seen = self.stamp()

        def look() -> None:
            if not self.alive():
                return
            if self.stamp() != self.seen:
                self.seen = self.stamp()
                self.redraw()
            self.app.root.after(2000, look)

        self.app.root.after(2000, look)

    def redraw(self) -> None:
        raise NotImplementedError

    def set_convert(self, on: bool, game: str | None = None, every: bool = False) -> bool:
        """The switch for converting; on, it says where the matches go."""
        to = None

        def do() -> None:
            nonlocal to
            held.switch(on, game, every)
            to = held.where(game)

        ok = self.save(do)
        if ok and on:
            self.app.flash(tr("Converting is on. The matches go to {folder}", folder=to), "good", 20)
        return ok

    def draw_waiting(self, parent, kind: str = "Primary", leave=None) -> None:
        """What came while converting is off, with the switch: one line, nothing while nothing waits. `leave`: what makes the line go."""
        waiting = held.report(self.rules, self.data)
        if not waiting:
            return
        app, px = self.app, self.app.theme.px
        names = {games.game_of(a): games.NAMES.get(games.game_of(a), a.game) for a in self.adapters}
        card = app.card(parent, pad=12)
        card.pack(fill="x", pady=(0, px(8)))
        app.button(card, "Switch on for every game", lambda: self.set_convert(True, every=True), kind, "Card.").pack(side="right", padx=(px(8), 0))
        if len(waiting) == 1:
            g = next(iter(waiting))
            app.button(card, "Only this game", lambda: self.set_convert(True, g), "Secondary", "Card.").pack(side="right", padx=(px(12), 0))
        if leave is not None:
            app.link(card, "Leave it so", leave, bg="panel", fg="dim").pack(side="right", padx=(px(12), 0))
        text = app.frame(card, "panel")
        text.pack(side="left", fill="x", expand=True)
        for s, fg in ((waiting_words(waiting, names), "warn"), (tr("Switched on, the matches go to {folder}", folder=held.where()), "dim")):
            lab = app.label(text, s, size=9.5, fg=fg, bg="panel", wrap=560)
            lab.pack(anchor="w")
            app.autowrap(lab, text, px(4))

    def change(self, patch: dict) -> bool:
        return self.save(lambda: library.change(patch))

    def save(self, do) -> bool:
        try:
            do()
        except OSError as e:
            self.app.flash(tr("Not saved: {error}", error=e), "bad")
            return False
        self.seen = self.stamp()
        self.redraw()
        return True


class Question(View):
    """"Where should your library be?", at the first start; skipping it changes nothing."""

    def __init__(self, app) -> None:
        tk = app.tk
        folder, most_room = suggestion()
        root = library.read().get("root")
        self.suggested = str(folder) if most_room and not root else None
        self.full = full_folders()
        better = bool(self.full and self.suggested and not nearly_full(folder))
        self.kind = tk.StringVar(value="existing" if (games.folder() / "library.sqlite").exists() and not better else "root")
        self.path = tk.StringVar(value=str(root or folder))
        self.convert = tk.BooleanVar(value=True)
        super().__init__(app)
        self.redraw()

    def redraw(self) -> None:
        from tkinter import filedialog, ttk

        if self.rules.answered():  # the app's window was faster
            self.app.show(self.app.page)
            return
        for w in self.box.winfo_children():
            w.destroy()
        app, px = self.app, self.app.theme.px
        app.heading(self.box, "Where should your library be?",
                    "3DHeat keeps your matches, maps and replays in folders you can also open in your file browser.")
        bar = app.action_bar(self.box)
        app.button(bar, "OK", self.done, "Primary", big=True).pack(side="right")
        app.primary = self.done
        app.button(bar, "Not now", self.later, "Ghost").pack(side="right", padx=(0, px(8)))
        app.label(bar, "You can change all of this later, for each game too.", size=9.5, fg="dim").pack(side="left")
        self.draw_waiting(self.box)
        options = [("root", "One folder for everything", "With a folder for each game and each map: Matches, Levels and Originals."),
                   ("existing", "Use the folders I already have", "Everything stays where it is.")]
        if self.kind.get() == "existing":
            options.reverse()
        for value, title, hint in options:
            card = app.card(self.box, pad=16)
            card.pack(fill="x", pady=(0, px(8)))
            ttk.Radiobutton(card, text=tr(title), value=value, variable=self.kind, style="Card.TRadiobutton", cursor="hand2").pack(anchor="w")
            app.label(card, hint, size=9.5, fg="dim", bg="panel").pack(anchor="w", padx=(px(24), 0))
            if value == "existing":
                for p in self.full:
                    app.label(card, tr("The drive of {folder} is nearly full: only {size} free.", folder=p, size=f"{num((_free(p) or 0) / (1 << 30))} GB"),
                              size=9.5, fg="warn", bg="panel", wrap=640).pack(anchor="w", padx=(px(24), 0), pady=(px(4), 0))
            if value == "root":
                row = app.frame(card, "panel")
                row.pack(fill="x", padx=(px(24), 0), pady=(px(10), 0))
                ttk.Entry(row, textvariable=self.path).pack(side="left", fill="x", expand=True)

                def pick() -> None:
                    d = filedialog.askdirectory(title=tr("Your library's folder"), parent=app.root)
                    if d:
                        self.path.set(str(Path(d)))
                        self.kind.set("root")

                app.button(row, "Choose…", pick, "Secondary", "Card.").pack(side="left", padx=(px(8), 0))
                note = app.label(card, "", size=9.5, fg="dim", bg="panel", wrap=640)
                note.pack(anchor="w", padx=(px(24), 0), pady=(px(6), 0))

                def tell(*_a, note=note) -> None:
                    if note.winfo_exists():
                        why = problem(self.path.get())
                        note.config(text=tr(why) if why else about(self.path.get(), self.path.get() == self.suggested), fg=app.c("warn" if why else "dim"))

                self.path.trace_add("write", tell)
                tell()
        card = app.card(self.box, pad=16)
        card.pack(fill="x", pady=(px(4), 0))
        ttk.Checkbutton(card, text=tr("Turn new replays into matches right away (your original replays stay where they are)"),
                        variable=self.convert, style="Card.TCheckbutton", cursor="hand2").pack(anchor="w")

    def later(self) -> None:
        """No answer now: the games can be set without it, and their page asks again."""
        self.app.library_later = True
        self.app.show("choose")

    def done(self) -> None:
        try:
            choose(self.path.get() if self.kind.get() == "root" else None, self.convert.get())
        except OSError as e:
            self.app.flash(str(e), "bad")
            return
        self.app.show(self.app.page)
        self.app.flash("Your library is ready.", "good")


class Games(View):
    """The default, and a row per game: closed it says how the game stands, open it has the switches."""

    open_row: str | None = None
    opened = None

    def __init__(self, app) -> None:
        super().__init__(app)
        self.vars: list = []
        px = app.theme.px
        app.heading(self.box, "Games and replays",
                    "What 3DHeat does for each game. A game does what the default says until you change it here or in the app.")
        self.head = app.frame(self.box)
        self.head.pack(fill="x")
        hold = app.frame(self.box)
        hold.pack(fill="both", expand=True, pady=(px(8), 0))
        from tkinter import ttk

        self.canvas = app.tk.Canvas(hold, bg=app.c("bg"), bd=0, highlightthickness=0)
        bar = ttk.Scrollbar(hold, orient="vertical", command=self.canvas.yview)
        bar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.canvas.configure(yscrollcommand=bar.set)
        self.list = app.frame(self.canvas)
        win = self.canvas.create_window(0, 0, window=self.list, anchor="nw")
        self.list.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=(0, 0, e.width, e.height)))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(win, width=e.width))
        self.redraw()

    def wheel(self, w) -> None:
        def turn(e) -> str:
            if self.list.winfo_height() > self.canvas.winfo_height():
                step = -1 if getattr(e, "num", 0) == 4 or e.delta > 0 else 1
                self.canvas.yview_scroll(step * 3, "units")
            return "break"

        for ev in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            w.bind(ev, turn)
        for c in w.winfo_children():
            self.wheel(c)

    def redraw(self) -> None:
        at = self.canvas.yview()[0]
        for w in (*self.head.winfo_children(), *self.list.winfo_children()):
            w.destroy()
        self.vars = []
        app, px = self.app, self.app.theme.px
        self.has_app = games.app() is not None
        default = library.default_rule(self.rules.all().get("replays") or {})
        self.held = held.report(self.rules, self.data)
        self.draw_waiting(self.head)
        if not self.rules.answered():
            self.draw_unanswered()
        self.draw_default(default)
        rows = games.rows(self.adapters)
        waits = [r for r in rows if r["id"] in self.held]
        found = [r for r in rows if r.get("found") and r not in waits]
        rest = [r for r in rows if not r.get("found") and r not in waits]
        for title, some in (("NEW REPLAYS WAIT HERE", waits), ("ON THIS COMPUTER", found), ("OTHER GAMES", rest)):
            if some:
                app.label(self.list, title, size=8, weight="bold", fg="faint").pack(anchor="w", pady=(px(10), px(4)))
            for r in some:
                self.draw_row(r)
        self.wheel(self.list)
        self.app.root.update_idletasks()
        self.canvas.yview_moveto(at)

    def reveal(self) -> None:
        """The row just opened, whole in view (or from its top, when it is higher than the view)."""
        if self.open_row is None or not self.opened.winfo_exists():
            return
        top, h = self.opened.winfo_y(), self.opened.winfo_height()
        view, all_ = self.canvas.winfo_height(), max(1, self.list.winfo_height())
        if top + h > self.canvas.canvasy(0) + view:
            self.canvas.yview_moveto(min(top, top + h - view) / all_)

    def check(self, parent, text: str, on: bool, command, **kw):
        from tkinter import ttk

        v = self.app.tk.BooleanVar(value=on)
        self.vars.append(v)
        return ttk.Checkbutton(parent, text=tr(text), variable=v, style="Card.TCheckbutton", cursor="hand2",
                               command=lambda: command(v.get()), **kw)

    def after(self, parent, now: str, command, delete: bool) -> None:
        from tkinter import ttk

        app, px = self.app, self.app.theme.px
        row = app.frame(parent, "panel")
        row.pack(anchor="w", pady=(px(6), 0), padx=(px(24), 0))
        app.label(row, "Original replays afterwards:", size=9.5, fg="dim", bg="panel").pack(side="left", padx=(0, px(8)))
        v = app.tk.StringVar(value=now)
        self.vars.append(v)
        for value, text in AFTER:
            if value == "delete" and not delete:
                continue
            # Only the app's queue checks a match well enough to touch its original.
            state = "normal" if self.has_app or value == "keep" else "disabled"
            ttk.Radiobutton(row, text=tr(text), value=value, variable=v, state=state, style="Card.TRadiobutton", cursor="hand2",
                            command=lambda: command(v.get())).pack(side="left", padx=(0, px(12)))

    def draw_unanswered(self) -> None:
        """The question where the library should be was put off: the matches go to the watcher's folder till then."""
        app, px = self.app, self.app.theme.px
        card = app.card(self.head, pad=12)
        card.pack(fill="x", pady=(0, px(8)))

        def ask() -> None:
            app.library_later = False
            app.show(app.page)

        app.button(card, "Choose a folder", ask, "Secondary", "Card.").pack(side="right", padx=(px(12), 0))
        text = app.frame(card, "panel")
        text.pack(side="left", fill="x", expand=True)
        lab = app.label(text, tr("You have not chosen a folder for your library yet. Until then, matches go to {folder}", folder=held.where()), size=9.5, fg="dim", bg="panel", wrap=560)
        lab.pack(anchor="w")
        app.autowrap(lab, text, px(4))

    def draw_default(self, d: dict) -> None:
        app, px = self.app, self.app.theme.px
        card = app.card(self.head, pad=14)
        card.pack(fill="x")
        app.label(card, "Default for every game", size=10.5, weight="bold", bg="panel").pack(anchor="w", pady=(0, px(6)))
        self.check(card, "Watch games", d["watch"], lambda on: self.change(patch_of(None, "watch", on))).pack(anchor="w")
        self.check(card, "Convert new replays right away", d["convert"], self.set_convert).pack(anchor="w")
        self.after(card, d["after"], lambda v: self.change(patch_of(None, "after", v)), delete=False)
        self.check(card, "Keep a copy of the replays of games that delete them by themselves", d["copy"],
                   lambda on: self.change(patch_of(None, "copy", on))).pack(anchor="w", pady=(px(6), 0))
        note = "Deleting originals can only be switched on for a single game, further down." if self.has_app else \
            "Originals can be moved or deleted once the 3DHeat app is on this computer and was opened once."
        app.label(card, note, size=9, fg="faint", bg="panel").pack(anchor="w", pady=(px(6), 0))

    def draw_row(self, g: dict) -> None:
        from .app.gui import dot

        app, px = self.app, self.app.theme.px
        rule = self.rules.rule(g["id"])
        own = rule["own"]
        is_open = self.open_row == g["id"]
        card = app.card(self.list, pad=10)
        card.pack(fill="x", pady=(0, px(4)), padx=(0, px(8)))
        if is_open:
            self.opened = card
        head = app.frame(card, "panel", cursor="hand2")
        head.pack(fill="x")
        tone = "good" if rule["watch"] and g.get("found") else "faint"
        dot(app.theme, head, app.c(tone), app.c("panel"), 9).pack(side="left", padx=(px(4), px(10)))
        app.label(head, g.get("name") or g["id"], size=10.5, weight="bold", bg="panel").pack(side="left")
        app.label(head, words(rule, g.get("files", False), g.get("ready", True)), size=9.5, fg="dim", bg="panel").pack(side="left", padx=(px(10), 0))
        app.label(head, "▾" if is_open else "▸", size=10, fg="faint", bg="panel").pack(side="right", padx=(px(8), px(2)))
        if own:
            app.label(head, "own settings", size=8.5, fg="accent", bg="panel").pack(side="right", padx=(px(8), 0))
        bits = [tr(w, n=g[k]) for k, w in (("waiting", "{n} waiting"), ("doubtful", "{n} to look at"), ("failed", "{n} failed")) if g.get(k)]
        button = None
        if g["id"] in self.held:
            bits = [tr("{n} not converted", n=num(self.held[g["id"]]["count"]))]
            button = app.button(head, "Switch on", lambda: self.set_convert(True, g["id"]), "Secondary", "Card.")
            button.pack(side="right", padx=(px(8), 0))
        if bits:
            app.label(head, ", ".join(bits), size=9, fg="warn" if g.get("failed") or g.get("doubtful") else "dim",
                      bg="panel").pack(side="right")

        def toggle(_e=None) -> None:
            self.open_row = None if is_open else g["id"]
            self.redraw()
            self.reveal()

        for w in (head, *head.winfo_children()):
            if w is not button:
                w.bind("<Button-1>", toggle)
        if is_open:
            self.draw_open(card, g, rule, own)

    def draw_open(self, card, g: dict, rule: dict, own: bool) -> None:
        from .app.gui import open_folder

        app, px, id = self.app, self.app.theme.px, g["id"]
        box = app.frame(card, "panel")
        box.pack(fill="x", padx=(px(23), 0), pady=(px(8), px(2)))
        self.check(box, "Watch this game", rule["watch"], lambda on: self.change(patch_of(id, "watch", on))).pack(anchor="w")
        if g.get("files"):
            c = self.check(box, "Convert new replays right away", rule["convert"], lambda on: self.set_convert(on, id))
            c.pack(anchor="w")
            if not rule["watch"]:
                c.state(["disabled"])
            self.after(box, rule["after"], lambda v: self.set_after(g, v), delete=True)
            if g.get("copies"):
                text, note = copy_words(g["copies"])
                c = self.check(box, text, rule["copy"], lambda on: self.change(patch_of(id, "copy", on)))
                c.pack(anchor="w", pady=(px(6), 0))
                if not rule["watch"] or rule["after"] == "delete":
                    c.state(["disabled"])
                    note = "No copies while the originals go to the recycle bin." if rule["watch"] else note
                app.label(box, note, size=9.5, fg="dim", bg="panel", wrap=640).pack(anchor="w", padx=(px(24), 0))
            conv = g.get("converter")
            if self.has_app and "converter" in g and not (conv or {}).get("installed"):
                app.label(box, "The converter for this game is not installed yet: get it in the app, Library, Tools.", size=9.5, fg="warn",
                          bg="panel").pack(anchor="w", pady=(px(6), 0))
            elif not g.get("ready", True) and id in CONVERTERS:
                url = f"https://github.com/Holdi601/{CONVERTERS[id]}"
                app.label(box, "The converter for this game is not installed. Its page says how to get it:", size=9.5, fg="warn",
                          bg="panel").pack(anchor="w", pady=(px(6), 0))
                app.link(box, url, lambda: webbrowser.open(url), bg="panel").pack(anchor="w")
            self.folders(box, g, rule)
            self.output(box, g, rule)
        row = app.frame(box, "panel")
        row.pack(fill="x", pady=(px(8), 0))
        if own:
            app.link(row, "Back to the default", lambda: self.change(back_to_default(id)), bg="panel").pack(side="left", padx=(0, px(16)))
        if g.get("output") and Path(g["output"]).is_dir():
            app.link(row, "Open its matches", lambda: open_folder(Path(g["output"])), bg="panel").pack(side="left")

    def set_after(self, g: dict, v: str) -> None:
        if v == "delete":
            if not self.app.ask("Original replays", tr(DELETE_TEXT, name=g.get("name") or g["id"]), "Move to the recycle bin", danger=True):
                self.redraw()
                return
        self.change(patch_of(g["id"], "after", v))

    def folders(self, box, g: dict, rule: dict) -> None:
        from tkinter import filedialog

        app, px = self.app, self.app.theme.px
        app.label(box, "Looks for replays in", size=9.5, weight="bold", bg="panel").pack(anchor="w", pady=(px(10), px(2)))
        for f in g.get("folders") or []:
            app.label(box, str(f), size=9.5, fg="dim", bg="panel").pack(anchor="w")
        for f in rule["folders"]:
            row = app.frame(box, "panel")
            row.pack(anchor="w")
            app.label(row, f, size=9.5, bg="panel").pack(side="left")
            app.link(row, "Remove", lambda f=f: self.change(patch_of(g["id"], "folders", [x for x in rule["folders"] if x != f] or None)),
                     bg="panel").pack(side="left", padx=(px(10), 0))

        def add() -> None:
            d = filedialog.askdirectory(title=tr("A folder with replays of {game}", game=g.get("name")), parent=app.root)
            if d and str(Path(d)) not in rule["folders"]:
                self.change(patch_of(g["id"], "folders", [*rule["folders"], str(Path(d))]))

        app.link(box, "Add a folder…", add, bg="panel").pack(anchor="w", pady=(px(2), 0))

    def output(self, box, g: dict, rule: dict) -> None:
        from tkinter import filedialog

        app, px = self.app, self.app.theme.px
        if not self.has_app:
            return
        app.label(box, "Puts matches into", size=9.5, weight="bold", bg="panel").pack(anchor="w", pady=(px(10), px(2)))
        row = app.frame(box, "panel")
        row.pack(anchor="w")
        app.label(row, rule["output"] or str(library.matches_dir(g["id"]) or g.get("output") or tr("the library")), size=9.5, fg="dim", bg="panel").pack(side="left")

        def pick() -> None:
            d = filedialog.askdirectory(title=tr("Matches of {game}", game=g.get("name")), parent=app.root)
            if d:
                self.change(patch_of(g["id"], "output", str(Path(d))))

        app.link(row, "Another folder…", pick, bg="panel").pack(side="left", padx=(px(10), 0))
        if rule["output"]:
            app.link(row, "The library's own", lambda: self.change(patch_of(g["id"], "output", None)), bg="panel").pack(side="left", padx=(px(10), 0))


def draw(app) -> None:
    app.own_view = Question(app) if first() and not getattr(app, "library_later", False) else Games(app)
