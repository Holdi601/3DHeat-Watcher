"""
Start with the computer: a tool that records in the background (`Spec.tray`) can be started when the user signs in,
without its window, as the icon by the clock. Off until the user switches it on in the window; nothing else sets it.

Windows: a value in the user's own `Run` key, which Windows also lists (and can switch off) under Startup apps.
Linux: a file in `~/.config/autostart`. Only the packaged program offers it.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from . import update

#: The argument that means: no window, only the icon by the clock.
FLAG = "--background"
RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
#: Where Windows keeps what the user switched off under Startup apps: an odd first byte is off.
APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"


def possible() -> bool:
    return update.frozen() and (os.name == "nt" or sys.platform.startswith("linux"))


def _desktop(tool_id: str) -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "autostart" / f"{tool_id}.desktop"


def _value(key: str, name: str):
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            return winreg.QueryValueEx(k, name)[0]
    except OSError:
        return None


def _command() -> str:
    exe = str(Path(sys.executable).resolve())
    if os.name == "nt":
        return f'"{exe}" {FLAG}'
    for c in '\\"`$':
        exe = exe.replace(c, "\\" + c)
    return f'"{exe}" {FLAG}'.replace("%", "%%")


def entry(tool_id: str) -> str:
    """The command that is started at sign-in, "" when there is none."""
    if os.name == "nt":
        return str(_value(RUN, tool_id) or "")
    try:
        lines = _desktop(tool_id).read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return ""
    return next((x[5:] for x in lines if x.startswith("Exec=")), "")


def is_on(tool_id: str) -> bool:
    if not entry(tool_id):
        return False
    if os.name == "nt":
        off = _value(APPROVED, tool_id)
        return not (isinstance(off, bytes) and off[:1] and off[0] & 1)
    return True


def switch(tool_id: str, name: str, on: bool) -> None:
    """The user's switch. Raises OSError when the system refuses it."""
    if os.name == "nt":
        import winreg

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN) as k:
            if on:
                winreg.SetValueEx(k, tool_id, 0, winreg.REG_SZ, _command())
            else:
                try:
                    winreg.DeleteValue(k, tool_id)
                except FileNotFoundError:
                    pass
        if _value(APPROVED, tool_id) is not None:  # what was switched off in Windows before: this switch is newer
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, APPROVED) as k:
                winreg.DeleteValue(k, tool_id)
        return
    f = _desktop(tool_id)
    if not on:
        f.unlink(missing_ok=True)
        return
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(f"[Desktop Entry]\nType=Application\nName={name}\nExec={_command()}\nTerminal=false\n", encoding="utf-8")


def follow(tool_id: str, name: str) -> None:
    """At each start: an entry that is there names this program, also after an update into another folder or a move."""
    old = entry(tool_id)
    if not possible() or not old or old == _command():
        return
    was = Path(old.split('"')[1]) if old.count('"') >= 2 else Path(old)
    here = update.install_dir()
    mine = update.app_folder(here)
    if was.is_file() and not (mine is not None and was.is_relative_to(mine)):
        return  # another copy that is still there: the user switched it on for that one
    try:
        if os.name == "nt":
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN, 0, winreg.KEY_SET_VALUE) as k:
                winreg.SetValueEx(k, tool_id, 0, winreg.REG_SZ, _command())
        else:
            switch(tool_id, name, True)
    except OSError:
        pass


def newer() -> Path | None:
    """In the 3DHeat app's folder: the program of the version `current` names, when this one is another."""
    here = update.install_dir()
    root = update.app_folder(here) if update.frozen() else None
    if root is None:
        return None
    try:
        now = (root / "current").read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return None
    exe = root / now / here.name / Path(sys.executable).name
    return exe if now and now != here.parent.name and exe.is_file() else None
