#!/usr/bin/env python3
"""
Album metadata and cover art. No API key needed.

    python karaoke_meta.py --all            # covers for every song that has none
    python karaoke_meta.py <song> --force   # redo one song (its folder name)

Sources, tried in order:
  1. Deezer (public search API, 1000 px covers);
  2. iTunes / Apple Music (public search API, 1200 px covers).

Output in songs/<song>/:
  cover.jpg        full-size cover (for the blurred background)
  cover-thumb.jpg  160 px thumbnail (lists)
  info.json        "meta": {source, album, year, url, ...}
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

# Windows consoles (cp1252): force UTF-8 so that ✓, ✅, ♪… don't crash the script.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

import requests

SONGS_DIR = Path(__file__).resolve().parent / "songs"
UA = {"User-Agent": "karaoke-club/0.1 (open source prototype)"}
TIMEOUT = 15
# Versions to avoid: a karaoke or live cover is not the album cover.
BAD = ("karaoke", "karaoké", "instrumental", "tribute", "made famous", "in the style of",
       "cover", "remix", "live", "8-bit", "lullaby", "piano version")


def log(msg: str) -> None:
    print(f"• {msg}", flush=True)


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", (s or "").lower()).encode("ascii", "ignore").decode()
    s = re.sub(r"\(.*?\)|\[.*?\]|\b(?:feat|ft)\..*| - .*", "", s)   # (Remastered), feat., ft., - Single
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _sim(a: str, b: str) -> float:
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return 0.0
    if a == b or a in b or b in a:
        return 1.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def _score(c: dict, artist: str, title: str, duration: float | None) -> float:
    s = 50 * _sim(title, c["title"]) + 40 * _sim(artist, c["artist"])
    blob = f"{c['title']} {c['artist']} {c.get('album', '')}".lower()
    wanted = f"{artist} {title}".lower()
    s -= sum(30 for w in BAD if w in blob and w not in wanted)
    if c.get("album") and _sim(c["album"], title) < 0.6:    # prefer a real album over a single
        s += 6
    if duration and c.get("duration"):
        diff = abs(c["duration"] - duration)
        s += 10 if diff <= 3 else (0 if diff <= 15 else -10)
    return s


# --------------------------------------------------------------- sources

def _deezer(artist: str, title: str) -> list[dict]:
    q = f'artist:"{artist}" track:"{title}"'
    r = requests.get("https://api.deezer.com/search/track", params={"q": q, "limit": 10},
                     headers=UA, timeout=TIMEOUT)
    r.raise_for_status()
    items = r.json().get("data", [])
    if not items:                                   # looser search
        r = requests.get("https://api.deezer.com/search/track",
                         params={"q": f"{artist} {title}", "limit": 10}, headers=UA, timeout=TIMEOUT)
        items = r.json().get("data", [])
    return [{
        "source": "deezer", "title": t["title"], "artist": t["artist"]["name"],
        "album": t["album"]["title"], "year": "", "duration": t.get("duration"),
        "cover": t["album"].get("cover_xl") or t["album"].get("cover_big"), "url": t.get("link"),
    } for t in items if t.get("album", {}).get("cover_xl") or t.get("album", {}).get("cover_big")]


def _itunes(artist: str, title: str) -> list[dict]:
    r = requests.get("https://itunes.apple.com/search",
                     params={"term": f"{artist} {title}", "entity": "song", "limit": 10},
                     headers=UA, timeout=TIMEOUT)
    r.raise_for_status()
    return [{
        "source": "itunes", "title": t["trackName"], "artist": t["artistName"],
        "album": t.get("collectionName", ""), "year": (t.get("releaseDate") or "")[:4],
        "duration": (t.get("trackTimeMillis") or 0) / 1000,
        # the size is in the URL: ask for 1200 px instead of 100 px
        "cover": t["artworkUrl100"].replace("100x100bb", "1200x1200bb"),
        "url": t.get("trackViewUrl"),
    } for t in r.json().get("results", []) if t.get("artworkUrl100")]


SOURCES = [("Deezer", _deezer), ("iTunes", _itunes)]


def find_meta(artist: str, title: str, duration: float | None = None) -> dict | None:
    """Best match, trying the sources in order."""
    for name, fn in SOURCES:
        try:
            cands = fn(artist, title)
        except Exception as e:
            log(f"{name} unavailable: {e}")
            continue
        if not cands:
            continue
        best = max(cands, key=lambda c: _score(c, artist, title, duration))
        if _score(best, artist, title, duration) >= 60:     # plausible title AND artist
            return best
    return None


# ---------------------------------------------------------------- files

def _thumb(src: Path, dest: Path, size: int = 160) -> None:
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(src),
                    "-vf", f"scale={size}:{size}:force_original_aspect_ratio=increase,crop={size}:{size}",
                    "-q:v", "3", str(dest)], check=True)


def fetch_cover(song_dir: Path, force: bool = False) -> bool:
    info_path = song_dir / "info.json"
    info = json.loads(info_path.read_text(encoding="utf-8")) if info_path.exists() else {}
    if (song_dir / "cover.jpg").exists() and info.get("meta") and not force:
        return True
    artist, title = info.get("artist", ""), info.get("title", "")
    if not title:
        return False
    meta = find_meta(artist, title, info.get("duration"))
    if not meta:
        log(f"no cover found for {artist} – {title}")
        info["meta"] = {"source": None, "checked": time.strftime("%Y-%m-%d")}
        info_path.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
        return False
    r = requests.get(meta["cover"], headers=UA, timeout=TIMEOUT)
    r.raise_for_status()
    (song_dir / "cover.jpg").write_bytes(r.content)
    try:
        _thumb(song_dir / "cover.jpg", song_dir / "cover-thumb.jpg")
    except Exception:                                   # no ffmpeg: keep the large one
        (song_dir / "cover-thumb.jpg").write_bytes(r.content)
    info["meta"] = {k: meta.get(k) for k in ("source", "album", "year", "url")}
    info["meta"]["matched"] = f"{meta['artist']} – {meta['title']}"
    info_path.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"cover: “{meta['album']}” ({meta['source']})")
    return True


def main() -> None:
    ap = argparse.ArgumentParser(description="Fetch album covers (Deezer, then iTunes).")
    ap.add_argument("songs", nargs="*", help="folder(s) in songs/")
    ap.add_argument("--all", action="store_true", help="every song")
    ap.add_argument("--force", action="store_true", help="redo even if a cover exists")
    args = ap.parse_args()
    dirs = sorted(d for d in SONGS_DIR.iterdir() if d.is_dir()) if args.all else \
        [SONGS_DIR / s.strip("/").split("/")[-1] for s in args.songs]
    if not dirs:
        ap.error("give a song or --all")
    ok = 0
    for d in dirs:
        if d.is_dir():
            print(f"\n🎵 {d.name}")
            try:
                ok += fetch_cover(d, args.force)
            except Exception as e:
                log(f"error: {e}")
    print(f"\n✅ {ok}/{len(dirs)} cover(s)")


if __name__ == "__main__":
    sys.exit(main())
