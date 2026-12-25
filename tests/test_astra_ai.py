import json
import unittest
from unittest.mock import patch

import astra_ai
import config
import database as db
import astra_stt


class AstraAiTests(unittest.TestCase):
    def test_parse_universal_command(self):
        self.assertEqual(astra_ai._parse_command("/астра")["action"], "request")
        self.assertEqual(
            astra_ai._parse_command("/астра что происходит в чате?"),
            {"action": "request", "query": "что происходит в чате?"},
        )
        self.assertEqual(
            astra_ai._parse_command("/astra explain quantum physics")["query"],
            "explain quantum physics",
        )
        self.assertEqual(
            astra_ai._parse_command("/астра анализ 7д")["query"], "анализ 7д"
        )

    def test_help_alias_and_unrelated_commands(self):
        self.assertEqual(astra_ai._parse_command("/астра помощь")["action"], "request")
        self.assertIsNone(astra_ai._parse_command("/профиль"))
        self.assertIsNone(astra_ai._parse_command("астра анализ 7д"))
        self.assertIsNone(astra_ai._parse_command("/ai анализ 30д"))

    def test_route_request_parses_model_json(self):
        payload = {
            "source": "archive",
            "period_seconds": 604800,
            "period_label": "7 дней",
            "search_query": "новогодняя встреча",
            "author_id": 123,
            "reason": "вопрос об истории чата",
        }
        with patch.object(astra_ai, "_deepseek", return_value=json.dumps(payload)):
            route = astra_ai._route_request("кто предложил новогоднюю встречу?")
        self.assertEqual(route["source"], "archive")
        self.assertEqual(route["period"], 7 * 86400)
        self.assertEqual(route["author_id"], 123)
        self.assertEqual(route["search_query"], "новогодняя встреча")

    def test_route_fallback_keeps_general_questions_out_of_archive(self):
        with patch.object(astra_ai, "_deepseek", side_effect=RuntimeError("offline")):
            general = astra_ai._route_request("объясни квантовую физику")
            archive = astra_ai._route_request("что обсуждали в чате?")
        self.assertEqual(general["source"], "general")
        self.assertEqual(archive["source"], "archive")

    def test_admin_address_is_sent_to_social_chat(self):
        conn = db.connect(":memory:")
        try:
            with patch.object(config, "ADMIN_IDS", {99}):
                self.assertTrue(astra_ai.handle_command(conn, 99, "/астра", {"peer_id": config.CHAT_PEER_ID}))
            row = conn.execute("SELECT payload FROM outbox ORDER BY id DESC LIMIT 1").fetchone()
            payload = json.loads(row["payload"])
            self.assertEqual(payload["peer_id"], config.CHAT_PEER_ID)
            self.assertIn("Да, я здесь", payload["message"])
            self.assertNotIn("private_admin", payload)
        finally:
            conn.close()

    def test_other_chat_is_silent(self):
        conn = db.connect(":memory:")
        try:
            with patch.object(config, "ADMIN_IDS", {99}):
                self.assertTrue(astra_ai.handle_command(conn, 99, "/астра", {"peer_id": config.CHAT_PEER_ID + 1}))
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0], 0)
        finally:
            conn.close()

    def test_non_admin_astra_command_is_silent(self):
        conn = db.connect(":memory:")
        try:
            with patch.object(config, "ADMIN_IDS", {99}):
                self.assertTrue(astra_ai.handle_command(conn, 100, "/астра привет", {"peer_id": config.CHAT_PEER_ID}))
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0], 0)
        finally:
            conn.close()

    def test_dialogue_history_is_bounded_and_expires(self):
        with patch.object(astra_ai.time, "time", return_value=1000):
            astra_ai._remember_turn(777, "первый вопрос", "первый ответ")
            self.assertEqual(len(astra_ai._get_admin_history(777)), 2)
        with patch.object(astra_ai.time, "time", return_value=1000 + astra_ai.HISTORY_TTL_SECONDS + 1):
            self.assertEqual(astra_ai._get_admin_history(777), [])
            astra_ai._remember_turn(777, "новый вопрос", "новый ответ")
            history = astra_ai._get_admin_history(777)
        self.assertEqual(len(history), 2)
        self.assertEqual(history[0]["content"], "новый вопрос")

    def test_router_receives_followup_dialogue_context(self):
        payload = {"source": "archive", "period_seconds": 86400,
                   "period_label": "сегодня", "search_query": "встреча",
                   "author_id": None, "reason": "уточнение"}
        with patch.object(astra_ai, "_deepseek", return_value=json.dumps(payload)) as mocked:
            astra_ai._route_request("а кто именно?", [
                {"role": "user", "content": "кто предложил встречу?"},
                {"role": "assistant", "content": "В архиве есть обсуждение встречи."},
            ])
        router_prompt = mocked.call_args.args[0][1]["content"]
        self.assertIn("кто предложил встречу?", router_prompt)
        self.assertIn("а кто именно?", router_prompt)

    def test_voice_url_allowlist(self):
        self.assertTrue(astra_stt._allowed_audio_url("https://cs1.vk.com/audio.ogg"))
        self.assertFalse(astra_stt._allowed_audio_url("http://cs1.vk.com/audio.ogg"))
        self.assertFalse(astra_stt._allowed_audio_url("https://example.com/audio.ogg"))


if __name__ == "__main__":
    unittest.main()
