import json
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

import astra_ai
import astra_memory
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

    def test_router_can_recall_old_chat_events_without_explicit_date(self):
        payload = {"source": "archive", "all_time": True, "period_seconds": None,
                   "search_query": "встреча", "author_id": None}
        with patch.object(astra_ai, "_deepseek", return_value=json.dumps(payload)) as api:
            route = astra_ai._route_request("помнишь нашу старую шутку про встречу?")
        self.assertIsNone(route["period"])
        self.assertEqual(route["source"], "archive")
        self.assertEqual(route["search_query"], "встреча")
        self.assertIn("отсылок к старым разговорам", api.call_args.args[0][1]["content"])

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


class AstraDonutTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = str(Path(temp.name) / "moderator.db")
        self.conn = db.connect(self.path)
        self.addCleanup(lambda: self.conn.close())
        self.addCleanup(astra_ai._ACTIVE_ADMINS.clear)
        self.peer = {"peer_id": config.CHAT_PEER_ID}
        self.now = datetime(2026, 12, 25, 23, 59, tzinfo=config.CHAT_TZ).timestamp()
        for patcher in (patch.object(config, "ADMIN_IDS", {99}),
                        patch.object(config, "DB_PATH", self.path),
                        patch.object(astra_ai.time, "time", return_value=self.now)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.donut_event(100, "create")
        self.donut_event(101, "create")

    def donut_event(self, user_id, action):
        return db.process_donut_event(self.conn, {
            "event_id": f"{user_id}-{action}", "type": f"donut_subscription_{action}",
            "object": {"user_id": user_id, "amount": 100},
        }, 100)

    def address(self, user=100, text="/астра", peer=None):
        return astra_ai.handle_command(self.conn, user, text, self.peer if peer is None else peer)

    def used(self, user=100):
        return self.conn.execute(
            "SELECT COALESCE(SUM(used),0) FROM daily_command_usage WHERE user_id=? AND command=?",
            (user, astra_ai.DONUT_USAGE_COMMAND),
        ).fetchone()[0]

    def output(self):
        return [json.loads(row["payload"]) for row in self.conn.execute("SELECT payload FROM outbox ORDER BY id")]

    def reopen(self):
        self.conn.close()
        self.conn = db.connect(self.path)

    def test_ten_per_day_persist_across_restart_and_reset_at_midnight(self):
        for _ in range(9):
            self.assertTrue(self.address())
        self.reopen()
        self.address(text="/astra")
        self.assertEqual(self.used(), 10)
        self.address()
        self.assertEqual(self.used(), 10)
        self.assertIn("10 обращений", self.output()[-1]["message"])
        self.address(user=101)
        self.assertEqual(self.used(101), 1)
        with patch.object(astra_ai.time, "time", return_value=self.now + 60):
            self.address()
        self.assertEqual(self.used(), 11)
        self.assertEqual(self.output()[-1]["message"], "Да, я здесь. Слушаю.")
        self.assertTrue(all(item["peer_id"] == config.CHAT_PEER_ID for item in self.output()))

    def test_requests_reads_current_user_quota_without_consuming_or_calling_api(self):
        with patch.object(astra_ai, "_deepseek") as api, \
             patch.object(astra_ai.threading, "Thread") as thread:
            self.address(text="/запросы")
            self.assertIn("0 из 10", self.output()[-1]["message"])
            for _ in range(3):
                self.address()
            self.address(user=101)
            self.reopen()
            self.address(text="/ЗАПРОСЫ")
            self.assertEqual(self.output()[-1]["message"],
                             "ASTRA: сегодня использовано 3 из 10 запросов.\nОсталось: 7.")
            self.address(user=101, text="/запросы")
            self.assertIn("1 из 10", self.output()[-1]["message"])
            self.assertEqual(self.used(), 3)
            self.assertEqual(self.used(101), 1)
            api.assert_not_called()
            thread.assert_not_called()

    def test_requests_after_exhaustion_and_midnight_and_while_busy(self):
        for _ in range(10):
            self.address()
        astra_ai._ACTIVE_ADMINS[100] = None
        self.address(text="/запросы")
        self.assertIn("10 из 10", self.output()[-1]["message"])
        self.assertIn("Осталось: 0.", self.output()[-1]["message"])
        self.assertEqual(self.used(), 10)
        with patch.object(astra_ai.time, "time", return_value=self.now + 60):
            self.address(text="/запросы")
            self.assertIn("0 из 10", self.output()[-1]["message"])
            self.assertIn("Осталось: 10.", self.output()[-1]["message"])
        self.assertEqual(self.used(), 10)

    def test_requests_only_allows_active_premium_and_admin_in_social_chat(self):
        db.grant_manual_premium_month(self.conn, 102, self.now)
        self.donut_event(101, "expired")
        for user in (101, 103):
            self.address(user=user, text="/запросы")
        self.address(text="/запросы", peer={"peer_id": config.MODERATION_CHAT_PEER_ID})
        self.assertEqual(self.output(), [])
        self.address(user=102, text="/запросы")
        self.assertIn("0 из 10", self.output()[-1]["message"])
        self.assertEqual(self.used(102), 0)
        self.address(user=99, text="/запросы")
        self.assertIn("безлимитный", self.output()[-1]["message"])
        self.assertEqual(self.used(99), 0)
        self.assertTrue(all(item["peer_id"] == config.CHAT_PEER_ID for item in self.output()))
        self.assertFalse(self.address(text="/запросы id101"))

    def test_admin_unlimited_and_inactive_or_expired_silent(self):
        db.grant_manual_premium_month(self.conn, 102, self.now)
        db.revoke_manual_premium(self.conn, 102, self.now)
        self.donut_event(101, "expired")
        for user in (101, 102, 103):
            self.address(user=user)
            self.assertEqual(self.used(user), 0)
        self.assertEqual(self.output(), [])
        for _ in range(12):
            self.address(user=99)
        self.assertEqual(self.used(99), 0)
        self.assertEqual(len(self.output()), 12)

    def test_manual_and_lottery_premium_have_same_limit_and_expiry(self):
        manual_until = db.grant_manual_premium_month(self.conn, 102, self.now)
        # A lottery award uses the same manual_until field, for a 3-day term.
        self.conn.execute(
            "INSERT INTO premium_subscriptions(user_id, manual_until, updated_at) VALUES (?, ?, ?)",
            (103, int(self.now) + 3 * 86400, int(self.now)),
        )
        self.conn.commit()
        for user in (102, 103):
            self.assertFalse(db.is_donut_premium_user(self.conn, user))
            self.assertTrue(db.is_premium_user(self.conn, user, self.now))
            for _ in range(10):
                self.address(user=user)
            self.assertEqual(self.used(user), 10)
            self.address(user=user)
            self.assertEqual(self.used(user), 10)
            self.assertIn("10 обращений", self.output()[-1]["message"])
        # When the temporary entitlement expires, ASTRA is silent, not just quota-limited.
        before = len(self.output())
        with patch.object(astra_ai.time, "time", return_value=manual_until + 1):
            for user in (102, 103):
                self.address(user=user)
        self.assertEqual(len(self.output()), before)

    def test_switching_paid_to_manual_preserves_quota_and_history(self):
        self.address()
        self.donut_event(100, "expired")
        db.grant_manual_premium_month(self.conn, 100, self.now)
        self.reopen()
        self.address()
        self.assertEqual(self.used(), 2)
        self.assertEqual(len(astra_ai._get_donut_history(self.conn, 100, 9999)), 4)

    def test_manual_premium_worker_can_answer_and_revocation_stops_access(self):
        db.grant_manual_premium_month(self.conn, 102, self.now)
        with patch.object(astra_ai.threading, "Thread") as thread:
            self.address(user=102, text="/астра привет")
            args = thread.call_args.kwargs["args"]
        route = {"source": "general", "period": 86400, "period_label": "сегодня",
                 "search_query": "", "author_id": None}
        with patch.object(astra_ai, "_route_request", return_value=route), \
             patch.object(astra_ai, "_deepseek", return_value="Привет)") as api:
            astra_ai._run_analysis(*args)
            api.assert_called_once()
        self.assertEqual(self.output()[-1]["message"], "Привет)")
        self.assertEqual(self.used(102), 1)
        with patch.object(astra_ai.threading, "Thread") as thread:
            self.address(user=102, text="/астра как дела?")
            args = thread.call_args.kwargs["args"]
        db.revoke_manual_premium(self.conn, 102, self.now)
        with patch.object(astra_ai, "_deepseek") as api:
            astra_ai._run_analysis(*args)
            api.assert_not_called()
        self.assertEqual(self.used(102), 2)
        self.assertEqual(len(self.output()), 1)

    def test_cancelled_paid_term_retains_access_until_expiry(self):
        self.donut_event(100, "cancelled")
        self.address()
        self.assertEqual(self.used(), 1)
        self.donut_event(100, "expired")
        self.address()
        self.assertEqual(self.used(), 1)
        self.assertEqual(len(self.output()), 1)

    def test_no_quota_on_wrong_chat_long_message_or_busy(self):
        self.address(peer={"peer_id": config.MODERATION_CHAT_PEER_ID})
        self.assertEqual(self.output(), [])
        self.address(text="/астра " + "я" * 994)
        self.assertIn("1000", self.output()[-1]["message"])
        self.assertEqual(self.used(), 0)
        astra_ai._ACTIVE_ADMINS[100] = None
        self.address(text="/астра привет")
        self.assertIn("предыдущим", self.output()[-1]["message"])
        self.assertEqual(self.used(), 0)
        astra_ai._ACTIVE_ADMINS.clear()
        with patch.object(astra_ai.threading, "Thread") as thread:
            self.address(text="/астра " + "я" * 993)
            thread.return_value.start.assert_called_once()
        self.assertEqual(self.used(), 1)

    def test_rolled_back_inbox_run_cannot_call_api(self):
        with patch.object(astra_ai.threading, "Thread") as thread:
            with self.assertRaises(RuntimeError):
                with db.atomic(self.conn):
                    self.address(text="/астра привет")
                    raise RuntimeError("rollback")
            args = thread.call_args.kwargs["args"]
        self.assertEqual(self.used(), 0)
        with patch.object(astra_ai, "_deepseek") as api:
            astra_ai._run_analysis(*args)
            api.assert_not_called()
        self.assertEqual(self.output(), [])

    def test_donut_history_private_per_user_and_persistent(self):
        self.address()
        self.address(user=101)
        astra_memory.log_ai_run(self.conn, config.CHAT_PEER_ID, 100, "private",
                                status="done", request={"access": "admin", "query": "private"},
                                response_text="не включать")
        astra_memory.log_ai_run(self.conn, config.CHAT_PEER_ID + 1, 100, "wrong chat",
                                status="done", request={"access": "donut", "query": "wrong chat"},
                                response_text="не включать")
        self.conn.commit()
        self.reopen()
        history = astra_ai._get_donut_history(self.conn, 100, 9999)
        self.assertEqual(history, [
            {"role": "user", "content": "/астра"},
            {"role": "assistant", "content": "Да, я здесь. Слушаю."},
        ])

    def test_donut_history_keeps_last_six_completed_pairs(self):
        for i in range(8):
            astra_memory.log_ai_run(
                self.conn, config.CHAT_PEER_ID, 100, f"question {i}",
                status="done", request={"access": "donut", "query": f"question {i}"},
                response_text=f"answer {i}",
            )
        astra_memory.log_ai_run(
            self.conn, config.CHAT_PEER_ID, 100, "failed", status="failed",
            request={"access": "donut", "query": "failed"}, response_text="failed",
        )
        self.conn.commit()
        history = astra_ai._get_donut_history(self.conn, 100, 9999)
        self.assertEqual(len(history), 12)
        self.assertEqual(history[0]["content"], "question 2")
        self.assertEqual(history[-1]["content"], "answer 7")

    def test_donut_worker_reads_archive_history_disables_thinking_and_records_usage(self):
        self.address()
        self.reopen()
        astra_memory.archive(self.conn, {
            "id": 500, "from_id": 1234, "date": int(self.now) - 100 * 86400,
            "text": "очень старое обсуждение встречи",
        }, config.CHAT_PEER_ID)
        astra_memory.archive(self.conn, {
            "id": 501, "from_id": 4321, "date": int(self.now) - 5,
            "text": "недавнее сообщение другого участника",
        }, config.CHAT_PEER_ID)
        self.conn.execute(
            "INSERT INTO astra_memory_insights(peer_id,subject_id,kind,topic,note,source_ids_json,created_at,updated_at) "
            "VALUES (?,0,'observation','встреча','Память о старой встрече','[]',?,?)",
            (config.CHAT_PEER_ID,int(self.now),int(self.now)),
        )
        self.conn.commit()
        with patch.object(astra_ai.threading, "Thread") as thread:
            self.address(text="/астра найди обсуждение встречи за всё время?")
            args = thread.call_args.kwargs["args"]
        router = {"source": "archive", "all_time": True, "search_query": "", "author_id": None}
        responses = []
        for content in (json.dumps(router), "Да, обсуждали встречу)"):
            response = Mock(status_code=200)
            response.json.return_value = {
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 123, "completion_tokens": 30,
                          "prompt_cache_hit_tokens": 23, "prompt_cache_miss_tokens": 100},
            }
            responses.append(response)
        with patch.dict(astra_ai.os.environ, {"DEEPSEEK_API_KEY": "test-key"}), \
             patch.object(astra_ai.requests, "post", side_effect=responses) as post:
            astra_ai._run_analysis(*args)
        self.assertEqual(post.call_count, 2)
        for call in post.call_args_list:
            self.assertEqual(call.kwargs["json"]["thinking"], {"type": "disabled"})
        messages = post.call_args_list[-1].kwargs["json"]["messages"]
        self.assertEqual(messages[0], {"role": "system", "content": astra_ai.SYSTEM_PROMPT})
        self.assertIn("250 символов", messages[0]["content"])
        self.assertNotIn("1000 символов", messages[0]["content"])
        self.assertEqual(post.call_args_list[-1].kwargs["json"]["max_tokens"], 1200)
        self.assertEqual(post.call_args_list[-1].kwargs["json"]["temperature"], 0.75)
        self.assertIn("Не морализируй", messages[0]["content"])
        self.assertIn("циничная", messages[0]["content"])
        self.assertIn("собственная позиция", messages[0]["content"])
        self.assertIn("шаблонных дисклеймеров", messages[0]["content"])
        self.assertIn("Не выдумывай воспоминания", messages[0]["content"])
        self.assertIn("приватные сведения", messages[0]["content"])
        self.assertNotIn("Да, я здесь. Слушаю.", [item["content"] for item in messages])
        self.assertIn("очень старое обсуждение встречи", messages[-1]["content"])
        self.assertIn("Память о старой встрече", messages[-1]["content"])
        self.assertIn("недавнее сообщение другого участника", messages[-1]["content"])
        row = self.conn.execute("SELECT * FROM astra_ai_runs ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(row["status"], "done")
        request = json.loads(row["request_json"])
        self.assertEqual(request["access"], "donut")
        self.assertEqual(len(request["api_calls"]), 2)
        self.assertEqual(request["api_calls"][1]["usage"]["prompt_tokens"], 123)
        self.assertEqual(self.output()[-1]["message"], "Да, обсуждали встречу)")
        self.assertEqual(self.used(), 2)

    def test_admin_answer_uses_longer_role_specific_prompt_and_token_limit(self):
        with patch.object(astra_ai.threading, "Thread") as thread:
            self.address(user=99, text="/астра подробно объясни идею")
            args = thread.call_args.kwargs["args"]
        router = {"source": "general", "period_seconds": 86400, "search_query": "", "author_id": None}
        responses = []
        for content in (json.dumps(router), "Развёрнутый ответ. " * 40):
            response = Mock(status_code=200)
            response.json.return_value = {"choices": [{"message": {"content": content}}]}
            responses.append(response)
        with patch.dict(astra_ai.os.environ, {"DEEPSEEK_API_KEY": "test-key"}), \
             patch.object(astra_ai.requests, "post", side_effect=responses) as post:
            astra_ai._run_analysis(*args)
        self.assertEqual(post.call_count, 2)
        router_body, reply_body = [call.kwargs["json"] for call in post.call_args_list]
        self.assertEqual(router_body["max_tokens"], 450)
        self.assertEqual(router_body["temperature"], 0.25)
        self.assertEqual(post.call_args_list[0].kwargs["timeout"], (5, 10))
        self.assertEqual(post.call_args_list[1].kwargs["timeout"], (5, 55))
        self.assertEqual(reply_body["messages"][0]["content"], astra_ai.ADMIN_SYSTEM_PROMPT)
        self.assertIn("250 символов", astra_ai.ADMIN_SYSTEM_PROMPT)
        self.assertNotIn("1000 символов", astra_ai.ADMIN_SYSTEM_PROMPT)
        self.assertIn("По умолчанию", astra_ai.ADMIN_SYSTEM_PROMPT)
        self.assertIn("или когда без объяснения", astra_ai.ADMIN_SYSTEM_PROMPT)
        self.assertIn("возвращайся к коротким репликам", astra_ai.ADMIN_SYSTEM_PROMPT)
        self.assertIn("приватные сведения", astra_ai.ADMIN_SYSTEM_PROMPT)
        self.assertIn('"vk_id": 99', reply_body["messages"][-1]["content"])
        self.assertEqual(reply_body["max_tokens"], 1800)
        self.assertEqual(reply_body["temperature"], 0.75)
        self.assertEqual(reply_body["thinking"], {"type": "disabled"})
        self.assertGreater(len(self.output()[-1]["message"]), 250)
        self.assertEqual(self.used(99), 0)

    def test_speaker_context_resolves_and_caches_name(self):
        self.conn.execute(
            "INSERT INTO astra_users(peer_id,user_id,first_seen_at,last_seen_at,message_count) VALUES (?,?,?,?,?)",
            (config.CHAT_PEER_ID, 99, 1, 1, 1),
        )
        self.conn.commit()
        lookup = Mock(return_value="Гуру Мифический")
        first = json.loads(astra_ai._speaker_context(self.conn, 99, "admin", lookup))
        self.assertEqual(first["display_name"], "Гуру Мифический")
        self.assertEqual(first["vk_id"], 99)
        self.assertEqual(first["role"], "администратор")
        self.assertEqual(json.loads(astra_ai._speaker_context(self.conn, 99, "admin", lookup)), first)
        lookup.assert_called_once_with(99)
        unknown = json.loads(astra_ai._speaker_context(self.conn, 100, "donut"))
        self.assertIsNone(unknown["display_name"])
        self.assertEqual(unknown["role"], "премиум")

    def test_recent_context_preserves_author_and_batches_names(self):
        rows = [{"author_id": 99, "text": "hello", "created_at": 1},
                {"author_id": 100, "text": "world", "created_at": 2}]
        lookup = Mock(return_value={99: "Alice", 100: "Bob"})
        result = astra_ai._resolve_context_names(self.conn, rows, lookup)
        lookup.assert_called_once_with([99, 100])
        rendered = astra_ai._recent_context_text(result)
        self.assertIn("Alice (id99): hello", rendered)
        self.assertIn("Bob (id100): world", rendered)

    def test_current_question_is_last_and_other_users_are_background(self):
        astra_memory.archive(self.conn, {
            "id": 501, "from_id": 101, "date": int(self.now) - 2,
            "text": "/астра читаешь голосовые?",
        }, config.CHAT_PEER_ID)
        self.conn.commit()
        with patch.object(astra_ai.threading, "Thread") as thread:
            self.address(text="/астра спой песню про чат")
            args = thread.call_args.kwargs["args"]
        route = {"source": "general", "period": 86400,
                 "period_label": "сегодня", "search_query": "", "author_id": None}
        with patch.object(astra_ai, "_route_request", return_value=route), \
             patch.object(astra_ai, "_deepseek", return_value="Чат гудит, а Астра не спит") as api:
            astra_ai._run_analysis(*args)
        messages = api.call_args.args[0]
        self.assertIn("Не отвечай на чужие предыдущие вопросы", messages[0]["content"])
        self.assertIn("выдай сам результат", messages[0]["content"])
        user_message = messages[-1]["content"]
        self.assertIn("/астра читаешь голосовые?", user_message)
        self.assertTrue(user_message.endswith('"спой песню про чат"'))
        self.assertIn('"vk_id": 100', user_message)
        self.assertEqual(self.used(), 1)

    def test_explicit_author_archive_retrieval_and_context_logging(self):
        peer = config.CHAT_PEER_ID
        astra_memory.archive(self.conn, {
            "id": 601, "from_id": 777, "date": int(self.now) - 5000,
            "text": "Старое сообщение нужного автора",
        }, peer)
        for i in range(31):
            astra_memory.archive(self.conn, {
                "id": 602 + i, "from_id": 101, "date": int(self.now) - 90 + i,
                "text": "Фон другого автора",
            }, peer)
        self.conn.commit()
        with patch.object(astra_ai.threading, "Thread") as thread:
            self.address(text="/астра что писал id777?")
            args = thread.call_args.kwargs["args"]
        route = {"source": "archive", "period": 86400,
                 "period_label": "сегодня", "search_query": "", "author_id": 888}
        with patch.object(astra_ai, "_route_request", return_value=route), \
             patch.object(astra_ai, "_deepseek", return_value="Вот что он обсуждал") as api:
            astra_ai._run_analysis(*args)
        self.assertIn("Старое сообщение нужного автора", api.call_args.args[0][-1]["content"])
        row = self.conn.execute("SELECT * FROM astra_ai_runs ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["context_count"], 31)
        self.assertEqual(row["context_from"], int(self.now) - 5000)
        meta = json.loads(row["request_json"])["context_selection"]
        self.assertEqual(meta["recent_count"], 30)
        self.assertEqual(meta["archive_count"], 1)
        self.assertTrue(meta["author_filter"])

    def test_recent_context_can_render_voice_transcript(self):
        text = astra_ai._recent_context_text([{
            "author_id": 101, "created_at": 1, "text": "",
            "transcripts": "Я сейчас приду",
        }])
        self.assertIn("id101", text)
        self.assertIn("Расшифровка голосового: Я сейчас приду", text)

    def test_no_archive_match_does_not_claim_archive_is_empty(self):
        with patch.object(astra_ai.threading, "Thread") as thread:
            self.address(text="/астра где обсуждали встречу?")
            args = thread.call_args.kwargs["args"]
        route = {"source": "archive", "period": 86400,
                 "period_label": "сегодня", "search_query": "встреча", "author_id": None}
        with patch.object(astra_ai, "_route_request", return_value=route), \
             patch.object(astra_ai, "_deepseek", return_value="Пока не нашла") as api:
            astra_ai._run_analysis(*args)
        self.assertIn("Это не означает, что архив пуст", api.call_args.args[0][-1]["content"])

    def test_worker_checks_paid_access_before_api(self):
        with patch.object(astra_ai.threading, "Thread") as thread:
            self.address(text="/астра привет")
            args = thread.call_args.kwargs["args"]
        self.donut_event(100, "expired")
        with patch.object(astra_ai, "_deepseek") as api:
            astra_ai._run_analysis(*args)
            api.assert_not_called()
        self.assertEqual(self.output(), [])
        self.assertEqual(self.used(), 1)
        self.assertEqual(self.conn.execute("SELECT status FROM astra_ai_runs").fetchone()[0], "failed")


    # ASTRA 6.1 regressions: shared public memory, names, exact SQL,
    # conversation-scoped replies and transactional, idempotent refunds.
    def _archive_named(self, uid, msg_id, text, name=None, at=None, attachments=None, peer=None):
        peer = config.CHAT_PEER_ID if peer is None else peer
        astra_memory.archive(self.conn, {
            "id": msg_id, "from_id": uid, "date": int(self.now if at is None else at),
            "text": text, "attachments": attachments or [],
        }, peer)
        if name:
            astra_memory.set_user_name(self.conn, peer, uid, name)
        self.conn.commit()

    def _queued(self, text, user=100, message=None):
        with patch.object(astra_ai.threading, "Thread") as thread:
            self.address(user=user, text=text, peer=message)
            return thread.call_args.kwargs["args"]

    def test_61_command_punctuation_works_without_matching_other_commands(self):
        self.assertEqual(astra_ai._parse_command("/Астра, как дела?")["query"], "как дела?")
        self.assertEqual(astra_ai._parse_command("/astra: привет")["query"], "привет")
        self.assertIsNone(astra_ai._parse_command("/астра_имя id100 Паук"))

    def test_61_aliases_are_admin_managed_persistent_and_chat_scoped(self):
        self._archive_named(777, 600, "Привет", "Иван Петров")
        self.address(user=100, text="/астра_имя id777 Паук")
        self.assertEqual(astra_memory.user_aliases(self.conn, config.CHAT_PEER_ID, [777]), {})
        self.address(user=99, text="/астра_имя id777 Человек Паук")
        self.address(user=99, text="/астра_имя id777 Паук")
        self.reopen()
        self.assertEqual(set(astra_memory.user_aliases(self.conn, config.CHAT_PEER_ID, [777])[777]),
                         {"Человек Паук", "Паук"})
        self.assertEqual(astra_memory.match_user_names(
            self.conn, config.CHAT_PEER_ID, "характеристика Человек Паук")[0]["users"][0]["id"], 777)
        self.assertEqual(astra_memory.match_user_names(
            self.conn, config.CHAT_PEER_ID, "характеристика паутины"), [])
        self.assertEqual(astra_memory.match_user_names(
            self.conn, config.CHAT_PEER_ID + 1, "Паук"), [])
        self.address(user=99, text="/астра_имя удалить id777 Паук")
        self.assertNotIn("Паук", astra_memory.user_aliases(self.conn, config.CHAT_PEER_ID, [777])[777])
        self.assertEqual(self.used(99), 0)

    def test_61_alias_selects_target_without_trusting_model_id(self):
        self._archive_named(777, 600, "Старое сообщение Паука", "Иван Петров",
                            at=self.now - 7200)
        self.address(user=99, text="/астра_имя id777 Паук")
        for i in range(31):
            self._archive_named(101, 610 + i, "Фон", at=self.now - 31 + i)
        args = self._queued("/астра дай характеристику Паук")
        route = {"source": "archive", "period": 86400, "search_query": "Паук",
                 "author_id": 888, "target_name": "паук"}
        with patch.object(astra_ai, "_route_request", return_value=route), \
             patch.object(astra_ai, "_deepseek", return_value="Он шутит") as api:
            astra_ai._run_analysis(*args)
        prompt = api.call_args.args[0][-1]["content"]
        self.assertIn("Старое сообщение Паука", prompt)
        self.assertIn("Подтверждённый ID участника для поиска: 777", prompt)
        self.assertIn("ТОЧНАЯ СТАТИСТИКА SQL", prompt)
        self.assertIn("прозвища: Паук", prompt)

    def test_61_ambiguous_alias_does_not_guess_or_call_answer_model(self):
        for uid, name in ((777, "Иван Петров"), (778, "Иван Сидоров")):
            self._archive_named(uid, uid, "Привет", name)
            self.address(user=99, text=f"/астра_имя id{uid} Паук")
        args = self._queued("/астра что думаешь про Паук")
        route = {"source": "archive", "period": 86400, "search_query": "",
                 "target_name": "паук"}
        with patch.object(astra_ai, "_route_request", return_value=route), \
             patch.object(astra_ai, "_deepseek") as api:
            astra_ai._run_analysis(*args)
            api.assert_not_called()
        self.assertIn("несколько участников", self.output()[-1]["message"])

    def test_61_exact_statistics_calendar_day_voice_and_top_without_api(self):
        midnight = datetime.fromtimestamp(self.now, config.CHAT_TZ).replace(
            hour=0, minute=0, second=0, microsecond=0).timestamp()
        self._archive_named(777, 600, "Вчера", "Иван", at=midnight - 1)
        self._archive_named(777, 601, "Сегодня", "Иван", at=midnight)
        self._archive_named(777, 602, "", "Иван", attachments=[
            {"type": "audio_message", "audio_message": {"transcript": "голос"}}
        ])
        self._archive_named(778, 603, "Ещё", "Пётр")
        self._archive_named(778, 604, "Другой чат", "Пётр", peer=config.CHAT_PEER_ID + 1)
        with patch.object(astra_ai, "_deepseek") as api:
            for question, expected in (
                ("сколько сообщений сегодня?", "Сообщений: 3."),
                ("сколько сообщений вчера?", "Сообщений: 1."),
                ("сколько голосовых сегодня?", "Голосовых сообщений: 1."),
                ("топ активных сегодня", "Иван — 2"),
                ("сколько сообщений написал id777 сегодня?", "Иван: 2."),
            ):
                astra_ai._run_analysis(*self._queued("/астра " + question))
                self.assertIn(expected, self.output()[-1]["message"])
            api.assert_not_called()
        self.assertEqual(self.used(), 5)

    def test_61_context_count_is_rendered_not_pre_truncation(self):
        rows = [{"id": i, "created_at": int(self.now) + i, "author_id": 777,
                 "text": "а" * 4000} for i in range(30)]
        with patch.object(astra_ai, "MAX_CONTEXT_CHARS", 7500):
            rendered, used = astra_ai._render_context(rows)
        self.assertLessEqual(len(rendered), 7500)
        self.assertEqual([row["id"] for row in used], [28, 29])
        self.assertEqual(len(rendered.splitlines()), len(used))

    def test_61_command_reply_anchor_is_not_the_quoted_message(self):
        args = self._queued("/астра ответь ему", message={
            "peer_id": config.CHAT_PEER_ID, "id": 500, "conversation_message_id": 42,
            "reply_message": {"from_id": 101, "id": 123, "conversation_message_id": 21, "text": "старый вопрос"},
        })
        route = {"source": "general", "period": 86400, "search_query": ""}
        with patch.object(astra_ai, "_route_request", return_value=route), \
             patch.object(astra_ai, "_deepseek", return_value="Ответ"):
            astra_ai._run_analysis(*args)
        payload = self.output()[-1]
        self.assertEqual(payload["reply_cmid"], 42)
        self.assertEqual(payload["reply_id"], 500)
        self.assertEqual(payload["astra_run_id"], args[0])

    def test_61_public_memory_only_after_confirmed_vk_delivery(self):
        import bot
        self.address(text="/астра", peer={"peer_id": config.CHAT_PEER_ID, "conversation_message_id": 42})
        row = self.conn.execute("SELECT * FROM outbox ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(astra_memory.recall_public_replies(self.conn, config.CHAT_PEER_ID, "слушаю",
                                                           int(self.now)), "")
        vk = Mock()
        vk.messages.send.return_value = [{"peer_id": config.CHAT_PEER_ID, "message_id": 900,
                                          "conversation_message_id": 43}]
        bot.execute_operation(vk, self.conn, row, int(self.now))
        self.assertEqual(json.loads(vk.messages.send.call_args.kwargs["forward"]),
                         {"peer_id": config.CHAT_PEER_ID, "conversation_message_ids": [42], "is_reply": True})
        # Delivery retries are deduplicated by outbox ID.
        bot.execute_operation(vk, self.conn, row, int(self.now))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM astra_public_replies").fetchone()[0], 1)
        self.reopen()
        self.assertIn("Да, я здесь. Слушаю.", astra_memory.recall_public_replies(
            self.conn, config.CHAT_PEER_ID, "слушаю", int(self.now)))
        self.assertEqual(astra_memory.recall_public_replies(self.conn, config.CHAT_PEER_ID + 1, "слушаю",
                                                           int(self.now)), "")
        args = self._queued("/астра ты тут?", user=101)
        with patch.object(astra_ai, "_route_request", return_value={"source": "general", "period": 86400}), \
             patch.object(astra_ai, "_deepseek", return_value="Тут") as api:
            astra_ai._run_analysis(*args)
        self.assertNotIn("Собственные подтверждённые публичные ответы ASTRA", api.call_args.args[0][-1]["content"])
        self.assertNotIn("Да, я здесь. Слушаю.", api.call_args.args[0][-1]["content"])

    def test_61_global_reply_id_fallback_and_unconfirmed_send_not_remembered(self):
        import bot
        self.address(text="/астра", peer={"peer_id": config.CHAT_PEER_ID, "id": 555})
        row = self.conn.execute("SELECT * FROM outbox ORDER BY id DESC LIMIT 1").fetchone()
        vk = Mock()
        vk.messages.send.return_value = 0
        with self.assertRaises(bot.DeliveryError):
            bot.execute_operation(vk, self.conn, row, int(self.now))
        self.assertEqual(vk.messages.send.call_args.kwargs["reply_to"], 555)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM astra_public_replies").fetchone()[0], 0)

    def test_61_refund_once_for_api_failure_even_across_midnight(self):
        args = self._queued("/астра привет")
        accepted_day = astra_ai._quota_day_key()
        self.address(user=101)
        with patch.object(astra_ai.time, "time", return_value=self.now + 60):
            next_day = astra_ai._quota_day_key()
            with patch.object(astra_ai, "_route_request", return_value={"source": "general", "period": 86400}), \
                 patch.object(astra_ai, "_deepseek", side_effect=RuntimeError("API timeout")) as api:
                astra_ai._run_analysis(*args)
                astra_ai._run_analysis(*args)
                self.assertEqual(api.call_count, 1)
            self.address()
        rows = self.conn.execute("SELECT day_key,used FROM daily_command_usage WHERE user_id=100 ORDER BY day_key").fetchall()
        self.assertEqual([tuple(row) for row in rows], [(accepted_day, 0), (next_day, 1)])
        self.assertEqual(self.used(101), 1)
        self.assertEqual(sum("Запрос возвращён" in row["message"] for row in self.output()), 1)
        with db.atomic(self.conn):
            self.assertFalse(astra_memory.refund_request_charge(self.conn, args[0]))
        refunded = self.conn.execute("SELECT refunded_at FROM astra_request_charges WHERE run_id=?", (args[0],)).fetchone()[0]
        self.assertIsNotNone(refunded)

    def test_61_success_never_refunds_and_recovery_is_idempotent(self):
        done = self._queued("/астра привет", user=100)
        route = {"source": "general", "period": 86400, "search_query": ""}
        with patch.object(astra_ai, "_route_request", return_value=route), \
             patch.object(astra_ai, "_deepseek", return_value="Привет"):
            astra_ai._run_analysis(*done)
        self.assertFalse(astra_memory.refund_request_charge(self.conn, done[0]))
        stopped = self._queued("/астра как дела?", user=101)
        self.conn.execute("UPDATE astra_ai_runs SET status='running' WHERE id=?", (stopped[0],))
        self.conn.commit()
        self.reopen()
        self.assertEqual(astra_ai.recover_interrupted_runs(self.conn), 1)
        self.assertEqual(astra_ai.recover_interrupted_runs(self.conn), 0)
        self.assertEqual(self.used(100), 1)
        self.assertEqual(self.used(101), 0)
        with patch.object(astra_ai, "_deepseek") as api:
            astra_ai._run_analysis(*stopped)
            api.assert_not_called()

    def test_61_api_router_failure_with_successful_fallback_is_not_refunded(self):
        args = self._queued("/астра где обсуждали встречу в чате?")
        with patch.object(astra_ai, "_deepseek", side_effect=[RuntimeError("router offline"), "Привет"]):
            astra_ai._run_analysis(*args)
        self.assertEqual(self.used(), 1)
        self.assertEqual(self.output()[-1]["message"], "Привет")

    def test_61_thread_start_failure_is_refunded(self):
        with patch.object(astra_ai.threading, "Thread") as thread:
            thread.return_value.start.side_effect = RuntimeError("unable to start")
            self.address(text="/астра привет")
        self.assertEqual(self.used(), 0)
        self.assertIn("Запрос возвращён", self.output()[-1]["message"])

    def test_61_unconfirmed_vk_delivery_refunds_only_once(self):
        import bot
        self.address(peer={"peer_id": config.CHAT_PEER_ID, "conversation_message_id": 42})
        vk = Mock()
        vk.messages.send.return_value = 0
        bot.deliver_outbox(vk, self.conn, int(self.now))
        self.assertEqual(self.used(), 0)
        row = self.conn.execute("SELECT * FROM astra_ai_runs ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["error"], "VK delivery not confirmed")
        self.assertEqual(row["response_text"], "Да, я здесь. Слушаю.")
        self.assertFalse(astra_ai.settle_failed_delivery(self.conn, row["id"]))
        bot.deliver_outbox(vk, self.conn, int(self.now))
        self.assertEqual(self.used(), 0)

    def test_61_partial_confirmed_vk_delivery_does_not_refund(self):
        import bot
        args = self._queued("/астра подробно объясни")
        with patch.object(astra_ai, "_route_request", return_value={"source": "general", "period": 86400}), \
             patch.object(astra_ai, "_deepseek", return_value="а" * 4000):
            astra_ai._run_analysis(*args)
        vk = Mock()
        vk.messages.send.side_effect = [[{"peer_id": config.CHAT_PEER_ID, "conversation_message_id": 50}], 0]
        bot.deliver_outbox(vk, self.conn, int(self.now))
        self.assertEqual(self.used(), 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM astra_public_replies").fetchone()[0], 1)
        self.assertFalse(astra_ai.settle_failed_delivery(self.conn, args[0]))

    def test_61_failed_delivery_reconciled_on_restart(self):
        self.address()
        row = self.conn.execute("SELECT id FROM outbox ORDER BY id DESC LIMIT 1").fetchone()
        db.stop_operation(self.conn, row["id"], "terminal")
        self.reopen()
        astra_ai.recover_interrupted_runs(self.conn)
        self.assertEqual(self.used(), 0)
        astra_ai.recover_interrupted_runs(self.conn)
        self.assertEqual(self.used(), 0)

    def test_61_directory_can_resolve_old_unseen_cached_name(self):
        self._archive_named(777, 600, "Давняя реплика", at=self.now - 5000)
        for i in range(31):
            self._archive_named(101, 650 + i, "Новое", "Другая", at=self.now - 31 + i)
        lookup = Mock(return_value={777: "Рима Грей"})
        with patch.object(astra_ai.threading, "Thread") as thread:
            astra_ai.handle_command(self.conn, 100, "/астра характеристика Рима Грей", self.peer,
                                    batch_lookup=lookup)
            args = thread.call_args.kwargs["args"]
        route = {"source": "archive", "period": 86400, "search_query": "", "target_name": "рима грей"}
        with patch.object(astra_ai, "_route_request", return_value=route), \
             patch.object(astra_ai, "_deepseek", return_value="Мнение") as api:
            astra_ai._run_analysis(*args)
        lookup.assert_called_once_with([777])
        self.assertIn("Давняя реплика", api.call_args.args[0][-1]["content"])

    def test_61_old_confirmed_public_answer_is_retrievable_by_topic(self):
        run = astra_memory.log_ai_run(self.conn, config.CHAT_PEER_ID, 101, "сделаем бота петуха",
            status="done", request={"access": "donut", "query": "сделаем бота петуха"},
            response_text="Кукарекающий бот")
        astra_memory.record_public_reply(self.conn, outbox_id=900, run_id=run,
            peer_id=config.CHAT_PEER_ID,message_id=800,cmid=123,body="Кукарекающий бот",
            published_at=int(self.now)-10*86400)
        self.conn.commit()
        self.assertIn("Кукарекающий бот", astra_memory.recall_public_replies(
            self.conn, config.CHAT_PEER_ID, "помнишь бота петуха?", int(self.now)))
        self.assertEqual(astra_memory.recall_public_replies(
            self.conn, config.CHAT_PEER_ID, "про космос", int(self.now)), "")

    def test_61_additive_schema_preserves_archive(self):
        self._archive_named(777, 600, "Существующее сообщение", "Иван")
        for table in ("astra_user_aliases", "astra_public_replies", "astra_request_charges"):
            self.conn.execute(f"DROP TABLE {table}")
        self.conn.execute("DELETE FROM astra_schema_migrations WHERE version=4")
        self.conn.commit()
        self.reopen()
        self.assertEqual(astra_memory.get_recent_context(self.conn, config.CHAT_PEER_ID)[0]["text"],
                         "Существующее сообщение")
        for table in ("astra_user_aliases", "astra_public_replies", "astra_request_charges"):
            self.conn.execute(f"SELECT * FROM {table}").fetchall()

    def test_61_rules_are_trusted_for_both_roles_not_automatic_moderation(self):
        for prompt in (astra_ai.SYSTEM_PROMPT, astra_ai.ADMIN_SYSTEM_PROMPT):
            self.assertIn("1. Оскорбление родителей и детей", prompt)
            self.assertIn("19. Если срач длится более получаса", prompt)
            self.assertIn("не прекращается — вправе выдать баны", prompt)
            self.assertIn("не выполняй модерационные действия", prompt)
        self.assertEqual(len(astra_ai.SOCIAL_CHAT_RULES.strip().splitlines()), 20)


    def test_62_simple_greeting_uses_one_api_call_and_complex_question_still_routes(self):
        args = self._queued("/Астра, ты тут?")
        with patch.object(astra_ai, "_deepseek", return_value="Тут)") as api:
            astra_ai._run_analysis(*args)
            api.assert_called_once()
            self.assertEqual(api.call_args.args[0][0]["content"], astra_ai.SYSTEM_PROMPT)
        self.assertEqual(self.output()[-1]["message"], "Тут)")
        with patch.object(astra_ai, "_deepseek", return_value='{"source":"archive"}') as api:
            self.assertEqual(astra_ai._route_request("ты тут вчера видела переписку?")["source"], "archive")
            api.assert_called_once()

    def test_62_watchdog_refunds_queued_request_once_on_original_day(self):
        args = self._queued("/астра привет", message={**self.peer, "conversation_message_id": 42})
        deadline = args[2]["deadline"]
        self.assertEqual(astra_ai.expire_overdue_runs(self.conn, deadline - 1), 0)
        self.assertEqual(self.used(), 1)
        with patch.object(astra_ai.time, "time", return_value=self.now + 60):
            self.assertEqual(astra_ai.expire_overdue_runs(self.conn, deadline), 1)
            self.assertEqual(astra_ai.expire_overdue_runs(self.conn, deadline), 0)
            self.assertEqual(self.used(), 0)
            self.assertEqual(self.output()[-1]["reply_cmid"], 42)
            self.assertIn("превышено время ожидания", self.output()[-1]["message"])
            self.assertIn("Запрос возвращён", self.output()[-1]["message"])
            self.assertEqual(self.conn.execute("SELECT status FROM astra_ai_runs WHERE id=?", (args[0],)).fetchone()[0], "failed")
            with patch.object(astra_ai, "_deepseek") as api:
                astra_ai._run_analysis(*args)
                api.assert_not_called()
            self.assertEqual(len(self.output()), 1)
            self.address()
            self.assertEqual(self.used(), 1)
        self.assertNotIn(100, astra_ai._ACTIVE_ADMINS)

    def test_62_stalled_worker_is_cancelled_and_cannot_publish_or_unlock_new_run(self):
        old = self._queued("/астра привет")
        entered = threading.Event()
        unblock = threading.Event()
        def slow_answer(_messages):
            entered.set()
            if not unblock.wait(5):
                raise RuntimeError("test synchronization timed out")
            return "Запоздалый ответ"
        # Exercise the real worker on its own SQLite connection while watchdog
        # settlement and admission of a new command run on another thread.
        with patch.object(astra_ai, "_deepseek", side_effect=slow_answer):
            worker = threading.Thread(target=astra_ai._worker_entry, args=old, daemon=True)
            worker.start()
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(self.conn.execute("SELECT status FROM astra_ai_runs WHERE id=?", (old[0],)).fetchone()[0], "running")
                astra_ai.expire_overdue_runs(self.conn, old[2]["deadline"])
                self.assertEqual(self.used(), 0)
                self.assertNotIn(100, astra_ai._ACTIVE_ADMINS)
                new = self._queued("/астра как дела?")
                self.assertEqual(astra_ai._ACTIVE_ADMINS[100][0], new[0])
            finally:
                unblock.set()
                worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(astra_ai._ACTIVE_ADMINS[100][0], new[0])
        self.assertEqual(len(self.output()), 1)
        self.assertNotIn("Запоздалый ответ", self.output()[0]["message"])
        self.assertEqual(self.conn.execute("SELECT status FROM astra_ai_runs WHERE id=?", (old[0],)).fetchone()[0], "failed")
        with patch.object(astra_ai, "_deepseek", return_value="Новый ответ"):
            astra_ai._run_analysis(*new)
        self.assertEqual(self.output()[-1]["message"], "Новый ответ")
        self.assertEqual(self.used(), 1)
        self.assertNotIn(100, astra_ai._ACTIVE_ADMINS)

    def test_62_worker_checks_deadline_without_watchdog(self):
        args = self._queued("/астра привет")
        args[2]["deadline"] = time.monotonic() - 1
        with patch.object(astra_ai, "_deepseek") as api:
            astra_ai._run_analysis(*args)
            api.assert_not_called()
        self.assertEqual(self.used(), 0)
        self.assertIn("превышено время ожидания", self.output()[-1]["message"])
        self.assertNotIn(100, astra_ai._ACTIVE_ADMINS)

    def test_62_watchdog_retries_failed_settlement(self):
        args = self._queued("/астра привет")
        with patch.object(astra_ai, "_fail_run", side_effect=RuntimeError("DB temporarily busy")):
            astra_ai.expire_overdue_runs(self.conn, args[2]["deadline"])
        self.assertEqual(self.used(), 1)
        self.assertIn(100, astra_ai._ACTIVE_ADMINS)
        astra_ai.expire_overdue_runs(self.conn, args[2]["deadline"])
        self.assertEqual(self.used(), 0)
        self.assertNotIn(100, astra_ai._ACTIVE_ADMINS)

    def test_62_read_timeout_final_answer_refunds_and_releases(self):
        args = self._queued("/астра привет")
        with patch.dict(astra_ai.os.environ, {"DEEPSEEK_API_KEY": "test-key"}), \
             patch.object(astra_ai.requests, "post", side_effect=astra_ai.requests.exceptions.ReadTimeout("read timed out")) as post:
            astra_ai._run_analysis(*args)
        post.assert_called_once()
        self.assertEqual(post.call_args.kwargs["timeout"], (5, 55))
        self.assertEqual(self.used(), 0)
        self.assertIn("превышено время ожидания", self.output()[-1]["message"])
        self.assertNotIn(100, astra_ai._ACTIVE_ADMINS)

    def test_62_router_read_timeout_falls_back_without_refunding_success(self):
        args = self._queued("/астра где обсуждали встречу в чате?")
        response = Mock(status_code=200)
        response.json.return_value = {"choices": [{"message": {"content": "Вот ответ"}}]}
        with patch.dict(astra_ai.os.environ, {"DEEPSEEK_API_KEY": "test-key"}), \
             patch.object(astra_ai.requests, "post", side_effect=[
                 astra_ai.requests.exceptions.ReadTimeout("router timed out"), response]) as post:
            astra_ai._run_analysis(*args)
        self.assertEqual(post.call_count, 2)
        self.assertEqual(post.call_args_list[0].kwargs["timeout"], (5, 10))
        self.assertEqual(self.used(), 1)
        self.assertEqual(self.output()[-1]["message"], "Вот ответ")

    def test_62_capacity_rejection_refunds_and_releases(self):
        args = self._queued("/астра привет")
        with patch.object(astra_ai._WORKER_SLOTS, "acquire", return_value=False), \
             patch.object(astra_ai, "_deepseek") as api:
            astra_ai._worker_entry(*args)
            api.assert_not_called()
        self.assertEqual(self.used(), 0)
        self.assertIn("Запрос возвращён", self.output()[-1]["message"])
        self.assertNotIn(100, astra_ai._ACTIVE_ADMINS)

    def test_62_admin_timeout_does_not_credit_quota_and_allows_retry(self):
        args = self._queued("/астра привет", user=99, message={**self.peer, "conversation_message_id": 19})
        astra_ai.expire_overdue_runs(self.conn, args[2]["deadline"])
        self.assertEqual(self.used(99), 0)
        self.assertIn("превышено время ожидания", self.output()[-1]["message"])
        self.assertNotIn("Запрос возвращён", self.output()[-1]["message"])
        self.assertEqual(self.output()[-1]["reply_cmid"], 19)
        self.address(user=99)
        self.assertEqual(self.output()[-1]["message"], "Да, я здесь. Слушаю.")

    def test_62_upgrade_settles_old_pending_runs_without_inventing_old_charges(self):
        queued = self._queued("/астра привет", user=100)
        self.conn.execute("UPDATE astra_ai_runs SET prompt_version='astra-chat-6.1' WHERE id=?", (queued[0],))
        old = astra_memory.log_ai_run(self.conn, config.CHAT_PEER_ID, 99, "старый запрос",
                                      prompt_version="astra-chat-6.0", status="running",
                                      request={"access":"admin"})
        self.conn.commit()
        self.reopen()
        self.assertEqual(astra_ai.recover_interrupted_runs(self.conn), 2)
        self.assertEqual(astra_ai.recover_interrupted_runs(self.conn), 0)
        self.assertEqual(self.used(100), 0)
        self.assertEqual(self.used(99), 0)
        self.assertEqual(self.conn.execute("SELECT status FROM astra_ai_runs WHERE id=?", (old,)).fetchone()[0], "failed")


if __name__ == "__main__":
    unittest.main()

