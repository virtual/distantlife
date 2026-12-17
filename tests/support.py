"""Test-suite bootstrap.

Import this module **before** importing ``application``/``connections`` so the
isolated database path and Redis-free session/rate-limit settings are in place
when those modules read the environment.

Running the suite through ``scripts/test.sh`` normally provides
``SQLITE_DB_PATH`` already.  Running a test module directly (for example
``python -m unittest tests.test_quest_routes``) creates a disposable database
from ``schema_current.sql`` plus ``tests/fixtures/min_seed.sql`` instead.
"""

from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from werkzeug.security import generate_password_hash

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "schema_current.sql"
SEED_PATH = ROOT / "tests" / "fixtures" / "min_seed.sql"
DB_INIT = ROOT / "scripts" / "db_init.py"

# Never let the test harness write to a developer's real database.
DEV_DB_NAMES = {"distantlife.db", "distantlife_local.db", "distantlifebk.db"}

_created_dir: Path | None = None


def _resolve_db_path() -> Path:
    configured = (os.environ.get("SQLITE_DB_PATH") or "").strip()
    if configured:
        path = Path(configured).expanduser().resolve()
        if path.name in DEV_DB_NAMES and path.parent == ROOT:
            raise RuntimeError(
                "SQLITE_DB_PATH points at the developer database; "
                "use scripts/test.sh or an explicit temporary path instead"
            )
        return path

    global _created_dir
    _created_dir = Path(tempfile.mkdtemp(prefix="distantlife-tests-"))
    return _created_dir / "test.db"


def _configure_environment(db_path: Path) -> None:
    os.environ["SQLITE_DB_PATH"] = str(db_path)

    # Force the test-only backends even if the developer's shell exports
    # production settings (for example FLASK_ENV=production).
    os.environ["SESSION_TYPE"] = "filesystem"
    os.environ["RATELIMIT_STORAGE_URI"] = "memory://"
    if os.environ.get("DISTANTLIFE_TEST_RATELIMIT") == "1":
        # Used by the rate-limit behavior test, which starts a fresh process.
        os.environ["RATELIMIT_ENABLED"] = "1"
    else:
        os.environ["RATELIMIT_ENABLED"] = "0"
    os.environ["DISTANTLIFE_VOCAB_LOG"] = "off"
    os.environ["FLASK_ENV"] = "testing"
    os.environ["SECRET_KEY"] = "test-only-secret"


def _ensure_database(db_path: Path) -> None:
    if db_path.is_file() and db_path.stat().st_size > 0:
        return

    command = [
        sys.executable,
        str(DB_INIT),
        "init",
        "--db",
        str(db_path),
        "--schema",
        str(SCHEMA_PATH),
        "--seed",
        str(SEED_PATH),
    ]
    if db_path.exists():
        command.append("--force")
    subprocess.run(command, cwd=ROOT, check=True)


def _cleanup() -> None:
    if _created_dir is not None:
        shutil.rmtree(_created_dir, ignore_errors=True)


DB_PATH = _resolve_db_path()
# Hash once per test process instead of once per created test user.
PASSWORD_HASH = generate_password_hash("ValidPassword123!")
_configure_environment(DB_PATH)
_ensure_database(DB_PATH)
atexit.register(_cleanup)

__all__ = ["DB_PATH", "PASSWORD_HASH"]
