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

    def test_schema_setup_does_not_leave_open_transaction(self):
        self.assertFalse(self.conn.in_transaction)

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

    def test_search_finds_voice_transcripts(self):
        astra_memory.archive(self.conn, {
            "id": 14, "from_id": 4, "date": 1700000000, "text": "",
            "attachments": [{
                "type": "audio_message",
                "audio_message": {"transcript": "В субботу встречаемся у дома"},
            }],
        }, 2000000002)
        rows = astra_memory.search_messages(self.conn, 2000000002, "встречаемся")
        self.assertEqual(len(rows), 1)
        self.assertIn("встречаемся", rows[0]["transcripts"])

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

    def test_context_expands_each_distant_match_without_crossing_period(self):
        for mid, timestamp, value in [(1, 1000, "встреча"), (2, 1100, "сосед первый"),
                                      (3, 5000, "встреча"), (4, 5100, "сосед второй"),
                                      (5, 5200, "вне периода")]:
            astra_memory.archive(self.conn, {"id": mid, "from_id": 1, "date": timestamp, "text": value}, 2000000002)
        context = astra_memory.build_context(self.conn, 2000000002, "встреча", end_at=5150)
        texts = {row["text"] for row in context}
        self.assertTrue({"сосед первый", "сосед второй"}.issubset(texts))
        self.assertNotIn("вне периода", texts)

    def test_legacy_logger_archive_is_migrated_without_data_loss(self):
        legacy = sqlite3.connect(":memory:")
        legacy.row_factory = sqlite3.Row
        legacy.execute("""
            CREATE TABLE astra_messages (
                peer_id INTEGER NOT NULL, identity TEXT NOT NULL, message_id INTEGER,
                cmid INTEGER, author_id INTEGER NOT NULL, created_at INTEGER NOT NULL,
                text TEXT NOT NULL DEFAULT '', reply_id INTEGER,
                attachments TEXT NOT NULL DEFAULT '[]', voice_transcript TEXT NOT NULL DEFAULT '',
                PRIMARY KEY(peer_id, identity)
            )
        """)
        legacy.execute("""
            INSERT INTO astra_messages VALUES
            (2000000002, 'id:77', 77, 9, 44, 1700000000, 'Старое сообщение',
             5, '["photo","audio_message"]', 'Голосовая расшифровка')
        """)
        astra_memory.ensure_schema(legacy)
        row = legacy.execute(
            "SELECT * FROM astra_messages WHERE identity='id:77'"
        ).fetchone()
        self.assertEqual(row["text"], "Старое сообщение")
        self.assertEqual(row["reply_to_id"], 5)
        self.assertIn("photo", row["attachments_json"])
        transcript = legacy.execute(
            "SELECT transcript FROM astra_transcripts WHERE message_identity='id:77'"
        ).fetchone()
        self.assertEqual(transcript["transcript"], "Голосовая расшифровка")
        preserved = legacy.execute(
            "SELECT text FROM astra_messages_legacy_v1 WHERE identity='id:77'"
        ).fetchone()
        self.assertEqual(preserved["text"], "Старое сообщение")
        legacy.close()

    def test_outgoing_and_action_events_are_ignored(self):
        self.assertFalse(astra_memory.archive(self.conn, {"id": 1, "from_id": 4, "out": 1}, 2))
        self.assertFalse(astra_memory.archive(self.conn, {"id": 2, "from_id": 4, "action": {"type": "x"}}, 2))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM astra_messages").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
