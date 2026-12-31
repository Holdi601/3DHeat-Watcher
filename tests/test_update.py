"""The updater: a release archive laid over a downloaded copy, the way GitHub serves it."""

from __future__ import annotations

import io
import zipfile

import pytest

import heat3d_update as up


def _zipball(files: dict[str, str]) -> bytes:
    """An archive shaped like GitHub's source zip: everything under one top folder."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Holdi601-3DHeat-Extractors-abc1234/", "")
        for name, text in files.items():
            z.writestr(f"Holdi601-3DHeat-Extractors-abc1234/{name}", text)
    return buf.getvalue()


def _copy(tmp_path):
    root = tmp_path / "tools"
    (root / "heat3d_watch").mkdir(parents=True)
    (root / "VERSION").write_text("1.1.0\n", encoding="utf-8")
    (root / "heat3d_watch" / "old_module.py").write_text("# removed upstream\n", encoding="utf-8")
    (root / "heat3d_watch" / "cli.py").write_text("# 1.1.0\n", encoding="utf-8")
    (root / "settings.json").write_text("{}", encoding="utf-8")  # the user's, not the release's
    return root


def test_a_downloaded_copy_is_brought_to_the_release(tmp_path, monkeypatch):
    root = _copy(tmp_path)
    release = up.Release(version="1.2.0", tag="v1.2.0", notes="", url="", archive="https://example.invalid/zip")
    blob = _zipball({"VERSION": "1.2.0\n", "heat3d_watch/cli.py": "# 1.2.0\n", "heat3d_watch/new.py": "x = 1\n"})
    monkeypatch.setattr(up, "ROOT", root)
    monkeypatch.setattr(up, "_get", lambda url: blob)
    monkeypatch.setattr(up, "is_checkout", lambda: False)
    assert "1.2.0" in up.apply(release)
    assert (root / "VERSION").read_text(encoding="utf-8").strip() == "1.2.0"
    assert (root / "heat3d_watch" / "cli.py").read_text(encoding="utf-8") == "# 1.2.0\n"
    assert (root / "heat3d_watch" / "new.py").exists()
    # A module the release no longer has is gone, so it cannot shadow its replacement...
    assert not (root / "heat3d_watch" / "old_module.py").exists()
    # ...and what the user made is untouched.
    assert (root / "settings.json").exists()


def test_an_archive_that_is_not_the_version_it_claims_is_refused(tmp_path, monkeypatch):
    root = _copy(tmp_path)
    release = up.Release(version="1.2.0", tag="v1.2.0", notes="", url="", archive="https://example.invalid/zip")
    monkeypatch.setattr(up, "ROOT", root)
    monkeypatch.setattr(up, "_get", lambda url: _zipball({"VERSION": "1.1.5\n", "heat3d_watch/cli.py": "bad"}))
    monkeypatch.setattr(up, "is_checkout", lambda: False)
    with pytest.raises(RuntimeError, match="1.1.5"):
        up.apply(release)
    assert (root / "heat3d_watch" / "cli.py").read_text(encoding="utf-8") == "# 1.1.0\n"


def test_paths_that_climb_out_of_the_archive_are_ignored(tmp_path, monkeypatch):
    root = _copy(tmp_path)
    release = up.Release(version="1.2.0", tag="v1.2.0", notes="", url="", archive="https://example.invalid/zip")
    monkeypatch.setattr(up, "ROOT", root)
    monkeypatch.setattr(up, "_get", lambda url: _zipball({"VERSION": "1.2.0\n", "../escaped.txt": "no"}))
    monkeypatch.setattr(up, "is_checkout", lambda: False)
    up.apply(release)
    assert not (tmp_path / "escaped.txt").exists()


def test_a_tool_says_a_newer_release_is_out_and_carries_on_when_nobody_can_answer(tmp_path, monkeypatch, capsys):
    from heat3d_watch.app import update as app_update

    monkeypatch.delenv("HEAT3D_NO_UPDATE", raising=False)
    monkeypatch.delenv("HEAT3D_AUTO_UPDATE", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    release = app_update.Release("9.0.0", "v9.0.0", "", "https://example.invalid/r")
    monkeypatch.setattr(app_update, "latest", lambda target, use_cache=True: release)
    applied = []
    monkeypatch.setattr(app_update, "_apply_and_restart", lambda target, r: applied.append(r.version))
    up.startup("heat3d_test", ask=False)
    err = capsys.readouterr().err
    assert "9.0.0 is out" in err and "--update" in err and applied == []


def test_an_archive_without_its_version_file_says_its_version_in_the_package(tmp_path, monkeypatch):
    """GitHub's archives leave VERSION out, so that packaged programs up to 1.6.0 refuse them (.gitattributes)."""
    from pathlib import Path

    assert "VERSION export-ignore" in (Path(up.__file__).resolve().parents[1] / ".gitattributes").read_text(encoding="utf-8")
    root = _copy(tmp_path)
    release = up.Release(version="1.2.0", tag="v1.2.0", notes="", url="", archive="https://example.invalid/zip")
    monkeypatch.setattr(up, "ROOT", root)
    monkeypatch.setattr(up, "is_checkout", lambda: False)
    monkeypatch.setattr(up, "_get", lambda url: _zipball({"heat3d_watch/__init__.py": '__version__ = "1.2.0"\n'}))
    up.apply(release)
    assert up.installed_version() == "1.2.0"
    monkeypatch.setattr(up, "_get", lambda url: _zipball({"heat3d_watch/cli.py": "# says nothing\n"}))
    with pytest.raises(RuntimeError, match=r"version \?"):
        up.apply(release)


def test_the_standalone_program_is_never_updated_from_the_source(tmp_path, monkeypatch, capsys):
    from heat3d_watch import cli
    from heat3d_watch.app import update as app_update

    root = _copy(tmp_path)
    (root / "VERSION").write_text("9.0.0\n", encoding="utf-8")  # what an earlier wrong update left there
    monkeypatch.setattr(up, "ROOT", root)
    monkeypatch.setattr(up.sys, "frozen", True, raising=False)
    release = app_update.Release("9.0.0", "v9.0.0", "", "https://example.invalid/r", archive="https://example.invalid/zip")
    monkeypatch.setattr(up, "_get", lambda url: pytest.fail("the source was asked for"))
    with pytest.raises(RuntimeError, match="package"):
        up.apply(release)
    assert up.installed_version() != "9.0.0"
    monkeypatch.setattr(app_update, "latest", lambda target, use_cache=True: release)
    monkeypatch.setattr(app_update, "apply", lambda target, r, **kw: f"package {r.version} for {target.tool_id}")
    assert cli.main(["update", "--check"]) == 0 and "package" not in capsys.readouterr().out
    assert cli.main(["update"]) == 0
    assert "package 9.0.0 for heat3d-watcher" in capsys.readouterr().out

    def broken(target, r, **kw):
        raise RuntimeError("no network")

    monkeypatch.setattr(app_update, "apply", broken)
    assert cli.main(["update"]) == 1 and "Not updated: no network" in capsys.readouterr().err
