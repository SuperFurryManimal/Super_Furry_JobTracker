#!/bin/sh
# Job Tracker for Mac. Double-click to start (the first time, right-click it and choose Open).
# Sets itself up on the first run; needs python3 (macOS offers to install it if it's missing).
cd "$(dirname "$0")" || exit 1

PY=.venv/bin/python
if ! "$PY" -c "import flask, anthropic, keyring" 2>/dev/null; then
  echo "Setting up Job Tracker (one-off, takes a minute or two)…"
  if ! command -v python3 >/dev/null 2>&1; then
    echo "python3 isn't installed. Run 'xcode-select --install' in Terminal, or get Python from python.org."
    exit 1
  fi
  rm -rf .venv
  python3 -m venv .venv && "$PY" -m pip install -q --upgrade pip && "$PY" -m pip install -q -r requirements.txt || exit 1
fi
exec "$PY" launcher.py
