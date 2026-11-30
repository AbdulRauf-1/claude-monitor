#!/bin/sh
# Update the Claude usage monitor agent to the latest version.
# Keeps config.json and state/ (your settings and history).
cd "$(dirname "$0")" && exec python3 agent/updater.py update
