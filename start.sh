#!/usr/bin/env sh
# Karaoke Club: start the server (macOS / Linux)
cd "$(dirname "$0")"
[ -f .venv/bin/activate ] && . .venv/bin/activate
exec python server.py "$@"
