import sqlite3
import tempfile
import unittest
from datetime import date, datetime, time, timedelta
from pathlib import Path

import config
import database as db


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(str(Path(self.tmp.name) / "test.db"))

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_atomic_recovers_after_failed_transaction(self):
        with self.assertRaises(RuntimeError):
            with db.atomic(self.conn):
                self.conn.execute("INSERT INTO inbox(event_key,payload,created_at) VALUES ('failed','{}',1)")
                raise RuntimeError("simulated failure")
        self.assertFalse(self.conn.in_transaction)
        db.store_inbox(self.conn, 'next', {}, now=2)
        self.assertEqual(self.conn.execute("SELECT event_key FROM inbox").fetchone()[0], 'next')

    def test_first_message_is_allowed(self):
        result = db.register_message(self.conn, 1, 2, now=1000)
        self.assertFalse(result["should_mute"])

    def test_second_message_within_ten_minutes_is_muted(self):
        db.register_message(self.conn, 1, 2, now=1000)
        result = db.register_message(self.conn, 1, 2, now=1001)
        self.assertTrue(result["should_mute"])
        self.assertFalse(result["already_muted"])

    def test_message_after_ten_minutes_is_allowed(self):
        db.register_message(self.conn, 1, 2, now=1000)
        result = db.register_message(self.conn, 1, 2, now=1600)
        self.assertFalse(result["should_mute"])

    def test_muted_user_stays_muted(self):
        db.register_message(self.conn, 1, 2, now=1000)
        db.register_message(self.conn, 1, 2, now=1001)
        result = db.register_message(self.conn, 1, 2, now=1002)
        self.assertTrue(result["already_muted"])

    def test_daily_message_and_mute_stats(self):
        timestamp = 1_760_000_000
        db.record_message(self.conn, 10, timestamp)
        db.record_message(self.conn, 10, timestamp)
        db.record_message(self.conn, 20, timestamp)
        db.record_mute(self.conn, 10, timestamp)

        local_date = __import__("datetime").datetime.fromtimestamp(
            timestamp, __import__("config").CHAT_TZ
        ).date()
        stats = db.get_daily_stats(self.conn, local_date)

        self.assertEqual(stats["messages"], 3)
        self.assertEqual(stats["mutes"], 1)
        self.assertEqual(stats["photos"], 0)
        self.assertEqual(stats["videos"], 0)
        self.assertEqual(stats["music"], 0)
        self.assertEqual(stats["voices"], 0)
        self.assertEqual(stats["top_users"][0], (10, 2))

    def test_daily_stats_includes_media_columns(self):
        timestamp = 1_760_000_000
        db.record_message(
            self.conn,
            10,
            timestamp,
            {"image": 2, "video": 3, "audio": 4, "voice": 5},
        )

        local_date = __import__("datetime").datetime.fromtimestamp(
            timestamp, __import__("config").CHAT_TZ
        ).date()
        stats = db.get_daily_stats(self.conn, local_date)

        self.assertEqual(
            {
                "photos": stats["photos"],
                "videos": stats["videos"],
                "music": stats["music"],
                "voices": stats["voices"],
            },
            {"photos": 2, "videos": 3, "music": 4, "voices": 5},
        )

    def test_daily_active_users_and_activity_vs_previous_seven_days(self):
        stat_date = date(2026, 10, 9)
        for days_ago in range(1, 8):
            timestamp = int(datetime.combine(
                stat_date - timedelta(days=days_ago), time(12), config.CHAT_TZ
            ).timestamp())
            for index in range(10):
                db.record_message(self.conn, 10 + index % 2, timestamp)

        today = int(datetime.combine(stat_date, time(12), config.CHAT_TZ).timestamp())
        for _ in range(13):
            db.record_message(self.conn, 10, today)
        for _ in range(2):
            db.record_message(self.conn, 20, today)
        db.record_mute(self.conn, 30, today)

        stats = db.get_daily_stats(self.conn, stat_date)

        self.assertEqual(stats["active_users"], 2)
        self.assertEqual(stats["activity_average_messages"], 10)
        self.assertEqual(stats["activity_percent"], 150)

    def test_activity_percent_is_unavailable_without_historical_messages(self):
        stat_date = date(2026, 10, 9)
        timestamp = int(datetime.combine(stat_date, time(12), config.CHAT_TZ).timestamp())
        db.record_message(self.conn, 10, timestamp)

        stats = db.get_daily_stats(self.conn, stat_date)

        self.assertEqual(stats["active_users"], 1)
        self.assertIsNone(stats["activity_percent"])

    def test_daily_chat_records_are_saved_only_when_beaten(self):
        first_day = date(2026, 10, 1)
        first_timestamp = int(datetime.combine(first_day, time(12), config.CHAT_TZ).timestamp())
        db.record_message(self.conn, 10, first_timestamp)
        db.record_message(self.conn, 20, first_timestamp)
        self.assertEqual(
            db.record_daily_chat_stats(self.conn, first_day),
            {"active_users": 2, "daily_messages": 2},
        )

        second_day = first_day + timedelta(days=1)
        second_timestamp = int(datetime.combine(second_day, time(12), config.CHAT_TZ).timestamp())
        for user_id in (10, 20, 30):
            for _ in range(14 // 3 + (user_id == 10)):
                db.record_message(self.conn, user_id, second_timestamp)
        records = db.record_daily_chat_stats(self.conn, second_day)

        self.assertEqual(records["active_users"], 3)
        self.assertEqual(records["daily_messages"], 13)
        self.assertEqual(db.record_daily_chat_stats(self.conn, second_day), {})

    def test_record_migration_backfills_existing_daily_history(self):
        first_day = date(2026, 10, 1)
        for day, user_messages in (
            (first_day, ((10, 4), (20, 4))),
            (first_day + timedelta(days=1), ((10, 8), (20, 4), (30, 4))),
        ):
            timestamp = int(datetime.combine(day, time(12), config.CHAT_TZ).timestamp())
            for user_id, message_count in user_messages:
                for _ in range(message_count):
                    db.record_message(self.conn, user_id, timestamp)

        self.conn.execute("DROP TABLE chat_stat_records")
        self.conn.execute("DELETE FROM schema_migrations WHERE version >= 9")
        self.conn.commit()
        migrated = db.connect(str(Path(self.tmp.name) / "test.db"))
        rows = {
            row["metric"]: (row["record_value"], row["stat_date"])
            for row in migrated.execute("SELECT * FROM chat_stat_records")
        }

        self.assertEqual(rows["active_users"], (3.0, "2026-10-02"))
        self.assertEqual(rows["daily_messages"], (16.0, "2026-10-02"))
        self.assertNotIn("activity_percent", rows)
        migrated.close()

    def test_migration_10_replaces_relative_record_with_daily_message_record(self):
        first_day = date(2026, 10, 1)
        for day, count in ((first_day, 8), (first_day + timedelta(days=1), 16),
                           (first_day + timedelta(days=2), 12)):
            timestamp = int(datetime.combine(day, time(12), config.CHAT_TZ).timestamp())
            for index in range(count):
                db.record_message(self.conn, 100 + index % 3, timestamp)

        self.conn.execute(
            "INSERT INTO chat_stat_records(metric, record_value, stat_date) VALUES (?, ?, ?)",
            ("activity_percent", 9999, first_day.isoformat()),
        )
        self.conn.execute("DELETE FROM schema_migrations WHERE version >= 10")
        self.conn.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (9, 0)"
        )
        self.conn.commit()

        migrated = db.connect(str(Path(self.tmp.name) / "test.db"))
        records = {
            row["metric"]: (row["record_value"], row["stat_date"])
            for row in migrated.execute("SELECT * FROM chat_stat_records")
        }
        self.assertEqual(records["daily_messages"], (16.0, "2026-10-02"))
        self.assertNotIn("activity_percent", records)
        migrated.close()

    def test_daily_user_stats(self):
        timestamp = 1_760_000_000
        db.record_message(self.conn, 10, timestamp)
        db.record_message(self.conn, 10, timestamp)
        db.record_message(self.conn, 20, timestamp)
        db.record_mute(self.conn, 10, timestamp)

        local_date = __import__("datetime").datetime.fromtimestamp(
            timestamp, __import__("config").CHAT_TZ
        ).date()
        stats = db.get_daily_user_stats(self.conn, local_date, [10, 20, 30])

        self.assertEqual(stats[10], {"messages": 2, "mutes": 1})
        self.assertEqual(stats[20], {"messages": 1, "mutes": 0})
        self.assertEqual(stats[30], {"messages": 0, "mutes": 0})

    def test_chat_legends_filter_threshold_and_sort_by_lifetime_messages(self):
        self.conn.executemany(
            "INSERT INTO daily_user_stats(stat_date, user_id, messages) VALUES (?, ?, ?)",
            [
                ("2026-10-01", 10, 100_000),
                ("2026-10-01", 20, 120_000),
                ("2026-10-01", 30, 99_999),
                ("2026-10-02", 10, 1),
            ],
        )
        self.conn.commit()
        self.assertEqual(db.get_chat_legends(self.conn), [(20, 120_000), (10, 100_001)])

    def test_reputation_one_vote_per_user_per_week(self):
        self.assertTrue(
            db.add_reputation_vote(
                self.conn, 1, 2, 1, "2026-10-05", now=1000
            )
        )
        self.assertFalse(
            db.add_reputation_vote(
                self.conn, 1, 2, -1, "2026-10-05", now=1001
            )
        )
        self.assertEqual(db.get_reputation(self.conn, 2), 1)
        self.assertFalse(
            db.add_reputation_vote(
                self.conn, 1, 3, 1, "2026-10-05", now=1002
            )
        )

        self.assertTrue(
            db.add_reputation_vote(
                self.conn, 1, 2, -1, "2026-10-12", now=2000
            )
        )
        self.assertEqual(db.get_reputation(self.conn, 2), 0)

    def test_processed_message_is_idempotent(self):
        self.assertTrue(db.claim_processed_message(self.conn, 2000000001, 123, 1000))
        self.assertFalse(db.claim_processed_message(self.conn, 2000000001, 123, 1001))
        self.assertTrue(db.claim_processed_message(self.conn, 2000000002, 123, 1002))

    def test_reputation_duplicate_can_be_detected_silently(self):
        self.assertFalse(db.has_reputation_vote(self.conn, 1, "2026-10-05"))
        self.assertTrue(db.add_reputation_vote(self.conn, 1, 2, 1, "2026-10-05", now=1000))
        self.assertTrue(db.has_reputation_vote(self.conn, 1, "2026-10-05"))

    def test_king_is_saved_once_per_day(self):
        self.assertTrue(db.save_king(self.conn, date(2026, 10, 5), 42, 100))
        self.assertFalse(db.save_king(self.conn, date(2026, 10, 5), 99, 200))
        self.assertEqual(
            db.get_king(self.conn, date(2026, 10, 5)),
            (42, 100),
        )

    def test_hero_titles_prioritize_senior_active_period_and_count_history(self):
        today = date(2026, 10, 9)
        for period_type, period_key, user_id in (
            ("day", "2026-10-09", 42),
            ("week", "2026-10-05", 42),
            ("month", "2026-10", 42),
            ("year", "2026", 42),
        ):
            self.assertTrue(db.save_hero_title(self.conn, period_type, period_key, user_id, 10))
        self.assertEqual(db.get_active_hero_title(self.conn, 42, today)["period_type"], "year")
        self.conn.execute("DELETE FROM hero_titles WHERE period_type = 'year'")
        self.conn.commit()
        self.assertEqual(db.get_active_hero_title(self.conn, 42, today)["period_type"], "month")
        self.assertEqual(db.get_user_hero_title_stats(self.conn, 42)["day"], (1, "2026-10-09"))

    def test_hero_title_migration_backfills_legacy_daily_history(self):
        db.save_king(self.conn, date(2026, 10, 8), 42, 100)
        self.conn.execute("DELETE FROM hero_titles WHERE period_type = 'day'")
        self.conn.commit()
        db._migration_15(self.conn)
        self.assertEqual(db.get_hero_title(self.conn, "day", "2026-10-09"), (42, 100))

    def test_migration_removes_midperiod_batch_seeded_hero_titles(self):
        today = date(2026, 10, 9)
        keys = {"week": "2026-10-05", "month": "2026-10", "year": "2026"}
        for period_type, period_key in keys.items():
            db.save_hero_title(self.conn, period_type, period_key, 42, 10)
            self.conn.execute(
                "INSERT INTO scheduler_state(event_key, created_at) VALUES (?, ?)",
                (f"hero:{period_type}:{period_key}", 1_800_000_000),
            )
        self.conn.commit()

        db._migration_16(self.conn, today=today)

        for period_type, period_key in keys.items():
            self.assertIsNone(db.get_hero_title(self.conn, period_type, period_key))
            self.assertFalse(db.scheduler_event_claimed(self.conn, f"hero:{period_type}:{period_key}"))

    def test_scheduler_event_is_idempotent(self):
        self.assertTrue(db.claim_scheduler_event(self.conn, "daily:2026-10-05-12"))
        self.assertFalse(db.claim_scheduler_event(self.conn, "daily:2026-10-05-12"))

    def test_chat_blacklist_add_remove_and_idempotency(self):
        self.assertTrue(db.add_chat_blacklist(self.conn, 42, 99, now=1000))
        self.assertFalse(db.add_chat_blacklist(self.conn, 42, 77, now=1001))
        self.assertTrue(db.is_chat_blacklisted(self.conn, 42))
        self.assertEqual(db.get_chat_blacklist(self.conn), [42])
        self.assertTrue(db.remove_chat_blacklist(self.conn, 42))
        self.assertFalse(db.remove_chat_blacklist(self.conn, 42))
        self.assertFalse(db.is_chat_blacklisted(self.conn, 42))

    def test_donut_lifecycle_is_idempotent_and_keeps_cancelled_term_active(self):
        create = {
            "event_id": "donut-1", "type": "donut_subscription_create",
            "object": {"user_id": 42, "amount": 50},
        }
        self.assertEqual(db.process_donut_event(self.conn, create, 50, now=1000), "activated")
        self.assertTrue(db.is_premium_user(self.conn, 42))
        self.assertEqual(db.process_donut_event(self.conn, create, 50, now=1001), "duplicate")

        cancel = {
            "event_id": "donut-2", "type": "donut_subscription_cancelled",
            "object": {"user_id": 42},
        }
        self.assertEqual(db.process_donut_event(self.conn, cancel, 50, now=2000), "cancelled")
        self.assertTrue(db.is_premium_user(self.conn, 42))

        expired = {
            "event_id": "donut-3", "type": "donut_subscription_expired",
            "object": {"user_id": 42},
        }
        self.assertEqual(db.process_donut_event(self.conn, expired, 50, now=3000), "expired")
        self.assertFalse(db.is_premium_user(self.conn, 42))

    def test_donut_payment_below_configured_minimum_does_not_grant_premium(self):
        event = {
            "event_id": "donut-small", "type": "donut_subscription_create",
            "object": {"user_id": 42, "amount": 49},
        }
        self.assertEqual(db.process_donut_event(self.conn, event, 50, now=1000), "below_minimum")
        self.assertFalse(db.is_premium_user(self.conn, 42))

    def test_admin_premium_grant_uses_calendar_month_extends_and_expires(self):
        start = int(datetime(2026, 1, 31, 12, 0, tzinfo=config.CHAT_TZ).timestamp())
        first_until = db.grant_manual_premium_month(self.conn, 42, now=start)
        first_date = datetime.fromtimestamp(first_until, config.CHAT_TZ)
        self.assertEqual((first_date.year, first_date.month, first_date.day), (2026, 2, 28))
        self.assertTrue(db.is_premium_user(self.conn, 42, now=first_until - 1))
        self.assertFalse(db.is_premium_user(self.conn, 42, now=first_until))

        second_until = db.grant_manual_premium_month(self.conn, 42, now=start)
        second_date = datetime.fromtimestamp(second_until, config.CHAT_TZ)
        self.assertEqual((second_date.year, second_date.month, second_date.day), (2026, 3, 28))
        self.assertTrue(db.is_premium_user(self.conn, 42, now=first_until))
        self.assertFalse(db.is_premium_user(self.conn, 42, now=second_until))

    def test_manual_premium_survives_donut_expiration_until_manual_deadline(self):
        now = int(datetime(2026, 10, 9, 14, 0, tzinfo=config.CHAT_TZ).timestamp())
        create = {
            "event_id": "donut-with-manual-1", "type": "donut_subscription_create",
            "object": {"user_id": 42, "amount": 50},
        }
        expired = {
            "event_id": "donut-with-manual-2", "type": "donut_subscription_expired",
            "object": {"user_id": 42},
        }
        db.grant_manual_premium_month(self.conn, 42, now=now)
        db.process_donut_event(self.conn, create, 50, now=now)
        db.process_donut_event(self.conn, expired, 50, now=now + 10)
        self.assertTrue(db.is_premium_user(self.conn, 42, now=now + 11))
        self.assertFalse(db.is_premium_user(
            self.conn, 42, now=db.get_manual_premium_until(self.conn, 42)
        ))

    def test_profile_view_limits_are_separate_by_target_type_and_day(self):
        self.assertTrue(db.try_consume_profile_view(self.conn, 7, "2026-10-31", "self", 2))
        self.assertTrue(db.try_consume_profile_view(self.conn, 7, "2026-10-31", "other", 2))
        self.assertTrue(db.try_consume_profile_view(self.conn, 7, "2026-10-31", "self", 2))
        self.assertFalse(db.try_consume_profile_view(self.conn, 7, "2026-10-31", "self", 2))
        self.assertTrue(db.try_consume_profile_view(self.conn, 7, "2026-11-01", "self", 2))

    def test_daily_command_quota_resets_on_a_new_day(self):
        for _ in range(3):
            self.assertTrue(db.try_consume_daily_command(
                self.conn, 7, "commands_link", "2026-11-21", 3
            ))
        self.assertFalse(db.try_consume_daily_command(
            self.conn, 7, "commands_link", "2026-11-21", 3
        ))
        self.assertTrue(db.try_consume_daily_command(
            self.conn, 7, "commands_link", "2026-11-22", 3
        ))

    def test_interval_cooldown_blocks_until_full_hour_has_elapsed(self):
        self.assertTrue(db.claim_interval_cooldown(self.conn, 7, "audio_recording", 1000, 3600))
        self.assertFalse(db.claim_interval_cooldown(self.conn, 7, "audio_recording", 4599, 3600))
        self.assertTrue(db.claim_interval_cooldown(self.conn, 7, "audio_recording", 4600, 3600))
        self.assertTrue(db.claim_interval_cooldown(self.conn, 8, "audio_recording", 1001, 3600))

    def test_duel_challenge_quota_five_and_accept_unlimited(self):
        for attempt in range(5):
            status, duel_id = db.create_chat_duel(
                self.conn, 2000000002, 1, attempt + 2, 100 + attempt,
                400 + attempt, "2026-11-21", is_admin=False,
            )
            self.assertEqual(status, "created")
            with db.atomic(self.conn):
                self.conn.execute(
                    "UPDATE chat_duels SET status = 'expired' WHERE duel_id = ?", (duel_id,)
                )
        self.assertEqual(db.create_chat_duel(
            self.conn, 2000000002, 1, 20, 200, 500, "2026-11-21", is_admin=False,
        )[0], "limit")

        # A user can accept repeatedly without spending their own challenge quota.
        for attempt in range(2):
            status, duel_id = db.create_chat_duel(
                self.conn, 2000000002, next(iter(config.ADMIN_IDS), 30) + (attempt if not config.ADMIN_IDS else 0), 1,
                201 + attempt, 501 + attempt, "2026-11-21", is_admin=True,
            )
            self.assertEqual(status, "created")
            self.assertEqual(db.accept_chat_duel(
                self.conn, 2000000002, 1, 202 + attempt,
                502 + attempt, "2026-11-21", is_admin=False,
            )[0], "accepted")
            with db.atomic(self.conn):
                self.conn.execute(
                    "UPDATE chat_duels SET status = 'completed' WHERE duel_id = ?", (duel_id,)
                )

    def test_admin_duel_challenge_quota_is_unlimited(self):
        for attempt in range(11):
            status, duel_id = db.create_chat_duel(
                self.conn, 2000000002, 99, attempt + 1, 100 + attempt,
                400 + attempt, "2026-11-21", is_admin=True,
            )
            self.assertEqual(status, "created")
            with db.atomic(self.conn):
                self.conn.execute(
                    "UPDATE chat_duels SET status = 'expired' WHERE duel_id = ?", (duel_id,)
                )

    def test_duel_daily_participation_quota_is_separate_from_challenges(self):
        status, duel_id = db.create_chat_duel(
            self.conn, 2000000002, 1, 2, 100, 400, "2026-11-21", is_admin=False,
        )
        self.assertEqual(status, "created")
        self.assertIsNotNone(duel_id)
        status, _ = db.accept_chat_duel(
            self.conn, 2000000002, 2, 101, 401, "2026-11-21", is_admin=False,
        )
        self.assertEqual(status, "accepted")
        self.assertEqual(db.get_chat_duel(self.conn, duel_id)["status"], "active")
        self.assertEqual(db.create_chat_duel(
            self.conn, 2000000002, 1, 3, 102, 402, "2026-11-21", is_admin=False,
        )[0], "busy")
        self.assertTrue(db.submit_chat_duel_guess(self.conn, 2000000002, 1, 44, 110))
        result = db.submit_chat_duel_guess(self.conn, 2000000002, 2, 51, 111)
        self.assertEqual(result["challenger_guess"], 44)
        self.assertEqual(result["opponent_guess"], 51)
        db.finish_chat_duel(self.conn, duel_id, 47, 1, 112)

        # Only the challenger spends their own daily duel-start quota.
        _, next_duel_id = db.create_chat_duel(
            self.conn, 2000000002, 99, 1, 113, 413, "2026-11-21", is_admin=True,
        )
        self.assertIsNotNone(next_duel_id)
        self.assertEqual(db.accept_chat_duel(
            self.conn, 2000000002, 1, 114, 414, "2026-11-21", is_admin=False,
        )[0], "accepted")

        # An active accepted duel blocks concurrent invitations.
        self.assertEqual(db.create_chat_duel(
            self.conn, 2000000002, 1, 4, 115, 415, "2026-11-21", is_admin=False,
        )[0], "busy")

    def test_characteristic_limits_and_signed_score(self):
        common = dict(regular_weekly_limit=1, premium_daily_limit=2, now=100)
        self.assertEqual(db.give_characteristic(
            self.conn, 1, 2, "токсик", 1, is_admin=False, is_premium=False,
            week_key="2026-W44", day_key="2026-10-31", **common,
        ), "applied")
        self.assertEqual(db.give_characteristic(
            self.conn, 1, 3, "интеллект", 1, is_admin=False, is_premium=False,
            week_key="2026-W44", day_key="2026-10-31", **common,
        ), "weekly_limit")
        self.assertEqual(db.get_user_characteristics(self.conn, 2), {"токсик": 1})

        premium_args = dict(regular_weekly_limit=1, premium_daily_limit=5, now=101)
        for target in (20, 21, 22, 23, 24):
            self.assertEqual(db.give_characteristic(
                self.conn, 10, target, "токсик", -1, is_admin=False, is_premium=True,
                week_key="2026-W44", day_key="2026-10-31", **premium_args,
            ), "applied")
        self.assertEqual(db.give_characteristic(
            self.conn, 10, 25, "токсик", 1, is_admin=False, is_premium=True,
            week_key="2026-W44", day_key="2026-10-31", **premium_args,
        ), "daily_limit")
        self.assertEqual(db.give_characteristic(
            self.conn, 10, 20, "интеллект", 1, is_admin=False, is_premium=True,
            week_key="2026-W44", day_key="2026-10-31", **premium_args,
        ), "target_day_limit")
        self.assertEqual(db.give_characteristic(
            self.conn, 10, 20, "токсик", 1, is_admin=False, is_premium=True,
            week_key="2026-W44", day_key="2026-11-01", **premium_args,
        ), "target_week_limit")
        self.assertEqual(db.give_characteristic(
            self.conn, 10, 20, "интеллект", 1, is_admin=False, is_premium=True,
            week_key="2026-W44", day_key="2026-11-01", **premium_args,
        ), "applied")
        self.assertEqual(db.give_characteristic(
            self.conn, 10, 20, "токсик", 1, is_admin=False, is_premium=True,
            week_key="2026-W45", day_key="2026-11-02", **premium_args,
        ), "applied")
        self.assertEqual(db.give_characteristic(
            self.conn, 99, 99, "токсик", 1, is_admin=True, is_premium=False,
            week_key="2026-W44", day_key="2026-10-31", **common,
        ), "self")

        # Opposite votes cancel out and zero-valued traits stay hidden.
        self.assertEqual(db.give_characteristic(
            self.conn, 99, 2, "токсик", -1, is_admin=True, is_premium=False,
            week_key="2026-W44", day_key="2026-10-31", **common,
        ), "applied")
        self.assertEqual(db.get_user_characteristics(self.conn, 2), {})

    def test_premium_reputation_allows_three_distinct_targets_daily_and_one_target_daily(self):
        first_day = int(datetime(2026, 10, 9, 12, tzinfo=config.CHAT_TZ).timestamp())
        next_day = int(datetime(2026, 10, 10, 12, tzinfo=config.CHAT_TZ).timestamp())
        self.assertTrue(db.add_reputation_vote(
            self.conn, 10, 20, 1, "2026-W41", now=first_day,
            is_premium=True, premium_daily_limit=3,
        ))
        self.assertFalse(db.add_reputation_vote(
            self.conn, 10, 20, -1, "2026-W41", now=first_day + 1,
            is_premium=True, premium_daily_limit=3,
        ))
        self.assertTrue(db.add_reputation_vote(
            self.conn, 10, 21, -1, "2026-W41", now=first_day + 2,
            is_premium=True, premium_daily_limit=3,
        ))
        self.assertTrue(db.add_reputation_vote(
            self.conn, 10, 22, 1, "2026-W41", now=first_day + 3,
            is_premium=True, premium_daily_limit=3,
        ))
        self.assertFalse(db.add_reputation_vote(
            self.conn, 10, 23, 1, "2026-W41", now=first_day + 4,
            is_premium=True, premium_daily_limit=3,
        ))
        self.assertTrue(db.add_reputation_vote(
            self.conn, 10, 20, -1, "2026-W41", now=next_day,
            is_premium=True, premium_daily_limit=3,
        ))
        self.assertTrue(db.add_reputation_vote(
            self.conn, 10, 23, 1, "2026-W41", now=next_day + 1,
            is_premium=True, premium_daily_limit=3,
        ))
        self.assertFalse(db.add_reputation_vote(
            self.conn, 10, 10, 1, "2026-W41", now=next_day + 2,
            is_admin=True, is_premium=False,
        ))
        self.assertTrue(db.add_reputation_vote(
            self.conn, 99, 20, 1, "2026-W41", now=next_day + 3,
            is_admin=True, is_premium=False,
        ))
        self.assertTrue(db.add_reputation_vote(
            self.conn, 99, 20, -1, "2026-W41", now=next_day + 4,
            is_admin=True, is_premium=False,
        ))

    def test_reputation_schema_migration_preserves_old_votes_and_allows_second_vote(self):
        self.assertTrue(db.add_reputation_vote(self.conn, 1, 2, 1, "2026-W44", now=100))
        self.conn.execute("DROP INDEX reputation_giver_week")
        self.conn.execute("DROP INDEX reputation_pair_week")
        self.conn.execute("ALTER TABLE reputation_votes RENAME TO reputation_votes_v13")
        self.conn.execute("""CREATE TABLE reputation_votes (
            giver_id INTEGER NOT NULL,
            receiver_id INTEGER NOT NULL,
            week_key TEXT NOT NULL,
            value INTEGER NOT NULL CHECK(value IN (-1, 1)),
            created_at INTEGER NOT NULL,
            PRIMARY KEY(giver_id, week_key)
        )""")
        self.conn.execute("""INSERT INTO reputation_votes(giver_id, receiver_id, week_key, value, created_at)
            SELECT giver_id, receiver_id, week_key, value, created_at FROM reputation_votes_v13""")
        self.conn.execute("DROP TABLE reputation_votes_v13")
        self.conn.execute("DELETE FROM schema_migrations WHERE version >= 13")
        self.conn.commit()
        self.conn.close()

        self.conn = db.connect(str(Path(self.tmp.name) / "test.db"))
        self.assertEqual(db.get_reputation(self.conn, 2), 1)
        self.assertTrue(db.add_reputation_vote(
            self.conn, 1, 3, -1, "2026-W44", now=101,
            is_premium=True, premium_daily_limit=3,
        ))
        self.assertEqual(db.get_reputation(self.conn, 3), -1)

    def test_legacy_database_survives_migration(self):
        self.conn.close()
        path = Path(self.tmp.name) / "legacy.db"

        legacy = sqlite3.connect(path)
        legacy.execute(
            """
            CREATE TABLE users (
                user_id INTEGER NOT NULL,
                peer_id INTEGER NOT NULL,
                last_message_time INTEGER NOT NULL DEFAULT 0,
                warnings INTEGER NOT NULL DEFAULT 0,
                mute_until INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (user_id, peer_id)
            )
            """
        )
        legacy.execute(
            "INSERT INTO users(user_id, peer_id, last_message_time, warnings, mute_until) "
            "VALUES (77, 2000000002, 1000, 3, 2000)"
        )
        legacy.commit()
        legacy.close()

        migrated = db.connect(str(path))
        row = migrated.execute(
            "SELECT user_id, peer_id, warnings, mute_until "
            "FROM users WHERE user_id = 77 AND peer_id = 2000000002"
        ).fetchone()

        self.assertEqual(tuple(row), (77, 2000000002, 3, 2000))
        self.assertEqual(
            migrated.execute(
                "SELECT MAX(version) FROM schema_migrations"
            ).fetchone()[0],
            db.SCHEMA_VERSION,
        )
        self.assertTrue((Path(self.tmp.name) / "backups").exists())

        self.conn = migrated


if __name__ == "__main__":
    unittest.main()
