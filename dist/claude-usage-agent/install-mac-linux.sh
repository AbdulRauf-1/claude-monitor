#!/bin/sh
# Claude usage agent - macOS / Linux installer.
#
#     sh install-mac-linux.sh                 # label = hostname
#     sh install-mac-linux.sh work-laptop     # custom dashboard label
#
# What it does: checks Python, backfills this machine's Claude Code history
# to the server once, then adds a crontab entry that ships new usage every
# 15 minutes. Safe to re-run.
set -eu

HERE=$(cd "$(dirname "$0")" && pwd)
LABEL=${1:-}

PY=$(command -v python3 || true)
if [ -z "$PY" ]; then
    echo "python3 was not found. Install Python 3.8+ and run this again." >&2
    exit 1
fi
if ! "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)'; then
    echo "$PY is older than Python 3.8. Please upgrade." >&2
    exit 1
fi
echo "Python  : $PY"

if [ -n "$LABEL" ]; then
    "$PY" - "$HERE/config.json" "$LABEL" <<'EOF'
import json, sys
path, label = sys.argv[1], sys.argv[2]
with open(path, encoding="utf-8-sig") as fh:
    cfg = json.load(fh)
cfg["label"] = label
with open(path, "w", encoding="utf-8") as fh:
    json.dump(cfg, fh, indent=2)
EOF
    echo "Label   : $LABEL"
fi
chmod 600 "$HERE/config.json"

echo
echo "Backfilling this machine's history (can take a minute)..."
if ! "$PY" "$HERE/agent/shipper.py" --once; then
    echo "Backfill failed - check the internet connection and the token in config.json." >&2
    exit 1
fi

echo
echo "Setting up plan-limit capture (Claude Code status line)..."
"$PY" "$HERE/agent/setup_statusline.py" install || echo "Limit capture was not set up; usage is still tracked." >&2

echo
echo "Scheduling it every minute..."
mkdir -p "$HERE/logs"
LINE="* * * * * cd \"$HERE\" && \"$PY\" agent/shipper.py --once >> logs/shipper.log 2>&1 # claude-usage-agent"
( crontab -l 2>/dev/null | grep -v '# claude-usage-agent$' || true; echo "$LINE" ) | crontab -

echo
echo "Done. This device now reports every minute."
echo "Keep this folder where it is - cron runs the agent from here."
echo "Plan limits are recorded the next time Claude Code shows its status line (start a new session)."
echo "Updates install by themselves (you'll see a notification). My page: the 'My Claude usage' shortcut on your desktop."
echo "To remove: crontab -l | grep -v '# claude-usage-agent\$' | crontab -"
echo "      and: \"$PY\" \"$HERE/agent/setup_statusline.py\" uninstall"
