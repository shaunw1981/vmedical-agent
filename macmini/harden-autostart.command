#!/usr/bin/env bash
#
# harden-autostart.command — DOUBLE-CLICK THIS ON THE MAC MINI.
#
# Makes the clinic Mac bring itself back up by itself after a power outage,
# reboot, or freeze — so the dashboard and Cloudflare tunnel return with no one
# touching it. It:
#   1. Sets the Mac to power back on after a power failure and auto-restart if
#      it freezes, and to never sleep (it's a server).
#   2. (Re)loads the dashboard background service and confirms it's set to start
#      at login and relaunch if it ever crashes.
#   3. Reports whether the tunnel (cloudflared), Tailscale and Ollama are
#      running and whether they start without a login.
#
# It will ask for your Mac password once (for the system power settings).
#
# ONE manual step a script isn't allowed to do — turning on Automatic Login —
# is explained at the end. That is the piece that lets everything start after a
# reboot when nobody signs in.

set -uo pipefail   # (no -e: run every step even if one optional command fails)

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LABEL="com.vmedical-agent"
PLIST="$HOME/Library/LaunchAgents/${LABEL}.plist"

echo "=============================================================="
echo " Making the clinic Mac self-recover after an outage/reboot."
echo " You'll be asked for your Mac password (for system settings)."
echo "=============================================================="
echo

# --- 1. Power / sleep resilience (needs admin) -------------------------------
echo "==> Power settings…"
sudo pmset -a autorestart 1       2>/dev/null && echo "    • power back on after a power failure"   || echo "    • (couldn't set autorestart)"
sudo pmset -a sleep 0             2>/dev/null && echo "    • never sleep the system"                || true
sudo pmset -a disksleep 0         2>/dev/null && echo "    • never sleep the disk"                  || true
sudo pmset -a womp 1              2>/dev/null && echo "    • wake for network access"               || true
sudo pmset -a displaysleep 10     2>/dev/null && echo "    • screen may sleep after 10 min (system stays awake)" || true
sudo systemsetup -setrestartpowerfailure on 2>/dev/null && echo "    • restart after power failure (confirmed)" || true
sudo systemsetup -setrestartfreeze on       2>/dev/null && echo "    • auto-restart if the Mac freezes"          || true
echo

# --- 2. Dashboard service: start at login + relaunch on crash ----------------
echo "==> Dashboard auto-start…"
if [ -f "$PLIST" ]; then
    launchctl unload "$PLIST" 2>/dev/null || true
    launchctl load   "$PLIST" 2>/dev/null || true
    if grep -q "<key>RunAtLoad</key>" "$PLIST" && grep -q "<key>KeepAlive</key>" "$PLIST"; then
        echo "    • ${LABEL} loaded — starts at login, relaunches if it crashes ✓"
    else
        echo "    • ${LABEL} loaded, but RunAtLoad/KeepAlive missing — re-run install.command"
    fi
else
    echo "    !! ${PLIST} not found — run install.command first, then this again."
fi
echo

# --- 3. Report the services we depend on -------------------------------------
echo "==> Services we depend on (should all say running):"
for svc in cloudflared tailscaled Tailscale ollama; do
    if pgrep -fiq "$svc"; then echo "    [running]      $svc"; else echo "    [NOT running]  $svc"; fi
done
echo
echo "    Do they start WITHOUT a login (system daemons = best for a server)?"
if ls /Library/LaunchDaemons/com.cloudflare*.plist >/dev/null 2>&1; then
    echo "    • cloudflared : system daemon ✓ (starts at boot, no login needed)"
else
    echo "    • cloudflared : NOT a system daemon — relies on login (auto-login covers it)"
fi
if ls /Library/LaunchDaemons/*tailscale*.plist >/dev/null 2>&1; then
    echo "    • Tailscale   : system daemon ✓"
else
    echo "    • Tailscale   : app/login item — relies on login (auto-login covers it)"
fi
echo "    • Ollama / app : login item — relies on login (auto-login covers it)"
echo

cat <<'NOTE'
==============================================================
 LAST STEP — turn on AUTOMATIC LOGIN (macOS won't let a script
 do this). This is what starts the dashboard, tunnel and the
 rest after a reboot when nobody signs in:

   System Settings  →  Users & Groups
     →  "Automatically log in as…"  (or the (i) next to the
         account)  →  choose THIS account  →  enter its password.

 ⚠ Automatic login needs FileVault to be OFF:
   System Settings → Privacy & Security → FileVault.
   • FileVault OFF  → the Mac fully recovers on its own after an
     outage (recommended for a server kept in a locked area).
   • FileVault ON   → the disk is encrypted at rest, but after a
     power loss someone must type the password at startup before
     anything runs. Decide with the clinic based on where the
     Mac lives and what their privacy requirements are.

 After enabling auto-login, do a test: restart the Mac, wait ~2
 minutes without touching it, then load the dashboard URL from
 your phone. If it loads, you're protected.
==============================================================
NOTE
read -r -p "Press Return to close this window." _
