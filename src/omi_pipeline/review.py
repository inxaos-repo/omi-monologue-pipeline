"""Read-only transcript review UI (GET /review), served on its own port (OMI_REVIEW_PORT, 8081).

Security model: the review port is NOT exposed on the LAN LoadBalancer. It is only reached via
the Authentik embedded outpost (proxy provider), which adds X-authentik-username. Requests
without that header are refused unless OMI_REVIEW_REQUIRE_SSO=0 (local dev).

Data sources (no writes, ever):
- <intake>/.omi-state.json      status per file (stored/deferred/failed/published)
- <archive>/<stem>.result.json  transcript, title, summary, wiki_url, todoist tasks
- audio in intake or archive    played via /review/audio/<name>; gone after 7-day retention
"""
from __future__ import annotations

import datetime as dt
import html
import json
import os
import re
import struct
import sys
import wave
from pathlib import Path
from urllib.parse import quote, urlencode

from .metrics import device_of
from .watcher import AUDIO_EXT, STATE_NAME

_TS_RE = re.compile(r"-(\d{8}-\d{6})(?:-\d+)?\.[A-Za-z0-9]+$")
_SAFE = re.compile(r"^[A-Za-z0-9_.-]+$")
MIME = {".ogg": "audio/ogg", ".opus": "audio/ogg", ".wav": "audio/wav", ".m4a": "audio/mp4",
        ".mp3": "audio/mpeg", ".flac": "audio/flac", ".webm": "audio/webm"}


def duration(f: Path) -> float | None:
    """Seconds of audio; Ogg via last page granule (48 kHz Opus), WAV via header."""
    try:
        if f.suffix.lower() in (".ogg", ".opus"):
            size = f.stat().st_size
            with f.open("rb") as fh:
                fh.seek(max(0, size - 65536))
                tail = fh.read()
                fh.seek(0)
                head = fh.read(4096)
            i = tail.rfind(b"OggS")
            if i < 0 or i + 14 > len(tail):
                return None
            (gran,) = struct.unpack_from("<q", tail, i + 6)
            pre = 0
            j = head.find(b"OpusHead")
            if j >= 0 and j + 12 <= len(head):
                (pre,) = struct.unpack_from("<H", head, j + 10)
            return max(0.0, (gran - pre) / 48000) if gran > 0 else None
        if f.suffix.lower() == ".wav":
            with wave.open(str(f)) as w:
                return w.getnframes() / float(w.getframerate())
    except (OSError, wave.Error, struct.error, EOFError):
        return None
    return None


def _when(name: str, mtime: float | None) -> dt.datetime:
    m = _TS_RE.search(name)
    if m:
        try:
            return dt.datetime.strptime(m.group(1), "%Y%m%d-%H%M%S")
        except ValueError:
            pass
    return dt.datetime.fromtimestamp(mtime or 0)


def _audio_dirs(intake: Path, archive: Path | None) -> list[Path]:
    return [d for d in (intake, archive) if d is not None and Path(d).is_dir()]


def find_audio(name: str, intake: Path, archive: Path | None) -> Path | None:
    if not _SAFE.match(name) or Path(name).suffix.lower() not in AUDIO_EXT:
        return None
    for d in _audio_dirs(intake, archive):
        p = Path(d) / name
        if p.is_file():
            return p
    return None


class _FileCache:
    """Per-path cache keyed by (mtime_ns, size); value recomputed only when the file changes."""

    def __init__(self, fn):
        self.fn = fn
        self.d: dict[str, tuple[tuple[int, int], object]] = {}
        self.dirty = False

    def get(self, path: Path, st: os.stat_result | None):
        if st is None:
            return self.fn(path)
        key = (st.st_mtime_ns, st.st_size)
        hit = self.d.get(str(path))
        if hit is not None and hit[0] == key:
            return hit[1]
        v = self.fn(path)
        self.d[str(path)] = (key, v)
        self.dirty = True
        return v

    def prune(self, seen: set[str]) -> None:
        for k in [k for k in self.d if k not in seen]:
            del self.d[k]
            self.dirty = True


def _read_json(p: Path):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def _scandir(d: Path):
    """Yield (DirEntry, stat) for regular non-hidden files; one stat per entry (cheap on NFS)."""
    try:
        it = os.scandir(d)
    except OSError:
        return
    with it:
        for e in it:
            if e.name.startswith("."):
                continue
            try:
                if not e.is_file():
                    continue
                st = e.stat()
            except OSError:
                continue
            yield e, st


class RecordIndex:
    """Incremental scanner: JSON parses and audio durations are cached per file (mtime+size), so a
    rescan after the first one only stats directory entries and re-reads changed files."""

    CACHE_VERSION = 1

    def __init__(self, intake: Path, archive: Path | None, cache_file: Path | None = None):
        self.intake = Path(intake)
        self.archive = Path(archive) if archive is not None else None
        self._json = _FileCache(_read_json)
        self._dur = _FileCache(duration)
        self.cache_file = Path(cache_file) if cache_file else None
        self._load_cache()

    def _load_cache(self) -> None:
        """Warm the per-file caches from disk so a restart does not re-read 20k files on NFS."""
        import pickle
        if not self.cache_file:
            return
        try:
            with self.cache_file.open("rb") as fh:
                data = pickle.load(fh)
            if data.get("v") == self.CACHE_VERSION:
                self._json.d, self._dur.d = data["json"], data["dur"]
        except Exception:
            pass

    def save_cache(self) -> None:
        import pickle
        if not self.cache_file or not (self._json.dirty or self._dur.dirty):
            return
        tmp = self.cache_file.with_name(self.cache_file.name + ".tmp")
        try:
            with tmp.open("wb") as fh:
                pickle.dump({"v": self.CACHE_VERSION, "json": self._json.d, "dur": self._dur.d}, fh,
                            protocol=pickle.HIGHEST_PROTOCOL)
            os.replace(tmp, self.cache_file)
            self._json.dirty = self._dur.dirty = False
        except OSError as ex:
            print(f"[omi-review] cannot write index cache {self.cache_file}: {ex!r}", file=sys.stderr, flush=True)

    def scan(self) -> tuple[list[dict], dict[str, dict]]:
        intake, archive = self.intake, self.archive
        state = _read_json(intake / STATE_NAME) or {}
        names: dict[str, dict] = {}
        seen: set[str] = set()
        results: dict[str, dict] = {}
        chunks: dict[str, dict] = {}
        sessions: dict[str, dict] = {}
        for d in _audio_dirs(intake, archive):
            is_archive = archive is not None and Path(d) == archive
            for e, st in _scandir(Path(d)):
                n = e.name
                suf = Path(n).suffix.lower()
                if suf in AUDIO_EXT and not n.endswith(".part"):
                    names.setdefault(n, {}).setdefault("audio", (Path(e.path), st))
                elif is_archive and n.endswith((".chunk.json", ".result.json", ".session.json")):
                    seen.add(e.path)
                    v = self._json.get(Path(e.path), st)
                    if not isinstance(v, dict):
                        continue
                    if n.endswith(".chunk.json"):
                        chunks[n[: -len(".chunk.json")]] = v
                    elif n.endswith(".session.json"):
                        sessions[n[: -len(".session.json")]] = v
                    else:
                        stem = n[: -len(".result.json")]
                        results[stem] = v
                        an = Path(v.get("audio") or "").name or stem
                        if Path(an).stem == stem and Path(an).suffix:
                            names.setdefault(an, {})
        for n in state:
            names.setdefault(n, {})
        out = []
        for n, info in names.items():
            s = state.get(n, {})
            r = results.get(Path(n).stem) or chunks.get(Path(n).stem, {})
            audio, mtime, dur = None, None, None
            if "audio" in info:
                audio, ast = info["audio"]
                mtime = ast.st_mtime
                seen.add(str(audio))
                dur = self._dur.get(audio, ast)
            status = s.get("status") or r.get("status") or "stored"
            if status == "dry-run":
                status = "published (dry-run)"
            out.append({
                "name": n,
                "when": _when(n, mtime),
                "device": device_of(n),
                "status": status,
                "error": s.get("error"),
                "attempts": s.get("attempts", 0),
                "deferrals": s.get("deferrals", 0),
                "audio": audio,
                "duration": dur,
                "transcript": r.get("transcript"),
                "title": r.get("title"),
                "summary": r.get("summary"),
                "wiki_url": r.get("wiki_url") or s.get("wiki"),
                "todoist": r.get("todoist") or [],
                "session": s.get("session") or r.get("session"),
            })
        out.sort(key=lambda x: (x["when"], x["name"]), reverse=True)
        self._json.prune(seen)
        self._dur.prune(seen)
        return out, sessions


def load_records(intake: Path, archive: Path | None) -> list[dict]:
    return RecordIndex(intake, archive).scan()[0]


class BackgroundIndex:
    """Holds the latest snapshot; a daemon thread rescans every `interval` seconds (or on demand).
    Requests never run a scan themselves: they read the last snapshot (waiting briefly only before
    the very first scan completes)."""

    def __init__(self, intake: Path, archive: Path | None, interval: float | None = None,
                 cache_file: Path | None = None):
        import threading
        self.idx = RecordIndex(intake, archive, cache_file)
        self.interval = float(interval if interval is not None else os.environ.get("OMI_REVIEW_REFRESH_S", "30"))
        self.snapshot: tuple[list[dict], dict[str, dict]] | None = None
        self.scanned_at: float | None = None
        self.scan_seconds: float | None = None
        self._ready = threading.Event()
        self._kick = threading.Event()
        self._started = False
        self._lock = threading.Lock()

    def start(self):
        import threading
        with self._lock:
            if self._started:
                return self
            self._started = True
        threading.Thread(target=self._loop, name="review-index", daemon=True).start()
        return self

    def refresh(self) -> None:
        import time
        t = time.monotonic()
        snap = self.idx.scan()
        self.snapshot, self.scanned_at, self.scan_seconds = snap, time.time(), time.monotonic() - t
        self._ready.set()
        self.idx.save_cache()

    def _loop(self):
        while True:
            try:
                self.refresh()
            except Exception as ex:  # keep serving the previous snapshot
                print(f"[omi-review] index scan failed: {ex!r}", file=sys.stderr, flush=True)
            self._kick.wait(self.interval)
            self._kick.clear()

    def get(self, wait: float = 1.0):
        self.start()
        self._ready.wait(wait)
        return self.snapshot


def load_sessions(archive: Path | None) -> dict[str, dict]:
    out: dict[str, dict] = {}
    if archive is None or not Path(archive).is_dir():
        return out
    for f in Path(archive).glob("*.session.json"):
        try:
            out[f.name[: -len(".session.json")]] = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
    return out


def _filter(recs: list[dict], q: str, day: str) -> list[dict]:
    if day:
        recs = [r for r in recs if r["when"].strftime("%Y-%m-%d") == day]
    if q:
        ql = q.lower()
        recs = [r for r in recs if any(ql in (r.get(k) or "").lower()
                                       for k in ("transcript", "title", "summary", "name", "device"))]
    return recs


CSS = """
body{font-family:system-ui,sans-serif;margin:0 auto;max-width:960px;padding:1rem;background:#111;color:#ddd}
a{color:#7ab7ff} h1{font-size:1.4rem} h2{font-size:1.1rem;border-bottom:1px solid #333;padding-top:1rem}
form{display:flex;gap:.5rem;flex-wrap:wrap} input{background:#222;color:#ddd;border:1px solid #444;padding:.4rem}
.rec{border:1px solid #2a2a2a;border-radius:6px;padding:.6rem .8rem;margin:.6rem 0;background:#181818}
.meta{font-size:.85rem;color:#999;display:flex;gap:.8rem;flex-wrap:wrap;align-items:center}
.st{padding:0 .4rem;border-radius:4px;font-weight:600;color:#000}
.st-published{background:#5c5}.st-deferred{background:#fc5}.st-failed{background:#f66}.st-stored{background:#9bf}
.tx{white-space:pre-wrap;margin:.4rem 0}.muted{color:#777;font-style:italic}.err{color:#f99;font-size:.8rem}
.sess{border-color:#355}.chunk{margin:.3rem 0 .3rem 1rem;padding:.3rem .6rem}
.st-transcribed{background:#ccc}.st-held{background:#c9f}
.settings{display:block;border:1px solid #444;padding:.5rem;margin-bottom:.8rem}
.settings div{margin:.2rem 0}button{background:#333;color:#ddd;border:1px solid #555;cursor:pointer}
audio{height:32px;vertical-align:middle} .days a{margin-right:.5rem}
"""


def _fmt_dur(s: float | None) -> str:
    if s is None:
        return "?"
    s = int(round(s))
    return f"{s // 60}:{s % 60:02d}"


def _chunk_html(r: dict, compact: bool = False) -> list[str]:
    e = html.escape
    p = []
    st = r["status"].split(" ")[0]
    p.append('<div class="rec chunk"><div class="meta">' if compact else '<div class="rec"><div class="meta">')
    p.append(f'<b>{e(r["when"].strftime("%H:%M:%S"))}</b>')
    if not compact or st != "published":
        label = "waiting for session to close" if st == "transcribed" else r["status"]
        p.append(f'<span class="st st-{e(st)}">{e(label)}</span>')
    p.append(f'<span>{e(_fmt_dur(r["duration"]))}</span>')
    if not compact:
        p.append(f'<span>device {e(r["device"])}</span>')
    if r["audio"] is not None:
        mime = MIME.get(r["audio"].suffix.lower(), "audio/ogg")
        p.append(f'<audio controls preload="none"><source src="/review/audio/{quote(r["name"])}" type="{mime}"></audio>')
    else:
        p.append('<span class="muted">audio deleted (7-day retention)</span>')
    if r["wiki_url"] and not compact:
        p.append(f'<a href="{e(r["wiki_url"])}" target="_blank" rel="noopener">wiki page</a>')
    p.append("</div>")
    if r["title"] and not compact:
        p.append(f"<div><b>{e(r['title'])}</b></div>")
    if r["transcript"]:
        p.append(f'<div class="tx">{e(r["transcript"])}</div>')
    else:
        p.append('<div class="muted">no transcript yet</div>')
    if r["todoist"] and not compact:
        p.append(_todo_html(r["todoist"]))
    if r["error"] and r["status"] in ("deferred", "failed"):
        p.append(f'<div class="err">{e(r["error"][:300])} (attempts {r["attempts"]}, deferrals {r["deferrals"]})</div>')
    p.append(f'<div class="meta">{e(r["name"])}</div></div>')
    return p


def _todo_html(tasks: list[dict]) -> str:
    e = html.escape
    return "<div>Todoist: " + "; ".join(
        f'<a href="https://app.todoist.com/app/task/{quote(str(t.get("id", "")))}" target="_blank" rel="noopener">'
        f'{e(t.get("content", ""))}</a>' for t in tasks) + "</div>"


def _settings_html() -> list[str]:
    from . import settings
    try:
        st, tok = settings.all_settings(), settings.csrf_token()
    except Exception:
        return []
    e = html.escape
    out = ['<form class="settings" method="post" action="/review/settings">',
           f'<input type="hidden" name="csrf" value="{e(tok)}">']
    for key, label in (("llm_enabled", "LLM summarization (title/summary/Todoist items)"),
                       ("publish_enabled", "Publish to wiki + Todoist")):
        on = st[key]
        out.append(f'<div><span class="st st-{"published" if on else "failed"}">{"ON" if on else "OFF"}</span> '
                   f'{e(label)} <button name="{key}" value="{"false" if on else "true"}">'
                   f'turn {"off" if on else "on"}</button></div>')
    if st.get("updated_at"):
        out.append(f'<div class="meta">last changed {e(st["updated_at"])} by {e(st.get("updated_by") or "?")}</div>')
    out.append('<div class="meta">When either is off, recordings are still stored and transcribed here; '
               'sessions closed meanwhile are held (never published later).</div></form>')
    return out


DEFAULT_LIMIT = 300


def render_page(recs: list[dict], q: str = "", day: str = "", user: str | None = None,
                sessions: dict[str, dict] | None = None, limit: int = DEFAULT_LIMIT,
                offset: int = 0, note: str = "") -> str:
    sessions = sessions or {}
    e = html.escape
    days: dict[str, int] = {}
    for r in recs:
        k = r["when"].strftime("%Y-%m-%d")
        days[k] = days.get(k, 0) + 1
    matched = _filter(recs, q, day)
    groups: dict[str, list[dict]] = {}
    for x in matched:
        if x.get("session"):
            groups.setdefault(x["session"], []).append(x)
    offset = max(0, offset)
    shown = matched[offset: offset + limit] if limit > 0 else matched[offset:]
    p = ['<!doctype html><html><head><meta charset="utf-8">',
         '<meta name="viewport" content="width=device-width,initial-scale=1">',
         f"<title>Omi review</title><style>{CSS}</style></head><body>",
         '<h1><a href="/review">Omi transcripts</a></h1>', *_settings_html(),
         '<form method="get" action="/review">',
         f'<input type="search" name="q" value="{e(q)}" placeholder="search transcripts" size="30">',
         f'<input type="date" name="day" value="{e(day)}"><input type="submit" value="Filter">',
         '<a href="/review">clear</a></form>',
         '<p class="days">Days: ' + " ".join(
             f'<a href="/review?{urlencode({"day": k})}">{k}</a> ({n})' for k, n in sorted(days.items(), reverse=True)[:30])
         + "</p>",
         f'<p class="meta">{len(matched)} of {len(recs)} recordings'
         + (f" (showing {offset + 1}-{offset + len(shown)})" if len(shown) < len(matched) else "") + "."
         + (f" {e(note)}" if note else "") + f' Read-only. Raw audio is kept 7 days.'
         + (f" Signed in as {e(user)}." if user else "") + "</p>"]
    cur = None
    done: set[str] = set()
    for r in shown:
        d = r["when"].strftime("%Y-%m-%d (%a)")
        if d != cur:
            p.append(f"<h2>{e(d)}</h2>")
            cur = d
        sid = r.get("session")
        if not sid:
            p += _chunk_html(r)
            continue
        if sid in done:
            continue
        done.add(sid)
        members = sorted(groups.get(sid, [r]), key=lambda x: x["when"])
        sm = sessions.get(sid, {})
        total = sum(x["duration"] or 0 for x in members)
        p.append('<div class="rec sess"><div class="meta">')
        p.append(f'<b>{e(members[0]["when"].strftime("%H:%M"))}-{e(members[-1]["when"].strftime("%H:%M"))}</b>')
        held = sm.get("status") == "held" or r["status"] == "held"
        p.append('<span class="st st-held">session held (not published)</span>' if held
                 else '<span class="st st-published">session</span>')
        p.append(f'<span>{len(members)} chunks, {e(_fmt_dur(total))}</span><span>device {e(r["device"])}</span>')
        if sm.get("wiki_url") or r["wiki_url"]:
            p.append(f'<a href="{e(sm.get("wiki_url") or r["wiki_url"])}" target="_blank" rel="noopener">wiki page</a>')
        p.append("</div>")
        if sm.get("title") or r["title"]:
            p.append(f"<div><b>{e(sm.get('title') or r['title'])}</b></div>")
        if sm.get("summary"):
            p.append(f'<div class="tx">{e(sm["summary"])}</div>')
        elif sm.get("note"):
            p.append(f'<div class="muted">{e(sm["note"])} (not published)</div>')
        if sm.get("todoist") or r["todoist"]:
            p.append(_todo_html(sm.get("todoist") or r["todoist"]))
        p.append(f'<details><summary>{len(members)} chunks: transcript and audio</summary>')
        for m in members:
            p += _chunk_html(m, compact=True)
        p.append(f'</details><div class="meta">{e(sid)}</div></div>')
    if not shown:
        p.append('<p class="muted">No recordings match.</p>')
    if limit > 0 and offset + limit < len(matched):
        nq = {k: v for k, v in (("q", q), ("day", day)) if v}
        nq.update(offset=str(offset + limit), limit=str(limit))
        p.append(f'<p><a href="/review?{e(urlencode(nq))}">older recordings &raquo;</a></p>')
    p.append("</body></html>")
    return "\n".join(p)


def default_cache_file(intake: Path) -> Path | None:
    v = os.environ.get("OMI_REVIEW_CACHE")
    if v is not None:
        return Path(v) if v else None
    return Path(intake).parent / ".omi-review-index.pkl"


def make_review_handler(intake: Path, archive: Path | None, require_sso: bool | None = None,
                        on_settings=None, cache_file: Path | None = None):
    from http.server import BaseHTTPRequestHandler
    from urllib.parse import parse_qs, unquote, urlparse
    index = BackgroundIndex(intake, archive, cache_file=cache_file).start()
    if require_sso is None:
        require_sso = os.environ.get("OMI_REVIEW_REQUIRE_SSO", "1") != "0"

    class R(BaseHTTPRequestHandler):
        server_version = "omi-review/1"

        def log_message(self, fmt, *a):
            pass

        def _send(self, code, body: bytes, ctype: str, extra: dict | None = None):
            self.send_response(code)
            self.send_header("content-type", ctype)
            self.send_header("content-length", str(len(body)))
            self.send_header("cache-control", "no-store")
            self.send_header("x-content-type-options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            u = urlparse(self.path)
            if u.path == "/healthz":
                return self._send(200, b"ok", "text/plain")
            user = self.headers.get("x-authentik-username")
            if require_sso and not user:
                return self._send(403, b"forbidden: open /review through the SSO proxy", "text/plain")
            if u.path in ("/", "/review/"):
                return self._send(302, b"", "text/plain", {"location": "/review"})
            if u.path == "/review":
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                day = q.get("day", "")
                if day and not re.match(r"^\d{4}-\d{2}-\d{2}$", day):
                    day = ""
                snap = index.get(wait=float(os.environ.get("OMI_REVIEW_FIRST_WAIT_S", "1")))
                if snap is None:  # warm-up: answer immediately, never block on the first scan
                    return self._send(200, b"<!doctype html><meta http-equiv=refresh content=5>"
                                      b"<title>Indexing...</title><p>Indexing recordings (first scan after "
                                      b"start), this page refreshes in 5s...</p>",
                                      "text/html; charset=utf-8", {"retry-after": "5"})
                recs, sess = snap

                def _int(k, dflt):
                    try:
                        return max(0, min(int(q.get(k, dflt)), 100000))
                    except ValueError:
                        return dflt
                age = int(dt.datetime.now().timestamp() - (index.scanned_at or 0))
                body = render_page(recs, q.get("q", "")[:200], day, user, sess,
                                   limit=_int("limit", DEFAULT_LIMIT), offset=_int("offset", 0),
                                   note=f"Index refreshed {age}s ago.").encode()
                return self._send(200, body, "text/html; charset=utf-8")
            if u.path.startswith("/review/audio/"):
                f = find_audio(unquote(u.path[len("/review/audio/"):]), intake, archive)
                if f is None:
                    return self._send(404, b"audio not found (deleted after 7 days?)", "text/plain")
                return self._send_file(f)
            self._send(404, b"not found", "text/plain")

        def do_POST(self):
            from . import settings
            u = urlparse(self.path)
            user = self.headers.get("x-authentik-username")
            if require_sso and not user:
                return self._send(403, b"forbidden", "text/plain")
            if u.path != "/review/settings":
                return self._send(404, b"not found", "text/plain")
            # CSRF: same-origin (Origin/Referer host must be ours) + per-install form token
            hosts = {h.split(",")[0].strip() for h in (self.headers.get("x-forwarded-host"),
                                                      self.headers.get("host"),
                                                      os.environ.get("OMI_PUBLIC_HOST")) if h}
            origin = self.headers.get("origin") or self.headers.get("referer") or ""
            if self.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none") \
                    or not origin or urlparse(origin).netloc not in hosts:
                return self._send(403, b"cross-origin request refused", "text/plain")
            n = int(self.headers.get("content-length") or 0)
            if n > 4096:
                return self._send(413, b"too large", "text/plain")
            form = {k: v[0] for k, v in parse_qs(self.rfile.read(n).decode()).items()}
            import hmac
            if not hmac.compare_digest(form.get("csrf", ""), settings.csrf_token()):
                return self._send(403, b"bad csrf token", "text/plain")
            vals = {k: form[k] == "true" for k in settings.KEYS if form.get(k) in ("true", "false")}
            if not vals:
                return self._send(400, b"nothing to change", "text/plain")
            st = settings.set_values(vals, user)
            print(f"[omi-review] settings changed by {user}: {vals}", file=sys.stderr, flush=True)
            try:
                if on_settings is not None:
                    on_settings(st)
                else:
                    from .cli import on_settings_changed
                    on_settings_changed(st)
            except Exception:
                pass
            return self._send(303, b"", "text/plain", {"location": "/review"})

        def _send_file(self, f: Path):
            data = f.read_bytes()
            ctype = MIME.get(f.suffix.lower(), "application/octet-stream")
            rng = self.headers.get("range", "")
            m = re.match(r"bytes=(\d*)-(\d*)$", rng.strip())
            if m and (m.group(1) or m.group(2)):
                n = len(data)
                if m.group(1):
                    a = int(m.group(1))
                    b = int(m.group(2)) if m.group(2) else n - 1
                else:
                    a, b = max(0, n - int(m.group(2))), n - 1
                b = min(b, n - 1)
                if a > b:
                    return self._send(416, b"", "text/plain", {"content-range": f"bytes */{n}"})
                return self._send(206, data[a:b + 1], ctype,
                                  {"content-range": f"bytes {a}-{b}/{n}", "accept-ranges": "bytes"})
            self._send(200, data, ctype, {"accept-ranges": "bytes"})

    return R


def _review_child(intake, archive, host, port, q, ready):
    """Entry point of the review subprocess: own interpreter, own GIL, so the transcription
    loop in the parent (CPU-heavy) cannot starve the HTTP server or the index scan."""
    from http.server import ThreadingHTTPServer
    srv = ThreadingHTTPServer((host, port), make_review_handler(
        Path(intake), archive and Path(archive), on_settings=q.put,
        cache_file=default_cache_file(Path(intake))))
    srv.daemon_threads = True
    ready.put(srv.server_address[1])
    print(f"[omi-review] listening on {host}:{srv.server_address[1]} (read-only, pid {os.getpid()})",
          file=sys.stderr, flush=True)
    srv.serve_forever()


class _ReviewProcess:
    def __init__(self, proc, port):
        self.proc, self.server_address = proc, ("", port)

    def shutdown(self):
        self.proc.terminate()
        self.proc.join(5)


def serve_review_background(intake: Path, archive: Path | None, host: str, port: int):
    """Run the review server in a separate process; relay settings toggles back to this one."""
    import multiprocessing as mp
    import threading
    ctx = mp.get_context("spawn")
    q, ready = ctx.Queue(), ctx.Queue()
    proc = ctx.Process(target=_review_child, name="omi-review",
                       args=(str(intake), archive and str(archive), host, port, q, ready), daemon=True)
    proc.start()

    def relay():
        while True:
            st = q.get()
            try:
                from .cli import on_settings_changed
                on_settings_changed(st)
            except Exception as ex:
                print(f"[omi-review] settings relay failed: {ex!r}", file=sys.stderr, flush=True)
    threading.Thread(target=relay, name="review-settings-relay", daemon=True).start()
    return _ReviewProcess(proc, ready.get(timeout=30))
