"""Starting with the computer (app/autostart.py) and the start without a window. Nothing here touches this machine's own list."""

import importlib
import json
import os
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PKG = json.loads((ROOT / "standalone.json").read_text(encoding="utf-8"))["spec"].split(".")[0]
hidden, autostart, entry, gui, update, spec = (importlib.import_module(f"{PKG}.app.{m}")
                                               for m in ("hidden", "autostart", "entry", "gui", "update", "spec"))
hidden.guard()  # no window of a test on the user's screen
ID = "heat3d-test"


class Registry(types.ModuleType):
    """winreg with a memory of its own."""

    HKEY_CURRENT_USER, REG_SZ, KEY_SET_VALUE = "HKCU", 1, 2

    def __init__(self):
        super().__init__("winreg")
        self.keys = {}

    class Key(str):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def OpenKey(self, hive, key, *a):
        if key not in self.keys:
            raise FileNotFoundError(key)
        return self.Key(key)

    def CreateKey(self, hive, key):
        self.keys.setdefault(key, {})
        return self.Key(key)

    def QueryValueEx(self, k, name):
        if name not in self.keys[k]:
            raise FileNotFoundError(name)
        return self.keys[k][name], 1

    def SetValueEx(self, k, name, r, t, v):
        self.keys[k][name] = v

    def DeleteValue(self, k, name):
        if name not in self.keys[k]:
            raise FileNotFoundError(name)
        del self.keys[k][name]


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """The packaged program in a folder, and a list of start entries that is not this machine's."""
    reg = Registry()
    monkeypatch.setitem(sys.modules, "winreg", reg)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(sys, "frozen", True, raising=False)

    def at(folder):
        exe = tmp_path / folder / (ID + (".exe" if os.name == "nt" else ""))
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_bytes(b"x")
        monkeypatch.setattr(sys, "executable", str(exe))
        return exe

    at("a b%c")
    return types.SimpleNamespace(reg=reg, at=at, tmp=tmp_path)


pytestmark = pytest.mark.skipif(sys.platform == "darwin", reason="not offered on macOS")


def test_it_is_off_until_it_is_switched_on_and_leaves_nothing_when_it_is_off_again(machine):
    assert autostart.possible() and not autostart.is_on(ID)
    autostart.follow(ID, "Test")
    assert autostart.entry(ID) == "" and not machine.reg.keys and not (machine.tmp / "config").exists()
    autostart.switch(ID, "Test", True)
    assert autostart.is_on(ID) and autostart.entry(ID).endswith(f'" {autostart.FLAG}') and "a b" in autostart.entry(ID)
    autostart.switch(ID, "Test", False)
    autostart.switch(ID, "Test", False)
    assert not autostart.is_on(ID) and autostart.entry(ID) == ""


def test_from_source_it_is_not_offered(monkeypatch):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert not autostart.possible()


@pytest.mark.skipif(os.name != "nt", reason="Windows' own list")
def test_switched_off_in_windows_counts_until_it_is_switched_on_here(machine):
    autostart.switch(ID, "Test", True)
    machine.reg.keys[autostart.APPROVED] = {ID: b"\x03\0\0\0"}
    assert not autostart.is_on(ID)
    before = autostart.entry(ID)
    autostart.follow(ID, "Test")
    assert not autostart.is_on(ID) and autostart.entry(ID) == before
    autostart.switch(ID, "Test", True)
    assert autostart.is_on(ID)
    machine.reg.keys[autostart.APPROVED][ID] = b"\x02\0\0\0"
    assert autostart.is_on(ID)


def test_the_entry_follows_the_program_but_never_takes_it_from_another_copy(machine):
    first = machine.at("one")
    autostart.switch(ID, "Test", True)
    of_first = autostart.entry(ID)
    second = machine.at("two")
    autostart.follow(ID, "Test")
    assert autostart.entry(ID) == of_first  # the first copy is still there
    first.unlink()
    autostart.follow(ID, "Test")
    assert str(second.parent.name) in autostart.entry(ID) and autostart.entry(ID) != of_first


def test_in_the_app_s_folder_the_newest_version_is_started(machine):
    old = machine.at(f"extractors/{ID}/1.0.0/{ID}")
    (machine.tmp / "extractors" / ID / "current").write_text("1.0.0", encoding="utf-8")
    autostart.switch(ID, "Test", True)
    assert autostart.newer() is None
    new = machine.at(f"extractors/{ID}/1.1.0/{ID}")
    (machine.tmp / "extractors" / ID / "current").write_text("1.1.0", encoding="utf-8")
    autostart.follow(ID, "Test")
    assert "1.1.0" in autostart.entry(ID)
    machine.at(f"extractors/{ID}/1.0.0/{ID}")
    assert autostart.newer() == new and old.is_file()


# ---------------------------------------------------------------- the window


class Icon:
    def __init__(self):
        self.told, self.state = [], ""

    def show(self, state, what=None):
        self.state = state

    def notify(self, text):
        self.told.append(text)

    def refresh(self):
        pass

    def close(self):
        pass


@pytest.fixture
def app(tmp_path, monkeypatch):
    tk = pytest.importorskip("tkinter")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "appdata"))
    monkeypatch.setenv("HEAT3D_LEVELS", str(tmp_path / "levels"))
    monkeypatch.setenv("HEAT3D_LANG", "en")
    monkeypatch.setattr(importlib.import_module(f"{PKG}.app.tray"), "start", lambda tool, post: Icon())
    monkeypatch.setattr(update, "available", lambda *a, **k: None)
    for again in range(4):
        try:
            root = tk.Tk()
            break
        except tk.TclError as e:
            why = e
    else:
        pytest.skip(f"no display: {why}")
    root.withdraw()
    made = []

    def make(begin, background=False):
        live = spec.Task("run", "Watch", [], lambda v, l: ["x"], kind="live", action="Start")
        s = spec.Spec(id=ID, name="3DHeat Test", repo="x/y", version="1.0.0", tools={"x": "x:y"}, default_tool="x", tasks=[live], tray=True, begin=begin)
        a = gui.App(root, s, entry.target(s), gui.Model(s), background=background)
        a.started = []
        a.start_task = lambda t: a.started.append(t.id)
        made.append(a)
        return a

    yield make
    root.destroy()


def drain(a, until, seconds=5.0):
    import time

    end = time.time() + seconds
    while time.time() < end and not until():
        a.root.update()
        time.sleep(0.02)


def test_opening_it_is_enough_once_something_is_set_up(app):
    a = app(lambda: "run")
    drain(a, lambda: a.started)
    a._begin_by_itself()
    assert a.started == ["run"]


def test_what_was_paused_stays_paused_until_it_is_begun_by_hand(app, monkeypatch):
    a = app(lambda: "run")
    a.proc, a.run = types.SimpleNamespace(terminate=lambda: None), {"kind": "live"}
    a._tray_action("pause")  # the icon, the page and the run page all come here
    assert a.pausing and a.run["stopped"] and a.paused()
    a.proc = None
    b = app(lambda: "run", background=True)  # the next start, also one without its window
    b.to_background()
    drain(b, lambda: b.begun)
    assert b.started == [] and b.tray.state == "paused"
    b._tray_action("resume")
    assert b.started == ["run"]
    del b.start_task
    monkeypatch.setattr(b, "begin", lambda *args: None)
    b.start_task(b.live_task)
    assert not b.paused()  # begun by hand: it begins by itself again
    c = app(lambda: "run")
    drain(c, lambda: c.started)
    assert c.started == ["run"]


def test_quitting_is_not_pausing(app):
    a = app(lambda: "run")
    a.proc, a.run = types.SimpleNamespace(terminate=lambda: None), {"kind": "live"}
    a.stop()  # what closing the program and an update do
    assert not a.paused()
    a.proc = None


def test_nothing_begins_while_nothing_is_set_up(app):
    a = app(lambda: "")
    drain(a, lambda: a.begun)
    assert a.begun and a.started == []


def test_an_update_comes_first_and_what_was_set_up_begins_when_it_fails(app, monkeypatch):
    monkeypatch.setattr(update, "available", lambda *a, **k: update.Release(version="2.0.0", tag="v2.0.0", notes="", url=""))
    monkeypatch.setattr(update, "auto_wanted", lambda *a: True)
    seen = []

    def apply(target, release, *, restart_args=None, log=None, progress=None):
        seen.append(restart_args)
        raise RuntimeError("no connection")

    monkeypatch.setattr(update, "apply", apply)
    monkeypatch.setattr(update, "frozen", lambda: True)
    a = app(lambda: "run", background=True)
    a.to_background()
    assert a.root.state() == "withdrawn" and a.tray.state == "idle"
    drain(a, lambda: a.started)
    assert seen == [[autostart.FLAG]] and a.started == ["run"]
    assert a.root.state() == "withdrawn" and "no connection" in a.tray.told[0] and a.offered.version == "2.0.0"


def test_the_switch_says_what_it_did(app, monkeypatch):
    a, got = app(None), []
    monkeypatch.setattr(autostart, "switch", lambda id, name, on: got.append(on))
    a.start_var.set(True)
    a.switch_start()

    def refuse(*args):
        raise PermissionError(13, "not allowed")

    monkeypatch.setattr(autostart, "switch", refuse)
    a.start_var.set(False)
    a.switch_start()
    assert got == [True] and a.start_var.get()
