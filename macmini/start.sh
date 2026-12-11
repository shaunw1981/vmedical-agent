#!/usr/bin/env bash
#
# start.sh — starts the notes app. The Mac Mini runs this automatically in the
# background (see install.command). You normally never run it by hand.
#
# "caffeinate" keeps the Mac from going to sleep while the app is running:
#   -i prevent idle sleep · -m prevent disk sleep · -s prevent system sleep (on AC)
# This is a safety layer only — the Mac should ALSO be set to never sleep at the
# system level (run macmini/harden-autostart.command once). The system setting
# matters because this caffeinate only holds while the app is up, so it can't
# cover the brief gap while the app restarts during a deploy.

set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."   # the project folder

exec caffeinate -ims .venv/bin/uvicorn app:app --host 127.0.0.1 --port 8000
