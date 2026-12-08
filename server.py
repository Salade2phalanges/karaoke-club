#!/usr/bin/env python3
"""
Karaoke Club web server.

    python server.py            # then open http://localhost:8000
    python server.py --port 9000

The server listens on the whole local network: the TV, the PC or a phone
can open the address printed at startup.

It serves:
  - the web page (static/index.html): library + player;
  - the files of prepared songs (songs/<slug>/...);
  - a small API: song list, lyrics offset, preparing new songs
    (karaoke_prep.py run in the background, one at a time);
  - party mode: the singers' queue, the guest page (/invite)
    and a QR code to join it.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from pathlib import Path

# Windows consoles (cp1252): force UTF-8 so that ✓, ✅, ♪… don't crash the script.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent
SONGS_DIR = ROOT / "songs"
STATIC_DIR = ROOT / "static"
PREP_SCRIPT = ROOT / "karaoke_prep.py"
QUEUE_FILE = ROOT / "queue.json"
MAX_PER_SINGER = 3          # max songs waiting per guest

SONGS_DIR.mkdir(exist_ok=True)
app = FastAPI(title="Karaoke Club")


# ------------------------------------------------------------------ songs

def song_dir(slug: str) -> Path:
    d = (SONGS_DIR / slug).resolve()
    if d.parent != SONGS_DIR.resolve() or not d.is_dir():
        raise HTTPException(404, "song not found")
    return d


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def song_summary(d: Path) -> dict | None:
    info = read_json(d / "info.json", None)
    if info is None:
        return None
    files = {p.name for p in d.iterdir()}
    source = next((f for f in sorted(files) if f.startswith("source.")
                   and not f.endswith((".part", ".ytdl"))), None)
    return {
        "slug": d.name,
        "artist": info.get("artist", ""),
        "title": info.get("title", d.name),
        "duration": info.get("duration"),
        "offset": info.get("offset", 0.0),
        "synced": bool(info.get("lyrics", {}).get("synced")),
        "word_sync": bool(info.get("lyrics", {}).get("word_sync")),
        "alignment": (info.get("alignment") or {}).get("status"),
        "instrumental": "instrumental.wav" if "instrumental.wav" in files else None,
        "vocals": "vocals.wav" if "vocals.wav" in files else None,
        "source": source,
        "playable": bool(source or "instrumental.wav" in files),
        "cover": "cover.jpg" in files,
        "album": (info.get("meta") or {}).get("album"),
        "year": (info.get("meta") or {}).get("year"),
        "added": (d / "info.json").stat().st_mtime,
    }


@app.get("/api/songs")
def list_songs():
    songs = [s for d in SONGS_DIR.iterdir() if d.is_dir() and (s := song_summary(d))]
    songs.sort(key=lambda s: (s["artist"].lower(), s["title"].lower()))
    return songs


@app.get("/api/songs/{slug}")
def get_song(slug: str):
    d = song_dir(slug)
    summary = song_summary(d)
    if not summary:
        raise HTTPException(404, "incomplete song")
    lyrics = read_json(d / "lyrics.json", {"synced": False, "lines": []})
    plain = (d / "lyrics.txt").read_text(encoding="utf-8") if (d / "lyrics.txt").exists() else ""
    return {**summary, "lines": lyrics.get("lines", []), "plain": plain}


class OffsetIn(BaseModel):
    offset: float = Field(ge=-30, le=30)


@app.post("/api/songs/{slug}/offset")
def set_offset(slug: str, body: OffsetIn):
    """Lyrics offset in seconds (positive = lyrics later)."""
    d = song_dir(slug)
    value = round(body.offset, 2)
    for name in ("info.json", "lyrics.json"):
        p = d / name
        data = read_json(p, None)
        if data is not None:
            data["offset"] = value
            p.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"offset": value}


@app.get("/media/{slug}/{name}")
def media(slug: str, name: str):
    d = song_dir(slug)
    allowed = name in ("instrumental.wav", "vocals.wav", "cover.jpg", "cover-thumb.jpg") \
        or name.startswith("source.")
    p = d / name
    if not allowed or not p.is_file():
        raise HTTPException(404)
    return FileResponse(p)


# --------------------------------------------------- preparation (jobs)

class Job:
    def __init__(self, query: str, url: str | None, cmd: list[str] | None = None):
        self.cmd = cmd
        self.id = uuid.uuid4().hex[:8]
        self.query = query
        self.url = url
        self.status = "waiting"        # waiting / running / done / error / cancelled
        self.log: deque[str] = deque(maxlen=200)
        self.created = time.time()
        self.slug: str | None = None
        self.proc: subprocess.Popen | None = None
        self.cancelled = False
        # Current step, for the progress bar: pct reached, end of the step (in %).
        self.stage = {"label": "Waiting", "start": 0, "end": 0, "pct": 0}
        if cmd:                                    # alignment-only job
            self.stage = {"label": "Syncing the lyrics", "start": 3, "end": 97, "pct": 3}

    def on_line(self, line: str) -> None:
        """Turn the script output into a step + percentage; keep the rest for "Details"."""
        if line.startswith("@@stage "):
            _, a, b, label = line.split(" ", 3)
            self.stage = {"label": label, "start": int(a), "end": int(b), "pct": int(a)}
            return
        m = re.match(r"@@pct (\d+)", line) or re.match(r"\s*(\d+)%\|", line)   # yt-dlp / Demucs
        if m:
            st = self.stage
            st["pct"] = max(st["pct"], round(st["start"] + (st["end"] - st["start"]) * int(m.group(1)) / 100))
            return
        self.log.append(line)

    def public(self) -> dict:
        stage = dict(self.stage)
        if self.status == "done":
            stage.update(label="Ready", pct=100, end=100)
        elif self.status == "error":
            stage.update(label="Failed")
        return {"id": self.id, "query": self.query, "status": self.status, "stage": stage,
                "error": self.error_text() if self.status == "error" else None,
                "log": list(self.log)[-8:], "slug": self.slug, "created": self.created}

    def error_text(self) -> str:
        """A readable sentence from the script's last error."""
        last = " ".join(list(self.log)[-4:]).lower()
        if "no video found" in last:
            return "No video found for this song."
        if "download failed" in last or "unable to download" in last:
            return "The download failed. Update yt-dlp or pick a specific video."
        if "file not found" in last:
            return "Audio file not found."
        return "Preparation failed."


jobs: dict[str, Job] = {}
job_queue: deque[Job] = deque()
queue_cv = threading.Condition()


# Preparation yields to other programs: the PC stays responsive, and when it
# has nothing else to do, preparation runs at full speed.
if os.name == "nt":
    LOW_PRIORITY = {"creationflags": subprocess.BELOW_NORMAL_PRIORITY_CLASS}
else:
    LOW_PRIORITY = {"start_new_session": True, "preexec_fn": lambda: os.nice(10)}


def kill_tree(proc: subprocess.Popen) -> None:
    """Stop the script AND what it started (Demucs runs in a subprocess)."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        import signal
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            proc.kill()


def run_job(job: Job) -> None:
    if job.cancelled:
        return
    job.status = "running"
    cmd = job.cmd or [sys.executable, "-u", str(PREP_SCRIPT), job.query]
    if job.url and not job.cmd:
        cmd += ["--url", job.url]
    try:
        # On Windows, a subprocess outputs cp1252 by default:
        # the ✓ and emoji in messages would crash the preparation.
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
        proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace", bufsize=1, env=env,
                                **LOW_PRIORITY)
        job.proc = proc
        if job.cancelled:                   # cancelled while starting
            kill_tree(proc)
        assert proc.stdout
        buf = ""
        # Demucs draws its progress bar with \r: split on it too.
        while ch := proc.stdout.read(1):
            if ch in "\r\n":
                line = buf.strip()
                buf = ""
                if not line:
                    continue
                if line.startswith("✅ Ready:") and not job.cmd:
                    job.slug = Path(line.split(":", 1)[1].strip()).name
                job.on_line(line)
            else:
                buf += ch
        proc.wait()
        job.status = "cancelled" if job.cancelled else ("done" if proc.returncode == 0 else "error")
    except Exception as e:                          # pragma: no cover
        job.log.append(f"error: {e}")
        job.status = "error"
    on_job_done(job)


def worker() -> None:
    while True:
        with queue_cv:
            while not job_queue:
                queue_cv.wait()
            job = job_queue.popleft()
        run_job(job)


threading.Thread(target=worker, daemon=True).start()


class PrepareIn(BaseModel):
    query: str = Field(min_length=2, max_length=200)
    url: str | None = Field(default=None, max_length=500)


@app.post("/api/prepare")
def prepare(body: PrepareIn):
    job = Job(body.query.strip(), (body.url or "").strip() or None)
    jobs[job.id] = job
    with queue_cv:
        job_queue.append(job)
        queue_cv.notify()
    return job.public()


class BatchIn(BaseModel):
    queries: list[str] = Field(max_length=500)


def _library_keys() -> set[str]:
    import karaoke_meta as meta
    keys = set()
    for d in SONGS_DIR.iterdir():
        sm = song_summary(d) if d.is_dir() else None
        if sm and sm["playable"]:
            keys.add(meta._norm(f"{sm['artist']} {sm['title']}"))
            keys.add(meta._norm(sm["title"]))
    return keys


@app.post("/api/prepare/batch")
def prepare_batch(body: BatchIn):
    """A list of songs (one per line): skip those already ready or already planned."""
    import karaoke_meta as meta
    library = _library_keys()
    pending = {meta._norm(j.query) for j in jobs.values() if j.status in ("waiting", "running")}
    added, skipped = [], []
    for raw in body.queries:
        q = " ".join(raw.replace("\t", " ").split()).strip(" -–•*")
        if len(q) < 2 or q.startswith("#"):
            continue
        q = q[:200]
        parts = [x.strip() for x in q.split(" - ", 1)]
        key = meta._norm(" ".join(parts))
        if key in library:
            skipped.append({"query": q, "reason": "already in the library"})
            continue
        if key in pending:
            skipped.append({"query": q, "reason": "already planned"})
            continue
        pending.add(key)
        job = Job(q, None)
        jobs[job.id] = job
        with queue_cv:
            job_queue.append(job)
            queue_cv.notify()
        added.append(q)
    return {"added": len(added), "skipped": skipped}


@app.post("/api/jobs/cancel-waiting")
def cancel_waiting():
    """Empty the waiting list (the running song carries on)."""
    with queue_cv:
        waiting = list(job_queue)
        job_queue.clear()
    for job in waiting:
        job.cancelled = True
        jobs.pop(job.id, None)
    ids = {j.id for j in waiting}
    with queue_lock:
        queue[:] = [e for e in queue if not (e.get("job") in ids and e["status"] == "preparing")]
        save_queue()
    return {"cancelled": len(waiting)}


@app.post("/api/songs/{slug}/align")
def align(slug: str):
    """(Re)align the lyrics word by word in the background (karaoke_align.py)."""
    d = song_dir(slug)
    try:
        import karaoke_align
        ok = karaoke_align.available()
    except ImportError:
        ok = False
    if not ok:
        raise HTTPException(501, "alignment not installed: pip install -r requirements-align.txt")
    summary = song_summary(d) or {}
    cmd = [sys.executable, "-u", str(ROOT / "karaoke_align.py"), slug, "--force"]
    job = Job(f"Alignment: {summary.get('artist', '')} - {summary.get('title', slug)}", None, cmd)
    job.slug = slug
    jobs[job.id] = job
    with queue_cv:
        job_queue.append(job)
        queue_cv.notify()
    return job.public()


# ------------------------------------------------------------ suggestions

_suggest_cache: dict[str, tuple[float, list]] = {}
# "(Remastered 2005)", "- Radio Edit"…: keep the title as people sing it.
_NOISE = re.compile(r"\s*[\(\[][^)\]]*(remaster|version|edit|mix|mono|stereo|live|deluxe|from|feat|ft\.)[^)\]]*[\)\]]"
                    r"|\s+-\s+.*(remaster|version|edit|mix|mono|stereo|live).*$", re.I)


def _clean_title(t: str) -> str:
    return _NOISE.sub("", t or "").strip() or t


@app.get("/api/suggest")
def suggest(q: str = ""):
    """Autocomplete "Artist - Title" via Deezer (no key), then iTunes."""
    import karaoke_meta as meta
    q = " ".join(q.split())[:100]
    if len(q) < 2:
        return []
    hit = _suggest_cache.get(q.lower())
    if hit and time.time() - hit[0] < 3600:
        items = hit[1]
    else:
        items = []
        try:
            r = meta.requests.get("https://api.deezer.com/search/track", params={"q": q, "limit": 12},
                                  headers=meta.UA, timeout=6)
            for t in r.json().get("data", []):
                items.append({"artist": t["artist"]["name"], "title": _clean_title(t["title"]),
                              "album": t["album"]["title"], "duration": t.get("duration"),
                              "cover": t["album"].get("cover_medium") or t["album"].get("cover_small")})
        except Exception:
            pass
        if not items:
            try:
                r = meta.requests.get("https://itunes.apple.com/search",
                                      params={"term": q, "entity": "song", "limit": 12},
                                      headers=meta.UA, timeout=6)
                for t in r.json().get("results", []):
                    items.append({"artist": t["artistName"], "title": _clean_title(t["trackName"]),
                                  "album": t.get("collectionName", ""),
                                  "duration": round((t.get("trackTimeMillis") or 0) / 1000),
                                  "cover": (t.get("artworkUrl100") or "")})
            except Exception:
                pass
        # The same song often comes up several times (album, best of, single): dedupe.
        seen, uniq = set(), []
        for it in items:
            key = (meta._norm(it["artist"]), meta._norm(it["title"]))
            blob = f"{it['title']} {it['artist']} {it['album']}".lower()
            if any(w in blob and w not in q.lower() for w in meta.BAD):
                continue                    # karaoke, covers, tributes…
            if key not in seen:
                seen.add(key)
                uniq.append(it)
        items = uniq[:8]
        _suggest_cache[q.lower()] = (time.time(), items)
        if len(_suggest_cache) > 500:
            _suggest_cache.clear()
    library = {}
    for d in SONGS_DIR.iterdir():
        sm = song_summary(d) if d.is_dir() else None
        if sm and sm["playable"]:
            library[(meta._norm(sm["artist"]), meta._norm(sm["title"]))] = sm["slug"]
    return [{**it, "query": f"{it['artist']} - {it['title']}",
             "slug": library.get((meta._norm(it["artist"]), meta._norm(it["title"])))} for it in items]


@app.delete("/api/jobs/{job_id}")
def cancel_job(job_id: str):
    """Remove a song from the list: cancel it if waiting, stop it if running."""
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "not found")
    job.cancelled = True
    with queue_cv:
        if job in job_queue:
            job_queue.remove(job)
    if job.proc:
        kill_tree(job.proc)
    if job.status in ("waiting", "running"):
        job.status = "cancelled"
    jobs.pop(job_id, None)
    # Guest requests tied to this song are removed from the queue.
    with queue_lock:
        queue[:] = [e for e in queue if not (e.get("job") == job_id and e["status"] == "preparing")]
        save_queue()
    return {"ok": True}


@app.get("/api/jobs")
def list_jobs():
    # Every waiting or running song, plus the last 10 finished.
    active = [j for j in jobs.values() if j.status in ("waiting", "running")]
    finished = sorted((j for j in jobs.values() if j not in active), key=lambda j: j.created)[-10:]
    return [j.public() for j in sorted(active + finished, key=lambda j: j.created, reverse=True)]


# ------------------------------------------------- party mode: the queue

queue_lock = threading.RLock()
TERMINAL = ("done", "error")


def load_queue() -> list[dict]:
    q = read_json(QUEUE_FILE, [])
    for e in q:                     # jobs lost if the server restarted
        if e.get("status") == "preparing":
            e["status"], e["message"] = "error", "preparation interrupted (server restarted)"
        if e.get("status") == "running":
            e["status"] = "ready"
    return q


queue: list[dict] = load_queue()


def save_queue() -> None:
    QUEUE_FILE.write_text(json.dumps(queue, ensure_ascii=False, indent=1), encoding="utf-8")


def find_entry(entry_id: str) -> dict:
    e = next((e for e in queue if e["id"] == entry_id), None)
    if not e:
        raise HTTPException(404, "request not found")
    return e


def entry_public(e: dict) -> dict:
    out = {k: e.get(k) for k in ("id", "singer", "client", "slug", "query", "title",
                                 "artist", "status", "message", "created")}
    out["cover"] = bool(e.get("slug")) and (SONGS_DIR / e["slug"] / "cover-thumb.jpg").exists()
    job = jobs.get(e.get("job") or "")
    if e["status"] == "preparing" and job:
        out["progress"] = job.public()["stage"]
        # position in the preparation queue (one at a time)
        waiting = [j.id for j in job_queue]
        if job.id in waiting:
            out["progress"]["label"] = f"Waiting ({waiting.index(job.id) + 1})"
    return out


def on_job_done(job: Job) -> None:
    if job.cancelled:
        return
    with queue_lock:
        for e in queue:
            if e.get("job") != job.id or e["status"] != "preparing":
                continue
            summary = song_summary(SONGS_DIR / job.slug) if job.slug else None
            if job.status == "done" and summary and summary["playable"]:
                e.update(status="ready", slug=job.slug,
                         title=summary["title"], artist=summary["artist"], message=None)
            else:
                e["status"] = "error"
                e["message"] = (job.log[-1] if job.log else "preparation failed")[:200]
        save_queue()


def enqueue_job(query: str, url: str | None) -> Job:
    job = Job(query, url)
    jobs[job.id] = job
    with queue_cv:
        job_queue.append(job)
        queue_cv.notify()
    return job


def insert_fair(e: dict) -> None:
    """Everyone gets a turn: a guest's 2nd song goes after everyone else's 1st
    song, and so on (the host can still reorder by hand)."""
    pending = [x for x in queue if x["status"] not in TERMINAL + ("running",)]
    seen: dict[str, int] = {}
    rounds = []
    for x in pending:
        rounds.append(seen.get(x["client"], 0))
        seen[x["client"]] = rounds[-1] + 1
    my_round = seen.get(e["client"], 0)
    after = None
    for x, r in zip(pending, rounds):
        if r <= my_round:
            after = x
    if after is None:
        queue.insert(queue.index(pending[0]) if pending else len(queue), e)
    else:
        queue.insert(queue.index(after) + 1, e)


class QueueIn(BaseModel):
    singer: str = Field(min_length=1, max_length=40)
    client: str = Field(min_length=4, max_length=64)
    slug: str | None = Field(default=None, max_length=120)
    query: str | None = Field(default=None, max_length=200)
    url: str | None = Field(default=None, max_length=500)


@app.get("/api/queue")
def get_queue():
    with queue_lock:
        current = next((e for e in queue if e["status"] == "running"), None)
        upcoming = [e for e in queue if e["status"] not in TERMINAL + ("running",)]
        errors = [e for e in queue if e["status"] == "error"]
        done = [e for e in queue if e["status"] == "done"]
        return {
            "current": entry_public(current) if current else None,
            "upcoming": [entry_public(e) for e in upcoming],
            "errors": [entry_public(e) for e in errors[-10:]],
            "history": [entry_public(e) for e in done[-5:]][::-1],
        }


@app.post("/api/queue")
def add_to_queue(body: QueueIn):
    singer = " ".join(body.singer.split())
    if not (body.slug or (body.query and body.query.strip())):
        raise HTTPException(400, "pick a song")
    with queue_lock:
        mine = [e for e in queue if e["client"] == body.client
                and e["status"] not in TERMINAL + ("running",)]
        if len(mine) >= MAX_PER_SINGER:
            raise HTTPException(429, f"at most {MAX_PER_SINGER} songs waiting per person")
        e = {"id": uuid.uuid4().hex[:8], "singer": singer, "client": body.client,
             "created": time.time(), "slug": None, "query": None, "title": None,
             "artist": None, "message": None, "job": None}
        if body.slug:
            d = SONGS_DIR / body.slug
            summary = song_summary(d) if d.is_dir() and d.parent == SONGS_DIR else None
            if not summary or not summary["playable"]:
                raise HTTPException(404, "song not found")
            e.update(slug=body.slug, title=summary["title"], artist=summary["artist"],
                     status="ready")
        else:
            q = " ".join(body.query.split())
            e.update(query=q, title=q, status="preparing",
                     job=enqueue_job(q, (body.url or "").strip() or None).id)
        insert_fair(e)
        save_queue()
        return entry_public(e)


@app.delete("/api/queue/{entry_id}")
def remove_from_queue(entry_id: str, client: str = "", host: bool = False):
    """A guest removes their own songs; the main screen (host) removes anything."""
    with queue_lock:
        e = find_entry(entry_id)
        if not host and e["client"] != client:
            raise HTTPException(403, "this is not your request")
        if not host and e["status"] == "running":
            raise HTTPException(409, "it's already your turn!")
        queue.remove(e)
        save_queue()
    return {"ok": True}


class MoveIn(BaseModel):
    delta: int = Field(ge=-50, le=50)


@app.post("/api/queue/{entry_id}/move")
def move_in_queue(entry_id: str, body: MoveIn):
    with queue_lock:
        e = find_entry(entry_id)
        pending = [x for x in queue if x["status"] not in TERMINAL + ("running",)]
        if e not in pending:
            raise HTTPException(409, "song already played")
        i = pending.index(e)
        j = max(0, min(len(pending) - 1, i + body.delta))
        if i != j:
            target = pending[j]
            queue.remove(e)
            k = queue.index(target)
            queue.insert(k if body.delta < 0 else k + 1, e)
            save_queue()
    return {"ok": True}


@app.post("/api/queue/{entry_id}/start")
def start_entry(entry_id: str):
    with queue_lock:
        e = find_entry(entry_id)
        if e["status"] not in ("ready", "running"):
            raise HTTPException(409, "song not ready")
        for x in queue:
            if x["status"] == "running" and x is not e:
                x["status"] = "done"
        e["status"] = "running"
        e["started"] = time.time()
        save_queue()
        return entry_public(e)


@app.post("/api/queue/{entry_id}/finish")
def finish_entry(entry_id: str):
    with queue_lock:
        e = find_entry(entry_id)
        e["status"] = "done"
        e["finished"] = time.time()
        save_queue()
    return {"ok": True}


@app.post("/api/queue/clear")
def clear_history():
    """Clear the history and errors (keep the current queue)."""
    with queue_lock:
        queue[:] = [e for e in queue if e["status"] not in TERMINAL]
        save_queue()
    return {"ok": True}


def join_url(request: Request) -> str:
    host = request.url.hostname or "localhost"
    if host in ("localhost", "127.0.0.1", "::1"):
        host = lan_ip()                     # phones don't know "localhost"
    port = request.url.port
    return f"http://{host}{f':{port}' if port and port != 80 else ''}/invite"


@app.get("/api/join")
def join_info(request: Request):
    return {"url": join_url(request)}


@app.get("/api/join.svg")
def join_qr(request: Request):
    import io
    import qrcode
    import qrcode.image.svg
    img = qrcode.make(join_url(request), image_factory=qrcode.image.svg.SvgPathImage,
                      box_size=10, border=1)
    buf = io.BytesIO()
    img.save(buf)
    return Response(buf.getvalue(), media_type="image/svg+xml",
                    headers={"Cache-Control": "no-store"})


# ------------------------------------------------------------------- page

@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/invite")
def guest_page():
    return FileResponse(STATIC_DIR / "guest.html")


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


if __name__ == "__main__":
    import uvicorn

    ap = argparse.ArgumentParser(description="Karaoke Club server")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--host", default="0.0.0.0",
                    help="0.0.0.0 = reachable from the local network (default)")
    args = ap.parse_args()
    print(f"\n🎤 Karaoke Club is ready:\n   on this PC     http://localhost:{args.port}\n"
          f"   on the network http://{lan_ip()}:{args.port}\n"
          f"   guests         http://{lan_ip()}:{args.port}/invite\n")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
