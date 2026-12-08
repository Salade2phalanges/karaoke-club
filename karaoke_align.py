#!/usr/bin/env python3
"""
Word-by-word lyrics alignment.

    python karaoke_align.py maxime-le-forestier-san-francisco   # one song (folder name)
    python karaoke_align.py --all                  # every song not aligned yet
    python karaoke_align.py --all --force          # realign everything
    python karaoke_align.py <song> --revert        # back to the original lyrics

How it works: the text is already known (LRCLIB); Whisper (through stable-ts)
only "fits" that text onto the vocals isolated by Demucs (forced alignment).
That is far more reliable than transcription, especially for singing.

  - Line-synced lyrics (LRC): we get the timing of every word, measure the
    global offset between the LRC and THIS audio, and badly aligned lines keep
    the (shifted) LRC time.
  - Plain text only: every line gets a time.

Result: lyrics.json gets, for each line, {"t", "text", "words": [{"t", "end", "text"}]}.
The previous file is kept in lyrics.orig.json (--revert restores it).
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import statistics
import sys
import time
import unicodedata
import warnings
from pathlib import Path

# Windows consoles (cp1252): force UTF-8 so that ✓, ✅, ♪… don't crash the script.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

SONGS_DIR = Path(__file__).resolve().parent / "songs"
DEFAULT_MODEL = "small"        # tiny / base / small / medium / large-v3
MAX_LINE_DEVIATION = 2.0       # s: tolerated gap with the (shifted) LRC; beyond = failed
MIN_GOOD_RATIO = 0.5           # below this, keep the LRC as is

_model_cache: dict[str, object] = {}


def log(msg: str) -> None:
    print(f"• {msg}", flush=True)


def warn(msg: str) -> None:
    print(f"⚠ {msg}", flush=True)


def available() -> bool:
    warnings.filterwarnings("ignore", category=SyntaxWarning)
    try:
        import stable_whisper  # noqa: F401
        return True
    except ImportError:
        return False


# ------------------------------------------------------------------ text

SECTION = re.compile(r"^\s*[\[(][^\])]*[\])]\s*$")   # [Chorus], (x2)…


def norm_chars(s: str) -> str:
    """Letters and digits only, no accents, lowercase."""
    s = unicodedata.normalize("NFKD", s.lower())
    return "".join(c for c in s if c.isalnum())


def detect_language(text: str) -> str | None:
    try:
        from langdetect import DetectorFactory, detect
        DetectorFactory.seed = 0
        return detect(text)
    except Exception:
        return None


# ---------------------------------------------------------------- model

def load_model(name: str, device: str | None):
    key = f"{name}:{device}"
    if key not in _model_cache:
        warnings.filterwarnings("ignore", category=SyntaxWarning)
        warnings.filterwarnings("ignore", message=".*failed to align.*")
        warnings.filterwarnings("ignore", message="Failed to align.*")
        import stable_whisper
        log(f"loading the Whisper model “{name}”…")
        _model_cache[key] = stable_whisper.load_model(name, device=device)
    return _model_cache[key]


def map_words_to_tokens(lines: list[str], aligned_words: list[tuple[str, float, float]]):
    """Match the words returned by Whisper to the words of the original text.

    Splits sometimes differ ("d'un", "temps-là", punctuation), so we compare
    character by character (letters/digits) rather than word by word.
    Returns, for each line, a list of (text, start, end) | None per word.
    """
    tokens = []                          # (line, word index, text)
    char_owner = []                      # for each normalized character: token number
    for li, line in enumerate(lines):
        for wi, tok in enumerate(line.split()):
            tokens.append((li, wi, tok))
            char_owner += [len(tokens) - 1] * len(norm_chars(tok))
    times: list[list[float]] = [[] for _ in tokens]

    pos = 0
    for word, start, end in aligned_words:
        n = len(norm_chars(word))
        for k in range(pos, min(pos + n, len(char_owner))):
            times[char_owner[k]] += [start, end]
        pos += n

    out = [[None] * len(line.split()) for line in lines]
    for ti, (li, wi, tok) in enumerate(tokens):
        if times[ti]:
            out[li][wi] = (tok, min(times[ti]), max(times[ti]))
    return out


def run_alignment(audio: Path, lines: list[str], language: str, model_name: str,
                  device: str | None):
    model = load_model(model_name, device)
    text = "\n".join(lines)
    result = model.align(str(audio), text, language=language, original_split=True,
                         verbose=None)
    words = [(w.word, float(w.start), float(w.end))
             for seg in result.segments for w in seg.words]
    return map_words_to_tokens(lines, words)


def clean_words(words: list, line_text: str, next_start: float | None):
    """Make words usable by the UI: increasing times, minimum durations,
    and no missing word (otherwise None: the line will be estimated)."""
    if not words or any(w is None for w in words):
        return None
    out = []
    for i, (tok, s, e) in enumerate(words):
        s = max(s, out[-1]["t"] if out else s)
        out.append({"t": round(s, 3), "end": round(max(e, s + 0.08), 3), "text": tok})
    for a, b in zip(out, out[1:]):                # no overlap
        a["end"] = round(min(a["end"], max(b["t"], a["t"] + 0.05)), 3)
    if next_start is not None:
        out[-1]["end"] = round(min(out[-1]["end"], max(next_start - 0.05, out[-1]["t"] + 0.08)), 3)
    span = out[-1]["end"] - out[0]["t"]
    if span < 0.15 * len(out):                    # all stacked at one spot: failed
        return None
    return out


# ------------------------------------------------------------- one song

def align_song(song_dir: Path, model_name: str = DEFAULT_MODEL, language: str | None = None,
               device: str | None = None, force: bool = False) -> bool:
    info_path = song_dir / "info.json"
    lyr_path = song_dir / "lyrics.json"
    info = json.loads(info_path.read_text(encoding="utf-8")) if info_path.exists() else {}
    lyrics = json.loads(lyr_path.read_text(encoding="utf-8")) if lyr_path.exists() else {}

    if lyrics.get("word_sync") and not force:
        log(f"{song_dir.name}: already aligned (--force to redo)")
        return True
    # Always start from the original lyrics (LRCLIB), never from a previous alignment.
    orig_path = song_dir / "lyrics.orig.json"
    if orig_path.exists():
        lyrics = json.loads(orig_path.read_text(encoding="utf-8"))
    elif lyr_path.exists():
        shutil.copy2(lyr_path, orig_path)

    synced = [l for l in lyrics.get("lines", []) if l.get("text", "").strip()]
    if synced:
        texts = [l["text"].strip() for l in synced]
        mode = "lrc"
    else:
        plain = (song_dir / "lyrics.txt").read_text(encoding="utf-8") \
            if (song_dir / "lyrics.txt").exists() else ""
        texts = [l.strip() for l in plain.splitlines() if l.strip() and not SECTION.match(l)]
        mode = "text"
    if not texts:
        warn(f"{song_dir.name}: no lyrics to align")
        return False

    audio = song_dir / "vocals.wav"
    if not audio.exists():
        audio = next((p for p in song_dir.glob("source.*")), None)
        if not audio:
            warn(f"{song_dir.name}: no audio")
            return False
        warn("no isolated vocals (vocals.wav): aligning on the full mix, less accurate")

    lang = language or detect_language("\n".join(texts)) or "en"
    log(f"aligning {len(texts)} lines ({'LRC' if mode == 'lrc' else 'plain text'}, "
        f"language: {lang}) on {audio.name}…")
    t0 = time.time()
    per_line = run_alignment(audio, texts, lang, model_name, device)
    log(f"alignment done in {time.time() - t0:.0f} s")

    # Clean words per line, and the start time found by the alignment.
    words_by_line = []
    for i, ws in enumerate(per_line):
        nxt = next((w[0][1] for w in per_line[i + 1:] if w and w[0]), None)
        words_by_line.append(clean_words(ws, texts[i], nxt))

    new_lines: list[dict] = []
    report: dict = {"model": model_name, "language": lang, "mode": mode,
                    "lines": len(texts), "date": time.strftime("%Y-%m-%d %H:%M")}

    if mode == "lrc":
        diffs = [w[0]["t"] - l["t"] for w, l in zip(words_by_line, synced) if w]
        if len(diffs) < max(2, MIN_GOOD_RATIO * len(synced)):
            warn("unreliable alignment: LRC lyrics kept as they are")
            report.update(status="failed", aligned=len(diffs))
            _save_report(info_path, info, report)
            return False
        shift = statistics.median(diffs)
        good = 0
        it = iter(zip(words_by_line, synced))
        cur = next(it, None)
        for line in lyrics["lines"]:                      # keep empty lines too
            if not line.get("text", "").strip():
                new_lines.append({"t": round(line["t"] + shift, 3), "text": ""})
                continue
            words, src = cur
            cur = next(it, None)
            prev_t = new_lines[-1]["t"] if new_lines else -1.0
            if words and abs((words[0]["t"] - src["t"]) - shift) <= MAX_LINE_DEVIATION \
                    and words[0]["t"] > prev_t:
                good += 1
                new_lines.append({"t": words[0]["t"], "text": src["text"], "words": words})
            else:                                          # badly aligned: shifted LRC
                new_lines.append({"t": round(src["t"] + shift, 3), "text": src["text"]})
        log(f"LRC → audio offset: {shift:+.2f} s; {good}/{len(synced)} lines "
            f"timed word by word")
        report.update(status="ok", shift=round(shift, 3), aligned=good)
    else:
        good = 0
        last_t = 0.0
        for words, text in zip(words_by_line, texts):
            if words and words[0]["t"] >= last_t - 0.5:
                good += 1
                last_t = words[0]["t"]
                new_lines.append({"t": words[0]["t"], "text": text, "words": words})
            else:
                new_lines.append({"t": None, "text": text})
        if good < max(2, MIN_GOOD_RATIO * len(texts)):
            warn(f"only {good}/{len(texts)} lines found: result deemed unreliable")
            report.update(status="failed", aligned=good)
            _save_report(info_path, info, report)
            return False
        _fill_missing_times(new_lines)
        log(f"{good}/{len(texts)} lines synced automatically")
        report.update(status="ok", aligned=good)

    new_lines.sort(key=lambda l: l["t"])
    lyr_path.write_text(json.dumps({
        "synced": True, "word_sync": True, "offset": 0.0, "source": f"alignment ({mode})",
        "lines": new_lines,
    }, ensure_ascii=False, indent=1), encoding="utf-8")

    info["offset"] = 0.0          # the times now match THIS audio
    info.setdefault("lyrics", {}).update(synced=True, word_sync=True)
    _save_report(info_path, info, report)
    return True


def _fill_missing_times(lines: list[dict]) -> None:
    """Lines without a time (plain text): spread between their neighbours."""
    i = 0
    while i < len(lines):
        if lines[i]["t"] is not None:
            i += 1
            continue
        j = i
        while j < len(lines) and lines[j]["t"] is None:
            j += 1
        before = lines[i - 1]["t"] if i > 0 else 0.0
        after = lines[j]["t"] if j < len(lines) else before + 3.0 * (j - i + 1)
        step = (after - before) / (j - i + 1)
        for k in range(i, j):
            lines[k]["t"] = round(before + step * (k - i + 1), 3)
        i = j


def _save_report(info_path: Path, info: dict, report: dict) -> None:
    info["alignment"] = report
    info_path.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")


def revert(song_dir: Path) -> None:
    orig = song_dir / "lyrics.orig.json"
    if not orig.exists():
        warn("nothing to restore")
        return
    shutil.copy2(orig, song_dir / "lyrics.json")
    info_path = song_dir / "info.json"
    info = json.loads(info_path.read_text(encoding="utf-8"))
    info.pop("alignment", None)
    info.setdefault("lyrics", {})["word_sync"] = False
    info["lyrics"]["synced"] = bool(json.loads(orig.read_text(encoding="utf-8")).get("lines"))
    info_path.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    log("original lyrics restored")


# ------------------------------------------------------------------ main

def main() -> None:
    ap = argparse.ArgumentParser(description="Align lyrics word by word (Whisper).")
    ap.add_argument("songs", nargs="*", help="folder(s) in songs/ (e.g. maxime-le-forestier-san-francisco)")
    ap.add_argument("--all", action="store_true", help="every song")
    ap.add_argument("--model", default=DEFAULT_MODEL,
                    help="Whisper model: base (fast), small (default), medium (accurate)")
    ap.add_argument("--language", help="force the language (fr, en, es…)")
    ap.add_argument("--device", choices=["cpu", "cuda"], help="force CPU or GPU")
    ap.add_argument("--force", action="store_true", help="realign even if already done")
    ap.add_argument("--revert", action="store_true", help="restore the original lyrics")
    args = ap.parse_args()

    if not available() and not args.revert:
        sys.exit("stable-ts is not installed: pip install -r requirements-align.txt")
    dirs = sorted(d for d in SONGS_DIR.iterdir() if d.is_dir()) if args.all else \
        [SONGS_DIR / s.strip("/").split("/")[-1] for s in args.songs]
    if not dirs:
        ap.error("give a song or --all")
    ok = 0
    for d in dirs:
        if not d.is_dir():
            warn(f"not found: {d.name}")
            continue
        print(f"\n🎵 {d.name}")
        if args.revert:
            revert(d)
            continue
        try:
            ok += align_song(d, args.model, args.language, args.device, args.force)
        except Exception as e:                   # one failed song does not block the others
            warn(f"error: {e}")
    if not args.revert:
        print(f"\n✅ {ok}/{len(dirs)} song(s) aligned")


if __name__ == "__main__":
    main()
