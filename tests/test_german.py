"""The window in German: the watcher's own texts all have one, and no page shows an English text."""

import re
import time
from pathlib import Path

import pytest
from test_lang import GERMAN, shown

from heat3d_watch import games_page as page
from heat3d_watch.app import lang
from heat3d_watch.app.library import GAME_FOLDERS
from heat3d_watch.app.spec import load_settings, save_settings
from heat3d_watch.german import TEXTS
from heat3d_watch.standalone_spec import SPEC

PKG = Path(page.__file__).parent


@pytest.fixture(autouse=True)
def english_again():
    yield
    lang.use("en")


def test_the_watchers_own_texts_are_in_german():
    need, loose = set(), []
    for name in ("games_page.py", "standalone_spec.py"):
        t, f = shown(PKG / name)
        need |= t
        loose += f
    need |= {SPEC.description, SPEC.notice, *(p.label for p in SPEC.pages), *(t for _, t in page.AFTER), *page.AFTER_SHORT.values(), page.DELETE_TEXT}
    for t in SPEC.tasks:
        need |= {x for x in (t.label, t.help, t.action, *(y for i in t.inputs for y in (i.label, i.hint))) if x}
    missing = need - set(GERMAN) - set(TEXTS)
    assert not missing, f"no German text for: {sorted(missing)}"
    assert not loose, f"texts put together outside tr(): {loose}"
    for en, de in TEXTS.items():
        assert set(re.findall(r"\{\w+\}", de)) <= set(re.findall(r"\{\w+\}", en)), en


def test_no_page_shows_an_english_text(tmp_path, monkeypatch):
    tk = pytest.importorskip("tkinter")
    from heat3d_watch import games
    from heat3d_watch.adapters import load
    from heat3d_watch.app import gui, library, update

    monkeypatch.setattr("heat3d_watch.adapters.replays.steam_libraries", lambda: [])
    for a in load().values():
        monkeypatch.setattr(type(a), "missing", lambda self: "not installed" if self.id == "wows-replays" else None)
    (library.data_dir() / "library").mkdir(parents=True)
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()

    def texts(w):
        if "text" in w.keys() and str(w.cget("text")).strip():
            yield str(w.cget("text"))
        if isinstance(w, tk.Text):
            yield w.get("1.0", "end")
        for c in w.winfo_children():
            yield from texts(c)

    seen: dict[str, set[str]] = {}
    try:
        for code in ("en", "de"):
            library.file().unlink(missing_ok=True)
            save_settings(SPEC.id, {**load_settings(SPEC.id), "language": code})
            assert lang.use(code, SPEC.texts) == code
            app = gui.App(root, SPEC, update.Target(SPEC.repo, SPEC.id, SPEC.name, SPEC.version), gui.Model(SPEC), check_updates=False)
            out = seen.setdefault(code, set())
            out.update(texts(root))  # the question
            app.own_view.kind.set("existing")
            app.own_view.done()
            library.change({"replays": {"games": {"cs2": {"after": "move"}, "wot": {"watch": False}, "dota2": {"convert": False}}}})
            for g in ("cs2", "wows", "iracing"):
                app.own_view.open_row = g
                app.own_view.redraw()
                out.update(texts(root))
            for p in ("setup", "choose"):
                app.show(p)
                out.update(texts(root))
            for t in SPEC.tasks:
                app.task_sel = t.id
                app.show("choose")
                out.update(texts(root))
            for kind in ("live", "task"):
                app.run = dict(kind=kind, task=SPEC.tasks[0], title=SPEC.tasks[0].label, t0=time.time() - 30, total=4, done=1, ok=1,
                               failed=0, errors=[], stamps=[time.time() - 10], now="Working…", out=str(tmp_path), code=0)
                app.show("run")
                out.update(texts(root))
                for end in (dict(code=0), dict(code=1), dict(code=0, stopped=True)):
                    app.run.update(ended=time.time(), stopped=False)
                    app.run.update(end)
                    app.show("done")
                    out.update(texts(root))
            app.run = {}
            app.offer_update(update.Release(version="99.0.0", tag="v99.0.0", notes="", url=""))
            out.update(texts(root))
            for w in root.winfo_children():
                if isinstance(w, tk.Toplevel):
                    w.destroy()
        same = {t for t in seen["en"] & seen["de"] if re.search(r"[A-Za-z]{3}", t)}
        names = set(GAME_FOLDERS.values()) | {g["name"] for g in games.rows(load().values())}
        fine = {t for t in same if t in names or t in GERMAN and GERMAN[t] == t or t in TEXTS and TEXTS[t] == t or str(tmp_path) in t
                or re.match(r"(v\d|https?://|[A-Za-z]:\\|/)", t) or t in ("Watcher", "3DHeat Watcher")}
        assert not same - fine, f"the German window says: {sorted(same - fine)}"
        assert len(seen["de"]) > 100
        app.set_language("en")
        assert load_settings(SPEC.id)["language"] == "en" and "STEPS" in set(texts(root))
    finally:
        root.destroy()
