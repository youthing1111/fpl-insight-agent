#!/usr/bin/env bash
# Stop everything activate.sh and the app start: fpl processes, the idle watcher,
# Langfuse, Colima and Ollama (server, runners and the menu-bar app). Safe to re-run:
# whatever isn't running is skipped.
#
#     ./down.sh
set -uo pipefail
cd "$(dirname "$0")"

say() { printf '\033[1m==>\033[0m %s\n' "$*"; }

# fpl processes (chat, ingest, brief...)
if pgrep -f "bin/fpl " >/dev/null; then
  say "stopping fpl processes"
  pkill -f "bin/fpl "
fi

# Idle watcher first, so it doesn't race the Langfuse/Colima stop
pid=$(cat data/langfuse-idle.pid 2>/dev/null || true)
if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
  say "stopping Langfuse idle watcher ($pid)"
  kill "$pid"
fi
rm -f data/langfuse-idle.pid

# Langfuse, then Colima (Homebrew's docker/docker-compose on Colima's socket, never Desktop)
if command -v colima >/dev/null && colima status >/dev/null 2>&1; then
  say "stopping Langfuse"
  PATH="$(brew --prefix)/bin:$PATH" DOCKER_HOST="unix://$HOME/.colima/default/docker.sock" \
    bash infra/langfuse/down.sh
  say "colima stop"
  colima stop
fi

# Ollama: the menu-bar app first (it would restart the server), then the server and runners
if pgrep -x Ollama >/dev/null; then
  say "quitting Ollama.app"
  osascript -e 'quit app "Ollama"' >/dev/null 2>&1 || true
fi
if pgrep -f "ollama (serve|runner)" >/dev/null; then
  say "stopping Ollama server"
  pkill -f "ollama (serve|runner)"
fi

sleep 1
left=$(pgrep -fl "ollama|colima|limactl|bin/fpl " || true)
if [ -n "$left" ]; then
  say "still running:"
  echo "$left"
  exit 1
fi
say "all stopped"
