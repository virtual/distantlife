#!/usr/bin/env bash
# Run the Distant Life test suite against a disposable database.
#
# No Redis is required: sessions use the filesystem backend and the rate
# limiter uses in-process memory.  Production defaults are unchanged.
#
# Usage:
#   bash scripts/test.sh          # full suite
#   bash scripts/test.sh --fast   # database-free validation tests only
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if [[ -n "${PYTHON:-}" ]]; then
  PYTHON_BIN="$PYTHON"
elif [[ -x .venv/bin/python ]]; then
  PYTHON_BIN=.venv/bin/python
elif [[ -x .venv/Scripts/python.exe ]]; then
  PYTHON_BIN=.venv/Scripts/python.exe
elif command -v python3 >/dev/null 2>&1; then
  PYTHON_BIN=python3
elif command -v python >/dev/null 2>&1; then
  PYTHON_BIN=python
else
  echo "error: python3/python not found on PATH" >&2
  exit 1
fi

MODE="full"
if [[ "${1:-}" == "--fast" ]]; then
  MODE="fast"
  shift
fi
if [[ $# -gt 0 ]]; then
  echo "error: unknown argument: $1" >&2
  exit 2
fi

mkdir -p .local
TEST_DB="${TEST_DB_PATH:-.local/distantlife_test_$$.db}"
case "$(basename "$TEST_DB")" in
  distantlife.db|distantlife_local.db|distantlifebk.db)
    echo "error: TEST_DB_PATH must not point at a developer database" >&2
    exit 1
    ;;
esac
cleanup() {
  rm -f "$TEST_DB" "$TEST_DB-wal" "$TEST_DB-shm"
}
trap cleanup EXIT
cleanup

"$PYTHON_BIN" scripts/db_init.py init --db "$TEST_DB" --seed tests/fixtures/min_seed.sql

export SQLITE_DB_PATH="$TEST_DB"
export FLASK_ENV=testing
export SECRET_KEY=test-only-secret
export SESSION_TYPE=filesystem
export RATELIMIT_STORAGE_URI=memory://
export RATELIMIT_ENABLED=0
export DISTANTLIFE_VOCAB_LOG=off

if [[ "$MODE" == "fast" ]]; then
  echo "Running fast tests (no Flask app or Redis)..."
  "$PYTHON_BIN" -m unittest -v \
    tests.test_questgen_config \
    tests.test_questgen_doctor \
    tests.test_questgen_validate \
    tests.test_questgen_content \
    tests.test_questgen_content_validate \
    tests.test_questgen_vocabulary \
    tests.test_questgen_english \
    tests.test_questgen_english_cli \
    tests.test_questgen_hebrew \
    tests.test_questgen_hebrew_cli \
    tests.test_questgen_summary \
    tests.test_questgen_summary_cli \
    tests.test_questgen_quiz \
    tests.test_questgen_quiz_cli \
    tests.test_questgen_jobs \
    tests.test_questgen_worker \
    tests.test_questgen_admin_routes \
    tests.test_questgen_publish \
    tests.test_quest_content_schema \
    tests.test_translations \
    tests.test_migration_report \
    tests.test_vocab_importer \
    tests.test_pos
else
  echo "Running full test suite against $TEST_DB..."
  "$PYTHON_BIN" -m unittest discover -s tests -t . -p "test_*.py" -v
fi
