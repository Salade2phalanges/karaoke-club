#!/usr/bin/env python3
"""
Prepare a song for karaoke.

    python karaoke_prep.py "Maxime Le Forestier - San Francisco"
    python karaoke_prep.py "san francisco"                   # artist guessed via LRCLIB
    python karaoke_prep.py "Maxime Le Forestier - San Francisco" --audio my_file.mp3
    python karaoke_prep.py "Maxime Le Forestier - San Francisco" --url https://youtu.be/...
    python karaoke_prep.py "Maxime Le Forestier - San Francisco" --preview

Each song gets a folder songs/<artist-title>/ with:
    source.*          original audio (YouTube or local file)
    instrumental.wav  track without vocals (Demucs)
    vocals.wav        isolated vocals (used for alignment and the guide voice)
    lyrics.lrc        synced lyrics (if found)
    lyrics.txt        plain lyrics
    lyrics.json       synced lyrics, ready for the web UI
    info.json         metadata (title, durations, sources, offset...)

Every step already done is reused (cache); --force redoes everything.
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
from dataclasses import dataclass, asdict
from pathlib import Path

# Windows consoles (cp1252): force UTF-8 so that ✓, ✅, ♪… don't crash the script.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

import requests

LRCLIB = "https://lrclib.net/api"
USER_AGENT = "karaoke-club/0.1 (open source prototype)"
SONGS_DIR = Path(__file__).resolve().parent / "songs"

# Words that flag a video that is NOT the studio version.
BAD_WORDS = ["live", "cover", "remix", "karaoke", "instrumental", "8d", "sped up",
             "slowed", "reverb", "reaction", "lyrics video edit", "nightcore", "acoustic",
             "piano version", "tutorial", "bass boosted", "1 hour", "10 hours"]
GOOD_WORDS = ["official audio", "audio officiel", "(audio)", "remastered"]


# --------------------------------------------------------------------------- utils

def log(msg: str) -> None:
    print(f"• {msg}", flush=True)


def stage(start: int, end: int, label: str) -> None:
    """Readable step for the UI: "@@stage start end label" (in %)."""
    print(f"@@stage {start} {end} {label}", flush=True)


def warn(msg: str) -> None:
    print(f"⚠ {msg}", flush=True)


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^\w\s-]", "", text).strip().lower()
    return re.sub(r"[\s_-]+", "-", text)[:80] or "song"


def probe_duration(path: Path) -> float | None:
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(path)],
            capture_output=True, text=True, check=True).stdout.strip()
        return float(out)
    except Exception:
        return None


def fmt_time(sec: float | None) -> str:
    if sec is None:
        return "?"
    sec = round(sec, 1)
    return f"{int(sec // 60)}:{sec % 60:04.1f}"


# ------------------------------------------------------------------------ lyrics

@dataclass
class LyricsMatch:
    artist: str
    title: str
    album: str | None
    duration: float | None
    synced: str | None
    plain: str | None
    instrumental: bool
    lrclib_id: int | None


def _lrclib(path: str, params: dict) -> object | None:
    try:
        r = requests.get(f"{LRCLIB}/{path}", params=params,
                         headers={"User-Agent": USER_AGENT}, timeout=20)
    except requests.RequestException as e:
        warn(f"LRCLIB unreachable: {e}")
        return None
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.json()


def _to_match(d: dict) -> LyricsMatch:
    return LyricsMatch(
        artist=d.get("artistName") or "", title=d.get("trackName") or "",
        album=d.get("albumName"), duration=d.get("duration"),
        synced=d.get("syncedLyrics"), plain=d.get("plainLyrics"),
        instrumental=bool(d.get("instrumental")), lrclib_id=d.get("id"))


def find_lyrics(artist: str | None, title: str, duration: float | None = None) -> LyricsMatch | None:
    """Look up lyrics on LRCLIB.

    Priority: synced lyrics whose duration matches the audio (±3 s),
    then any synced lyrics, then plain text.
    """
    # 1) Exact lookup (LRCLIB tolerates ±2 s on the duration).
    if artist and duration:
        d = _lrclib("get", {"artist_name": artist, "track_name": title,
                            "duration": round(duration)})
        if isinstance(d, dict) and d.get("syncedLyrics"):
            return _to_match(d)

    # 2) Fuzzy search, then rank the results.
    params = {"track_name": title, "artist_name": artist} if artist else {"q": title}
    results = _lrclib("search", params) or []
    if not results and artist:
        results = _lrclib("search", {"q": f"{artist} {title}"}) or []
    if not results:
        return None

    def sim(a: str | None, b: str | None) -> float:
        a, b = slugify(a or ""), slugify(b or "")
        if not a or not b:
            return 0.0
        return 1.0 if a == b else difflib.SequenceMatcher(None, a, b).ratio()

    def score(d: dict) -> float:
        s = 60 * sim(title, d.get("trackName"))
        if artist:
            s += 40 * sim(artist, d.get("artistName"))
        if d.get("syncedLyrics"):
            s += 100
        elif d.get("plainLyrics"):
            s += 10
        if duration and d.get("duration"):
            diff = abs(d["duration"] - duration)
            s += 50 if diff <= 3 else max(0, 30 - diff)
        return s

    best = max(results, key=score)
    return _to_match(best)


LRC_TIME = re.compile(r"\[(\d+):(\d+(?:[.:]\d+)?)\]")
LRC_OFFSET = re.compile(r"\[offset:\s*([+-]?\d+)\]", re.I)


def parse_lrc(lrc: str) -> list[dict]:
    """LRC -> sorted [{"t": seconds, "text": "..."}]. Handles several
    timestamps per line and the [offset:] tag (in milliseconds)."""
    offset = 0.0
    m = LRC_OFFSET.search(lrc)
    if m:
        offset = int(m.group(1)) / 1000.0
    lines = []
    for raw in lrc.splitlines():
        stamps = LRC_TIME.findall(raw)
        if not stamps:
            continue
        text = LRC_TIME.sub("", raw).strip()
        for mm, ss in stamps:
            t = int(mm) * 60 + float(ss.replace(":", ".")) - offset
            lines.append({"t": round(max(t, 0.0), 3), "text": text})
    lines.sort(key=lambda l: l["t"])
    return lines


# -------------------------------------------------------------------------- audio

def pick_youtube(artist: str, title: str, ref_duration: float | None) -> dict | None:
    """Search YouTube and pick the video closest to the studio version
    (duration close to the lyrics, no live/cover/remix...)."""
    try:
        import yt_dlp
    except ImportError:
        sys.exit("yt-dlp is not installed: pip install -r requirements.txt")

    query = f"ytsearch10:{artist} {title} audio"
    try:
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True,
                               "extract_flat": True, "skip_download": True}) as ydl:
            info = ydl.extract_info(query, download=False)
    except yt_dlp.utils.DownloadError as e:
        sys.exit(f"YouTube search failed: {e}\n"
                 "→ check the connection, update yt-dlp (pip install -U yt-dlp), "
                 "or use --audio / --url")
    entries = [e for e in (info or {}).get("entries", []) if e]
    if not entries:
        return None

    wanted = f"{artist} {title}".lower()

    def score(e: dict) -> float:
        name = (e.get("title") or "").lower()
        channel = (e.get("channel") or e.get("uploader") or "").lower()
        s = 0.0
        # "Artist - Topic" channels publish the album version.
        if channel.endswith("- topic"):
            s += 40
        if artist.lower() in channel:
            s += 15
        s += sum(10 for w in GOOD_WORDS if w in name)
        s -= sum(40 for w in BAD_WORDS if w in name and w not in wanted)
        if title.lower() in name:
            s += 10
        dur = e.get("duration")
        if ref_duration and dur:
            diff = abs(dur - ref_duration)
            s += 50 if diff <= 2 else (25 if diff <= 5 else -diff)
        return s

    ranked = sorted(entries, key=score, reverse=True)
    for e in ranked[:3]:
        log(f"  candidate: {e.get('title')} [{fmt_time(e.get('duration'))}] "
            f"— {e.get('channel') or e.get('uploader')}  (score {score(e):.0f})")
    return ranked[0]


def _download_progress(d: dict) -> None:
    total = d.get("total_bytes") or d.get("total_bytes_estimate")
    if d.get("status") == "downloading" and total:
        print(f"@@pct {100 * d.get('downloaded_bytes', 0) / total:.0f}", flush=True)


def download_audio(url: str, dest_dir: Path) -> Path:
    import yt_dlp
    opts = {
        "quiet": True, "no_warnings": True, "format": "bestaudio/best",
        "outtmpl": str(dest_dir / "source.%(ext)s"), "noplaylist": True,
        "progress_hooks": [_download_progress],
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            return Path(ydl.prepare_filename(info))
    except yt_dlp.utils.DownloadError as e:
        sys.exit(f"download failed: {e}\n"
                 "→ update yt-dlp (pip install -U yt-dlp) or use --audio")


def find_source(song_dir: Path) -> Path | None:
    files = [p for p in song_dir.glob("source.*") if p.suffix not in (".part", ".ytdl")]
    return files[0] if files else None


def separate(source: Path, song_dir: Path, model: str, device: str | None) -> None:
    """Demucs: produces instrumental.wav and vocals.wav."""
    with tempfile.TemporaryDirectory() as tmp:
        cmd = [sys.executable, "-m", "demucs", "--two-stems", "vocals",
               "-n", model, "-o", tmp, str(source)]
        if device:
            cmd += ["-d", device]
        t0 = time.time()
        subprocess.run(cmd, check=True)
        out = Path(tmp) / model / source.stem
        shutil.move(str(out / "no_vocals.wav"), song_dir / "instrumental.wav")
        shutil.move(str(out / "vocals.wav"), song_dir / "vocals.wav")
        log(f"separation done in {time.time() - t0:.0f} s")


# ------------------------------------------------------------------------ preview

def preview(song_dir: Path) -> None:
    """Play the instrumental and show the lyrics in time in the terminal."""
    audio = song_dir / "instrumental.wav"
    if not audio.exists():
        audio = find_source(song_dir)
    lyrics_file = song_dir / "lyrics.json"
    if not audio or not lyrics_file.exists():
        warn("nothing to preview (audio or synced lyrics missing)")
        return
    lines = json.loads(lyrics_file.read_text())["lines"]
    if not lines:
        warn("no synced lyrics for this song")
        return
    player = shutil.which("ffplay")
    proc = None
    if player:
        proc = subprocess.Popen([player, "-nodisp", "-autoexit", "-loglevel", "quiet", str(audio)])
    else:
        warn("ffplay not found: showing the lyrics without sound")
    print("\n🎤  Ctrl+C to stop\n")
    start = time.monotonic()
    try:
        for i, line in enumerate(lines):
            delay = line["t"] - (time.monotonic() - start)
            if delay > 0:
                time.sleep(delay)
            nxt = lines[i + 1]["text"] if i + 1 < len(lines) else ""
            print(f"\033[2K\r[{fmt_time(line['t'])}]  \033[1m{line['text'] or '♪'}\033[0m")
            if nxt:
                print(f"\033[2m           {nxt}\033[0m\033[1A", end="", flush=True)
        if proc:
            proc.wait()
    except KeyboardInterrupt:
        pass
    finally:
        if proc and proc.poll() is None:
            proc.terminate()
        print()


# -------------------------------------------------------------------------- main

def main() -> None:
    ap = argparse.ArgumentParser(description="Prepare a song for karaoke.")
    ap.add_argument("query", help='"Artist - Title" (or just the title)')
    ap.add_argument("--audio", type=Path, help="local audio file (instead of YouTube)")
    ap.add_argument("--url", help="exact URL to download (YouTube, SoundCloud...)")
    ap.add_argument("--model", default="htdemucs",
                    help="Demucs model: htdemucs (default), htdemucs_ft (better, 4x slower)")
    ap.add_argument("--device", choices=["cpu", "cuda", "mps"], help="force CPU/GPU")
    ap.add_argument("--no-separation", action="store_true", help="keep the vocals")
    ap.add_argument("--no-align", action="store_true",
                    help="skip word-by-word alignment")
    ap.add_argument("--whisper-model", default="small",
                    help="Whisper model for alignment: base, small (default), medium")
    ap.add_argument("--force", action="store_true", help="ignore the cache")
    ap.add_argument("--preview", action="store_true", help="play the result in the terminal")
    args = ap.parse_args()

    if " - " in args.query:
        artist, title = (s.strip() for s in args.query.split(" - ", 1))
    else:
        artist, title = None, args.query.strip()

    local_duration = probe_duration(args.audio) if args.audio else None
    if args.audio and not args.audio.exists():
        sys.exit(f"file not found: {args.audio}")

    # 1) Lyrics (also give the artist, the title and the reference duration).
    stage(1, 6, "Finding the lyrics")
    log(f"looking for lyrics: {args.query}")
    lyr = find_lyrics(artist, title, local_duration)
    if lyr:
        artist = artist or lyr.artist
        title = lyr.title or title
        log(f"LRCLIB: {lyr.artist} – {lyr.title} [{fmt_time(lyr.duration)}] "
            f"{'synced ✓' if lyr.synced else ('instrumental' if lyr.instrumental else 'plain text only')}")
        if not artist:
            warn('tip: use "Artist - Title" if this is not the right song')
    else:
        warn("no lyrics found on LRCLIB")
    if not artist:
        artist = "unknown"

    song_dir = SONGS_DIR / slugify(f"{artist}-{title}")
    if args.force and song_dir.exists():
        shutil.rmtree(song_dir)
    song_dir.mkdir(parents=True, exist_ok=True)
    info_path = song_dir / "info.json"
    info = json.loads(info_path.read_text()) if info_path.exists() else {}
    info.update({"artist": artist, "title": title})

    # 2) Source audio.
    source = find_source(song_dir)
    if source:
        log(f"audio already there: {source.name}")
    elif args.audio:
        source = song_dir / f"source{args.audio.suffix.lower()}"
        shutil.copy2(args.audio, source)
        info["audio_origin"] = {"type": "file", "name": args.audio.name}
    else:
        url = args.url
        if not url:
            stage(6, 10, "Finding the audio")
            log("searching YouTube…")
            choice = pick_youtube(artist, title, lyr.duration if lyr else None)
            if not choice:
                sys.exit("no video found")
            url = choice.get("url") or f"https://www.youtube.com/watch?v={choice['id']}"
            info["audio_origin"] = {"type": "youtube", "url": url, "title": choice.get("title"),
                                    "channel": choice.get("channel") or choice.get("uploader")}
        else:
            info["audio_origin"] = {"type": "url", "url": url}
        stage(10, 25, "Downloading")
        log(f"downloading: {url}")
        source = download_audio(url, song_dir)
    audio_duration = probe_duration(source)
    info["duration"] = audio_duration
    log(f"audio: {source.name} [{fmt_time(audio_duration)}]")

    # 3) If the audio duration differs from the lyrics found, look for
    #    a version of the lyrics timed to THIS audio.
    if lyr and lyr.duration and audio_duration and abs(lyr.duration - audio_duration) > 3:
        warn(f"durations differ: lyrics {fmt_time(lyr.duration)} / audio "
             f"{fmt_time(audio_duration)} — looking for a closer version")
        better = find_lyrics(artist, title, audio_duration)
        if better and better.synced and better.duration and \
                abs(better.duration - audio_duration) < abs(lyr.duration - audio_duration):
            lyr = better
            log(f"better match: [{fmt_time(lyr.duration)}]")
        else:
            warn("no better match: lyrics may be offset, adjustable later in the UI")

    # 4) Save the lyrics.
    lines = parse_lrc(lyr.synced) if lyr and lyr.synced else []
    lyrics_path = song_dir / "lyrics.json"
    prev = json.loads(lyrics_path.read_text(encoding="utf-8")) if lyrics_path.exists() else {}
    same_lyrics = bool(lyr) and info.get("lyrics", {}).get("lrclib_id") == lyr.lrclib_id
    if prev.get("word_sync") and same_lyrics:
        log("lyrics already aligned word by word (cache)")
    else:
        if lyr:
            if lyr.synced:
                (song_dir / "lyrics.lrc").write_text(lyr.synced, encoding="utf-8")
            plain = lyr.plain or "\n".join(l["text"] for l in lines)
            if plain:
                (song_dir / "lyrics.txt").write_text(plain, encoding="utf-8")
        lyrics_path.write_text(json.dumps({
            "synced": bool(lines), "offset": info.get("offset", 0.0), "lines": lines,
        }, ensure_ascii=False, indent=1), encoding="utf-8")
        (song_dir / "lyrics.orig.json").unlink(missing_ok=True)   # new original lyrics
        info.pop("alignment", None)
        info["lyrics"] = {
            "source": "lrclib" if lyr else None, "lrclib_id": lyr.lrclib_id if lyr else None,
            "synced": bool(lines), "duration": lyr.duration if lyr else None,
            "instrumental": lyr.instrumental if lyr else False,
        }
    info.setdefault("offset", 0.0)

    # 5) Vocals / instrumental separation.
    if args.no_separation:
        log("separation skipped (--no-separation)")
    elif (song_dir / "instrumental.wav").exists():
        log("instrumental already there (cache)")
    else:
        stage(25, 75, "Removing the vocals")
        log(f"separating the vocals with Demucs ({args.model})… "
            "(about 1-2x the song length on CPU)")
        separate(source, song_dir, args.model, args.device)
    info["separated"] = (song_dir / "instrumental.wav").exists()
    info_path.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")

    # 5b) Album cover (Deezer, then iTunes; no API key).
    stage(75, 78, "Album cover")
    try:
        import karaoke_meta
        karaoke_meta.fetch_cover(song_dir, force=args.force)
        info = json.loads(info_path.read_text(encoding="utf-8"))
    except Exception as e:
        warn(f"cover not fetched: {e}")

    # 6) Word-by-word alignment (Whisper), if installed.
    has_text = (song_dir / "lyrics.txt").exists() or lines
    if args.no_align or not has_text or (lyr and lyr.instrumental):
        if args.no_align:
            log("alignment skipped (--no-align)")
    else:
        import karaoke_align
        if not karaoke_align.available():
            log("word-by-word alignment not installed (pip install -r requirements-align.txt)")
        else:
            stage(78, 99, "Syncing the lyrics")
            try:
                karaoke_align.align_song(song_dir, args.whisper_model,
                                         device=args.device if args.device != "mps" else None,
                                         force=args.force)
            except Exception as e:
                warn(f"alignment failed: {e}")
            info = json.loads(info_path.read_text(encoding="utf-8"))

    info_path.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n✅ Ready: {song_dir}")
    for p in sorted(song_dir.iterdir()):
        print(f"   {p.name:<18} {p.stat().st_size / 1e6:6.1f} MB")

    if args.preview:
        preview(song_dir)


if __name__ == "__main__":
    main()
