import json
import tempfile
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
        astra_ai._ACTIVE_ADMINS.add(100)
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
        astra_ai._ACTIVE_ADMINS.add(100)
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
            self.address(text="/астра что обсуждали за всё время?")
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
        self.assertIn("Да, я здесь. Слушаю.", [item["content"] for item in messages])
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
        self.assertEqual(router_body["max_tokens"], 3500)
        self.assertEqual(router_body["temperature"], 0.25)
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


if __name__ == "__main__":
    unittest.main()

