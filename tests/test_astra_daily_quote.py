import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import astra_daily_quote as quote
import astra_memory
import astra_news as news
import bot
import config
import database as db


class DailyQuoteTests(unittest.TestCase):
    PHRASE = "Мы искали тишину, а нашли повод поговорить."
    COMMENT = "Иногда даже молчание здесь становится темой для разговора."

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name) / "quote.db")
        self.conn = db.connect(self.path)
        self.peer = config.CHAT_PEER_ID
        self.end = int(datetime(2026, 12, 27, 23, 50, tzinfo=quote.TZ).timestamp())
        self.start = self.end - 86400
        self.clock = patch("time.time", return_value=self.end)
        self.clock.start()
        self.flag = patch.dict("os.environ", {"ASTRA_DAILY_QUOTE_ENABLED": "true", "DEEPSEEK_API_KEY": "test-key"})
        self.flag.start()
        self.vk = MagicMock()
        self.vk.messages.send.return_value = [{"peer_id": self.peer, "message_id": 88, "conversation_message_id": 7}]
        bot.ACTIVE_CONN = self.conn

    def tearDown(self):
        bot.ACTIVE_CONN = None
        self.conn.close()
        self.flag.stop()
        self.clock.stop()
        self.temp.cleanup()

    def add(self, mid, at, text=None, uid=42, accepted=True, peer=None, name=True, **extra):
        peer = self.peer if peer is None else peer
        msg = {"id": mid, "conversation_message_id": mid+1000, "peer_id": peer,
               "from_id": uid, "date": at, "text": self.PHRASE if text is None else text, **extra}
        with db.atomic(self.conn):
            astra_memory.archive(self.conn, msg, peer)
            if name:
                astra_memory.set_user_name(self.conn, peer, uid, f"Участник {uid}")
            if accepted:
                news.accept_message(self.conn, peer, msg, at)
        return msg

    def names(self, ids):
        return {uid: f"Участник {uid}" for uid in ids}

    def editor(self, conn, issue, rows):
        return {"id": rows[0]["id"], "comment": self.COMMENT, "text": "Поддельная фраза", "author": "Поддельное имя"}

    def tick(self, now=None, ai=None):
        quote.tick(self.conn, self.names, self.end if now is None else now, ai or self.editor)

    def issue(self):
        return self.conn.execute("SELECT * FROM astra_daily_quotes ORDER BY id DESC LIMIT 1").fetchone()

    def sends(self):
        return [json.loads(row[0]) for row in self.conn.execute("SELECT payload FROM outbox WHERE kind='send' ORDER BY id")]

    def rows(self):
        return quote.collect(self.conn, {"peer_id":self.peer,"period_from":self.start,"period_to":self.end})

    def test_exact_period_and_publication_window(self):
        self.assertEqual(quote.period(self.end), (self.start, self.end))
        self.assertEqual(quote.period(self.end-1), (self.start-86400,self.start))
        self.add(1,self.start)
        self.tick(self.end-1)
        self.assertIsNone(self.issue())
        self.tick(self.end+600)
        self.assertIsNone(self.issue())
        self.tick()
        self.assertEqual(self.issue()["period_from"],self.start)
        self.assertEqual(self.issue()["period_to"],self.end)

    def test_verified_quote_permanent_delivery_and_restart(self):
        self.add(1,self.start+3600,uid=42)
        self.tick()
        issue=self.issue()
        body=f'💬 ЦИТАТА ДНЯ\n\n«{self.PHRASE}»\n— Участник 42, 00:50\n\nASTRA: {self.COMMENT}'
        self.assertEqual(issue["body"],body)
        self.assertEqual(issue["status"],"sending")
        self.assertFalse(self.sends()[0]["temporary"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM daily_command_usage").fetchone()[0],0)
        self.conn.close()
        self.conn=db.connect(self.path)
        quote.recover(self.conn,self.end+1)
        self.tick(self.end+2)
        self.assertEqual(len(self.sends()),1)
        bot.deliver_outbox(self.vk,self.conn,self.end+2)
        self.assertEqual(self.issue()["status"],"published")
        self.assertEqual(self.issue()["vk_message_id"],88)
        self.assertEqual(self.issue()["cmid"],7)
        self.tick(self.end+3)
        self.assertEqual(len(self.sends()),1)
        self.vk.messages.send.assert_called_once()

    def test_empty_and_model_skip(self):
        ai=MagicMock(side_effect=AssertionError("no suitable sources"))
        self.tick(ai=ai)
        self.assertEqual(self.issue()["status"],"skipped")
        self.assertFalse(self.sends())
        ai.assert_not_called()
        self.add(2,self.end+10)
        ai=MagicMock(return_value={"id":None,"comment":""})
        self.tick(self.end+86400,ai)
        self.assertEqual(self.issue()["status"],"skipped")
        ai.assert_called_once()
        self.assertFalse(self.sends())

    def test_acceptance_safety_and_boundaries(self):
        self.add(1,self.start-1,"Фраза до начала окна анализа.")
        self.add(2,self.start)
        self.add(3,self.end,"Фраза после завершения окна анализа.")
        self.add(4,self.start+1,"Это удалённое сообщение чата.",accepted=False)
        self.add(5,self.start+2,"Мой телефон +7 999 123 45 67")
        self.add(6,self.start+3,"/астра расскажи что-нибудь")
        self.add(7,self.start+4,"Мой личный диагноз неизвестен.")
        self.add(8,self.start+5,"Это сообщение отозвали позднее.")
        self.add(9,self.start+6,"Это другой чат не наш.",peer=self.peer+10)
        self.add(10,self.start+7,"Смотрим эту чудесную картинку.",attachments=[{"type":"photo","photo":{"id":1}}])
        self.add(11,self.start+8,"Это реплика из пересылки.",fwd_messages=[{"id":99,"from_id":77,"text":"Другая реплика"}])
        with db.atomic(self.conn):
            news.withdraw_message(self.conn,self.peer,8,1008)
        self.assertEqual([r["text"] for r in self.rows()],[self.PHRASE])

    def test_context_and_unresolved_reply(self):
        msg=self.add(1,self.start+10,"Смысл вечерней встречи был в беседе.")
        self.add(2,self.start+20,reply_message=msg)
        self.add(3,self.start+30,"Это отдельная непонятная реплика.",reply_message={"id":999,"conversation_message_id":1999,"from_id":123,"text":"Чужой контекст"})
        rows=self.rows()
        self.assertEqual(len(rows),2)
        self.assertIn({"relation":"ответ на","text":msg["text"]},rows[1]["context"])
        self.assertIn(rows[0]["id"],[r["id"] for r in rows[1]["context_refs"]])

    def test_no_duplicates_across_days(self):
        self.add(1,self.start+100)
        self.tick()
        bot.deliver_outbox(self.vk,self.conn,self.end)
        self.add(2,self.end+100,self.PHRASE.upper().replace(",","").replace(".","!"),uid=50)
        self.tick(self.end+86400)
        self.assertEqual(self.issue()["status"],"skipped")
        self.assertEqual(len(self.sends()),1)

    def test_existing_newspaper_quote_excluded(self):
        self.add(1,self.start+100)
        mid=self.rows()[0]["id"]
        with db.atomic(self.conn):
            self.conn.execute("""INSERT INTO astra_news_issues(peer_id,period_from,period_to,status,quote_id,draft,created_at)
                VALUES (?,?,?,'published',?,?,?)""",(self.peer,self.start-100,self.end-100,mid,
                f"Цитата дня\n«{self.PHRASE}» — Участник 42",self.end-100))
        self.tick()
        self.assertEqual(self.issue()["status"],"skipped")

    def test_newspaper_respects_daily_quote(self):
        self.add(1,self.start+100)
        self.tick()
        rows,_,_=news.collect(self.conn,{"peer_id":self.peer,"period_from":self.start,"period_to":self.end},self.names)
        self.assertEqual(len(rows),1)
        self.assertFalse(rows[0]["quote_ok"])

    def test_unknown_id_and_invalid_comment_bounded_retry(self):
        ai=MagicMock(return_value={"id":999,"comment":self.COMMENT})
        self.add(1,self.start+100)
        self.tick(ai=ai)
        self.assertEqual(self.issue()["status"],"queued")
        self.tick(self.end+1,ai)
        self.assertEqual(ai.call_count,1)
        self.tick(self.end+60,ai)
        self.tick(self.end+120,ai)
        self.assertEqual(self.issue()["status"],"failed")
        self.assertEqual(ai.call_count,3)
        self.assertFalse(self.sends())
        rows=self.rows()
        with self.assertRaises(ValueError):
            quote.validate({"id":rows[0]["id"],"comment":"Первое. Второе. Третье. Четвёртое."},rows)

    def test_withdrawal_after_model_prevents_queue(self):
        self.add(1,self.start+100)
        def editor(conn,issue,rows):
            with db.atomic(conn):
                news.withdraw_message(conn,self.peer,1,1001)
            return self.editor(conn,issue,rows)
        self.tick(ai=editor)
        self.assertFalse(self.sends())
        self.assertEqual(self.issue()["status"],"queued")

    def test_withdrawal_or_late_delivery_prevents_send(self):
        self.add(1,self.start+100)
        self.tick()
        issue=self.issue()
        self.assertFalse(quote.can_deliver(self.conn,issue["id"],issue["outbox_id"],self.peer,self.end+600,issue["body"]))
        with db.atomic(self.conn):
            news.withdraw_message(self.conn,self.peer,1,1001)
        bot.deliver_outbox(self.vk,self.conn,self.end)
        self.vk.messages.send.assert_not_called()
        quote.recover(self.conn,self.end+2)
        self.assertEqual(self.issue()["status"],"uncertain")

    def test_context_withdrawal_prevents_send(self):
        self.add(1,self.start+100)
        self.add(2,self.start+101,"Все наши дискуссии начинаются с улыбки.")
        self.tick()
        with db.atomic(self.conn):
            news.withdraw_message(self.conn,self.peer,2,1002)
        bot.deliver_outbox(self.vk,self.conn,self.end)
        self.vk.messages.send.assert_not_called()

    def test_candidate_budget_and_coverage(self):
        for bucket in range(6):
            for i in range(20):
                mid=bucket*20+i+1
                self.add(mid,self.start+bucket*14400+i*5,f"Это мысль номер {mid} о жизни нашего чата.")
        rows=self.rows()
        self.assertEqual(len(rows),quote.MAX_CANDIDATES)
        self.assertEqual({(r["created_at"]-self.start)//14400 for r in rows},set(range(6)))

    def test_model_request_no_author_ids_and_persisted_usage(self):
        self.add(1,self.start+100)
        response=MagicMock()
        response.json.return_value={"choices":[{"message":{"content":json.dumps({"id":1,"comment":self.COMMENT})}}],
                                    "usage":{"total_tokens":1234}}
        with patch.object(quote.requests,"post",return_value=response) as post:
            self.tick(ai=quote.model_json)
        request=post.call_args.kwargs["json"]
        sent=json.loads(request["messages"][1]["content"])
        self.assertFalse(sent["audience_reactions_available"])
        self.assertEqual(set(sent["candidates"][0]),{"id","text","time","context"})
        self.assertEqual(self.issue()["api_calls"],1)
        self.assertEqual(self.issue()["tokens"],1234)
        self.assertEqual(self.issue()["status"],"sending")

    def test_missing_name_resolves_from_vk_id(self):
        self.add(1,self.start+100,uid=12,name=False)
        names=MagicMock(return_value={12:"Реальное имя"})
        quote.tick(self.conn,names,self.end,self.editor)
        self.assertIn("— Реальное имя,",self.issue()["body"])
        names.assert_called_once_with([12])

    def test_disabled_no_jobs(self):
        self.add(1,self.start+100)
        with patch.dict("os.environ",{"ASTRA_DAILY_QUOTE_ENABLED":"false"}):
            self.tick()
        self.assertIsNone(self.issue())


if __name__ == "__main__":
    unittest.main()
