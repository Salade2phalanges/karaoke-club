<p align="center">
  <img src="static/logo.png" alt="Karaoke Club" width="420">
</p>

<p align="center">
  <b>A self-hosted karaoke party app.</b><br>
  Type a song, it removes the vocals, syncs the lyrics word by word, and your guests queue up from their phones.
</p>

<p align="center">
  <img src="docs/screenshots/player-dark.jpg" alt="Player showing San Francisco by Maxime Le Forestier, the sung words highlighted in yellow" width="800">
</p>

> ⚠️ **Personal use only.** Karaoke Club is a hobby project meant for private parties at home.
> It downloads audio from YouTube and lyrics from LRCLIB: that content belongs to its rights holders.
> Read [Legal notice](#legal-notice) before using it.

## Features

- **Any song, prepared automatically**: lyrics from [LRCLIB](https://lrclib.net), audio with [yt-dlp](https://github.com/yt-dlp/yt-dlp), vocals removed with [Demucs](https://github.com/facebookresearch/demucs), album covers from Deezer or iTunes.
- **Word-by-word lyrics**: Whisper (through [stable-ts](https://github.com/jianfch/stable-ts)) fits the lyrics onto the isolated vocals, so each word lights up as it is sung.
- **Party mode**: the TV shows a QR code, guests scan it and add songs from their phones. The queue is fair (everyone gets a turn), and the next song starts on its own after a 20-second countdown.
- **Guide vocals**: mix the original vocals back in, at any volume.
- **Lyrics offset**: nudge the timing, or press **Sync here** when a line starts.
- **Batch preparation**: paste a list of songs and let it run in the background, at low priority.
- **Dark and light themes**, remembered on each device.
- **No account, no API key, no cloud**: everything runs on your own computer.

## Screenshots

The reference song in these screenshots is **San Francisco** by Maxime Le Forestier.

| Library | Party mode (TV) |
|---|---|
| ![Library with a song being prepared](docs/screenshots/library.jpg) | ![Party mode announcing Marine for San Francisco](docs/screenshots/party-dark.jpg) |

| Player, light theme | Party mode, light theme |
|---|---|
| ![Player in the light theme](docs/screenshots/player-light.jpg) | ![Party mode in the light theme](docs/screenshots/party-light.jpg) |

<p align="center">
  <img src="docs/screenshots/guest-phone.jpg" alt="Guest page on a phone, dark and light themes" width="520"><br>
  <i>The guest page on a phone: no app to install.</i>
</p>

## Installation

You need **Python 3.10 or newer** (3.11 recommended) and **ffmpeg**:

- Windows: `winget install ffmpeg`
- macOS: `brew install ffmpeg`
- Linux: `sudo apt install ffmpeg`

```bash
git clone https://github.com/Salade2phalanges/karaoke-club.git
cd karaoke-club
python -m venv .venv
source .venv/bin/activate        # Windows (cmd): .venv\Scripts\activate.bat
pip install -r requirements.txt
pip install -r requirements-align.txt   # optional: word-by-word lyrics
```

On first use, Demucs downloads its model (about 80 MB) and Whisper its own (about 460 MB for `small`).
With an NVIDIA graphics card, install the CUDA build of PyTorch: separation becomes about 10 times faster.

## Quick start

```bash
python server.py
```

Or double-click `start.bat` on Windows, or run `./start.sh` on macOS / Linux.

Then open **http://localhost:8000**. The address for the local network (for a TV or a phone) is printed at startup.

1. Type an artist or a title: suggestions appear. Pick one, and preparation starts (about 2 to 5 minutes on a CPU). A yellow bar shows the progress.
2. Click a song in the library to sing.

To prepare many songs at once, open **Add a list**, paste one song per line (`Artist - Title`) or choose a `.txt` file, then click **Prepare all**. Songs already in the library are skipped, and lines starting with `#` are comments.

### Player shortcuts

| Key | Action |
|---|---|
| Space | play / pause |
| ← / → | back / forward 5 s |
| `[` / `]` | lyrics 0.1 s earlier / later (Shift: 0.5 s) |
| `S` or **Sync here** | press when a line really starts: the offset is set for you |
| `V` | guide vocals on / off |
| `F` | full screen |
| Esc | back to the library |

The offset is saved for each song.

## Party mode

1. On the computer plugged into the TV, click **Start the party**. A QR code appears.
2. Guests scan it: the `/invite` page opens on their phone. They enter their first name, then pick a song from the library, or request a new one, which is prepared automatically.
3. Their phone shows their place in the queue, then "You're up soon" and "It's your turn!".
4. The TV announces the next singer, starts the song after 20 seconds (or right away with **Let's go** / Enter), and moves on at the end of the song.

Queue rules:

- **Everyone gets a turn**: a guest's 2nd song goes after everyone else's 1st song.
- At most 3 songs waiting per guest. Guests can remove their own songs.
- From the TV, the host can move (↑ ↓) or remove (✕) any song, **Skip** a singer, or untick **Auto-play next**.

The queue is saved in `queue.json` and survives a server restart.

> There is no password: anyone on the same Wi-Fi network can open the guest page. It is designed for a party at home, not for the internet.

## Preparing songs from the command line

```bash
python karaoke_prep.py "Maxime Le Forestier - San Francisco"
python karaoke_prep.py "Maxime Le Forestier - San Francisco" --preview   # sing in the terminal
python karaoke_prep.py "Maxime Le Forestier - San Francisco" --audio my-own-copy.flac
```

| Option | Effect |
|---|---|
| `--audio FILE` | use a local audio file instead of YouTube (best quality) |
| `--url URL` | force a specific video (YouTube, SoundCloud, Bandcamp…) |
| `--model htdemucs_ft` | better separation, about 4 times slower |
| `--device cuda` / `mps` | force the GPU (NVIDIA / Apple Silicon) |
| `--no-separation` | keep the vocals (quick test) |
| `--no-align` | skip word-by-word alignment |
| `--force` | redo everything, ignoring the cache |

Always write **"Artist - Title"**: with a title alone, LRCLIB may return a cover version.

Other tools:

```bash
python karaoke_align.py --all                         # align every song not aligned yet
python karaoke_align.py <song-folder> --model medium  # more accurate
python karaoke_align.py <song-folder> --revert        # back to the original lyrics
python karaoke_meta.py --all                          # fetch missing album covers
```

## How it works

| Step | Tool | Notes |
|---|---|---|
| Lyrics | LRCLIB | free and open database, no key |
| Audio | yt-dlp | prefers "Artist - Topic" channels and the duration that matches the lyrics; avoids live, cover and remix versions |
| Vocals removal | Demucs (`htdemucs`) | produces `instrumental.wav` and `vocals.wav` |
| Album cover | Deezer, then iTunes | public search APIs, no key |
| Word timing | Whisper via stable-ts | forced alignment of the known lyrics onto the isolated vocals |
| Web app | FastAPI + vanilla JavaScript | no build step |

Each song is stored in `songs/<artist-title>/`:

```
songs/maxime-le-forestier-san-francisco/
  source.webm        original audio
  instrumental.wav   without vocals (what is played)
  vocals.wav         vocals only (guide vocals, alignment)
  lyrics.lrc         synced lyrics (standard format)
  lyrics.txt         plain lyrics
  lyrics.json        lines and word timings used by the player
  cover.jpg          album cover; cover-thumb.jpg: 160 px thumbnail
  info.json          metadata: sources, durations, offset…
```

The `songs/` folder is listed in `.gitignore`: **never commit it**, it contains copyrighted audio and lyrics.

## Known limits

- Without `requirements-align.txt`, word highlighting is only estimated from word length.
- Alignment can drift on very fast passages (rap), on backing vocals, or when the lyrics don't match the version played (live, remix).
- yt-dlp breaks from time to time when YouTube changes: run `pip install -U yt-dlp`.

## Ideas

- **Pitch scoring**: detect the sung note from the microphone (Web Audio, YIN or CREPE) and compare it with the melody of `vocals.wav`.
- **Key change**: transpose the instrumental without changing the tempo.
- **Duets**: two singers, two highlight colors.

## Legal notice

**The code** is released under the [MIT License](LICENSE). It contains no audio, no lyrics and no API key.

**The content it fetches is not covered by that license.** Songs, recordings, lyrics and album covers belong to their authors, performers and publishers:

- Karaoke Club is intended **for personal, private, non-commercial use only**, for example a party with friends at home.
- Downloading from YouTube may break [YouTube's Terms of Service](https://www.youtube.com/t/terms). Using `--audio` with music you own is the cleanest option.
- Lyrics come from LRCLIB and are protected by copyright. Album covers come from Deezer and iTunes.
- Do not publish, share, stream or sell the files in `songs/`, and do not use this project for public or paid performances. Those require licenses from the rights holders, or from a collective management organization such as SACEM, ASCAP or PRS.
- You are responsible for complying with the laws of your country.

The screenshots show San Francisco by Maxime Le Forestier (lyrics excerpt and album cover) only to illustrate the app. All rights belong to their respective owners.
