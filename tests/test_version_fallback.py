"""The version a copy without the VERSION file reports (the standalone program) is the repository's VERSION."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_fallback_version_is_the_repository_version():
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    init = (ROOT / "heat3d_watch" / "__init__.py").read_text(encoding="utf-8")
    fallback = re.search(r'except OSError:\s*__version__ = "([^"]+)"', init)
    assert fallback and fallback.group(1) == version
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'^version = "([^"]+)"', pyproject, re.M).group(1) == version
