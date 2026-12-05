#!/usr/bin/env bash
# Stop Langfuse, then Colima, once no `fpl` command has run for FPL_LANGFUSE_IDLE_SECONDS
# (default 900, read from the project .env). Like the app's Ollama idle stop, for Docker.
#
# Started in the background by activate.sh (one instance: data/langfuse-idle.pid); logs to
# data/langfuse-idle.log. Exits on its own once it has stopped them, or when Colima is
# already stopped. "In use" means an `fpl` process from this repo's venv is running
# (`fpl chat`, `uv run fpl ...`); browsing the Langfuse UI alone doesn't count.
# Colima is stopped only if no other containers run on it.
set -uo pipefail

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
CHECK_EVERY=${FPL_IDLE_CHECK_EVERY:-60}  # seconds between checks (tests set it lower)
export PATH="$(brew --prefix)/bin:$PATH"
export DOCKER_HOST="unix://$HOME/.colima/default/docker.sock"

limit=$(sed -n 's/^FPL_LANGFUSE_IDLE_SECONDS=\([0-9]*\).*/\1/p' "$ROOT/.env" 2>/dev/null | head -1)
limit=${limit:-900}
pidfile="$ROOT/data/langfuse-idle.pid"
echo $$ >"$pidfile"
trap 'rm -f "$pidfile"' EXIT

log() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*"; }
log "watching: stop after ${limit}s without an fpl process"

idle=0
while sleep "$CHECK_EVERY"; do
  if ! colima status >/dev/null 2>&1; then
    log "colima already stopped; exiting"
    exit 0
  fi
  if pgrep -f "$ROOT/.venv/bin/fpl" >/dev/null; then
    idle=0
    continue
  fi
  idle=$((idle + CHECK_EVERY))
  if [ "$idle" -ge "$limit" ]; then
    log "idle ${idle}s: stopping Langfuse"
    bash "$ROOT/infra/langfuse/down.sh"
    if [ -z "$(docker ps -q 2>/dev/null)" ]; then
      log "stopping colima"
      colima stop
    else
      log "other containers still running on colima; leaving it up"
    fi
    exit 0
  fi
done
