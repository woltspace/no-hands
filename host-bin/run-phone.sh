#!/bin/bash
# Mac-side No-hands stack for a Docker-hosted lodge: Asterisk container + bridge.
# The speech server (~/.woltspace/no-hands-speech) must be up on 127.0.0.1:4077.
set -uo pipefail
APP="$(cd "$(dirname "$0")/.." && pwd)"
cd "$APP"
export PATH="$APP/host-bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
export NOHANDS_AGENT_ROOT=/workspace/wolts/apps/no-hands
export NOHANDS_AGENT_PROFILE=/workspace/wolts/apps/no-hands/runtime/personal
export NOHANDS_CONTROL_TCP_PORT=18976
curl -sf http://127.0.0.1:4077/health >/dev/null || { echo "speech server down"; exit 1; }
docker compose -f runtime/personal/compose.json up -d || exit 1
exec .venv/bin/python -W ignore setup.py bridge --name personal
