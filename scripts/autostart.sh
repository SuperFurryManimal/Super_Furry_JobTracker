#!/bin/sh
# Start Job Tracker automatically when you log in to your Mac (via a launchd LaunchAgent).
#   scripts/autostart.sh install     turn it on (and start it now)
#   scripts/autostart.sh uninstall   turn it off
#   scripts/autostart.sh status      is it running?
set -e

LABEL="local.job-tracker"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
PROJECT="$(cd "$(dirname "$0")/.." && pwd)"
PYTHON="$PROJECT/.venv/bin/python"
DOMAIN="gui/$(id -u)"
PORT="${PORT:-5151}"

case "$1" in
  install)
    [ -x "$PYTHON" ] || { echo "Run 'make setup' first."; exit 1; }
    mkdir -p "$HOME/Library/LaunchAgents" "$PROJECT/logs"
    cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PYTHON</string>
    <string>$PROJECT/app.py</string>
    <string>--port</string><string>$PORT</string>
  </array>
  <key>WorkingDirectory</key><string>$PROJECT</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>$PROJECT/logs/job-tracker.log</string>
  <key>StandardErrorPath</key><string>$PROJECT/logs/job-tracker.log</string>
</dict>
</plist>
PLIST
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true   # replace any older copy
    launchctl bootstrap "$DOMAIN" "$PLIST"
    echo "Installed. Job Tracker now starts at login: http://localhost:$PORT"
    ;;
  uninstall)
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    rm -f "$PLIST"
    echo "Removed. Job Tracker will no longer start at login."
    ;;
  status)
    if launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; then
      launchctl print "$DOMAIN/$LABEL" | grep -E "state =|pid =" | sed 's/^[[:space:]]*/  /'
    else
      echo "  not installed"
    fi
    ;;
  *)
    echo "Usage: $0 install|uninstall|status"; exit 1 ;;
esac
