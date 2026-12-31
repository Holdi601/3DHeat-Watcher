"""Every test runs against a throwaway data folder, without asking GitHub for updates."""

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT,):
    if str(p) not in sys.path:
        sys.path.append(str(p))

from heat3d_watch.app import hidden  # noqa: E402

hidden.guard()  # no window of a test on the user's screen
# While the tests are collected too: what the 3DHeat app installed on this machine decides nothing here.
os.environ["HEAT3D_DATA_DIR"] = str(ROOT / "tests" / "no-app-here")


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("HEAT3D_NO_UPDATE", "1")
    monkeypatch.setenv("HEAT3D_NO_TOAST", "1")
    monkeypatch.setenv("HEAT3D_WATCH_HOME", str(tmp_path / "home"))
    # The library's settings are the 3DHeat app's: never this machine's own.
    monkeypatch.setenv("HEAT3D_DATA_DIR", str(tmp_path / "3dheat"))
    yield
