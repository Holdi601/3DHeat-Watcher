"""
The converters the 3DHeat app installed, and what a converter left behind.

The app keeps its extractors in `<data>/extractors/<id>/<version>/<id>/<id>.exe`, the version in use named by
`<data>/extractors/<id>/current`. Each is a program that needs no Python; `<id> <tool> ...` runs one of its commands.
"""

from __future__ import annotations

import importlib.util
import io
import json
import logging
import os
import shutil
import sys
import zipfile
from pathlib import Path

from .app import library

log = logging.getLogger("heat3d_watch")


def installed(id: str, tool: str) -> list[str] | None:
    """How to run a command of an extractor the app installed; None when it is not there."""
    root = library.data_dir() / "extractors" / id
    try:
        version = (root / "current").read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return None
    if not version or version in (".", "..") or any(c in version for c in '/\\:'):
        return None
    exe = root / version / id / (f"{id}.exe" if sys.platform == "win32" else id)
    return [str(exe), tool] if exe.is_file() else None


def python() -> bool:
    """Whether this program can run a converter's source: the packaged watcher is no Python."""
    return not getattr(sys, "frozen", False)


def env(command: list[str]) -> dict:
    """The surroundings of a converter: no updates while it works, its text in UTF-8, no folder of this program."""
    return {**os.environ, "HEAT3D_NO_UPDATE": "1", "PYTHONIOENCODING": "utf-8", "PYINSTALLER_RESET_ENVIRONMENT": "1"}


def match_in(folder: Path) -> tuple[dict, object | None] | None:
    """
    The match a converter wrote below `folder`: its document and its main table (a path, or the bytes as a file).
    Loose files (`<match>.match.json`, `<match>.parquet`) and the one-file form (`<match>.3dheat`) are both read.
    None when there is no match.
    """
    for doc in sorted(folder.rglob("*.match.json")):
        stem = doc.name[: -len(".match.json")]
        own = doc.with_name(f"{stem}.parquet")
        if not own.is_file():  # a table of another name; never a sidecar (`<match>.units.parquet`)
            own = next((t for t in sorted(doc.parent.glob("*.parquet")) if t.name.count(".") == 1), None)
        return json.loads(doc.read_text(encoding="utf-8")), own
    for match in sorted(folder.rglob("*.3dheat")):
        try:
            with zipfile.ZipFile(match) as z:
                by = {m.get("role"): m.get("name") for m in reversed(json.loads(z.read("manifest.json")).get("members") or [])}
                if not by.get("match"):
                    continue
                return json.loads(z.read(by["match"])), io.BytesIO(z.read(by["table"])) if by.get("table") else None
        except (OSError, ValueError, KeyError, zipfile.BadZipFile) as e:
            log.warning("%s could not be read: %s", match.name, e)
    return None


def command(name: str, module: str, source: Path | None, app: str, given: str = "") -> list[str] | None:
    """
    How to run the converter `name`: its command on PATH; the one the 3DHeat app installed (`<app>` in its
    extractors folder), unless the variable `given` names a source folder; else, run from source, `python -m
    <module>` when the package is installed or its folder `source` was found. None when it is nowhere.
    """
    found = shutil.which(name)
    if found:
        return [found]
    if source is None or not (given and os.environ.get(given)):
        own = installed(app, name)
        if own:
            return own
    if python() and (source is not None or importlib.util.find_spec(module) is not None):
        return [sys.executable, "-m", module]
    return None
