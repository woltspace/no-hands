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
# Noise tolerance: raise to make Milo harder to interrupt, lower to make him more responsive.
export NOHANDS_BARGE_IN_SECONDS=1.0     # continuous speech needed to duck Milo while he talks (upstream: 0.4)
export NOHANDS_BARGE_IN_MIN_WORDS=3     # words needed to cancel his answer (stop/arrête/attends/Milo always work)
export NOHANDS_DUCK_GAIN=1.0            # no volume dip when people talk over Milo; his answer plays out, their speech is sent next
export NOHANDS_REPLY_WAIT_SECONDS=8.0   # wait for caller to finish speaking before a ready answer starts (was 1.5)
export NOHANDS_SILENCE_SECONDS=1.8      # pause needed to end an utterance (was 1.1; prevents "uhh"/"umm" splits)
export NOHANDS_VAD_MODE=2               # gentler VAD so soft fillers/vowels aren't treated as silence (was 3)
export NOHANDS_MAX_UTTERANCE_SECONDS=300 # 5 min max monologue before forcing a split (was 120)
export NOHANDS_NOISE_GATE=2.0           # voice must be this many times louder than the background
curl -sf http://127.0.0.1:4077/health >/dev/null || { echo "speech server down"; exit 1; }
docker compose -f runtime/personal/compose.json up -d || exit 1
exec .venv/bin/python -W ignore setup.py bridge --name personal
