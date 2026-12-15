#!/usr/bin/env bash
# =============================================================================
# total-recall — Ollama Setup Script
# =============================================================================
# Installs Ollama, pulls a default model, and prints the shell exports you need
# to connect total-recall to your local Ollama instance.
#
# Usage:
#   ./scripts/ollama-setup.sh              # install + pull llama3:8b
#   ./scripts/ollama-setup.sh mistral:7b   # install + pull a specific model
#   ./scripts/ollama-setup.sh --list       # list installed models only
#   ./scripts/ollama-setup.sh --pull-only  # skip install, just pull the model
#
# After running, add the printed exports to your shell profile:
#   ~/.bashrc, ~/.zshrc, or ~/.profile
#
# Supported platforms: Linux (x86_64, arm64), macOS (Intel + Apple Silicon)
# GPU: NVIDIA (auto-detected), AMD (ROCm, manual), CPU fallback always works
# =============================================================================

set -euo pipefail

# ── Defaults ─────────────────────────────────────────────────────────────────
DEFAULT_MODEL="${1:-llama3:8b}"
OLLAMA_PORT="${OLLAMA_PORT:-11434}"
OLLAMA_HOST="http://localhost:${OLLAMA_PORT}"

# ANSI colours (disabled if not a terminal)
if [ -t 1 ]; then
  C='\033[0;36m'   # cyan
  G='\033[0;32m'   # green
  Y='\033[1;33m'   # yellow
  B='\033[1m'      # bold
  D='\033[2m'      # dim
  R='\033[0m'      # reset
else
  C=''; G=''; Y=''; B=''; D=''; R=''
fi

banner() { echo -e "\n${C}${B}◈  $*${R}"; }
ok()     { echo -e "  ${G}✓${R}  $*"; }
info()   { echo -e "  ${D}$*${R}"; }
warn()   { echo -e "  ${Y}!${R}  $*"; }
die()    { echo -e "  ${Y}✗  $*${R}" >&2; exit 1; }

# ── Argument parsing ──────────────────────────────────────────────────────────
LIST_ONLY=false
PULL_ONLY=false

for arg in "$@"; do
  case "$arg" in
    --list)      LIST_ONLY=true ;;
    --pull-only) PULL_ONLY=true ;;
    --help|-h)
      sed -n '2,25p' "$0" | sed 's/^# //; s/^#//'
      exit 0
      ;;
  esac
done

# ── Helper: run ollama CLI locally, via Docker, or skip ──────────────────────
# Detects (once) if a Docker container is serving Ollama
_DOCKER_CONTAINER=""
_detect_docker_ollama() {
  [ -n "$_DOCKER_CONTAINER" ] && return
  if command -v docker &>/dev/null; then
    _DOCKER_CONTAINER="$(docker ps --format '{{.Names}}' 2>/dev/null | grep -i ollama | head -1)"
  fi
}

# Run an ollama subcommand via: local binary → docker exec → REST API (pull only)
_ollama_cli() {
  if command -v ollama &>/dev/null; then
    ollama "$@"
  else
    _detect_docker_ollama
    if [ -n "$_DOCKER_CONTAINER" ]; then
      docker exec "$_DOCKER_CONTAINER" ollama "$@"
    else
      warn "ollama CLI not found and no Docker container detected."
      return 1
    fi
  fi
}

# REST-API pull fallback (streams progress to stdout)
_api_pull() {
  local model="$1"
  info "Pulling via REST API (${OLLAMA_HOST}/api/pull)…"
  curl -sf "${OLLAMA_HOST}/api/pull" \
    -H 'Content-Type: application/json' \
    -d "{\"name\":\"${model}\",\"stream\":false}" \
    -o /dev/null
}

# ── --list: show installed models and exit ────────────────────────────────────
if $LIST_ONLY; then
  banner "Installed Ollama models"
  if _ollama_cli list 2>/dev/null; then
    : # success
  elif curl -sf "${OLLAMA_HOST}/api/tags" 2>/dev/null | python3 -c "
import sys, json
d = json.load(sys.stdin)
for m in d.get('models', []):
    print(m['name'], '\t', m.get('size',''))
" 2>/dev/null; then
    ok "(via REST API — install ollama CLI for richer output)"
  else
    warn "Ollama is not running at ${OLLAMA_HOST}."
    info "Start it with:  ollama serve   or   docker compose up -d ollama"
  fi
  exit 0
fi

# ── OS detection ──────────────────────────────────────────────────────────────
OS="$(uname -s)"
ARCH="$(uname -m)"

banner "total-recall · Ollama Setup"
info "OS: ${OS}  Arch: ${ARCH}  Model: ${DEFAULT_MODEL}"

# ── Step 1: Install Ollama (if not already present) ──────────────────────────
_detect_docker_ollama
if $PULL_ONLY; then
  info "Skipping install (--pull-only)."
elif command -v ollama &>/dev/null; then
  OLLAMA_VERSION="$(ollama --version 2>/dev/null | head -1 || echo 'unknown')"
  ok "Ollama already installed: ${OLLAMA_VERSION}"
elif [ -n "$_DOCKER_CONTAINER" ]; then
  ok "Ollama running in Docker container: ${_DOCKER_CONTAINER} (no local binary needed)"
elif _ollama_running; then
  ok "Ollama server already running at ${OLLAMA_HOST} (binary may be in a non-standard path)"
else
  banner "Installing Ollama"
  case "$OS" in
    Linux)
      info "Running official install script (curl | sh)…"
      curl -fsSL https://ollama.ai/install.sh | sh
      ;;
    Darwin)
      if command -v brew &>/dev/null; then
        info "Installing via Homebrew…"
        brew install ollama
      else
        warn "Homebrew not found. Downloading Ollama.app…"
        DMGURL="https://github.com/ollama/ollama/releases/latest/download/Ollama-darwin.zip"
        TMPDIR_OLLAMA="$(mktemp -d)"
        curl -L "$DMGURL" -o "$TMPDIR_OLLAMA/ollama.zip"
        unzip -q "$TMPDIR_OLLAMA/ollama.zip" -d "$TMPDIR_OLLAMA"
        mv "$TMPDIR_OLLAMA/Ollama.app" /Applications/
        rm -rf "$TMPDIR_OLLAMA"
        info "Ollama.app installed to /Applications. Open it once to register the CLI."
      fi
      ;;
    *)
      die "Unsupported OS: ${OS}. Install Ollama manually from https://ollama.ai"
      ;;
  esac
  ok "Ollama installed."
fi

# ── Step 2: Start Ollama server (if not running) ──────────────────────────────
banner "Starting Ollama server"

_ollama_running() {
  curl -sf "${OLLAMA_HOST}/api/tags" >/dev/null 2>&1
}

if _ollama_running; then
  ok "Ollama is already running at ${OLLAMA_HOST}"
elif [ -n "$_DOCKER_CONTAINER" ]; then
  ok "Using Docker container: ${_DOCKER_CONTAINER}"
else
  info "Starting ollama serve in background…"
  nohup ollama serve >"${TMPDIR:-/tmp}/ollama.log" 2>&1 &
  OLLAMA_PID=$!
  echo "$OLLAMA_PID" > "${TMPDIR:-/tmp}/ollama.pid"
  info "PID: ${OLLAMA_PID}  Log: ${TMPDIR:-/tmp}/ollama.log"

  # Wait up to 20s for the server to start
  for i in $(seq 1 20); do
    if _ollama_running; then
      ok "Ollama is ready (${i}s)"
      break
    fi
    if [ "$i" -eq 20 ]; then
      die "Ollama did not start in 20s. Check log: ${TMPDIR:-/tmp}/ollama.log"
    fi
    sleep 1
  done
fi

# ── Step 3: GPU detection ─────────────────────────────────────────────────────
banner "GPU detection"

_has_nvidia=false
_has_amd=false
_has_metal=false

if command -v nvidia-smi &>/dev/null && nvidia-smi &>/dev/null 2>&1; then
  _has_nvidia=true
  GPU_INFO="$(nvidia-smi --query-gpu=name,memory.total --format=csv,noheader 2>/dev/null | head -1)"
  ok "NVIDIA GPU detected: ${GPU_INFO}"
elif [ -d /sys/class/drm ] && ls /sys/class/drm/*/device/vendor 2>/dev/null | xargs grep -ql "0x1002" 2>/dev/null; then
  _has_amd=true
  ok "AMD GPU detected"
elif [ "$OS" = "Darwin" ] && sysctl -n machdep.cpu.brand_string 2>/dev/null | grep -q "Apple"; then
  _has_metal=true
  CHIP="$(sysctl -n machdep.cpu.brand_string 2>/dev/null)"
  ok "Apple Silicon detected: ${CHIP} (Metal acceleration)"
else
  warn "No GPU detected — using CPU. llama3:8b will be slow (~1-3 tok/s)."
  warn "Consider phi3:mini for faster CPU inference."
fi

# ── Step 4: Pull the model ────────────────────────────────────────────────────
banner "Pulling model: ${DEFAULT_MODEL}"

# Check if already cached (via REST API — works regardless of CLI/Docker)
_model_exists() {
  curl -sf "${OLLAMA_HOST}/api/tags" 2>/dev/null \
    | python3 -c "import sys,json; ms=[m['name'] for m in json.load(sys.stdin).get('models',[])]; exit(0 if any(m.startswith('$1') for m in ms) else 1)" 2>/dev/null
}

if _model_exists "$DEFAULT_MODEL"; then
  ok "Model '${DEFAULT_MODEL}' is already cached — no download needed."
else
  info "Downloading model (this may take a while depending on your connection)…"
  info "Model size reference:"
  info "  phi3:mini          ~2.2 GB   (fastest, CPU-friendly)"
  info "  mistral:7b         ~4.1 GB   (balanced)"
  info "  llama3:8b          ~4.7 GB   (recommended default)"
  info "  qwen2.5-coder:7b   ~4.7 GB   (best for code projects)"
  info ""
  # Try CLI first (local or Docker), fall back to REST API
  if ! _ollama_cli pull "${DEFAULT_MODEL}" 2>/dev/null; then
    _api_pull "${DEFAULT_MODEL}" || die "Could not pull model. Is Ollama running at ${OLLAMA_HOST}?"
  fi
  ok "Model '${DEFAULT_MODEL}' ready."
fi

# ── Step 5: Verify the model works ───────────────────────────────────────────
banner "Smoke test"
info "Sending a test prompt to ${DEFAULT_MODEL}…"

SMOKE_RESPONSE="$(curl -sf "${OLLAMA_HOST}/api/generate" \
  -H "Content-Type: application/json" \
  -d "{\"model\":\"${DEFAULT_MODEL}\",\"prompt\":\"Reply with exactly one word: ready\",\"stream\":false}" \
  2>/dev/null | python3 -c "import sys,json; print(json.load(sys.stdin).get('response','').strip())" 2>/dev/null || echo "")"

if [ -n "$SMOKE_RESPONSE" ]; then
  ok "Model responded: \"${SMOKE_RESPONSE}\""
else
  warn "Smoke test got no response — Ollama may still be loading the model. Try again in a moment."
fi

# ── Step 6: Print setup instructions ─────────────────────────────────────────
banner "Setup complete"

# Figure out where the server is actually coming from
_SERVER_SOURCE="local binary"
if [ -n "$_DOCKER_CONTAINER" ]; then
  _SERVER_SOURCE="Docker container '${_DOCKER_CONTAINER}'"
fi

cat <<EOF

${G}${B}◉  Ollama server is running${R}
  ${B}URL :${R}  ${C}${OLLAMA_HOST}${R}
  ${B}Via :${R}  ${_SERVER_SOURCE}
  ${B}Model:${R}  ${C}${DEFAULT_MODEL}${R}

${B}Call the API directly:${R}
  ${C}# List models
  curl ${OLLAMA_HOST}/api/tags${R}

  ${C}# Generate a response
  curl ${OLLAMA_HOST}/api/generate \\
    -H 'Content-Type: application/json' \\
    -d '{"model":"${DEFAULT_MODEL}","prompt":"hello","stream":false}'${R}

  ${C}# Chat (multi-turn)
  curl ${OLLAMA_HOST}/api/chat \\
    -H 'Content-Type: application/json' \\
    -d '{"model":"${DEFAULT_MODEL}","messages":[{"role":"user","content":"hello"}]}'${R}

EOF

if [ -n "$_DOCKER_CONTAINER" ]; then
  cat <<EOF
${B}Manage the Docker container:${R}
  ${C}docker exec ${_DOCKER_CONTAINER} ollama list${R}          ${D}# see installed models${R}
  ${C}docker exec ${_DOCKER_CONTAINER} ollama pull mistral:7b${R}  ${D}# pull another model${R}
  ${C}docker logs ${_DOCKER_CONTAINER}${R}                       ${D}# view server logs${R}

EOF
fi

cat <<EOF
${B}Connect total-recall to this model:${R}

${C}  # Add to ~/.bashrc or ~/.zshrc:
  export TOTAL_RECALL_OLLAMA_MODEL=${DEFAULT_MODEL}
  export TOTAL_RECALL_OLLAMA_URL=${OLLAMA_HOST}${R}

${D}  Then reload:  source ~/.bashrc${R}

${B}Or set for this session only:${R}
  ${C}export TOTAL_RECALL_OLLAMA_MODEL=${DEFAULT_MODEL}
  export TOTAL_RECALL_OLLAMA_URL=${OLLAMA_HOST}${R}

${B}Run total-recall with Ollama:${R}
  ${C}total-recall search "your query"${R}             ${D}# HyDE search via Ollama${R}
  ${C}total-recall dream --once --ollama ${DEFAULT_MODEL}${R}  ${D}# dream cycle with Ollama${R}
  ${C}total-recall consolidate-llm --ollama ${DEFAULT_MODEL}${R} ${D}# LLM consolidation${R}

${B}Pull more models anytime:${R}
  ${C}ollama pull mistral:7b${R}              ${D}# if CLI installed locally${R}
  ${C}docker exec <container> ollama pull mistral:7b${R}   ${D}# if running in Docker${R}
  ${C}./scripts/ollama-setup.sh --list${R}    ${D}# list installed models${R}

${B}Model recommendations:${R}
  ${D}phi3:mini          2.2 GB  CPU-only / fastest${R}
  ${D}mistral:7b         4.1 GB  fast, good at code${R}
  ${D}llama3:8b          4.7 GB  best balance (default)${R}
  ${D}qwen2.5-coder:7b   4.7 GB  code-heavy projects${R}
  ${D}llama3:70b        40.0 GB  near-GPT-4 quality (big VRAM needed)${R}

EOF

# ── Step 7: Offer to write exports to shell profile ──────────────────────────
PROFILE_FILE=""
if [ -n "${BASH_VERSION:-}" ] && [ -f "$HOME/.bashrc" ]; then
  PROFILE_FILE="$HOME/.bashrc"
elif [ -n "${ZSH_VERSION:-}" ] && [ -f "$HOME/.zshrc" ]; then
  PROFILE_FILE="$HOME/.zshrc"
elif [ -f "$HOME/.profile" ]; then
  PROFILE_FILE="$HOME/.profile"
fi

if [ -n "$PROFILE_FILE" ]; then
  echo -e "  ${Y}Would you like to append the exports to ${PROFILE_FILE}? [y/N]${R} \c"
  read -r _ans </dev/tty 2>/dev/null || _ans=""
  case "$_ans" in
    [yY]|[yY][eE][sS])
      if grep -q "TOTAL_RECALL_OLLAMA_MODEL" "$PROFILE_FILE" 2>/dev/null; then
        warn "Exports already present in ${PROFILE_FILE} — skipping to avoid duplicates."
      else
        {
          echo ""
          echo "# total-recall: local Ollama LLM backend"
          echo "export TOTAL_RECALL_OLLAMA_MODEL=${DEFAULT_MODEL}"
          echo "export TOTAL_RECALL_OLLAMA_URL=${OLLAMA_HOST}"
        } >> "$PROFILE_FILE"
        ok "Exports written to ${PROFILE_FILE}"
        info "Run: source ${PROFILE_FILE}"
      fi
      ;;
    *)
      info "Skipped. Copy the exports above manually."
      ;;
  esac
fi
