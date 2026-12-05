#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
# Homebrew's standalone docker-compose (with Colima) if present, else the `docker compose` plugin.
compose() { if command -v docker-compose >/dev/null; then docker-compose "$@"; else docker compose "$@"; fi; }
compose down "$@"   # pass -v to also delete trace data
