"""What a converter left behind: the match below a folder, as loose files or as one `.3dheat` file."""

from __future__ import annotations

import io
import json
import logging
import zipfile
from pathlib import Path

log = logging.getLogger("heat3d_watch")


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
