#!/usr/bin/env python3
"""Backfill legacy pet gender values and print a migration report.

Existing pets may still have ``neutral`` (or another legacy value) after the
gender rollout.  This command assigns every such pet a deterministic valid
gender:

1. keep ``male``/``female`` values as-is;
2. use ``pet_types.default_gender`` when it is ``male`` or ``female``;
3. otherwise use pet ID parity, with even IDs becoming ``female``.

The command is idempotent.  Use ``--dry-run`` to preview the report without
changing the database, or ``--report`` to write the report as JSON.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "distantlife.db"
VALID_GENDERS = ("male", "female")


def normalize_gender_value(gender):
    """Return a lower-case valid gender, or ``None`` for a legacy value."""
    if isinstance(gender, str):
        normalized = gender.strip().lower()
        if normalized in VALID_GENDERS:
            return normalized
    return None


def deterministic_gender(pet_id, default_gender=None):
    """Return the replacement gender for a legacy pet."""
    normalized_default = normalize_gender_value(default_gender)
    if normalized_default is not None:
        return normalized_default
    try:
        numeric_id = int(pet_id)
    except (TypeError, ValueError):
        numeric_id = 0
    return "female" if numeric_id % 2 == 0 else "male"


def migrate_pet_genders(connection, dry_run=False):
    """Assign valid genders to legacy pets and return the change report."""
    rows = connection.execute(
        """
        SELECT p.id, p.name, p.gender, pt.default_gender
        FROM pets p
        LEFT JOIN pet_types pt ON pt.id = p.type
        ORDER BY p.id
        """
    ).fetchall()

    report = []
    for row in rows:
        old_gender = row["gender"]
        normalized_old = normalize_gender_value(old_gender)
        if normalized_old is not None:
            new_gender = normalized_old
            if old_gender == new_gender:
                continue
        else:
            new_gender = deterministic_gender(row["id"], row["default_gender"])

        report.append(
            {
                "pet_id": int(row["id"]),
                "name": row["name"],
                "old_gender": old_gender,
                "new_gender": new_gender,
            }
        )
        if not dry_run:
            connection.execute(
                "UPDATE pets SET gender = ? WHERE id = ?",
                (new_gender, row["id"]),
            )

    if not dry_run and report:
        connection.commit()

    return report


def _connect(db_path):
    if not Path(db_path).is_file():
        raise SystemExit(f"database not found: {db_path}")
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    return connection


def _print_report(report, dry_run):
    verb = "Would change" if dry_run else "Changed"
    print(f"{verb} {len(report)} pet(s)")
    for entry in report:
        print(
            f"  {entry['pet_id']}: {entry['name']!r} "
            f"{entry['old_gender']!r} -> {entry['new_gender']!r}"
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db",
        default=os.environ.get("SQLITE_DB_PATH", str(DEFAULT_DB)),
        help="SQLite database path (default: SQLITE_DB_PATH or distantlife.db)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report planned changes without writing them",
    )
    parser.add_argument(
        "--report",
        help="write the change report as JSON to this path",
    )
    args = parser.parse_args(argv)

    connection = _connect(args.db)
    try:
        report = migrate_pet_genders(connection, dry_run=args.dry_run)
    finally:
        connection.close()

    _print_report(report, args.dry_run)
    if args.report:
        report_path = Path(args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"report written to {report_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
