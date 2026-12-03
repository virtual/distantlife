#!/usr/bin/env python3
"""Create, validate, and back up SQLite databases for Distant Life.

The project no longer depends on a committed database or on replaying the
historical migrations.  ``schema_current.sql`` is a structure-only snapshot of
the canonical schema, and ``tests/fixtures/min_seed.sql`` provides the small,
deterministic data set used by the test suite.

Typical use::

    python scripts/db_init.py init --db /tmp/distantlife_test.db \
        --seed tests/fixtures/min_seed.sql
    python scripts/db_init.py validate --db /tmp/distantlife_test.db --require-seed
    python scripts/db_init.py backup --db distantlife.db --out .local/backups/
    python scripts/db_init.py dump-schema --db distantlife.db --out schema_current.sql

The ``init`` command refuses to replace a database that is not a disposable
test path (for example ``distantlife.db``) unless the caller explicitly opts in
with ``--allow-dev-db``.  This keeps an accidental agent command from wiping a
developer's working database.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SCHEMA = ROOT / "schema_current.sql"
DEFAULT_SEED = ROOT / "tests" / "fixtures" / "min_seed.sql"

# Databases that hold real developer data.  Never replace these by accident.
DEV_DB_NAMES = {"distantlife.db", "distantlife_local.db", "distantlifebk.db"}

# The archived tables are historical artifacts from the lemma cutover.  A fresh
# database should not contain them.
ARCHIVED_MARKER = "_old_archived_"

REQUIRED_TABLES = (
    "languages",
    "word_type",
    "pet_types",
    "word_sets",
    "lemma",
    "lemma_form",
    "sense",
    "sense_translation",
    "set_item",
    "users",
    "pets",
    "owners",
    "user_pet_unlocks",
    "user_completed_episodes",
)

TYPE_ORDER = {"table": 0, "index": 1, "trigger": 2, "view": 3}


class DbInitError(RuntimeError):
    """Raised for user-facing setup errors."""


def _connect(db_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    return connection


def _sqlite_master_rows(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    rows = connection.execute(
        """
        SELECT type, name, sql
        FROM sqlite_master
        WHERE type IN ('table', 'index', 'trigger', 'view')
          AND name NOT LIKE 'sqlite_%'
          AND sql IS NOT NULL
        """
    ).fetchall()
    rows = [row for row in rows if ARCHIVED_MARKER not in row["name"]]
    return sorted(rows, key=lambda row: (TYPE_ORDER.get(row["type"], 9), row["name"]))


def _read_sql(path: Path) -> str:
    if not path.is_file():
        raise DbInitError(f"SQL file not found: {path}")
    return path.read_text(encoding="utf-8")


def _check_target(db_path: Path, allow_dev_db: bool) -> None:
    if db_path.name in DEV_DB_NAMES and not allow_dev_db:
        raise DbInitError(
            f"refusing to replace {db_path.name!r}; pass --allow-dev-db only if "
            "you are certain you want to discard that database"
        )


def init_db(
    db_path: Path,
    schema_path: Path = DEFAULT_SCHEMA,
    seed_path: Path | None = DEFAULT_SEED,
    force: bool = False,
    allow_dev_db: bool = False,
) -> None:
    db_path = db_path.resolve()
    _check_target(db_path, allow_dev_db)

    if db_path.exists() and not force:
        raise DbInitError(f"{db_path} already exists; pass --force to replace it")

    if db_path.exists():
        db_path.unlink()

    db_path.parent.mkdir(parents=True, exist_ok=True)
    schema_sql = _read_sql(schema_path)
    seed_sql = _read_sql(seed_path) if seed_path is not None else None

    connection = _connect(db_path)
    try:
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.executescript(schema_sql)
        if seed_sql is not None:
            connection.executescript(seed_sql)
        connection.commit()
        validate_db(connection, require_seed=seed_sql is not None)
    finally:
        connection.close()

    print(f"initialized {db_path}")
    if seed_path is not None:
        print(f"seeded from {seed_path}")


def _validate_pos_integrity(connection: sqlite3.Connection) -> None:
    """Check that POS labels and references are internally consistent."""
    empty = connection.execute(
        "SELECT COUNT(*) FROM word_type WHERE type IS NULL OR trim(type) = ''"
    ).fetchone()[0]
    if empty:
        raise DbInitError("word_type contains empty labels")

    duplicates = connection.execute(
        """
        SELECT lower(trim(type)) AS label, COUNT(*) AS count
        FROM word_type
        GROUP BY lower(trim(type))
        HAVING COUNT(*) > 1
        """
    ).fetchall()
    if duplicates:
        labels = ", ".join(row["label"] for row in duplicates)
        raise DbInitError(f"duplicate word_type labels: {labels}")

    orphan_lemmas = connection.execute(
        """
        SELECT COUNT(*)
        FROM lemma l
        LEFT JOIN word_type wt ON wt.id = l.pos_id
        WHERE l.pos_id IS NOT NULL AND wt.id IS NULL
        """
    ).fetchone()[0]
    orphan_senses = connection.execute(
        """
        SELECT COUNT(*)
        FROM sense s
        LEFT JOIN word_type wt ON wt.id = s.part_of_speech
        WHERE s.part_of_speech IS NOT NULL AND wt.id IS NULL
        """
    ).fetchone()[0]
    if orphan_lemmas or orphan_senses:
        raise DbInitError(
            "word_type references are missing: "
            f"{orphan_lemmas} lemma row(s), {orphan_senses} sense row(s)"
        )

    drift = connection.execute(
        """
        SELECT COUNT(*)
        FROM lemma l
        JOIN sense s ON s.lemma_id = l.id AND s.is_primary = 1
        WHERE l.pos_id IS NOT s.part_of_speech
        """
    ).fetchone()[0]
    if drift:
        raise DbInitError(
            f"{drift} lemma row(s) disagree with their primary sense POS"
        )


def validate_db(connection: sqlite3.Connection, require_seed: bool = False) -> None:
    tables = {
        row["name"]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    missing = [table for table in REQUIRED_TABLES if table not in tables]
    if missing:
        raise DbInitError("missing required tables: " + ", ".join(missing))

    integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
    if integrity != "ok":
        raise DbInitError(f"sqlite integrity_check failed: {integrity}")

    _validate_pos_integrity(connection)

    if require_seed:
        languages = {
            row["charcode"]
            for row in connection.execute("SELECT charcode FROM languages")
        }
        if not {"en", "he"}.issubset(languages):
            raise DbInitError(
                "seed is incomplete: expected English and Hebrew language rows"
            )

        word_sets = connection.execute("SELECT COUNT(*) FROM word_sets").fetchone()[0]
        set_items = connection.execute("SELECT COUNT(*) FROM set_item").fetchone()[0]
        if word_sets < 1 or set_items < 1:
            raise DbInitError(
                "seed is incomplete: expected at least one word set with items"
            )

        pet_types = {
            row["id"]
            for row in connection.execute("SELECT id FROM pet_types")
        }
        if not {1, 10}.issubset(pet_types):
            raise DbInitError(
                "seed is incomplete: expected pet_types 1 (Dragon) and 10 (Faun)"
            )


def validate_path(db_path: Path, require_seed: bool = False) -> None:
    db_path = db_path.resolve()
    if not db_path.is_file():
        raise DbInitError(f"database not found: {db_path}")

    connection = _connect(db_path)
    try:
        validate_db(connection, require_seed=require_seed)
        counts = {
            "languages": connection.execute("SELECT COUNT(*) FROM languages").fetchone()[0],
            "word_sets": connection.execute("SELECT COUNT(*) FROM word_sets").fetchone()[0],
            "set_items": connection.execute("SELECT COUNT(*) FROM set_item").fetchone()[0],
            "lemmas": connection.execute("SELECT COUNT(*) FROM lemma").fetchone()[0],
            "users": connection.execute("SELECT COUNT(*) FROM users").fetchone()[0],
        }
    finally:
        connection.close()

    print(f"validated {db_path}")
    for name, count in counts.items():
        print(f"  {name}: {count}")


def backup_db(db_path: Path, out_path: Path) -> None:
    db_path = db_path.resolve()
    out_path = out_path.resolve()
    if not db_path.is_file():
        raise DbInitError(f"database not found: {db_path}")
    if out_path.exists():
        raise DbInitError(f"backup target already exists: {out_path}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    source = sqlite3.connect(db_path)
    destination = sqlite3.connect(out_path)
    try:
        source.backup(destination)
    finally:
        destination.close()
        source.close()

    print(f"backed up {db_path} -> {out_path}")


def dump_schema(db_path: Path, out_path: Path) -> None:
    db_path = db_path.resolve()
    if not db_path.is_file():
        raise DbInitError(f"database not found: {db_path}")

    connection = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        rows = _sqlite_master_rows(connection)
    finally:
        connection.close()

    lines = [
        "-- Canonical Distant Life schema (structure only).",
        f"-- Generated from: {db_path.name}",
        "-- Regenerate with: python scripts/db_init.py dump-schema --db <db> --out schema_current.sql",
        "--",
        "-- Archived tables from the lemma cutover are intentionally excluded.",
        "",
    ]
    for row in rows:
        sql = (row["sql"] or "").strip()
        if not sql:
            continue
        lines.append(sql.rstrip(";") + ";")
        lines.append("")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    print(f"wrote {out_path} ({len(rows)} objects)")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    init_parser = subparsers.add_parser("init", help="create a database from schema + seed")
    init_parser.add_argument("--db", type=Path, required=True)
    init_parser.add_argument("--schema", type=Path, default=DEFAULT_SCHEMA)
    init_parser.add_argument(
        "--seed",
        type=Path,
        default=DEFAULT_SEED,
        help="seed SQL file; pass --no-seed for an empty schema",
    )
    init_parser.add_argument("--no-seed", action="store_true")
    init_parser.add_argument("--force", action="store_true")
    init_parser.add_argument(
        "--allow-dev-db",
        action="store_true",
        help="allow replacing a known developer database (dangerous)",
    )

    validate_parser = subparsers.add_parser("validate", help="check schema and optional seed")
    validate_parser.add_argument("--db", type=Path, required=True)
    validate_parser.add_argument("--require-seed", action="store_true")

    backup_parser = subparsers.add_parser("backup", help="copy a database safely")
    backup_parser.add_argument("--db", type=Path, required=True)
    backup_parser.add_argument("--out", type=Path, required=True)

    dump_parser = subparsers.add_parser(
        "dump-schema", help="write a structure-only schema snapshot"
    )
    dump_parser.add_argument("--db", type=Path, required=True)
    dump_parser.add_argument("--out", type=Path, required=True)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    try:
        if args.command == "init":
            seed = None if args.no_seed else args.seed
            init_db(
                args.db,
                schema_path=args.schema,
                seed_path=seed,
                force=args.force,
                allow_dev_db=args.allow_dev_db,
            )
        elif args.command == "validate":
            validate_path(args.db, require_seed=args.require_seed)
        elif args.command == "backup":
            backup_db(args.db, args.out)
        elif args.command == "dump-schema":
            dump_schema(args.db, args.out)
        else:  # pragma: no cover - argparse enforces this
            raise DbInitError(f"unknown command: {args.command}")
    except (DbInitError, sqlite3.Error) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
