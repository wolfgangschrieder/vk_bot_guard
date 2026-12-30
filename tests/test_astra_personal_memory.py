import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import astra_ai
import astra_memory
import astra_personal_memory as pm
import config
import database as db


class PersonalMemoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = str(Path(self.temp.name) / "moderator.db")
        self.conn = db.connect(self.path)
        self.addCleanup(lambda: self.conn.close())
        self.peer = config.CHAT_PEER_ID
        self.now = 1798250400
        self.mid = 0
        for patcher in (patch.object(pm.time,"time",return_value=self.now),
                        patch.dict(pm.os.environ,{"DEEPSEEK_API_KEY":"test-key",
                            "ASTRA_MEMORY_ENABLED":"true","ASTRA_MEMORY_MONTHLY_BUDGET_RUB":"150",
                            "ASTRA_MEMORY_RUB_PER_USD":"90"})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def reopen(self):
        self.conn.close()
        self.conn = db.connect(self.path)

    def archive(self, user=42, text="Обсуждали встречу", peer=None):
        self.mid += 1
        astra_memory.archive(self.conn,{"id":self.mid,"from_id":user,
                                      "date":self.now,"text":text},self.peer if peer is None else peer)
        self.conn.commit()
        return self.conn.execute("SELECT MAX(id) FROM astra_messages").fetchone()[0]

    def consent(self, user, command="/память вкл"):
        return pm.handle_command(self.conn,user,command,{"peer_id":self.peer})

    def cursor(self):
        return self.conn.execute("SELECT last_message_id FROM astra_memory_engine_state").fetchone()[0]

    def runs(self):
        return self.conn.execute("SELECT * FROM astra_memory_analysis_runs ORDER BY id").fetchall()

    def insights(self):
        return self.conn.execute("SELECT * FROM astra_memory_insights ORDER BY id").fetchall()

    def result(self, notes, usage=None):
        return {"choices":[{"finish_reason":"stop","message":{"content":json.dumps({"notes":notes})}}],
                "usage":usage or {"prompt_tokens":1000,"completion_tokens":200,"prompt_cache_hit_tokens":100}}

    def initialize(self):
        with patch.object(pm,"_api") as api:
            self.assertFalse(pm.tick(self.conn,self.now))
            api.assert_not_called()

    def test_init_skips_old_archive_and_hourly_batch_is_durable(self):
        old = self.archive(text="OLD ARCHIVE")
        self.initialize()
        self.assertEqual(self.cursor(),old)
        ids = [self.archive(text=f"Встреча обсуждение {i}") for i in range(20)]
        self.archive(text="не этот чат",peer=self.peer+1)
        self.archive(text="/астра вопрос")
        with patch.object(pm,"_api",return_value=self.result([
            {"scope":"chat","kind":"observation","topic":"встреча","note":"Обсуждали встречу","sources":[ids[0]]}
        ])) as api:
            self.assertFalse(pm.tick(self.conn,self.now+3599))
            api.assert_not_called()
            self.assertTrue(pm.tick(self.conn,self.now+3600))
            prompt=json.loads(api.call_args.args[0])
            self.assertEqual([m["id"] for m in prompt["messages"]],ids)
            self.assertTrue(all(m["subject"]=="p1" for m in prompt["messages"]))
            self.assertIsNone(pm._consent(self.conn,self.peer,42))
            self.assertEqual(self.runs()[0]["status"],"done")
            self.assertEqual(self.runs()[0]["cost_nano_usd"],900*300+100*6+200*1200)
            self.assertEqual(len(self.insights()),1)
            self.reopen()
            self.assertFalse(pm.tick(self.conn,self.now+7200))
            self.assertEqual(api.call_count,1)

    def test_110_backlog_catches_up_at_five_minutes_under_budget(self):
        self.initialize()
        for i in range(pm.MAX_ROWS*2+1):
            self.archive(text=f"Обсуждение события {i}")
        with patch.object(pm,"_api",return_value=self.result([])) as api:
            self.assertFalse(pm.tick(self.conn,self.now+pm.BACKLOG_INTERVAL-1))
            api.assert_not_called()
            with patch.dict(pm.os.environ,{"ASTRA_MEMORY_MONTHLY_BUDGET_RUB":"0"}):
                self.assertFalse(pm.tick(self.conn,self.now+pm.BACKLOG_INTERVAL))
            api.assert_not_called()
            self.assertTrue(pm.tick(self.conn,self.now+2*pm.BACKLOG_INTERVAL))
            self.assertGreater(self.cursor(),0)
            self.assertEqual(api.call_count,1)

    def test_small_batch_waits_three_hours_and_disabled_or_budget_no_api(self):
        self.initialize()
        self.archive()
        with patch.object(pm,"_api",return_value=self.result([])) as api:
            self.assertFalse(pm.tick(self.conn,self.now+3600))
            self.assertFalse(pm.tick(self.conn,self.now+7200))
            with patch.dict(pm.os.environ,{"ASTRA_MEMORY_MONTHLY_BUDGET_RUB":"0"}):
                self.assertFalse(pm.tick(self.conn,self.now+10800))
            self.assertEqual(self.cursor(),0)
            api.assert_not_called()
            with patch.dict(pm.os.environ,{"ASTRA_MEMORY_ENABLED":"false"}):
                self.assertFalse(pm.tick(self.conn,self.now+14400))
            self.assertTrue(pm.tick(self.conn,self.now+14400))
            self.assertEqual(api.call_count,1)

    def test_month_budget_resets_without_losing_pending_messages(self):
        self.initialize()
        for _ in range(20):
            self.archive()
        with patch.object(pm,"_api",side_effect=RuntimeError("offline")):
            self.assertFalse(pm.tick(self.conn,self.now+3600))
        with patch.object(pm,"_budget_nano",return_value=self.runs()[0]["cost_nano_usd"]), \
             patch.object(pm,"_api",return_value=self.result([])) as api:
            self.assertFalse(pm.tick(self.conn,self.now+7200))
            api.assert_not_called()
            # After calendar rollover the previous reservation no longer consumes this month's budget.
            self.assertTrue(pm.tick(self.conn,self.now+32*86400))
            self.assertEqual(api.call_count,1)
        self.assertGreater(self.cursor(),0)
        self.assertNotEqual(self.runs()[0]["month_key"],self.runs()[1]["month_key"])

    def test_failure_preserves_cursor_and_cost_then_retries(self):
        self.initialize()
        for _ in range(20):
            self.archive()
        with patch.object(pm,"_api",side_effect=RuntimeError("secret not logged")):
            self.assertFalse(pm.tick(self.conn,self.now+3600))
        row = self.runs()[0]
        self.assertEqual(row["status"],"failed")
        self.assertGreater(row["cost_nano_usd"],0)
        self.assertEqual(row["error_code"],"RuntimeError")
        self.assertEqual(self.cursor(),0)
        self.reopen()
        with patch.object(pm,"_api",return_value=self.result([])) as api:
            self.assertFalse(pm.tick(self.conn,self.now+3601))
            self.assertTrue(pm.tick(self.conn,self.now+7200))
            self.assertEqual(api.call_count,1)
        self.assertGreater(self.cursor(),0)
        self.assertEqual(len(self.runs()),2)

    def test_automatic_individual_memory_for_active_users_without_commands(self):
        self.initialize()
        first = self.archive(user=42,text="предлагаю встречу")
        second = self.archive(user=43,text="обсудим настольные игры")
        for _ in range(18):
            self.archive(user=42)
        def answer(raw):
            messages = {m["id"]:m for m in json.loads(raw)["messages"]}
            self.assertEqual(messages[first]["subject"],"p1")
            self.assertEqual(messages[second]["subject"],"p2")
            return self.result([
                {"scope":"person","subject":"p1","kind":"observation","topic":"встреча",
                 "note":"Предложение встречи","sources":[first]},
                {"scope":"person","subject":"p2","kind":"opinion","topic":"игры",
                 "note":"Интересная идея настольных игр","sources":[second]},
            ])
        with patch.object(pm,"_api",side_effect=answer):
            self.assertTrue(pm.tick(self.conn,self.now+3600))
        self.assertIsNone(pm._consent(self.conn,self.peer,42))
        self.assertIsNone(pm._consent(self.conn,self.peer,43))
        self.reopen()
        self.assertIn("Предложение встречи",pm.recall(self.conn,42,"встреча",9999))
        self.assertNotIn("настольных игр",pm.recall(self.conn,42,"игры",9999))
        self.assertIn("настольных игр",pm.recall(self.conn,43,"игры",9999))
        self.consent(42,"/память выкл")
        self.assertNotIn("Предложение встречи",pm.recall(self.conn,42,"встреча",9999))
        # Status is default enabled for a new user without prior commands.
        self.consent(44,"/память")
        out=self.conn.execute("SELECT payload FROM outbox ORDER BY id DESC LIMIT 1").fetchone()
        self.assertIn("включена",json.loads(out["payload"])["message"])

    def test_reenable_cutoff_and_source_validation_no_cross_user_recall(self):
        self.initialize()
        self.consent(42,"/память выкл")
        pre = self.archive(user=42,text="память выключена")
        self.consent(42)
        self.consent(43,"/память выкл")
        own = self.archive(user=42,text="люблю обсуждать кино")
        other = self.archive(user=43,text="посторонний текст")
        for _ in range(18):
            self.archive(user=43)
        def answer(raw):
            messages = {m["id"]:m for m in json.loads(raw)["messages"]}
            self.assertEqual(messages[pre]["subject"],"")
            self.assertEqual(messages[own]["subject"],"p1")
            self.assertEqual(messages[other]["subject"],"")
            return self.result([
                {"scope":"person","subject":"p1","kind":"opinion","topic":"кино","note":"Интересный аргумент о кино","sources":[own]},
                {"scope":"person","subject":"p1","kind":"observation","topic":"чужое","note":"Не сохранять","sources":[other]},
                {"scope":"person","subject":"p2","kind":"observation","topic":"чужое2","note":"Не сохранять","sources":[other]},
                {"scope":"person","subject":"p1","kind":"observation","topic":"контакт","note":"Адрес https://example.com","sources":[own]},
                {"scope":"chat","kind":"observation","topic":"встреча","note":"Обсуждение встречи","sources":[other]},
                {"scope":"chat","kind":"observation","topic":"выдумка","note":"Не сохранять","sources":[99999]},
            ])
        with patch.object(pm,"_api",side_effect=answer):
            self.assertTrue(pm.tick(self.conn,self.now+3600))
        self.assertEqual(len(self.insights()),2)
        self.assertIn("Интересный аргумент",pm.recall(self.conn,42,"кино",9999))
        self.assertNotIn("Интересный аргумент",pm.recall(self.conn,43,"кино",9999))
        self.assertIn("Обсуждение встречи",pm.recall(self.conn,43,"встреча",9999))
        self.consent(42,"/память выкл")
        self.assertNotIn("Интересный аргумент",pm.recall(self.conn,42,"кино",9999))
        self.assertEqual(len(self.insights()),1)

    def test_disabling_automatic_memory_during_call_prevents_personal_note(self):
        self.initialize()
        ids=[self.archive() for _ in range(20)]
        def answer(raw):
            self.consent(42,"/память выкл")
            return self.result([{"scope":"person","subject":"p1","kind":"observation",
                                "topic":"встреча","note":"Предложение встречи","sources":[ids[0]]}])
        with patch.object(pm,"_api",side_effect=answer):
            self.assertTrue(pm.tick(self.conn,self.now+3600))
        self.assertEqual(len(self.insights()),0)

    def test_self_memory_automatic_and_clear(self):
        for i in range(8):
            astra_memory.log_ai_run(self.conn,self.peer,42,"встреча",status="done",
                                    request={"access":"donut","query":"встреча на крыше"},
                                    response_text=f"ответ о встрече номер {i}")
        self.conn.commit()
        self.assertIn("ответ о встрече номер 0",pm.recall(self.conn,42,"встреча",9999))
        self.assertEqual(pm.recall(self.conn,43,"встреча",9999),"")
        self.consent(42,"/память очистить")
        self.assertEqual(pm.recall(self.conn,42,"встреча",9999),"")

    def test_http_payload_explicitly_disables_thinking_and_uses_json(self):
        response=Mock()
        response.json.return_value=self.result([])
        with patch.object(pm.requests,"post",return_value=response) as post:
            pm._api("test")
        payload=post.call_args.kwargs["json"]
        self.assertEqual(payload["model"],"deepseek-flash")
        self.assertEqual(payload["thinking"],{"type":"disabled"})
        self.assertEqual(payload["response_format"],{"type":"json_object"})
        self.assertEqual(payload["max_tokens"],pm.MAX_OUTPUT_TOKENS)

    def test_interrupted_reservation_stays_charged_and_batches_not_skipped(self):
        self.initialize()
        for _ in range(20):
            self.archive()
        job=pm._prepare(self.conn,self.peer,self.now+3600)
        self.assertIsNotNone(job)
        self.reopen()
        with patch.object(pm,"_api",return_value=self.result([])):
            self.assertTrue(pm.tick(self.conn,self.now+7200))
        self.assertEqual(self.runs()[0]["status"],"interrupted")
        self.assertEqual(self.runs()[0]["cost_nano_usd"],job["reserve"])
        self.assertEqual(self.runs()[1]["cursor_start"],0)
        self.assertGreater(self.cursor(),0)

    def test_duplicate_topic_updates_and_daily_maintenance(self):
        self.initialize()
        for ix in range(2):
            ids=[self.archive() for _ in range(20)]
            with patch.object(pm,"_api",return_value=self.result([
                {"scope":"chat","kind":"observation","topic":"встреча",
                 "note":f"Состояние обсуждения {ix}","sources":[ids[0]]}
            ])):
                self.assertTrue(pm.tick(self.conn,self.now+(ix+1)*3600))
        self.assertEqual(len(self.insights()),1)
        self.assertEqual(self.insights()[0]["note"],"Состояние обсуждения 1")
        with patch.object(pm,"_api") as api:
            pm.tick(self.conn,self.now+pm.NOTE_TTL+3*3600)
            api.assert_not_called()
        self.assertEqual(self.insights()[0]["is_active"],0)

    def test_command_other_chat_is_silent_and_regular_user_can_control_consent(self):
        self.assertTrue(pm.handle_command(self.conn,42,"/память вкл",{"peer_id":self.peer+1}))
        self.assertIsNone(pm._consent(self.conn,self.peer,42))
        self.assertTrue(self.consent(42,"/память выкл"))
        self.assertFalse(pm._consent(self.conn,self.peer,42)["enabled"])
        self.assertTrue(self.consent(42))
        self.assertTrue(pm._consent(self.conn,self.peer,42)["enabled"])
        self.assertFalse(pm.handle_command(self.conn,42,"/астра",{"peer_id":self.peer}))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM daily_command_usage").fetchone()[0],0)
