#!/bin/bash
# Runs a project script with this Mac's Python environment.
# Examples:  ./run.sh pipeline.py      ./run.sh review_app.py --live
# The review app runs at http://127.0.0.1:5057
cd "$(dirname "$0")"
exec "$HOME/Library/Application Support/bellhaven-sync/venv/bin/python" "$@"
