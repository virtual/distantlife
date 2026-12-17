import sqlite3
import unittest

import tests.support  # noqa: F401  (provides an isolated SQLITE_DB_PATH)
from application import app
from helpers import (
    choose_pet_gender,
    get_pet_gender_icon_class,
    get_pet_gender_label,
    normalize_pet_gender,
)
from scripts.migrate_pet_gender import (
    deterministic_gender,
    migrate_pet_genders,
)


class PetGenderHelperTestCase(unittest.TestCase):
    def test_normalize_keeps_valid_genders(self):
        self.assertEqual("male", normalize_pet_gender("male"))
        self.assertEqual("female", normalize_pet_gender("female"))

    def test_normalize_falls_back_to_male_for_legacy_values(self):
        self.assertEqual("male", normalize_pet_gender("neutral"))
        self.assertEqual("male", normalize_pet_gender(""))
        self.assertEqual("male", normalize_pet_gender(None))

    def test_choose_pet_gender_uses_valid_defaults(self):
        self.assertEqual("male", choose_pet_gender("male"))
        self.assertEqual("female", choose_pet_gender("female"))
        self.assertIn(choose_pet_gender("random"), {"male", "female"})
        self.assertIn(choose_pet_gender(None), {"male", "female"})

    def test_gender_label_and_icon_render_only_male_or_female(self):
        with app.test_request_context("/"):
            self.assertEqual("Male", get_pet_gender_label("male"))
            self.assertEqual("Female", get_pet_gender_label("female"))
            self.assertEqual("Male", get_pet_gender_label("neutral"))
        self.assertEqual("fa fa-solid fa-mars", get_pet_gender_icon_class("male"))
        self.assertEqual("fa fa-solid fa-venus", get_pet_gender_icon_class("female"))
        self.assertEqual("fa fa-solid fa-mars", get_pet_gender_icon_class("neutral"))
        self.assertNotIn("genderless", get_pet_gender_icon_class("neutral"))


class PetGenderMigrationTestCase(unittest.TestCase):
    def _connection(self):
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        connection.executescript(
            """
            CREATE TABLE pet_types (
                id INTEGER PRIMARY KEY,
                default_gender TEXT
            );
            CREATE TABLE pets (
                id INTEGER PRIMARY KEY,
                type INTEGER,
                name TEXT,
                gender TEXT
            );
            """
        )
        connection.executemany(
            "INSERT INTO pet_types (id, default_gender) VALUES (?, ?)",
            [
                (1, "female"),
                (2, "random"),
                (3, "male"),
            ],
        )
        return connection

    def test_deterministic_gender_prefers_type_default_then_id_parity(self):
        self.assertEqual("female", deterministic_gender(2, "female"))
        self.assertEqual("male", deterministic_gender(2, "male"))
        self.assertEqual("female", deterministic_gender(2, "random"))
        self.assertEqual("female", deterministic_gender(4, None))
        self.assertEqual("male", deterministic_gender(5, None))
        self.assertEqual("male", deterministic_gender(3, None))

    def test_migration_backfills_legacy_pets_and_reports_changes(self):
        connection = self._connection()
        try:
            connection.executemany(
                "INSERT INTO pets (id, type, name, gender) VALUES (?, ?, ?, ?)",
                [
                    (1, 1, "From type", "neutral"),
                    (2, 2, "Even id", "neutral"),
                    (3, 3, "Already valid", "male"),
                    (4, 2, "Uppercase", "FEMALE"),
                ],
            )

            report = migrate_pet_genders(connection)

            self.assertEqual(
                [
                    {
                        "pet_id": 1,
                        "name": "From type",
                        "old_gender": "neutral",
                        "new_gender": "female",
                    },
                    {
                        "pet_id": 2,
                        "name": "Even id",
                        "old_gender": "neutral",
                        "new_gender": "female",
                    },
                    {
                        "pet_id": 4,
                        "name": "Uppercase",
                        "old_gender": "FEMALE",
                        "new_gender": "female",
                    },
                ],
                report,
            )
            genders = {
                row["id"]: row["gender"]
                for row in connection.execute("SELECT id, gender FROM pets")
            }
            self.assertEqual({1: "female", 2: "female", 3: "male", 4: "female"}, genders)
        finally:
            connection.close()

    def test_migration_dry_run_does_not_write(self):
        connection = self._connection()
        try:
            connection.execute(
                "INSERT INTO pets (id, type, name, gender) VALUES (1, 2, 'Pet', 'neutral')"
            )

            report = migrate_pet_genders(connection, dry_run=True)

            self.assertEqual(1, len(report))
            stored = connection.execute("SELECT gender FROM pets WHERE id = 1").fetchone()["gender"]
            self.assertEqual("neutral", stored)
        finally:
            connection.close()

    def test_migration_is_idempotent(self):
        connection = self._connection()
        try:
            connection.execute(
                "INSERT INTO pets (id, type, name, gender) VALUES (1, 2, 'Pet', 'neutral')"
            )
            self.assertEqual(1, len(migrate_pet_genders(connection)))
            self.assertEqual([], migrate_pet_genders(connection))
        finally:
            connection.close()


if __name__ == "__main__":
    unittest.main()
