import tempfile
import unittest
from pathlib import Path

import database as db


class CharacteristicDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test.db"
        self.conn = db.connect(str(self.db_path))

    def tearDown(self):
        self.conn.close()
        self.temp_dir.cleanup()

    def test_schema_migration_creates_characteristic_tables(self):
        version = self.conn.execute(
            "SELECT MAX(version) FROM schema_migrations"
        ).fetchone()[0]
        self.assertEqual(version, 6)
        tables = {
            row["name"]
            for row in self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        self.assertIn("user_characteristics", tables)
        self.assertIn("characteristic_gives", tables)

    def test_regular_user_has_one_characteristic_per_week(self):
        args = dict(
            giver_id=10, target_id=20, trait_key="воздухан", delta=1,
            is_admin=False, week_key="2026-11-23",
            regular_weekly_limit=1, now=1795600000,
        )
        self.assertEqual(db.give_characteristic(self.conn, **args), "applied")
        args["target_id"] = 21
        self.assertEqual(db.give_characteristic(self.conn, **args), "weekly_limit")
        self.assertEqual(
            db.get_user_characteristics(self.conn, 20),
            {"воздухан": 1},
        )
        self.assertEqual(db.get_user_characteristics(self.conn, 21), {})

    def test_admin_is_not_limited(self):
        for target_id in (20, 21, 22):
            result = db.give_characteristic(
                self.conn, giver_id=1, target_id=target_id,
                trait_key="воздухан", delta=1, is_admin=True,
                week_key="2026-11-23", regular_weekly_limit=1,
                now=1795600000,
            )
            self.assertEqual(result, "applied")

    def test_negative_characteristic_updates_score(self):
        result = db.give_characteristic(
            self.conn, giver_id=10, target_id=20,
            trait_key="воздухан", delta=-1, is_admin=True,
            week_key="2026-11-23", regular_weekly_limit=1,
            now=1795600000,
        )
        self.assertEqual(result, "applied")
        self.assertEqual(
            db.get_user_characteristics(self.conn, 20),
            {"воздухан": -1},
        )


if __name__ == "__main__":
    unittest.main()
