"""Atomic JSON writes: readers (responder, recent, review) poll chunk.json while the worker and
the background wake-stitch thread rewrite it. Path.write_text truncates first, so a concurrent
reader could see an empty/partial file (JSONDecodeError). Write a unique temp file in the same
directory, fsync, then os.replace() so readers see either the old or the new content."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path


def write_json(path: Path, obj, indent: int | None = 2) -> None:
    path = Path(path)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(obj, indent=indent))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
