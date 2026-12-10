"""Move old files out of the hot NFS dirs (boss decision 2026-12-09: move, never delete).

<archive> holds ~100k entries and <intake> ~30k; every relist of those dirs on NFS cost seconds
and stalled the heybob reply path. This moves top-level files older than KEEP_DAYS (default 7)
to sibling dirs on the same share, bucketed by file month:

    /data/archive/<f>  ->  /data/archive-old/YYYY-MM/<f>
    /data/intake/<f>   ->  /data/intake-old/YYYY-MM/<f>

os.rename only (same filesystem, so cheap and atomic). Every move is appended to a TSV manifest
(old<TAB>new) under <archive>-old/. Batched with sleeps to keep NFS load low.

Readers and how far back they look (why 7 days is safe):
- recent.load / responder / outreach / dictation / wakestitch: <= 24 h of chunk.json.
- SessionCloser: chunks of intake-state entries still "transcribed"/"stored"/"deferred"/"failed"
  -> those stems are never moved, whatever their age.
- diarize / memory outbox / lyrics: their own subdirs (never touched; only top-level files move).
- review UI: lists whatever is present; moved items drop out of it (still on the share).
- retention.py: deletes published audio > 7 d; moving first is the boss's preferred outcome.
Never moved: dirs, dotfiles, *.part, *.pending, *.jsonl/state/config files (only known
pipeline outputs: audio, .chunk/.result/.session/.speakers.json, .md).
Run: python -m omi_pipeline.archive_mover [--dry-run]; env KEEP_DAYS, OMI_ARCHIVE_DIR,
OMI_INTAKE_DIR, MOVER_BATCH (200), MOVER_SLEEP_S (1.0).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

AUDIO = (".ogg", ".opus", ".wav", ".m4a", ".mp3", ".flac")
OUTPUTS = (".chunk.json", ".result.json", ".session.json", ".speakers.json", ".md") + AUDIO
# intake state statuses whose files a reader still needs (SessionCloser / watcher retries)
DONE = {"held", "published"}


def log(m: str) -> None:
    print(f"[omi-mover] {m}", file=sys.stderr, flush=True)


def _stem(name: str) -> str:
    for suf in OUTPUTS:
        if name.endswith(suf):
            return name[: -len(suf)]
    return name


def protected_stems(intake: Path) -> set[str]:
    try:
        state = json.loads((intake / ".omi-state.json").read_text())
    except (OSError, ValueError):
        return set()
    return {_stem(n) for n, s in state.items()
            if not isinstance(s, dict) or s.get("status") not in DONE}


def candidates(d: Path, cutoff: float, protect: set[str], audio_only: bool = False):
    if not d.is_dir():
        return
    with os.scandir(d) as it:
        for e in it:
            n = e.name
            if n.startswith(".") or not e.is_file(follow_symlinks=False):
                continue
            if not n.endswith(AUDIO if audio_only else OUTPUTS):
                continue
            if _stem(n) in protect:
                continue
            try:
                mt = e.stat(follow_symlinks=False).st_mtime
            except OSError:
                continue
            if mt < cutoff:
                yield Path(e.path), mt


def move_dir(src: Path, cutoff: float, protect: set[str], manifest, audio_only: bool = False,
             batch: int = 200, sleep_s: float = 1.0, dry_run: bool = False) -> tuple[int, int]:
    dst_root = src.with_name(src.name + "-old")
    made: set[Path] = set()
    n = size = 0
    for p, mt in candidates(src, cutoff, protect, audio_only):
        dst_dir = dst_root / time.strftime("%Y-%m", time.localtime(mt))
        dst = dst_dir / p.name
        try:
            sz = p.stat().st_size
            if not dry_run:
                if dst_dir not in made:
                    dst_dir.mkdir(parents=True, exist_ok=True)
                    made.add(dst_dir)
                if dst.exists():
                    log(f"skip {p}: {dst} exists")
                    continue
                os.rename(p, dst)
                manifest.write(f"{p}\t{dst}\n")
        except OSError as ex:
            log(f"could not move {p}: {ex}")
            continue
        n += 1
        size += sz
        if n % batch == 0:
            if not dry_run:
                manifest.flush()
            log(f"{src}: {n} moved ({size / 1e6:.0f} MB)")
            time.sleep(sleep_s)
    return n, size


def run(archive: Path, intake: Path, keep_days: float, batch: int = 200, sleep_s: float = 1.0,
        dry_run: bool = False, now: float | None = None) -> dict:
    if keep_days < 1:
        raise ValueError("KEEP_DAYS must be >= 1")
    cutoff = (now or time.time()) - keep_days * 86400
    protect = protected_stems(intake)
    mdir = archive.with_name(archive.name + "-old")
    out = {"cutoff": cutoff, "keep_days": keep_days, "protected": len(protect), "dry_run": dry_run}
    if not dry_run:
        mdir.mkdir(parents=True, exist_ok=True)
    mpath = mdir / f"manifest-{time.strftime('%Y%m%d-%H%M%S')}.tsv"
    with (open(os.devnull, "w") if dry_run else open(mpath, "a")) as m:
        out["archive"] = move_dir(archive, cutoff, protect, m, False, batch, sleep_s, dry_run)
        out["intake"] = move_dir(intake, cutoff, protect, m, True, batch, sleep_s, dry_run)
    out["manifest"] = None if dry_run else str(mpath)
    if not dry_run and out["archive"][0] + out["intake"][0] == 0:
        mpath.unlink(missing_ok=True)
        out["manifest"] = None
    log(json.dumps(out))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="omi-archive-mover")
    ap.add_argument("--archive", default=os.environ.get("OMI_ARCHIVE_DIR", "/data/archive"))
    ap.add_argument("--intake", default=os.environ.get("OMI_INTAKE_DIR", "/data/intake"))
    ap.add_argument("--keep-days", type=float, default=float(os.environ.get("KEEP_DAYS", "7")))
    ap.add_argument("--batch", type=int, default=int(os.environ.get("MOVER_BATCH", "200")))
    ap.add_argument("--sleep", type=float, default=float(os.environ.get("MOVER_SLEEP_S", "1.0")))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    run(Path(a.archive), Path(a.intake), a.keep_days, a.batch, a.sleep, a.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
