#!/usr/bin/env bash
#
# install-lightspeed-sync.command — run the Lightspeed incremental sync every
# 30 minutes, so POS purchase history stays current in the dashboard without
# anyone pressing "Sync now". Double-click, or run over SSH.
#
# Prerequisite: Lightspeed must already be connected (Admin → Lightspeed shows
# "Connected"), i.e. LIGHTSPEED_DOMAIN_PREFIX / CLIENT_ID / CLIENT_SECRET are in
# .env and the OAuth connect has been completed in the browser.

set -euo pipefail
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="$APP_DIR/.venv/bin/python"
SCRIPT="$APP_DIR/sync_lightspeed.py"
LABEL="com.vmedical-agent.lightspeed-sync"
PLIST="$HOME/Library/LaunchAgents/${LABEL}.plist"
LOG="$APP_DIR/data/lightspeed-sync.log"

if [ ! -x "$PY" ]; then
  echo "⚠️  Can't find the app's Python at $PY — is the venv set up?"
  [ -t 0 ] && read -r -p "Press Return to close." _ || true
  exit 1
fi

echo "Checking the Lightspeed connection…"
if ! ( cd "$APP_DIR" && "$PY" "$SCRIPT" --ping ); then
  echo "❌ Couldn't reach Lightspeed. Connect it first (Admin → Lightspeed), then run this again."
  [ -t 0 ] && read -r -p "Press Return to close." _ || true
  exit 1
fi

echo "Running one sync now to verify…"
if ! ( cd "$APP_DIR" && "$PY" "$SCRIPT" >> "$LOG" 2>&1 ); then
  echo "❌ The test sync failed — see $LOG. Not scheduling until it works."
  [ -t 0 ] && read -r -p "Press Return to close." _ || true
  exit 1
fi

mkdir -p "$HOME/Library/LaunchAgents" "$APP_DIR/data"
cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>${LABEL}</string>
  <key>ProgramArguments</key>
  <array><string>${PY}</string><string>${SCRIPT}</string></array>
  <key>WorkingDirectory</key><string>${APP_DIR}</string>
  <key>StartInterval</key><integer>1800</integer>
  <key>StandardOutPath</key><string>${LOG}</string>
  <key>StandardErrorPath</key><string>${LOG}</string>
</dict>
</plist>
PLIST

UID_NUM="$(id -u)"; DOMAIN="gui/${UID_NUM}"
launchctl bootout "${DOMAIN}/${LABEL}" 2>/dev/null || true
if ! launchctl bootstrap "$DOMAIN" "$PLIST" 2>/dev/null; then
  launchctl unload "$PLIST" 2>/dev/null || true
  launchctl load "$PLIST" 2>/dev/null || true
fi

echo "✅ Lightspeed sync scheduled every 30 minutes. Log: $LOG"
[ -t 0 ] && read -r -p "Press Return to close." _ || true
