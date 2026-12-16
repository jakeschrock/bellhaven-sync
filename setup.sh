#!/bin/bash
# One-time setup on each Mac: creates a Python environment OUTSIDE the synced
# project folder (per-Mac things don't belong in ~/Projects) and installs the libraries.
set -e
VENV="$HOME/Library/Application Support/bellhaven-sync/venv"
python3 -m venv "$VENV"
"$VENV/bin/pip" install --quiet --upgrade pip
"$VENV/bin/pip" install --quiet -r "$(dirname "$0")/requirements.txt"
echo "Done. Python environment is at: $VENV"
