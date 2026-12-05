# Set up and activate the project on macOS (Apple Silicon). Source it, don't run it:
#
#     . ./activate.sh
#
# Every step is skipped when already done, so it doubles as the daily "start" command:
#   1. Homebrew tools: uv, ollama, ffmpeg (only the missing ones)
#   2. Python deps (uv sync), .env from .env.example, the SQLite database
#   3. Ollama models named in .env (FPL_LLM_MODEL, FPL_EMBED_MODEL)
#   4. Docker for Langfuse: Colima + Homebrew's docker CLI and docker-compose (never Docker
#      Desktop); then the Langfuse stack (infra/langfuse/up.sh), keys written into .env
#   5. the venv activated in this shell, then `fpl doctor`
#
# Langfuse and Colima stop by themselves after FPL_LANGFUSE_IDLE_SECONDS (default 900) with
# no `fpl` process running (infra/langfuse/idle-stop.sh); the next run starts them again.
#
# Sourced into your shell, so it never exits it: a failed step prints why and returns.
# Stop everything (fpl, Langfuse, Colima and Ollama, Ollama.app included): `./down.sh`.

_fpl_say() { printf '\033[1m==>\033[0m %s\n' "$*"; }
_fpl_err() { printf '\033[31merror:\033[0m %s\n' "$*" >&2; }

_fpl_brew() {
  local cmd pkg missing=()
  for pair in "$@"; do
    cmd=${pair%%:*} pkg=${pair#*:}
    command -v "$cmd" >/dev/null 2>&1 || missing+=("$pkg")
  done
  [ ${#missing[@]} -eq 0 ] && return 0
  _fpl_say "brew install ${missing[*]}"
  brew install "${missing[@]}"
}

# Set KEY=value in .env: replace the line if present (even empty), else append.
_fpl_env_set() {
  if grep -q "^$1=" .env; then
    sed -i '' "s|^$1=.*|$1=$2|" .env
  else
    printf '%s=%s\n' "$1" "$2" >>.env
  fi
}

_fpl_env_get() { sed -n "s/^$1=//p" "$2" | head -1; }

_fpl_tools() {
  if ! command -v brew >/dev/null 2>&1; then
    _fpl_err "Homebrew is required: https://brew.sh, then re-run . ./activate.sh"
    return 1
  fi
  _fpl_brew uv:uv ollama:ollama ffmpeg:ffmpeg
}

_fpl_python() {
  _fpl_say "uv sync"
  uv sync --quiet || return 1
  if [ ! -f .env ]; then
    cp .env.example .env && _fpl_say "created .env from .env.example"
  fi
  uv run --quiet fpl db init >/dev/null
}

_fpl_models() {
  local started="" models m
  models=$(uv run --quiet python -c \
    'from fpl_agent.config import get_settings as g; s = g(); print(s.llm_model, s.embed_model)') \
    || return 1
  if ! curl -fsS http://localhost:11434/api/version >/dev/null 2>&1; then
    ollama serve >/dev/null 2>&1 &
    started=$!
    for _ in $(seq 1 30); do
      curl -fsS http://localhost:11434/api/version >/dev/null 2>&1 && break
      sleep 0.5
    done
  fi
  for m in $models; do
    if ! ollama show "$m" >/dev/null 2>&1; then
      _fpl_say "ollama pull $m"
      ollama pull "$m" || { [ -n "$started" ] && kill "$started"; return 1; }
    fi
  done
  # Only stop a server this script started; the app starts its own when needed.
  [ -n "$started" ] && kill "$started" 2>/dev/null
  return 0
}

# Docker for Langfuse is always Colima with Homebrew's docker CLI and docker-compose, never
# Docker Desktop (owner decision): its CLI and compose plugin aren't used even if installed.
_fpl_docker() {
  local f missing=()
  for f in colima docker docker-compose; do
    brew list --formula "$f" >/dev/null 2>&1 || missing+=("$f")
  done
  if [ ${#missing[@]} -gt 0 ]; then
    _fpl_say "brew install ${missing[*]}"
    brew install "${missing[@]}" || return 1
  fi
  if ! colima status >/dev/null 2>&1; then
    # 2 GB fits Langfuse with infra/langfuse/docker-compose.override.yml (~1.6 GB used,
    # little headroom); FPL_COLIMA_MEMORY (GiB, e.g. 2.5) raises it.
    local mem="${FPL_COLIMA_MEMORY:-$(_fpl_env_get FPL_COLIMA_MEMORY .env)}"
    _fpl_say "colima start (2 CPU, ${mem:-2} GB)"
    colima start --cpu 2 --memory "${mem:-2}" || return 1
  fi
  for _ in $(seq 1 60); do
    _fpl_with_colima docker info >/dev/null 2>&1 && return 0
    sleep 2
  done
  _fpl_err "Colima's Docker didn't answer within 2 minutes"
  return 1
}

# Run a command with Homebrew's docker/docker-compose first on PATH, talking to Colima's
# socket directly (DOCKER_HOST overrides any context, Docker Desktop's included).
_fpl_with_colima() {
  PATH="$(brew --prefix)/bin:$PATH" DOCKER_HOST="unix://$HOME/.colima/default/docker.sock" "$@"
}

_fpl_langfuse() {
  local host pk sk
  _fpl_with_colima bash infra/langfuse/up.sh || return 1
  # up.sh seeds a project with these keys on first run; put them in .env (no copy-paste).
  pk=$(_fpl_env_get LANGFUSE_INIT_PROJECT_PUBLIC_KEY infra/langfuse/.env)
  sk=$(_fpl_env_get LANGFUSE_INIT_PROJECT_SECRET_KEY infra/langfuse/.env)
  host=$(_fpl_env_get LANGFUSE_HOST .env)
  host=${host:-http://localhost:3000}
  _fpl_env_set LANGFUSE_HOST "$host"
  _fpl_env_set LANGFUSE_PUBLIC_KEY "$pk"
  _fpl_env_set LANGFUSE_SECRET_KEY "$sk"
  _fpl_say "Langfuse keys written to .env"
  printf 'waiting for Langfuse at %s ' "$host"
  for _ in $(seq 1 90); do
    if curl -fsS "$host/api/public/health" >/dev/null 2>&1; then
      echo "ok"
      return 0
    fi
    printf '.'
    sleep 2
  done
  echo
  _fpl_err "Langfuse isn't healthy yet (first boot can take a few minutes); fpl doctor will say"
  return 0
}

# One background watcher stops Langfuse and Colima after FPL_LANGFUSE_IDLE_SECONDS without
# an fpl process (infra/langfuse/idle-stop.sh). A subshell keeps it out of your job list.
_fpl_idle_watch() {
  local pid
  pid=$(cat data/langfuse-idle.pid 2>/dev/null)
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
    return 0
  fi
  mkdir -p data
  (nohup bash infra/langfuse/idle-stop.sh >>data/langfuse-idle.log 2>&1 &)
  _fpl_say "idle stop on: Langfuse and Colima stop after $(_fpl_env_get FPL_LANGFUSE_IDLE_SECONDS .env | grep -o '^[0-9]*' || true)s idle (default 900)"
}

_fpl_activate() {
  cd "$1" || return 1
  _fpl_tools || return 1
  _fpl_python || { _fpl_err "uv sync / .env / db init failed"; return 1; }
  _fpl_models || { _fpl_err "pulling Ollama models failed"; return 1; }
  if _fpl_docker; then
    if _fpl_langfuse; then
      _fpl_idle_watch
    else
      _fpl_err "Langfuse didn't start; the app runs without tracing"
    fi
  else
    _fpl_err "Colima didn't start: skipping Langfuse; the app runs without tracing"
  fi
  # shellcheck disable=SC1091
  . .venv/bin/activate || return 1
  _fpl_say "venv active: fpl doctor"
  fpl doctor
}

if [ -n "${BASH_SOURCE[0]:-}" ] && [ "${BASH_SOURCE[0]}" = "$0" ]; then
  echo "Source it instead: . ./activate.sh" >&2
  exit 1
fi
# The repo root, found here at top level: inside a zsh function $0 is the function's name.
_fpl_root=$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)
_fpl_cwd=$PWD
_fpl_activate "$_fpl_root"
_fpl_rc=$?
cd "$_fpl_cwd" || true
unset _fpl_root _fpl_cwd
unset -f _fpl_say _fpl_err _fpl_brew _fpl_env_set _fpl_env_get _fpl_tools _fpl_python \
  _fpl_models _fpl_docker _fpl_with_colima _fpl_langfuse _fpl_idle_watch _fpl_activate
return $_fpl_rc 2>/dev/null || true
