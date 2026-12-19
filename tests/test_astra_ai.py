import json
import unittest
from unittest.mock import patch

import astra_ai
import config
import database as db
import astra_stt


class AstraAiTests(unittest.TestCase):
    def test_parse_admin_commands(self):
        self.assertEqual(astra_ai._parse_command("/астра помощь")["action"], "help")
        self.assertEqual(astra_ai._parse_command("/astra анализ 7д")["period"], 7 * 86400)
        self.assertEqual(astra_ai._parse_command("/ai анализ 30д")["period"], 30 * 86400)
        self.assertEqual(astra_ai._parse_command("/астра вопрос кто предложил встречу")["action"], "question")
        self.assertEqual(astra_ai._parse_command("/астра найти шашлык")["action"], "topic")

    def test_parse_participant_id_and_period(self):
        parsed = astra_ai._parse_command("/астра участник id123 7д")
        self.assertEqual(parsed["author_id"], 123)
        self.assertEqual(parsed["period"], 7 * 86400)

    def test_unrelated_commands_are_ignored(self):
        self.assertIsNone(astra_ai._parse_command("/профиль"))
        self.assertIsNone(astra_ai._parse_command("астра анализ 7д"))

    def test_admin_help_is_sent_to_private_dm(self):
        conn = db.connect(":memory:")
        try:
            with patch.object(config, "ADMIN_IDS", {99}):
                self.assertTrue(astra_ai.handle_command(conn, 99, "/астра помощь"))
            row = conn.execute("SELECT payload FROM outbox ORDER BY id DESC LIMIT 1").fetchone()
            payload = json.loads(row["payload"])
            self.assertEqual(payload["peer_id"], 99)
            self.assertIn("/астра анализ 7д", payload["message"])
        finally:
            conn.close()

    def test_non_admin_astra_command_is_silent(self):
        conn = db.connect(":memory:")
        try:
            with patch.object(config, "ADMIN_IDS", {99}):
                self.assertTrue(astra_ai.handle_command(conn, 100, "/астра помощь"))
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0], 0)
        finally:
            conn.close()

    def test_voice_url_allowlist(self):
        self.assertTrue(astra_stt._allowed_audio_url("https://cs1.vk.com/audio.ogg"))
        self.assertFalse(astra_stt._allowed_audio_url("http://cs1.vk.com/audio.ogg"))
        self.assertFalse(astra_stt._allowed_audio_url("https://example.com/audio.ogg"))


if __name__ == "__main__":
    unittest.main()
