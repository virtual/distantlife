#!/usr/bin/env bash
# Bootstrap a Linux/WSL (or Windows Git Bash) development environment.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if [[ -n "${PYTHON:-}" ]]; then
  BASE_PYTHON="$PYTHON"
elif command -v python3 >/dev/null 2>&1; then
  BASE_PYTHON=python3
elif command -v python >/dev/null 2>&1; then
  BASE_PYTHON=python
else
  echo "error: python3/python not found on PATH" >&2
  exit 1
fi

if [[ ! -d .venv ]]; then
  echo "Creating .venv with $BASE_PYTHON..."
  "$BASE_PYTHON" -m venv .venv
fi

if [[ -x .venv/bin/python ]]; then
  VENV_PYTHON=.venv/bin/python
elif [[ -x .venv/Scripts/python.exe ]]; then
  VENV_PYTHON=.venv/Scripts/python.exe
else
  echo "error: could not find the Python executable inside .venv" >&2
  exit 1
fi

echo "Installing Python dependencies..."
"$VENV_PYTHON" -m pip install --upgrade pip
"$VENV_PYTHON" -m pip install -r requirements-dev.txt

if command -v npm >/dev/null 2>&1; then
  echo "Installing frontend dependencies..."
  if ! npm ci; then
    echo "warning: npm ci failed; falling back to npm install" >&2
    npm install || echo "warning: npm install failed; SCSS build commands may not work" >&2
  fi
else
  echo "warning: npm not found; skipping SCSS dependencies" >&2
fi

mkdir -p .local
if [[ ! -f .local/dev.db ]]; then
  echo "Creating a clean development database at .local/dev.db..."
  "$VENV_PYTHON" scripts/db_init.py init --db .local/dev.db --seed tests/fixtures/min_seed.sql
fi

if command -v redis-cli >/dev/null 2>&1; then
  if ! redis-cli ping >/dev/null 2>&1; then
    echo "warning: Redis is installed but not responding; start redis-server for the default session backend" >&2
  fi
else
  echo "note: Redis is not installed. Local development can run without it:"
  echo "      export SESSION_TYPE=filesystem RATELIMIT_STORAGE_URI=memory://"
fi

echo
echo "Bootstrap complete."
echo "  Activate:  source .venv/bin/activate   # Windows Git Bash: source .venv/Scripts/activate"
echo "  Test:      bash scripts/test.sh"
echo "  Lint:      ruff check ."
echo "  Dev DB:    SQLITE_DB_PATH=.local/dev.db flask --app application run"
