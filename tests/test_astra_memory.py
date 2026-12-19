import json
import sqlite3
import unittest

import astra_memory


class AstraMemoryTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        astra_memory.ensure_schema(self.conn)

    def tearDown(self):
        self.conn.close()

    def test_archive_message_and_user_counters(self):
        message = {
            "id": 101, "conversation_message_id": 7, "peer_id": 2000000002,
            "from_id": 55, "date": 1700000000, "text": "Привет, встречаемся в субботу?",
            "attachments": [],
        }
        self.assertTrue(astra_memory.archive(self.conn, message, 2000000002))
        self.assertEqual(astra_memory.archive_stats(self.conn, 2000000002)["messages"], 1)
        self.assertEqual(astra_memory.archive_stats(self.conn, 2000000002)["users"], 1)
        row = self.conn.execute("SELECT * FROM astra_messages").fetchone()
        self.assertEqual(row["text"], message["text"])
        self.assertEqual(row["author_id"], 55)

    def test_deduplication_by_vk_identity(self):
        msg = {"id": 11, "from_id": 4, "date": 1700000000, "text": "one"}
        astra_memory.archive(self.conn, msg, 2000000002)
        astra_memory.archive(self.conn, {**msg, "text": "edited text"}, 2000000002)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM astra_messages").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT message_count FROM astra_users").fetchone()[0], 1)

    def test_voice_transcript_is_stored_separately(self):
        msg = {
            "id": 12, "from_id": 4, "date": 1700000000, "text": "",
            "attachments": [{"type": "audio_message", "audio_message": {"transcript": "Предлагаю встречу"}}],
        }
        astra_memory.archive(self.conn, msg, 2000000002)
        row = self.conn.execute("SELECT * FROM astra_transcripts").fetchone()
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["transcript"], "Предлагаю встречу")

    def test_forwarded_and_reply_context_are_preserved(self):
        msg = {
            "id": 13, "from_id": 4, "date": 1700000000, "text": "Смотри",
            "reply_message": {"id": 9, "from_id": 3, "text": "Исходное сообщение"},
            "fwd_messages": [{"id": 8, "from_id": 2, "text": "Пересланный текст"}],
        }
        astra_memory.archive(self.conn, msg, 2000000002)
        row = self.conn.execute("SELECT * FROM astra_messages").fetchone()
        self.assertEqual(row["reply_to_id"], 9)
        self.assertIn("Исходное сообщение", row["reply_context_json"])
        self.assertIn("Пересланный текст", row["forwards_json"])

    def test_search_and_context(self):
        for mid, text_value in [(1, "Обсуждаем встречу в субботу"), (2, "Будет шашлык"), (3, "Поговорим про работу")]:
            astra_memory.archive(self.conn, {
                "id": mid, "from_id": mid, "date": 1700000000 + mid * 60, "text": text_value,
            }, 2000000002)
        rows = astra_memory.search_messages(self.conn, 2000000002, "встречу")
        self.assertTrue(rows)
        context = astra_memory.build_context(self.conn, 2000000002, "встречу")
        self.assertTrue(any("встречу" in row["text"] for row in context))

    def test_outgoing_and_action_events_are_ignored(self):
        self.assertFalse(astra_memory.archive(self.conn, {"id": 1, "from_id": 4, "out": 1}, 2))
        self.assertFalse(astra_memory.archive(self.conn, {"id": 2, "from_id": 4, "action": {"type": "x"}}, 2))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM astra_messages").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
