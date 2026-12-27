import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import astra_memory
import astra_news as news
import bot
import config
import database as db


class NewsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name) / "news.db")
        self.conn = db.connect(self.path)
        self.peer = config.CHAT_PEER_ID
        self.end = int(datetime(2026, 12, 27, 10, tzinfo=news.TZ).timestamp())
        self.start = self.end - 86400
        self.clock = patch("time.time", return_value=self.end)
        self.clock.start()
        self.flag = patch.dict("os.environ", {"ASTRA_NEWS_ENABLED": "true", "DEEPSEEK_API_KEY": "test-key"})
        self.flag.start()
        self.admins = patch.object(config, "ADMIN_IDS", {99})
        self.admins.start()
        news.recover(self.conn, self.start)
        self.vk = MagicMock()
        self.vk.messages.send.return_value = [{"peer_id": self.peer, "message_id": 88, "conversation_message_id": 7}]
        bot.ACTIVE_CONN = self.conn

    def tearDown(self):
        bot.ACTIVE_CONN = None
        self.conn.close()
        self.admins.stop()
        self.flag.stop()
        self.clock.stop()
        self.temp.cleanup()

    def add(self, mid, at, text="Чат обсуждает, как устроить вечер.", uid=42, accepted=True, **extra):
        msg = {"id": mid, "conversation_message_id": mid+1000, "peer_id": self.peer,
               "from_id": uid, "date": at, "text": text, **extra}
        with db.atomic(self.conn):
            astra_memory.archive(self.conn, msg, self.peer)
            astra_memory.set_user_name(self.conn, self.peer, uid, f"Участник {uid}")
            if accepted:
                news.accept_message(self.conn, self.peer, msg, at)
        return msg

    def issue(self):
        return self.conn.execute("SELECT * FROM astra_news_issues ORDER BY id DESC LIMIT 1").fetchone()

    def sends(self):
        return [json.loads(r[0]) for r in self.conn.execute("SELECT payload FROM outbox WHERE kind='send' ORDER BY id")]

    def names(self, ids):
        return {uid: f"Участник {uid}" for uid in ids}

    def editor(self, conn, issue, prompt, data, **kw):
        ids = [r["id"] for r in data["messages"]]
        if kw.get("shortlist"):
            return {"ids": ids[:3]}
        return {
            "headline": "Вечер, который ждал своего часа",
            "main_event": {"text": "Участники обсуждали планы на вечер. Пока главная тема — сама встреча.", "ids": ids[:1]},
            "chronicle": [],
            "person": {"id": ids[0], "reason": "поднял тему вечерней встречи"},
            "quote_id": next((r["id"] for r in data["messages"] if r["quote_ok"]), None),
            "column": {"text": "На мой взгляд, разговор лучше спорить умеет, когда есть конкретная идея.", "ids": ids[:1]},
            "question": "Что стоит сделать на следующей встрече?",
        }

    def test_exact_moscow_period_and_boundary(self):
        self.assertEqual(news.period(self.end), (self.start, self.end))
        self.assertEqual(news.period(self.end-1), (self.start-86400,self.start))
        self.assertEqual(news.period(self.end+1), (self.start,self.end))

    def test_collection_only_accepted_window_and_safe_text(self):
        self.add(1,self.start-1)
        self.add(2,self.start,"Публичная фраза про встречу.")
        self.add(3,self.end-1,"Вечер будет весёлым.")
        self.add(4,self.end)
        self.add(5,self.start+1,"Это удалили",accepted=False)
        self.add(6,self.start+2,"Мой телефон +7 999 123 45 67")
        self.add(7,self.start+3,"/астра привет")
        self.add(8,self.start+4,"Ссылка https://example.invalid")
        self.add(9,self.start+5,"Потом удалили ботовым решением")
        news.withdraw_message(self.conn,self.peer,9,1009)
        self.conn.commit()
        issue = news.request_issue(self.conn,self.peer,self.end)
        rows, stats, _ = news.collect(self.conn, issue, self.names)
        self.assertEqual([r["quote"] for r in rows], ["Публичная фраза про встречу.","Вечер будет весёлым."])
        self.assertEqual(stats["archived_messages"],7)
        self.assertEqual(stats["accepted_messages"],5)
        self.assertEqual(stats["usable_messages"],2)
        self.assertFalse(stats["partial"])

    def test_person_and_quote_are_database_values(self):
        self.add(1,self.start+10,"Вопрос вечера — куда пойдём?")
        news.tick(self.conn,self.names,self.end,self.editor)
        issue = self.issue()
        self.assertEqual(issue["status"],"sending")
        self.assertEqual(issue["number"],1)
        self.assertIn("«Вопрос вечера — куда пойдём?» — Участник 42",issue["body"])
        self.assertIn("Участник 42 — поднял тему",issue["body"])
        self.assertIn("№001",issue["body"])
        self.assertEqual(json.loads(issue["source_ids_json"]),[1])
        self.assertFalse(self.sends()[0]["temporary"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM daily_command_usage").fetchone()[0],0)
        news.tick(self.conn,self.names,self.end+10,self.editor)
        self.assertEqual(len(self.sends()),1)
        bot.deliver_outbox(self.vk,self.conn,self.end)
        self.assertEqual(self.issue()["status"],"published")
        news.recover(self.conn,self.end+30)
        news.tick(self.conn,self.names,self.end+31,self.editor)
        self.assertEqual(len(self.sends()),1)

    def test_no_messages_no_api_and_sequential_numbers(self):
        ai = MagicMock(side_effect=AssertionError("must not call model"))
        news.tick(self.conn,self.names,self.end-1,ai)
        self.assertIsNone(self.issue())
        news.tick(self.conn,self.names,self.end,ai)
        self.assertIn("нет подходящего публичного материала",self.issue()["body"])
        bot.deliver_outbox(self.vk,self.conn,self.end)
        news.tick(self.conn,self.names,self.end+86400,ai)
        self.assertEqual(self.issue()["number"],2)
        ai.assert_not_called()

    def test_private_preview_then_publish_same_draft(self):
        self.add(1,self.start+10)
        t = self.end+3*3600
        self.assertTrue(news.handle_command(self.conn,99,"/новости превью",t,self.peer))
        news.tick(self.conn,self.names,t,self.editor)
        self.assertEqual(self.issue()["status"],"ready")
        self.assertIsNone(self.issue()["number"])
        private = [p for p in self.sends() if p.get("private_admin")]
        self.assertEqual(len(private),1)
        self.assertEqual(private[0]["peer_id"],99)
        self.assertIn("ЧЕРНОВИК",private[0]["message"])
        self.assertTrue(news.handle_command(self.conn,99,"/новости выпустить",t,self.peer))
        ai = MagicMock(side_effect=AssertionError("reuse draft"))
        news.tick(self.conn,self.names,t,ai)
        self.assertEqual(self.issue()["status"],"sending")
        self.assertEqual(self.issue()["number"],1)
        ai.assert_not_called()

    def test_admin_only_and_published_archive(self):
        news.handle_command(self.conn,42,"/новости выпустить",self.end,self.peer)
        self.assertIsNone(self.issue())
        news.tick(self.conn,self.names,self.end,self.editor)
        news.handle_command(self.conn,99,"/новости архив",self.end,self.peer)
        self.assertIn("пока нет",self.sends()[-1]["message"])
        bot.deliver_outbox(self.vk,self.conn,self.end)
        news.handle_command(self.conn,99,"/новости 1",self.end,self.peer)
        self.assertEqual(self.sends()[-1]["message"],self.issue()["body"])
        news.handle_command(self.conn,99,"/новости архив",self.end,self.peer)
        self.assertIn("№001",self.sends()[-1]["message"])
        self.assertIn("№001",news.recall(self.conn,self.peer,"что было в выпуске газеты?"))
        self.assertEqual(news.recall(self.conn,self.peer,"привет"),"")
        self.assertEqual(news.recall(self.conn,self.peer,"выпуск 999"),"")
        self.assertTrue(self.sends()[-1]["temporary"])

    def test_invalid_optional_quote_is_omitted(self):
        self.add(1,self.start+10)
        def invalid(*args,**kwargs):
            result = self.editor(*args,**kwargs)
            result["quote_id"] = 9999
            result["person"] = {"id": 9999, "reason": "Выдумка"}
            result["chronicle"] = [{"text": "Выдуманный сюжет.", "ids": [9999]}]
            return result
        news.tick(self.conn,self.names,self.end,invalid)
        self.assertEqual(self.issue()["status"],"sending")
        self.assertIsNone(self.issue()["quote_id"])
        self.assertNotIn("Выдумка",self.issue()["body"])
        self.assertNotIn("Выдуманный сюжет",self.issue()["body"])
        self.assertEqual(len(self.sends()),1)

    def test_repair_uses_real_evidence_and_does_not_repeat_shortlist(self):
        self.add(1,self.start+10)
        calls=[]
        def repair(conn,issue,prompt,data,**kw):
            calls.append(prompt)
            result=self.editor(conn,issue,prompt,data,**kw)
            if len(calls)==1:
                result["main_event"]["ids"]=[9999]
                result["main_event"]["text"]="Неподтверждённое событие."
            return result
        news.tick(self.conn,self.names,self.end,repair)
        self.assertEqual(len(calls),2)
        self.assertIn("render:evidence_invalid",calls[1])
        self.assertEqual(self.issue()["status"],"sending")
        self.assertNotIn("Неподтверждённое",self.issue()["body"])

    def test_invalid_core_uses_only_truthful_fallback_after_bounded_attempts(self):
        self.add(1,self.start+10)
        def invalid(*args,**kwargs):
            result=self.editor(*args,**kwargs)
            result["main_event"]={"text":"Неподтверждённое событие.", "ids":[9999]}
            return result
        for offset in (0,61,182,400):
            news.tick(self.conn,self.names,self.end+offset,invalid)
        issue=self.issue()
        self.assertEqual(issue["status"],"sending")
        self.assertEqual(issue["attempts"],3)
        self.assertEqual(issue["last_error"],"render_repair:evidence_invalid")
        self.assertTrue(json.loads(issue["stats_json"])["fallback"])
        self.assertEqual(len(self.sends()),1)
        self.assertNotIn("Неподтверждённое событие",issue["body"])
        self.assertIn("не удалось завершить авторский анализ",issue["body"])
        self.assertIn("Сообщений, принятых редакцией: 1.",issue["body"])
        self.assertEqual(json.loads(issue["source_ids_json"]),[])
        bot.deliver_outbox(self.vk,self.conn,self.end+400)
        self.assertEqual(self.issue()["status"],"published")

    def test_failed_legacy_issue_reopens_today_only_and_keeps_cost(self):
        self.add(1,self.start+10)
        news.request_issue(self.conn,self.peer,self.end,publish=True)
        with db.atomic(self.conn):
            self.conn.execute("""UPDATE astra_news_issues SET version='astra-news-1.0',
                status='failed',last_error='ValueError',attempts=3,api_calls=3,tokens=29550""")
        news.recover(self.conn,self.end+3*3600)
        issue=self.issue()
        self.assertEqual(issue["status"],"queued")
        self.assertEqual(issue["version"],news.VERSION)
        self.assertEqual(issue["api_calls"],3)
        self.assertEqual(issue["tokens"],29550)
        self.assertEqual(issue["attempts"],0)
        news.tick(self.conn,self.names,self.end+3*3600,self.editor)
        self.assertEqual(self.issue()["status"],"sending")
        bot.deliver_outbox(self.vk,self.conn,self.end+3*3600)
        news.recover(self.conn,self.end+3*3600+2)
        self.assertEqual(self.issue()["status"],"published")
        self.assertEqual(len(self.sends()),1)

    def test_legacy_recovery_never_reopens_a_potentially_delivered_issue(self):
        self.add(1,self.start+10)
        news.request_issue(self.conn,self.peer,self.end,publish=True)
        with db.atomic(self.conn):
            self.conn.execute("""UPDATE astra_news_issues SET version='astra-news-1.0',
                status='failed',last_error='ValueError',attempts=3,api_calls=3,outbox_id=99""")
        news.recover(self.conn,self.end+1)
        self.assertEqual(self.issue()["status"],"failed")

    def test_short_valid_issue_on_active_day_not_cancelled(self):
        for i in range(22):
            self.add(i+1,self.start+i+1)
        news.tick(self.conn,self.names,self.end,self.editor)
        self.assertEqual(self.issue()["status"],"sending")
        self.assertLess(len(self.issue()["body"]),1500)
        self.assertTrue(json.loads(self.issue()["stats_json"])["active_day"])

    def test_long_draft_is_compacted_without_altering_quote(self):
        self.add(1,self.start+10,"Подлинная фраза о встрече.")
        def long_result(conn,issue,prompt,data,**kw):
            result=self.editor(conn,issue,prompt,data,**kw)
            result["main_event"]["text"]="Длинное описание встречи. "*70
            result["column"]["text"]="Разговор бывает неожиданным. "*40
            result["chronicle"]=[{"text":"Участники обсудили планы. "*30,"ids":[1]}]*3
            return result
        news.tick(self.conn,self.names,self.end,long_result)
        self.assertEqual(self.issue()["status"],"sending")
        self.assertLessEqual(len(self.issue()["body"]),2500)
        self.assertIn("«Подлинная фраза о встрече.»",self.issue()["body"])

    def test_parser_accepts_json_fence_and_rejects_non_object(self):
        self.assertEqual(news.parse_editor_json('```json\n{"ids":[1]}\n```'), {"ids":[1]})
        with self.assertRaisesRegex(news.EditorialError,"json_not_object"):
            news.parse_editor_json("[1]")
        with self.assertRaisesRegex(news.EditorialError,"json_invalid"):
            news.parse_editor_json("broken response")

    def test_invalid_shortlist_falls_back_to_real_candidates(self):
        rows=[{"id":i+1,"author":1,"name":"Автор","at":"10:00","time":self.start+i*72,
               "reply_to":None,"text":"Длинное сообщение "*27,"quote_ok":False,"quote":""} for i in range(1200)]
        stats={}
        calls=[]
        def pick(conn,issue,prompt,data,**kw):
            calls.append(data["messages"])
            if len(calls)==1:
                return {"ids":["bad",9999999]}
            return {"ids":[str(data["messages"][0]["id"]),9999999]}
        final=news.select_material(self.conn,{"period_from":self.start},rows,stats,pick)
        self.assertEqual(len(calls),6)
        self.assertEqual(stats["shortlist_local_blocks"],1)
        self.assertEqual({(r["time"]-self.start)//14400 for r in final},set(range(6)))
        self.assertTrue(all(1<=r["id"]<=1200 for r in final))

    def test_only_final_editor_call_when_api_budget_nearly_exhausted(self):
        issue=news.request_issue(self.conn,self.peer,self.end,publish=True)
        with db.atomic(self.conn):
            self.conn.execute("UPDATE astra_news_issues SET api_calls=?", (news.MAX_CALLS-1,))
        rows=[{"id":i+1,"author":1,"name":"Автор","at":"10:00","time":self.start+i*72,
               "reply_to":None,"text":"Длинное сообщение "*27,"quote_ok":False,"quote":""} for i in range(1200)]
        stats={}
        shortlist=MagicMock(side_effect=AssertionError("must reserve the final call"))
        final=news.select_material(self.conn,issue,rows,stats,shortlist)
        shortlist.assert_not_called()
        self.assertEqual(stats["shortlist_local_blocks"],6)
        self.assertTrue(final)
        self.assertEqual({(r["time"]-self.start)//14400 for r in final},set(range(6)))

    def test_legacy_recovery_does_not_publish_yesterdays_issue(self):
        news.request_issue(self.conn,self.peer,self.end-86400,publish=True)
        with db.atomic(self.conn):
            self.conn.execute("""UPDATE astra_news_issues SET version='astra-news-1.0',
                status='failed',last_error='ValueError',attempts=3,api_calls=3""")
        news.recover(self.conn,self.end+1)
        self.assertEqual(self.issue()["status"],"failed")

    def test_restart_generating_and_api_budget(self):
        issue = news.request_issue(self.conn,self.peer,self.end,publish=True)
        self.conn.execute("UPDATE astra_news_issues SET status='generating',attempts=1,api_calls=? WHERE id=?",
                          (news.MAX_CALLS,issue["id"]))
        self.conn.commit()
        news.recover(self.conn,self.end)
        self.assertEqual(self.issue()["status"],"failed")

    def test_api_budget_persisted_before_network_and_counts_usage(self):
        issue = news.request_issue(self.conn,self.peer,self.end)
        self.conn.execute("UPDATE astra_news_issues SET status='generating' WHERE id=?",(issue["id"],))
        self.conn.commit()
        response = MagicMock()
        response.json.return_value = {"choices":[{"message":{"content":'{"ids":[1]}'}}],"usage":{"total_tokens":123}}
        def response_fn(*args,**kwargs):
            self.assertEqual(self.issue()["api_calls"],1)
            self.assertFalse(self.conn.in_transaction)
            return response
        with patch.object(news.requests,"post",side_effect=response_fn):
            self.assertEqual(news.model_json(self.conn,issue,news.SHORTLIST,{},shortlist=True),{"ids":[1]})
        self.assertEqual(self.issue()["tokens"],123)
        with patch.object(news.requests,"post",side_effect=TimeoutError()):
            with self.assertRaises(TimeoutError):
                news.model_json(self.conn,issue,news.SHORTLIST,{})
        self.assertEqual(self.issue()["api_calls"],2)

    def test_ambiguous_delivery_never_resends(self):
        news.tick(self.conn,self.names,self.end,self.editor)
        self.vk.messages.send.return_value = 0
        bot.deliver_outbox(self.vk,self.conn,self.end)
        news.tick(self.conn,self.names,self.end+10,self.editor)
        self.assertEqual(self.issue()["status"],"uncertain")
        news.handle_command(self.conn,99,"/новости выпустить",self.end+15,self.peer)
        news.tick(self.conn,self.names,self.end+20,self.editor)
        self.assertEqual(len([s for s in self.sends() if s.get("astra_news_id")]),1)
        self.assertEqual(self.vk.messages.send.call_count,1)

    def test_removed_source_blocks_queued_publication(self):
        self.add(1,self.start+10)
        news.tick(self.conn,self.names,self.end,self.editor)
        news.withdraw_message(self.conn,self.peer,1,1001)
        self.conn.commit()
        bot.deliver_outbox(self.vk,self.conn,self.end)
        self.vk.messages.send.assert_not_called()
        news.tick(self.conn,self.names,self.end+10,self.editor)
        self.assertEqual(self.issue()["status"],"uncertain")

    def test_large_day_samples_all_six_periods(self):
        rows = []
        for i in range(1200):
            rows.append({"id":i+1,"author":1,"name":"Автор","at":"10:00","time":self.start+i*72,
                         "reply_to":None,"text":"Длинное сообщение "*27,"quote_ok":False,"quote":""})
        stats = {}
        issue = {"period_from":self.start}
        blocks=[]
        def pick(conn,issue,prompt,data,**kwargs):
            self.assertLessEqual(len(news._json(data["messages"])),news.BATCH_INPUT)
            blocks.append(data["messages"][0]["id"])
            return {"ids":[data["messages"][0]["id"],data["messages"][-1]["id"]]}
        final = news.select_material(self.conn,issue,rows,stats,pick)
        self.assertEqual(len(blocks),6)
        self.assertEqual(blocks,[1,201,401,601,801,1001])
        self.assertTrue(final)
        self.assertEqual(stats["editor_messages"],len(final))
        self.assertLessEqual(stats["reviewed_messages"],1200)

    def test_active_issue_length_and_unknown_name_rejected(self):
        rows = [{"id":i,"name":"Достоверное имя","quote_ok":True,"quote":"Проверенная фраза"}
                for i in range(1,21)]
        result = self.editor(None,None,None,{"messages":rows})
        result["main_event"]["text"] = ("В центре разговора была важная тема. "*12).strip()
        result["chronicle"] = [{"text":("Участники продолжили обсуждать событие. "*6).strip(),"ids":[2]},
                               {"text":("В споре возникло ещё одно мнение. "*6).strip(),"ids":[3]}]
        result["column"]["text"] = ("На мой взгляд, беседа не обязана быть скучной. "*12).strip()
        title,body,refs,quote = news.render(result,rows,{},[])
        self.assertGreaterEqual(len(body),1400)
        self.assertLessEqual(len(body),2370)
        self.assertEqual(refs,[1,2,3])
        self.assertEqual(quote,1)
        rows[0]["name"] = ""
        with self.assertRaises(ValueError):
            news.render(result,rows,{},[])

    def test_no_catchup_after_noon(self):
        news.tick(self.conn,self.names,self.end+7201,self.editor)
        self.assertIsNone(self.issue())

    def test_inbox_moderation_marks_only_accepted(self):
        with patch("time.time",return_value=self.start+1):
            msg = {"id": 111, "conversation_message_id": 1111, "peer_id": self.peer,
                   "from_id": 99,"date":self.start+1,"text":"Встреча в субботу"}
            bot.handle_new_message(self.vk,self.conn,msg)
            bot.handle_new_message(self.vk,self.conn,{**msg,"id":112,"conversation_message_id":1112,"text":"/новости"})
            self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM astra_news_sources").fetchone()[0],1)
            bot.delete_message(self.vk,msg)
            self.assertEqual(self.conn.execute("SELECT withdrawn FROM astra_news_sources").fetchone()[0],1)


if __name__ == "__main__":
    unittest.main()
