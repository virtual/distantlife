#!/usr/bin/env bash
# Check, install, and pull the models used by the quest generation pipeline.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

INSTALL=0
SKIP_PULL=0

usage() {
  cat <<'EOF'
Usage: scripts/ollama-setup.sh [--install] [--skip-pull]

  --install    Install Ollama with the official installer if it is missing.
  --skip-pull  Do not pull the models listed in questgen.toml.
EOF
}

for arg in "$@"; do
  case "$arg" in
    --install) INSTALL=1 ;;
    --skip-pull) SKIP_PULL=1 ;;
    -h|--help) usage; exit 0 ;;
    *)
      echo "error: unknown argument: $arg" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if ! command -v curl >/dev/null 2>&1; then
  echo "error: curl is required" >&2
  exit 1
fi

if ! command -v ollama >/dev/null 2>&1; then
  if [[ "$INSTALL" -eq 1 ]]; then
    echo "Installing Ollama..."
    curl -fsSL https://ollama.com/install.sh | sh
  else
    echo "Ollama is not installed."
    echo "Run: scripts/ollama-setup.sh --install"
    exit 1
  fi
fi

if [[ -n "${PYTHON:-}" ]]; then
  PYTHON_BIN="$PYTHON"
elif [[ -x .venv/bin/python ]]; then
  PYTHON_BIN=.venv/bin/python
elif command -v python3 >/dev/null 2>&1; then
  PYTHON_BIN=python3
else
  echo "error: python3 is required to read questgen.toml" >&2
  exit 1
fi

BASE_URL="$("$PYTHON_BIN" -c 'from questgen.config import load_config; print(load_config().llm.base_url)')"
if [[ -z "$BASE_URL" ]]; then
  echo "error: could not determine the Ollama base URL" >&2
  exit 1
fi

if ! curl -fsS --max-time 5 "${BASE_URL}/api/tags" >/dev/null 2>&1; then
  echo "Ollama API is not reachable at ${BASE_URL}."
  echo "Start it with: ollama serve"
  echo "Then re-run this script."
  exit 1
fi

if command -v nvidia-smi >/dev/null 2>&1; then
  GPU_INFO="$(nvidia-smi --query-gpu=name,memory.total --format=csv,noheader 2>/dev/null | head -n 1 || true)"
  if [[ -n "$GPU_INFO" ]]; then
    echo "GPU: $GPU_INFO"
  else
    echo "warning: nvidia-smi is present but did not report a GPU; Ollama will use CPU"
  fi
else
  echo "warning: nvidia-smi not found; Ollama will use CPU"
fi

if [[ "$SKIP_PULL" -eq 0 ]]; then
  mapfile -t MODELS < <("$PYTHON_BIN" -c 'from questgen.config import load_config; print("\n".join(load_config().models.required()))')

  for model in "${MODELS[@]}"; do
    [[ -z "$model" ]] && continue
    echo "Pulling $model..."
    ollama pull "$model"
  done
fi

echo
echo "Ollama is ready."
echo "Recommended shell settings:"
echo "  export OLLAMA_KEEP_ALIVE=30m"
echo "  export OLLAMA_MAX_LOADED_MODELS=1"
echo "  export OLLAMA_NUM_PARALLEL=1"
echo "  export OLLAMA_FLASH_ATTENTION=1"
echo "  export OLLAMA_KV_CACHE_TYPE=q8_0"
echo
echo "Run: scripts/questgen doctor"
