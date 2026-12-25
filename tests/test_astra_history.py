import tempfile
import unittest
from pathlib import Path
from datetime import datetime
from unittest.mock import patch, MagicMock

import astra_history as history
import astra_memory
import bot
import config
import database as db


class HistoryTests(unittest.TestCase):
    def test_period_and_cross_midnight(self):
        now = datetime(2026, 12, 25, 20, tzinfo=config.CHAT_TZ)
        start, end = history.parse_period("24.12 23:00 - 01:00", now)
        self.assertEqual((start.day, end.day, end.hour), (24, 25, 1))
        self.assertEqual((now - history.parse_period("24ч", now)[0]).total_seconds(), 86400)
        with self.assertRaises(ValueError):
            history.parse_period("26.12 10:00 - 11:00", now)

    def test_only_admin_gets_archive_and_delivery_is_dm(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(config, "ADMIN_IDS", {99}):
            conn = db.connect(str(Path(tmp) / "test.db"))
            try:
                now = int(datetime(2026, 12, 25, 20, tzinfo=config.CHAT_TZ).timestamp())
                astra_memory.archive(conn, {"id": 1, "from_id": 5, "date": now-60, "text": "Архив"}, config.CHAT_PEER_ID)
                conn.commit()
                with patch("time.time", return_value=now):
                    self.assertTrue(history.handle_command(conn, 5, "/история 24ч", now))
                    self.assertFalse(db.due_operations(conn, now))
                    self.assertTrue(history.handle_command(conn, 99, "/история 24ч", now))
                    with patch.object(history, "send_document", return_value=123) as send:
                        bot.deliver_outbox(MagicMock(), conn, now)
                        send.assert_called_once()
                        self.assertEqual(send.call_args.args[1]["peer_id"], 99)
                        self.assertIn("Архив", send.call_args.args[1]["report"])
                    self.assertFalse(db.due_operations(conn, now))
            finally:
                conn.close()
