import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import config
import database as db
import weekly_lottery


class WeeklyLotteryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(str(Path(self.tmp.name) / "lottery.db"))
        self.monday = int(datetime(2026, 12, 7, 0, 0, tzinfo=config.CHAT_TZ).timestamp())
        self.sunday_close = int(datetime(2026, 12, 13, 21, 0, tzinfo=config.CHAT_TZ).timestamp())

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def earn_ticket(self, user_id=42):
        issued = False
        for index in range(1000):
            timestamp = self.monday + (index // 30) * 3600 + (index % 30)
            issued = weekly_lottery.record_message(
                self.conn, user_id, f"Обычное сообщение номер {index}", timestamp
            )
        return issued

    def test_only_eligible_text_is_counted_and_ticket_is_issued_at_1000(self):
        self.assertFalse(weekly_lottery.record_message(self.conn, 7, "ок", self.monday))
        self.assertFalse(weekly_lottery.record_message(self.conn, 7, "/profile", self.monday))
        self.assertFalse(weekly_lottery.record_message(self.conn, 7, "Первое обычное", self.monday))
        self.assertFalse(weekly_lottery.record_message(
            self.conn, 7, "Первое   обычное", self.monday + 1
        ))
        for index in range(1, 1000):
            timestamp = self.monday + (index // 30) * 3600 + (index % 30) + 10
            issued = weekly_lottery.record_message(
                self.conn, 7, f"Разное сообщение {index}", timestamp
            )
        self.assertTrue(issued)
        status = weekly_lottery.user_status(self.conn, 7, self.monday + 35 * 3600)
        self.assertEqual(status["messages"], 1000)
        self.assertTrue(status["ticket"])
        self.assertEqual(status["remaining"], 0)

    def test_hourly_limit_is_30_and_resets_after_one_hour(self):
        for index in range(30):
            self.assertFalse(weekly_lottery.record_message(
                self.conn, 8, f"Текст номер {index}", self.monday + index
            ))
        self.assertFalse(weekly_lottery.record_message(
            self.conn, 8, "Тридцать первое сообщение", self.monday + 30
        ))
        self.assertFalse(weekly_lottery.record_message(
            self.conn, 8, "Новое окно после часа", self.monday + 3600
        ))
        status = weekly_lottery.user_status(self.conn, 8, self.monday + 3601)
        self.assertEqual(status["messages"], 31)

    def test_messages_after_sunday_2100_are_not_counted(self):
        self.assertFalse(weekly_lottery.record_message(
            self.conn, 9, "Позднее сообщение", self.sunday_close
        ))
        self.assertEqual(
            weekly_lottery.user_status(self.conn, 9, self.sunday_close)["messages"], 0
        )

    def test_draw_grants_three_days_once_and_extends_existing_manual_premium(self):
        self.assertTrue(self.earn_ticket(42))
        previous_until = self.sunday_close + 1000
        self.conn.execute(
            "INSERT INTO premium_subscriptions(user_id, manual_until, updated_at) VALUES (?, ?, ?)",
            (42, previous_until, self.sunday_close - 10),
        )
        self.conn.commit()
        with patch.object(weekly_lottery.secrets, "choice", return_value=42):
            self.assertEqual(weekly_lottery.settle_due_periods(self.conn, self.sunday_close), 1)
            self.assertEqual(weekly_lottery.settle_due_periods(self.conn, self.sunday_close + 1), 0)
        row = self.conn.execute(
            "SELECT manual_until FROM premium_subscriptions WHERE user_id = 42"
        ).fetchone()
        self.assertEqual(
            row["manual_until"], previous_until + weekly_lottery.PREMIUM_PRIZE_SECONDS
        )
        draws = self.conn.execute(
            "SELECT winner_id, ticket_count FROM weekly_lottery_draws"
        ).fetchone()
        self.assertEqual((draws["winner_id"], draws["ticket_count"]), (42, 1))
        self.assertTrue(weekly_lottery.has_won(self.conn, 42))

    def test_empty_period_is_closed_without_awarding_a_prize(self):
        weekly_lottery.ensure_period(self.conn, self.monday)
        self.assertEqual(weekly_lottery.settle_due_periods(self.conn, self.sunday_close), 1)
        draw = self.conn.execute("SELECT winner_id, ticket_count FROM weekly_lottery_draws").fetchone()
        self.assertEqual((draw["winner_id"], draw["ticket_count"]), (0, 0))


if __name__ == "__main__":
    unittest.main()
