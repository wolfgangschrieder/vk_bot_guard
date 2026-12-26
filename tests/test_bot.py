import json
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import bot
import config
import database as db


class TimeoutSessionTests(unittest.TestCase):
    def test_timeout_replaces_explicit_none_but_preserves_configured_value(self):
        session = bot.TimeoutSession()
        with patch.object(bot.requests.Session, 'request', return_value=object()) as request:
            session.request('GET', 'https://api.vk.com', timeout=None)
            self.assertEqual(request.call_args.kwargs['timeout'], 10)

            session.request('GET', 'https://api.vk.com', timeout=30)
            self.assertEqual(request.call_args.kwargs['timeout'], 30)


class BotTests(unittest.TestCase):
    def test_astra_memory_default_and_optout_through_inbox(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/память', uid=10, mid=1))
        self.assertIn("включена", self.queued('send')[-1]['message'])
        bot.handle_new_message(self.vk, self.conn, self.message('/память выкл', uid=10, mid=2))
        row = self.conn.execute("SELECT enabled FROM astra_memory_consent WHERE user_id=10").fetchone()
        self.assertEqual(row["enabled"], 0)
        self.assertIn("отключена", self.queued('send')[-1]['message'])

    def test_astra_request_counter_through_inbox(self):
        db.grant_manual_premium_month(self.conn, 10, self.now)
        bot.handle_new_message(self.vk, self.conn, self.message('/астра', uid=10))
        bot.handle_new_message(self.vk, self.conn, self.message('/запросы', uid=10, mid=2))
        message = self.queued('send')[-1]
        self.assertEqual(message['peer_id'], config.CHAT_PEER_ID)
        self.assertIn('1 из 10', message['message'])
        self.assertIn('Осталось: 9.', message['message'])
        used = self.conn.execute(
            "SELECT used FROM daily_command_usage WHERE user_id=10 AND command='astra'"
        ).fetchone()
        self.assertEqual(used['used'], 1)

    def test_astra_manual_premium_command_through_inbox(self):
        db.grant_manual_premium_month(self.conn, 10, self.now)
        bot.handle_new_message(self.vk, self.conn, self.message('/астра', uid=10))
        messages = self.queued('send')
        self.assertEqual(messages[-1]['message'], 'Да, я здесь. Слушаю.')
        self.assertEqual(messages[-1]['peer_id'], config.CHAT_PEER_ID)
        used = self.conn.execute(
            "SELECT used FROM daily_command_usage WHERE user_id=10 AND command='astra'"
        ).fetchone()
        self.assertEqual(used['used'], 1)


    def test_profile_restores_manual_premium_expiry_and_donut_status(self):
        until = db.grant_manual_premium_month(self.conn, 10, self.now)
        bot.handle_new_message(self.vk, self.conn, self.message('/profile @kenaya', uid=99))
        profile = self.queued('send')[-1]['message']
        expected = datetime.fromtimestamp(until, config.CHAT_TZ).strftime("%d.%m.%Y")
        self.assertIn("💎 Don Premium: активен", profile)
        self.assertIn(f"📅 Подписка до: {expected}", profile)
        self.assertNotIn("расширенные возможности чата", profile)


    def test_lottery_bonus_mute_is_not_spent_if_target_already_muted(self):
        import weekly_lottery
        weekly_lottery.ensure_schema(self.conn)
        self.conn.execute(
            "INSERT INTO weekly_lottery_bonus_mutes"
            "(period_key,user_id,available_from,expires_at,used_at,target_id) "
            "VALUES ('2026-10-05',1,?,?,0,0)",
            (self.now - 60, self.now + 7 * 86400),
        )
        self.conn.commit()
        with patch.object(bot, "apply_mute", return_value=False):
            self.assertTrue(bot.handle_command(
                self.vk, self.conn, 1, "/лотерейныймут @id2", self.now
            ))
        status = weekly_lottery.bonus_mute_status(self.conn, 1, self.now)
        self.assertFalse(status["used"])


    def test_lottery_bonus_mute_command_spends_prize_after_queueing_mute(self):
        import weekly_lottery
        weekly_lottery.ensure_schema(self.conn)
        self.conn.execute(
            "INSERT INTO weekly_lottery_bonus_mutes"
            "(period_key,user_id,available_from,expires_at,used_at,target_id) "
            "VALUES ('2026-10-05',1,?,?,0,0)",
            (self.now - 60, self.now + 7 * 86400),
        )
        self.conn.commit()
        with patch.object(bot, "apply_mute", return_value=True) as apply:
            self.assertTrue(bot.handle_command(
                self.vk, self.conn, 1, "/лотерейныймут @id2", self.now
            ))
        apply.assert_called_once()
        self.assertEqual(apply.call_args.kwargs["duration_seconds"], 7200)
        self.assertEqual(apply.call_args.kwargs["hourly_segments"], 2)
        status = weekly_lottery.bonus_mute_status(self.conn, 1, self.now)
        self.assertTrue(status["used"])
        self.assertEqual(status["target_id"], 2)


    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.tmp.name) / 'test.db')
        self.conn = db.connect(self.path)
        bot.ACTIVE_CONN = self.conn
        bot.STAT_ACCESS_CACHE.clear()
        self.vk = MagicMock()
        self.vk.messages.send.return_value = 100
        self.vk.messages.delete.return_value = 1
        self.vk.messages.changeConversationMemberRestrictions.return_value = 1
        self.vk.messages.removeChatUser.return_value = 1
        self.vk.messages.getConversationMembers.return_value = {
            'items': [{'member_id': user_id} for user_id in range(1, 101)],
        }
        self.vk.users.get.side_effect = self.profiles
        self.now = int(datetime(2026, 10, 9, 14, tzinfo=config.CHAT_TZ).timestamp())
        self.clock = patch('time.time', return_value=self.now)
        self.clock.start()
        self.admins = patch.object(config, 'ADMIN_IDS', {99})
        self.admins.start()
        self.stat_ids = patch.object(config, 'STAT_ALLOWED_IDS', set())
        self.stat_ids.start()

    def tearDown(self):
        self.stat_ids.stop()
        self.admins.stop()
        self.clock.stop()
        bot.ACTIVE_CONN = None
        self.conn.close()
        self.tmp.cleanup()

    def profiles(self, user_ids):
        aliases = {'kenaya': 10, 'piterparker34': 20, 'id1122341522': 1122341522}
        return [{'id': aliases.get(uid, int(uid) if uid.isdigit() else 0),
                 'first_name': 'Test', 'last_name': 'User'} for uid in str(user_ids).split(',')]

    def message(self, text='hello', uid=1, mid=1, peer=None, **extra):
        return {'id': mid, 'peer_id': peer or config.CHAT_PEER_ID, 'from_id': uid,
                'text': text, 'date': self.now, **extra}

    def grant_donut(self, user_id, event_id=None):
        event = {
            'event_id': event_id or f'test-donut-{user_id}',
            'type': 'donut_subscription_create',
            'object': {'user_id': user_id, 'amount': config.PREMIUM_DONUT_MIN_AMOUNT_RUB},
        }
        return db.process_donut_event(
            self.conn, event, config.PREMIUM_DONUT_MIN_AMOUNT_RUB, now=self.now,
        )

    def queued(self, kind=None):
        rows = self.conn.execute('SELECT * FROM outbox ORDER BY id').fetchall()
        return [json.loads(row['payload']) for row in rows if kind is None or row['kind'] == kind]

    def drain(self, now=None):
        for _ in range(4):
            bot.deliver_outbox(self.vk, self.conn, self.now if now is None else now)



    def test_strict_rules_admin_only_and_not_social_rules(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/правила', uid=99, peer=config.MODERATION_CHAT_PEER_ID))
        self.assertEqual(self.queued('send')[0]['message'], bot.MODERATION_CHAT_RULES_TEXT)
        bot.handle_new_message(self.vk, self.conn, self.message('/правила', uid=1, mid=2, peer=config.MODERATION_CHAT_PEER_ID))
        self.assertEqual(len(self.queued('send')), 1)
        self.assertEqual(len(self.queued('delete')), 1)

    def test_astra_private_delivery_and_revoked_admin(self):
        db.enqueue(self.conn, "send", {"peer_id": 99, "private_admin": True, "message": "private", "temporary": False, "delay": 600, "depends_on": None, "keyboard": None})
        bot.deliver_outbox(self.vk, self.conn, self.now)
        self.assertEqual(self.vk.messages.send.call_args.kwargs['peer_ids'], '99')
        db.enqueue(self.conn, "send", {"peer_id": 99, "private_admin": True, "message": "private", "temporary": False, "delay": 600, "depends_on": None, "keyboard": None})
        with patch.object(config, "ADMIN_IDS", set()):
            bot.deliver_outbox(self.vk, self.conn, self.now)
        self.assertEqual(self.vk.messages.send.call_count, 1)

    def test_premium_no_plus_and_revoke(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/подписка @id2', uid=99))
        self.assertTrue(db.is_premium_user(self.conn, 2, self.now))
        bot.handle_new_message(self.vk, self.conn, self.message('/подписка - @id2', uid=99, mid=2))
        self.assertFalse(db.is_premium_user(self.conn, 2, self.now))

    def test_airhead_alias_keeps_existing_trait_key(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/воздухан + @id2', uid=99))
        self.assertEqual(db.get_user_characteristics(self.conn, 2), {'вохдухан': 1})
        self.assertIn('Вохдухан', self.queued('send')[0]['message'])

    def test_lexicon_uses_whole_words_and_phrases(self):
        for word in ('компания', 'температура', 'олимпиада'):
            self.assertFalse(bot.contains_any_prohibited_term(word), word)
        for text in ('МП!', 'без   предоплаты', 'цена: 3 тыс'):
            self.assertTrue(bot.contains_any_prohibited_term(text), text)

    def test_numeric_mentions_have_boundaries(self):
        self.assertEqual(bot.parse_target_user_id('/мут @123abc'), 0)
        self.assertEqual(bot.parse_target_user_id('/мут @id123abc'), 0)
        self.assertEqual(bot.parse_target_user_id('/мут @id123'), 123)
        self.assertEqual(bot.parse_target_user_id('/мут [id123|Иван]'), 123)

    def test_profile_alias_and_admin_commands(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/profile @kenaya', uid=99))
        profile = self.queued('send')[0]['message']
        self.assertEqual(profile.splitlines()[0], '👤 [id10|Test User]')
        self.assertNotIn('🛡️ АДМИНИСТРАТОР ЧАТА', profile)
        self.assertNotIn('ПРОФИЛЬ УЧАСТНИКА', profile)
        self.assertIn('⚔️ Дуэли: 0/0', profile)
        self.assertNotIn('Герой дня:', profile)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM daily_user_stats').fetchone()[0], 0)

        bot.handle_new_message(self.vk, self.conn,
                               self.message('/профиль @kenaya', uid=99, mid=2))
        self.assertEqual(self.queued('send')[1]['message'].splitlines()[0], '👤 [id10|Test User]')

    def test_admin_profile_has_distinct_shield_status_and_keeps_message_rank(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/profile @id99', uid=1))
        profile = self.queued('send')[0]['message']
        self.assertEqual(profile.splitlines()[0], '👤 [id99|Test User]')
        self.assertEqual(profile.splitlines()[1], '🛡️ АДМИНИСТРАТОР ЧАТА')
        self.assertIn('🥉 Ранг:  1 · Новичок', profile)
        self.assertIn('💬 Сообщений за всё время: 0', profile)

    def test_profile_shows_reputation_hero_activity_and_best_day(self):
        today = datetime.fromtimestamp(self.now, config.CHAT_TZ).date()
        daily_counts = {
            today: 34,
            today - timedelta(days=1): 61,
            today - timedelta(days=2): 20,
            today - timedelta(days=3): 20,
            today - timedelta(days=4): 15,
            today - timedelta(days=5): 12,
            today - timedelta(days=6): 20,
        }
        for stat_date, count in daily_counts.items():
            timestamp = int(datetime.combine(
                stat_date, datetime.min.time(), tzinfo=config.CHAT_TZ
            ).timestamp())
            for _ in range(count):
                db.record_message(self.conn, 10, timestamp)
        for offset in range(3):
            db.save_king(self.conn, today - timedelta(days=offset + 1), 10, 5)
        monday = today - timedelta(days=today.weekday())
        db.save_hero_title(self.conn, "week", monday.isoformat(), 10, 45)
        db.save_hero_title(self.conn, "month", today.strftime("%Y-%m"), 10, 90)
        db.save_hero_title(self.conn, "year", str(today.year), 10, 120)
        for index in range(12):
            self.conn.execute(
                'INSERT INTO reputation_votes(giver_id, receiver_id, week_key, value, created_at) '
                'VALUES (?, 10, ?, 1, ?)',
                (100 + index, f'week-{index}', self.now),
            )
        self.conn.commit()

        bot.handle_new_message(self.vk, self.conn, self.message('/profile @kenaya', uid=99))
        profile = self.queued('send')[0]['message']
        self.assertTrue(profile.startswith('👤 [id10|Test User]'))
        self.assertNotIn('ПРОФИЛЬ УЧАСТНИКА', profile)
        self.assertIn('⚔️ Дуэли: 0/0', profile)
        self.assertIn('⭐ Репутация: +12', profile)
        self.assertIn('🥉 Ранг:  1 · Новичок', profile)
        self.assertIn('💬 Сообщений за всё время: 182', profile)
        self.assertIn('🏆 Герой дня: 3 раза', profile)
        self.assertIn('👑 Герой недели: 1 раз', profile)
        self.assertNotIn('(последний:', profile)
        self.assertIn('💎 Герой месяца: 1 раз', profile)
        self.assertIn('🌟 Герой года: 1 раз', profile)
        self.assertIn('Don Premium — расширенные возможности чата', profile)
        self.assertNotIn('В паре с:', profile)
        self.assertIn('\n📊 АКТИВНОСТЬ', profile)
        self.assertIn('Сегодня: 34 сообщения', profile)
        self.assertNotIn('За 7 дней:', profile)
        self.assertIn('8 октября — 61 сообщение', profile)

    def test_marriage_proposal_requires_target_acceptance_and_appears_in_profile_and_pairs(self):
        self.grant_donut(1)
        self.grant_donut(2)
        bot.handle_new_message(self.vk, self.conn, self.message('/свадьба @id2', uid=1))
        proposal = self.queued('send')[-1]['message']
        self.assertIn('предлагает', proposal)
        self.assertIn('/да @id1', proposal)
        self.vk.messages.getConversationMembers.assert_called_with(
            peer_id=config.CHAT_PEER_ID, member_ids='1,2', count=2,
        )
        self.assertIsNone(db.get_marriage(self.conn, 1))

        bot.handle_new_message(self.vk, self.conn, self.message('/да @id1', uid=3, mid=2))
        self.assertIsNone(db.get_marriage(self.conn, 1))

        bot.handle_new_message(self.vk, self.conn, self.message('/да @id1', uid=2, mid=3))
        self.assertEqual(db.get_marriage(self.conn, 1), (2, self.now))
        self.assertEqual(db.get_marriage(self.conn, 2), (1, self.now))
        self.assertIn('теперь пара', self.queued('send')[-1]['message'])

        bot.handle_new_message(self.vk, self.conn, self.message('/profile @id1', uid=99, mid=4))
        self.assertIn('💍 В паре с: [id2|Test User]', self.queued('send')[-1]['message'])
        self.assertIn('с 09.10.2026', self.queued('send')[-1]['message'])

        bot.handle_new_message(self.vk, self.conn, self.message('/пары', uid=3, mid=5))
        pair_list = self.queued('send')[-1]['message']
        self.assertIn('[id1|Test User] 💞 [id2|Test User]', pair_list)
        self.assertIn('Всего пар: 1', pair_list)

    def test_only_premium_or_admin_can_propose_but_any_member_can_accept(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/свадьба @id2', uid=1))
        self.assertIsNone(db.get_marriage_proposal(self.conn, 1, 2, self.now + 1))
        self.assertIn('могут премиум-участники и администраторы',
                      self.queued('send')[-1]['message'])

        # An active Don user can propose to a regular member.
        self.grant_donut(1)
        bot.handle_new_message(self.vk, self.conn, self.message('/свадьба @id2', uid=1, mid=2))
        self.assertIsNotNone(db.get_marriage_proposal(self.conn, 1, 2, self.now + 1))
        bot.handle_new_message(self.vk, self.conn, self.message('/да @id1', uid=2, mid=3))
        self.assertEqual(db.get_marriage(self.conn, 1), (2, self.now))

    def test_manually_granted_premium_can_propose_and_admin_can_propose_to_any_member(self):
        db.grant_manual_premium_month(self.conn, 1, self.now)
        bot.handle_new_message(self.vk, self.conn, self.message('/свадьба @id2', uid=1, mid=1))
        self.assertIsNotNone(db.get_marriage_proposal(self.conn, 1, 2, self.now + 1))

        bot.handle_new_message(self.vk, self.conn, self.message('/да @id1', uid=2, mid=2))
        self.assertEqual(db.get_marriage(self.conn, 1), (2, self.now))

        bot.handle_new_message(self.vk, self.conn, self.message('/свадьба @id3', uid=99, mid=3))
        self.assertIsNotNone(db.get_marriage_proposal(self.conn, 99, 3, self.now + 1))
        bot.handle_new_message(self.vk, self.conn, self.message('/да @id99', uid=3, mid=4))
        self.assertEqual(db.get_marriage(self.conn, 99), (3, self.now))

    def test_marriage_rejects_self_blacklisted_absent_and_already_engaged_users(self):
        for user_id in (1, 2, 3):
            self.grant_donut(user_id)
        bot.handle_new_message(self.vk, self.conn, self.message('/свадьба @id1', uid=1))
        self.assertIsNone(db.get_marriage_proposal(self.conn, 1, 1, self.now + 1))

        self.vk.messages.getConversationMembers.return_value = {'items': [{'member_id': 1}]}
        bot.handle_new_message(self.vk, self.conn, self.message('/свадьба @id2', uid=1, mid=2))
        self.assertIsNone(db.get_marriage_proposal(self.conn, 1, 2, self.now + 1))

        self.vk.messages.getConversationMembers.return_value = {
            'items': [{'member_id': user_id} for user_id in range(1, 101)],
        }
        db.add_chat_blacklist(self.conn, 2, 99, self.now)
        bot.handle_new_message(self.vk, self.conn, self.message('/свадьба @id2', uid=1, mid=3))
        self.assertIsNone(db.get_marriage_proposal(self.conn, 1, 2, self.now + 1))

        db.remove_chat_blacklist(self.conn, 2)
        bot.handle_new_message(self.vk, self.conn, self.message('/свадьба @id2', uid=1, mid=4))
        bot.handle_new_message(self.vk, self.conn, self.message('/свадьба @id3', uid=2, mid=5))
        self.assertIsNone(db.get_marriage_proposal(self.conn, 2, 3, self.now + 1))

    def test_proposals_expire_can_be_cancelled_and_one_user_cannot_stack_them(self):
        self.grant_donut(1)
        self.grant_donut(2)
        self.grant_donut(3)
        bot.handle_new_message(self.vk, self.conn, self.message('/свадьба @id2', uid=1))
        bot.handle_new_message(self.vk, self.conn, self.message('/свадьба @id3', uid=1, mid=2))
        self.assertIsNotNone(db.get_marriage_proposal(self.conn, 1, 2, self.now + 1))
        self.assertIsNone(db.get_marriage_proposal(self.conn, 1, 3, self.now + 1))

        bot.handle_new_message(self.vk, self.conn, self.message('/отменить свадьбу', uid=1, mid=3))
        self.assertIsNone(db.get_marriage_proposal(self.conn, 1, 2, self.now + 1))

        status = db.create_marriage_proposal(self.conn, 1, 2, self.now, config.MARRIAGE_PROPOSAL_SECONDS)
        self.assertEqual(status, 'created')
        expired = db.accept_marriage_proposal(
            self.conn, 1, 2, self.now + config.MARRIAGE_PROPOSAL_SECONDS,
        )
        self.assertEqual(expired, 'not_found')
        self.assertIsNone(db.get_marriage(self.conn, 1))

    def test_regular_user_can_divorce_only_their_own_pair_without_don(self):
        db.create_marriage_proposal(self.conn, 1, 2, self.now, config.MARRIAGE_PROPOSAL_SECONDS)
        db.accept_marriage_proposal(self.conn, 1, 2, self.now + 1)
        self.grant_donut(2)
        db.create_marriage_proposal(self.conn, 3, 4, self.now, config.MARRIAGE_PROPOSAL_SECONDS)
        db.accept_marriage_proposal(self.conn, 3, 4, self.now + 1)

        bot.handle_new_message(self.vk, self.conn, self.message('/развод @id4', uid=1))
        self.assertIsNotNone(db.get_marriage(self.conn, 1))

        bot.handle_new_message(self.vk, self.conn, self.message('/развод @id2', uid=1, mid=2))
        self.assertIsNone(db.get_marriage(self.conn, 1))
        self.assertIsNone(db.get_marriage(self.conn, 2))
        self.assertIn('больше не пара', self.queued('send')[-1]['message'])

    def test_admin_can_divorce_any_pair_by_mentioning_either_spouse(self):
        db.create_marriage_proposal(self.conn, 1, 2, self.now, config.MARRIAGE_PROPOSAL_SECONDS)
        db.accept_marriage_proposal(self.conn, 1, 2, self.now + 1)

        bot.handle_new_message(self.vk, self.conn, self.message('/развод @id2', uid=99))

        self.assertIsNone(db.get_marriage(self.conn, 1))
        self.assertIsNone(db.get_marriage(self.conn, 2))
        self.assertIn('по команде администратора', self.queued('send')[-1]['message'])

    def test_period_commands_publish_top_five_for_rolling_windows(self):
        today = datetime.fromtimestamp(self.now, config.CHAT_TZ).date()

        def add_messages(user_id, day, count):
            start = int(datetime.combine(day, datetime.min.time(), config.CHAT_TZ).timestamp())
            for offset in range(count):
                db.record_message(self.conn, user_id, start + 12 * 3600 + offset)

        add_messages(1, today, 5)
        add_messages(2, today - timedelta(days=2), 3)
        add_messages(3, today - timedelta(days=20), 7)
        add_messages(4, today - timedelta(days=200), 9)
        for index, command in enumerate(('/неделя', '/месяц', '/год'), start=1):
            bot.handle_new_message(self.vk, self.conn, self.message(command, uid=99, mid=index))
        reports = [item['message'] for item in self.queued('send')]
        self.assertIn('📊 ТОП-5 ЗА НЕДЕЛЯ', reports[0])
        self.assertIn('🥇 [id1|Test User] — 5', reports[0])
        self.assertIn('🥈 [id2|Test User] — 3', reports[0])
        self.assertIn('📊 ТОП-5 ЗА МЕСЯЦ', reports[1])
        self.assertIn('🥇 [id1|Test User] — 5', reports[1])
        self.assertNotIn('[id3|', reports[1])
        self.assertIn('📊 ТОП-5 ЗА ГОД', reports[2])
        self.assertIn('🥇 [id4|Test User] — 9', reports[2])

    def test_period_top_commands_are_admin_only(self):
        for index, command in enumerate(('/неделя', '/месяц', '/год'), start=1):
            bot.handle_new_message(self.vk, self.conn, self.message(command, uid=1, mid=index))
        self.assertEqual(self.queued('send'), [])
        self.assertEqual(len(self.queued('delete')), 3)

    def test_commands_link_allows_admin_and_three_daily_premium_uses(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/команды', uid=99))
        payload = self.queued('send')[0]
        self.assertEqual(payload['message'],
                         f'📖 Список команд бота: [{bot.COMMANDS_URL}|команды]')
        self.assertIsNone(payload['keyboard'])
        self.assertEqual(payload['peer_id'], config.CHAT_PEER_ID)

        bot.handle_new_message(self.vk, self.conn, self.message('/команды', uid=1, mid=2))
        db.grant_manual_premium_month(self.conn, 2, now=self.now)
        for mid in (3, 4, 5, 6):
            bot.handle_new_message(
                self.vk, self.conn, self.message('/команды', uid=2, mid=mid)
            )
        self.assertEqual(len(self.queued('send')), 4)
        # Ordinary users and premium users over their daily quota are handled silently.
        self.assertEqual(len(self.queued('delete')), 2)

    def test_duel_closes_with_rep_loss_day_mute_and_temporary_title(self):
        db.grant_manual_premium_month(self.conn, 1, self.now)
        bot.handle_new_message(self.vk, self.conn,
                               self.message('/дуэль @id2', uid=1, mid=1))
        challenge = self.queued('send')[0]['message']
        self.assertIn('/принять', challenge)
        self.assertIn('командой /число 50', challenge)
        self.assertIn('Бот выберет случайное число.', challenge)
        self.assertIn('до 5 вызовов', challenge)
        bot.handle_new_message(self.vk, self.conn,
                               self.message('/принять', uid=2, mid=2))
        with patch.object(bot.random, 'randint', return_value=49):
            bot.handle_new_message(self.vk, self.conn,
                                   self.message('/число 42', uid=1, mid=3))
            bot.handle_new_message(self.vk, self.conn,
                                   self.message('/число 55', uid=2, mid=4))
        reports = [item['message'] for item in self.queued('send')]
        result = next(message for message in reports if 'ДУЭЛЬ ЗАВЕРШЕНА' in message)
        self.assertIn('🎯 Загаданное ботом число: 49', result)
        self.assertIn('🏆 Победил ', result)
        self.assertIn('✨ Победителю начислено +1 ⭐ репутации.', result)
        self.assertIn('−1 репутация ⭐, мут на 30 минут.', result)
        self.assertIn('Неудачник', result)
        self.assertIn('мут на 30 минут', result)
        self.assertEqual(db.get_reputation(self.conn, 1), -1)
        self.assertEqual(db.get_reputation(self.conn, 2), 1)
        mute = self.queued('mute')[0]
        self.assertEqual(mute['until'], self.now + 60 * 60)
        delayed = [row for row in self.conn.execute(
            "SELECT payload, next_attempt FROM outbox WHERE kind = 'send' ORDER BY id"
        )]
        delayed_status = next(row for row in delayed
                              if 'снято звание' in json.loads(row['payload'])['message'])
        self.assertEqual(delayed_status['next_attempt'], self.now + 1800)

    def test_regular_users_cannot_initiate_games(self):
        for mid, command in enumerate(('/дуэль @id2', '/рулетка @id2'), 1):
            bot.handle_new_message(self.vk, self.conn, self.message(command, uid=1, mid=mid))
            self.assertIn('Premium', self.queued('send')[-1]['message'])
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM chat_duels').fetchone()[0], 0)

    def test_duels_help_command_explains_rules_for_chat_users(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/дуэли', uid=1))
        payload = self.queued('send')[0]
        self.assertEqual(payload['peer_id'], config.CHAT_PEER_ID)
        for expected in ('/дуэль @username', '/принять', '/число 42',
                         'до 5 вызовов', 'Шестой вызов удаляется молча'):
            self.assertIn(expected, payload['message'])
        self.assertNotIn('/дуэль + @username', payload['message'])
        self.assertIn('ничья', payload['message'].casefold())

    def test_challenge_notifies_when_target_already_played_today(self):
        db.grant_manual_premium_month(self.conn, 1, self.now)
        day_key = datetime.fromtimestamp(self.now, config.CHAT_TZ).date().isoformat()
        self.assertTrue(db.try_consume_daily_command(
            self.conn, 1, 'duel_started', day_key, 1,
        ))
        bot.handle_new_message(
            self.vk, self.conn,
            self.message('/дуэль @id2', uid=1, mid=1),
        )
        sent = [item['message'] for item in self.queued('send')]
        self.assertEqual(len(sent), 1)
        self.assertIn('уже была дуэль сегодня', sent[0].casefold())
        self.assertIn('после 00:00 по Москве', sent[0])
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM chat_duels').fetchone()[0], 0)

    def test_fourth_daily_duel_invitation_is_deleted_without_reply(self):
        db.grant_manual_premium_month(self.conn, 1, self.now)
        for attempt in range(5):
            target_id = attempt + 2
            bot.handle_new_message(
                self.vk, self.conn,
                self.message(f'/дуэль @id{target_id}', uid=1, mid=attempt + 1),
            )
            duel_id = self.conn.execute(
                "SELECT MAX(duel_id) FROM chat_duels"
            ).fetchone()[0]
            with db.atomic(self.conn):
                self.conn.execute(
                    "UPDATE chat_duels SET status = 'expired' WHERE duel_id = ?", (duel_id,)
                )

        sent_before = len(self.queued('send'))
        bot.handle_new_message(
            self.vk, self.conn, self.message('/дуэль @id20', uid=1, mid=6)
        )
        self.assertEqual(len(self.queued('send')), sent_before)
        deleted_ids = [item['params'].get('message_ids') for item in self.queued('delete')]
        self.assertIn('6', deleted_ids)

    def test_duel_rejects_a_number_already_chosen_by_the_opponent(self):
        db.grant_manual_premium_month(self.conn, 1, self.now)
        bot.handle_new_message(self.vk, self.conn,
                               self.message('/дуэль @id2', uid=1, mid=1))
        bot.handle_new_message(self.vk, self.conn,
                               self.message('/принять', uid=2, mid=2))
        with patch.object(bot.random, 'randint', return_value=50):
            bot.handle_new_message(self.vk, self.conn,
                                   self.message('/число 50', uid=1, mid=3))
            bot.handle_new_message(self.vk, self.conn,
                                   self.message('/число 50', uid=2, mid=4))
            self.assertIn('Число 50 уже занято', self.queued('send')[-1]['message'])
            bot.handle_new_message(self.vk, self.conn,
                                   self.message('/число 51', uid=2, mid=5))
        self.assertEqual(db.get_chat_duel_record(self.conn, 1), (1, 0))
        self.assertEqual(db.get_chat_duel_record(self.conn, 2), (0, 1))

    def test_duel_tie_has_no_penalty_mute_or_temporary_status(self):
        db.grant_manual_premium_month(self.conn, 1, self.now)
        bot.handle_new_message(self.vk, self.conn,
                               self.message('/дуэль @id2', uid=1, mid=1))
        bot.handle_new_message(self.vk, self.conn,
                               self.message('/принять', uid=2, mid=2))
        with patch.object(bot.random, 'randint', return_value=50):
            bot.handle_new_message(self.vk, self.conn,
                                   self.message('/число 40', uid=1, mid=3))
            bot.handle_new_message(self.vk, self.conn,
                                   self.message('/число 60', uid=2, mid=4))
        result = next(item['message'] for item in self.queued('send')
                      if 'ДУЭЛЬ ЗАВЕРШЕНА' in item['message'])
        self.assertIn('Ничья', result)
        self.assertEqual(self.queued('mute'), [])
        self.assertEqual(db.get_reputation(self.conn, 1), 0)
        self.assertEqual(db.get_reputation(self.conn, 2), 0)

    def test_admin_loser_loses_reputation_but_is_not_muted_or_given_title(self):
        bot.handle_new_message(self.vk, self.conn,
                               self.message('/дуэль @id2', uid=99, mid=1))
        bot.handle_new_message(self.vk, self.conn,
                               self.message('/принять', uid=2, mid=2))
        with patch.object(bot.random, 'randint', return_value=100):
            bot.handle_new_message(self.vk, self.conn,
                                   self.message('/число 0', uid=99, mid=3))
            bot.handle_new_message(self.vk, self.conn,
                                   self.message('/число 100', uid=2, mid=4))
        result = next(item['message'] for item in self.queued('send')
                      if 'ДУЭЛЬ ЗАВЕРШЕНА' in item['message'])
        self.assertIn('без мута и звания', result)
        self.assertNotIn('Неудачник', result)
        self.assertEqual(self.queued('mute'), [])
        self.assertEqual(db.get_reputation(self.conn, 99), -1)
        self.assertEqual(db.get_reputation(self.conn, 2), 2)

    def test_chat_ad_command_is_admin_only_with_donation_button(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/реклама', uid=99))
        payload = self.queued('send')[0]
        self.assertEqual(payload['peer_id'], config.CHAT_PEER_ID)
        self.assertIn('За обычным чатом стоит большая работа', payload['message'])
        self.assertIn('поддержи проект', payload['message'])
        self.assertIn('Каждый донат помогает двигаться дальше.', payload['message'])
        self.assertNotIn('расширенные возможности', payload['message'])
        self.assertIn('\n\n', payload['message'])
        action = payload['keyboard']['buttons'][0][0]['action']
        self.assertEqual(action, {
            'type': 'open_link',
            'link': 'https://vk.ru/vlgchat?w=app51528700_38291769%3FisCloseForwardPush%3Dtrue%23%3Fowner_id%3D-234090559%26type%3Dgoal%26params%3D%7B%2522goal_id%2522%3A16677%7D%26in_modal%3Dtrue',
            'label': '💛 Поддержать чат донатом',
        })

        bot.handle_new_message(self.vk, self.conn, self.message('/реклама', uid=10, mid=2))
        self.assertEqual(len(self.queued('send')), 1)
        self.assertEqual(len(self.queued('delete')), 1)

    def test_day_mute_donation_ad_command_is_admin_only_and_has_goal_button(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/вбан', uid=99))
        payload = self.queued('send')[0]
        self.assertEqual(payload['peer_id'], config.CHAT_PEER_ID)
        self.assertIn('Хочешь на 24 часа отправить кого-то подумать о своём поведении?', payload['message'])
        self.assertIn('Поддержи @vlgchat донатом на 1 000 ₽', payload['message'])
        self.assertIn('чата мут на сутки!', payload['message'])
        self.assertIn('перейти к цели поддержки', payload['message'])
        self.assertEqual(payload['keyboard']['buttons'][0][0]['action'], {
            'type': 'open_link',
            'link': 'https://vk.ru/vlgchat/monetization/goals/edit/16692',
            'label': '🔇 Поддержать чат на 1 000 ₽',
        })

        bot.handle_new_message(self.vk, self.conn,
                               self.message('/вбан', uid=10, mid=2))
        self.assertEqual(len(self.queued('send')), 1)
        self.assertEqual(len(self.queued('delete')), 1)

    def test_rules_command_is_admin_only_and_has_link_button(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/правила', uid=99))
        payload = self.queued('send')[0]
        self.assertEqual(payload['peer_id'], config.CHAT_PEER_ID)
        self.assertIn('ознакомьтесь с правилами чата', payload['message'])
        self.assertEqual(payload['keyboard']['buttons'][0][0]['action'], {
            'type': 'open_link',
            'link': bot.CHAT_RULES_URL,
            'label': '📜 Читать правила чата',
        })

        bot.handle_new_message(self.vk, self.conn,
                               self.message('/правила', uid=10, mid=2))
        self.assertEqual(len(self.queued('send')), 1)
        self.assertEqual(len(self.queued('delete')), 1)

    def test_rules_post_is_scheduled_once_each_wednesday_at_thirteen_moscow(self):
        wednesday = datetime(2026, 11, 18, 12, 55, tzinfo=config.CHAT_TZ)
        db.claim_scheduler_event(self.conn, 'checkpoint', int(wednesday.timestamp()))
        for tick in (wednesday + timedelta(minutes=10),
                     wednesday + timedelta(minutes=11)):
            bot.scheduler_tick(self.vk, self.conn, tick)

        messages = [item for item in self.queued('send')
                    if 'ознакомьтесь с правилами чата' in item['message']]
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]['peer_id'], config.CHAT_PEER_ID)
        self.assertEqual(
            messages[0]['keyboard']['buttons'][0][0]['action']['link'],
            'https://vk.ru/topic-234090559_69535638',
        )
        self.assertTrue(db.scheduler_event_claimed(self.conn, 'rules-post:2026-11-18'))

    def test_court_is_admin_only_and_opens_for_five_minutes(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/суд @id2', uid=10))
        self.assertEqual(self.queued('send'), [])
        self.assertEqual(len(self.queued('delete')), 1)

        bot.handle_new_message(self.vk, self.conn, self.message('/суд @id2', uid=99, mid=2))
        payload = self.queued('send')[0]
        self.assertIn('⚖️ СУД ЧАТА ОТКРЫТ', payload['message'])
        self.assertIn('На скамье подсудимых — [id2|Test User]', payload['message'])
        self.assertIn('Обвиняется во всех грехах мира!', payload['message'])
        self.assertIn('/виновен — поддержать обвинение', payload['message'])
        self.assertIn('/оправдан — поддержать защиту', payload['message'])
        self.assertIn('мут на 2 часа', payload['message'])
        self.assertEqual(payload['peer_id'], config.CHAT_PEER_ID)
        trial = db.get_active_chat_trial(self.conn, config.CHAT_PEER_ID)
        self.assertEqual(trial['target_id'], 2)
        self.assertEqual(trial['expires_at'] - trial['started_at'], 300)

    def test_court_target_cannot_vote_and_tie_acquits(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/суд @id2', uid=99))
        start_sends = len(self.queued('send'))
        bot.handle_new_message(self.vk, self.conn, self.message('/виновен', uid=2, mid=2))
        bot.handle_new_message(self.vk, self.conn, self.message('/виновен', uid=3, mid=3))
        bot.handle_new_message(self.vk, self.conn, self.message('/оправдан', uid=4, mid=4))
        bot.handle_new_message(self.vk, self.conn, self.message('/оправдан', uid=3, mid=5))
        count = self.conn.execute('SELECT COUNT(*) FROM chat_trial_votes').fetchone()[0]
        self.assertEqual(count, 2)

        self.assertEqual(bot.finalize_due_chat_trials(self.vk, self.conn, self.now + 600), 1)
        sends = self.queued('send')
        self.assertEqual(len(sends), start_sends + 1)
        result = sends[-1]['message']
        self.assertIn('🔴 За обвинение: 0', result)
        self.assertIn('🟢 За оправдание: 2', result)
        self.assertIn('Вердикт: ОПРАВДАН.', result)
        self.assertIn('Подсудимый свободен!', result)
        self.assertEqual(self.queued('mute'), [])

    def test_court_majority_guilty_queues_two_hour_mute_and_lists_voters(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/суд @id2', uid=99))
        bot.handle_new_message(self.vk, self.conn, self.message('/виновен', uid=3, mid=2))
        bot.handle_new_message(self.vk, self.conn, self.message('/виновен', uid=4, mid=3))
        bot.handle_new_message(self.vk, self.conn, self.message('/оправдан', uid=5, mid=4))

        self.assertEqual(bot.finalize_due_chat_trials(self.vk, self.conn, self.now + 600), 1)
        sends = self.queued('send')
        result = sends[-1]['message']
        self.assertIn('🔴 За обвинение: 2', result)
        self.assertIn('[id3|Test User]', result)
        self.assertIn('[id4|Test User]', result)
        self.assertIn('🟢 За оправдание: 1', result)
        self.assertIn('Вердикт: ВИНОВЕН.', result)
        self.assertIn('Мут выдан.', result)
        mutes = self.queued('mute')
        self.assertEqual(len(mutes), 2)
        self.assertEqual(mutes[0]['user_id'], 2)
        self.assertEqual(mutes[0]['until'] - mutes[0]['requested_at'], 3600)
        self.assertEqual(mutes[1]['requested_at'], mutes[0]['until'])
        self.assertEqual(mutes[1]['until'] - mutes[1]['requested_at'], 3600)

    def test_nomination_is_admin_only_and_winning_is_saved_in_profile(self):
        bot.handle_new_message(self.vk, self.conn,
                               self.message('/номинация @id2', uid=10))
        self.assertEqual(self.queued('send'), [])
        self.assertEqual(len(self.queued('delete')), 1)

        bot.handle_new_message(self.vk, self.conn,
                               self.message('/номинация @id2', uid=99, mid=2))
        start = self.queued('send')[0]['message']
        self.assertIn('👑 Народная номинация', start)
        self.assertIn('Сейчас чат решает, достоин ли', start)
        self.assertIn('[id2|Test User] звания', start)
        self.assertIn('за вклад в жизнь чата!', start)
        self.assertIn('/достоин — поддержать номинацию', start)
        self.assertIn('/мимо — пока не присуждать', start)
        nomination = db.get_active_chat_nomination(self.conn, config.CHAT_PEER_ID)
        self.assertEqual(nomination['expires_at'] - nomination['started_at'], 600)

        bot.handle_new_message(self.vk, self.conn, self.message('/достоин', uid=2, mid=3))
        bot.handle_new_message(self.vk, self.conn, self.message('/достоин', uid=3, mid=4))
        bot.handle_new_message(self.vk, self.conn, self.message('/мимо', uid=4, mid=5))
        bot.handle_new_message(self.vk, self.conn, self.message('/достоин', uid=4, mid=6))
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM chat_nomination_votes'
        ).fetchone()[0], 2)

        self.assertEqual(bot.finalize_due_chat_nominations(
            self.vk, self.conn, self.now + 600,
        ), 1)
        sends = self.queued('send')
        self.assertEqual(len(sends), 2)
        result = sends[-1]['message']
        self.assertIn('🏆 ПРИЗНАНИЕ ПРИСУЖДЕНО', result)
        self.assertIn('«👑 Народная номинация»', result)
        self.assertIn('🔵 Достоин — 2', result)
        self.assertIn('[id3|Test User]', result)
        self.assertIn('[id4|Test User]', result)
        self.assertIn('⚪ Мимо — 0', result)
        self.assertEqual(db.get_chat_nomination_wins(self.conn, 2), 1)

        bot.handle_new_message(self.vk, self.conn,
                               self.message('/profile @id2', uid=99, mid=7))
        profile = self.queued('send')[-1]['message']
        self.assertIn('👑 Народная номинация — 1 победа', profile)

    def test_nomination_tie_does_not_award_profile_record(self):
        bot.handle_new_message(self.vk, self.conn,
                               self.message('/номинация @id2', uid=99))
        bot.handle_new_message(self.vk, self.conn, self.message('/достоин', uid=3, mid=2))
        bot.handle_new_message(self.vk, self.conn, self.message('/мимо', uid=4, mid=3))

        self.assertEqual(bot.finalize_due_chat_nominations(
            self.vk, self.conn, self.now + 600,
        ), 1)
        result = self.queued('send')[-1]['message']
        self.assertIn('🏅 ИТОГИ ГОЛОСОВАНИЯ', result)
        self.assertIn('В этот раз признание не присуждено.', result)
        self.assertEqual(db.get_chat_nomination_wins(self.conn, 2), 0)


    def test_morning_post_formats_date_weather_advice_and_question(self):
        report = bot.build_morning_message(
            date(2026, 10, 9),
            '🌦 Волгоград: +2…+8°C, слабый дождь, осадки: 45%, ветер до 18 км/ч. (Open-Meteo)',
            {'text': 'Возьми с собой зонт.'},
            {'text': 'Что сегодня может сделать день лучше?'},
        )
        self.assertIn('☀️ Доброе утро, чат!', report)
        self.assertIn('📅 Сегодня: пятница, 9 октября', report)
        self.assertIn('🌦 Волгоград:', report)
        self.assertIn('🧥 Совет дня: Возьми с собой зонт.', report)
        self.assertIn('💬 Вопрос дня: Что сегодня может сделать день лучше?', report)
        self.assertIn('🌅 Ночной режим чата отключён.', report)

    def test_morning_post_is_scheduled_once_at_eight_moscow_time(self):
        morning = datetime(2026, 10, 9, 8, 5, tzinfo=config.CHAT_TZ)
        content = {
            'advice': [{'id': 'a1', 'text': 'Проветри комнату.'}],
            'question': [{'id': 'q1', 'text': 'Как настроение?'}],
        }
        with patch.object(bot.morning_content, 'load_content', return_value=content) as load, \
                patch.object(bot.morning_content, 'fetch_weather', return_value='🌤 Волгоград: ясно') as weather:
            bot.scheduler_tick(self.vk, self.conn, morning)
            bot.scheduler_tick(self.vk, self.conn, morning + timedelta(minutes=1))
        reports = [item['message'] for item in self.queued('send')]
        morning_reports = [text for text in reports if text.startswith('☀️ Доброе утро, чат!')]
        self.assertEqual(len(morning_reports), 1)
        self.assertIn('🧥 Совет дня: Проветри комнату.', morning_reports[0])
        self.assertIn('💬 Вопрос дня: Как настроение?', morning_reports[0])
        self.assertIn('🌅 Ночной режим чата отключён.', morning_reports[0])
        load.assert_called_once_with(morning.date())
        weather.assert_called_once()

    def test_project_news_is_published_once_at_scheduled_time(self):
        publish_at = datetime(2026, 11, 14, 12, 30, tzinfo=config.CHAT_TZ)
        news = [{"datetime": publish_at.replace(tzinfo=None).isoformat(timespec="minutes"),
                 "text": "В чате появился новый раздел!"}]
        with patch.object(bot.morning_content, 'load_news', return_value=news):
            bot.scheduler_tick(self.vk, self.conn, publish_at + timedelta(minutes=2))
            bot.scheduler_tick(self.vk, self.conn, publish_at + timedelta(minutes=3))
        reports = [item['message'] for item in self.queued('send')]
        news_reports = [text for text in reports if text.startswith('📰 Новости проекта')]
        self.assertEqual(news_reports, ['📰 Новости проекта\n\nВ чате появился новый раздел!'])

    def test_project_news_outside_late_window_is_skipped(self):
        publish_at = datetime(2026, 11, 14, 12, 30, tzinfo=config.CHAT_TZ)
        news = [{"datetime": publish_at.replace(tzinfo=None).isoformat(timespec="minutes"),
                 "text": "Устаревшая новость"}]
        with patch.object(bot.morning_content, 'load_news', return_value=news):
            bot.scheduler_tick(self.vk, self.conn, publish_at + timedelta(minutes=31))
        self.assertFalse(any(item['message'].startswith('📰 Новости проекта')
                             for item in self.queued('send')))

    def test_legends_command_lists_everyone_at_threshold_in_descending_order(self):
        self.conn.executemany(
            "INSERT INTO daily_user_stats(stat_date, user_id, messages) VALUES (?, ?, ?)",
            [
                ('2026-10-01', 10, 100_000),
                ('2026-10-01', 20, 125_000),
                ('2026-10-01', 30, 99_999),
            ],
        )
        self.conn.commit()

        bot.handle_new_message(self.vk, self.conn, self.message('/легенды', uid=5))

        report = self.queued('send')[0]['message']
        self.assertIn('🌟 ЛЕГЕНДЫ ЧАТА 🌟', report)
        self.assertLess(report.index('1. [id20|Test User] — 125 000 сообщений'),
                        report.index('2. [id10|Test User] — 100 000 сообщений'))
        self.assertNotIn('@id30', report)
        self.assertTrue(report.endswith('Всего легенд: 2'))

    def test_legends_command_shows_empty_list_message(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/легенды'))
        self.assertEqual(
            self.queued('send')[0]['message'],
            'Пока в чате нет ни одной Легенды. Станьте первым — отправьте 100 000 сообщений!',
        )

    def test_profile_shows_donut_premium_only_when_active(self):
        event = {
            'event_id': 'premium-profile',
            'type': 'donut_subscription_create',
            'object': {'user_id': 1, 'amount': 50},
        }
        self.assertEqual(db.process_donut_event(self.conn, event, 50, now=self.now), 'activated')
        bot.handle_new_message(self.vk, self.conn, self.message('/profile', uid=1))
        profile = self.queued('send')[0]['message']
        self.assertIn('⭐ Репутация:', profile)
        self.assertIn('ПОДДЕРЖИВАЕТ @vlgchat', profile)
        self.assertIn('Don Premium: активен', profile)
        self.assertNotIn('DON-ПРЕМИУМ АКТИВЕН', profile)

    def test_admin_can_grant_and_extend_one_month_premium_subscription(self):
        bot.handle_new_message(
            self.vk, self.conn, self.message('/подписка + @id2', uid=99, mid=1)
        )
        self.assertTrue(db.is_premium_user(self.conn, 2, now=self.now))
        notice = self.queued('send')[0]['message']
        self.assertIn('🎉 В чате новый премиум-участник!', notice)
        self.assertIn('[id2|Test User]', notice)
        self.assertIn('премиум-доступ на месяц', notice)

        expires_at = db.get_manual_premium_until(self.conn, 2)
        bot.handle_new_message(
            self.vk, self.conn, self.message('/подписка + @id2', uid=99, mid=2)
        )
        self.assertGreater(db.get_manual_premium_until(self.conn, 2), expires_at)
        self.assertIn('Премиум-подписка продлена', self.queued('send')[1]['message'])

        bot.handle_new_message(
            self.vk, self.conn, self.message('/profile @id2', uid=99, mid=3)
        )
        profile = self.queued('send')[2]['message']
        self.assertIn('📅 Подписка до: ', profile)

    def test_admin_can_grant_multiple_months_premium(self):
        bot.handle_new_message(
            self.vk, self.conn, self.message('/подписка + 2 @id2', uid=99, mid=1)
        )
        first = db.get_manual_premium_until(self.conn, 2)
        self.assertIn('на 2 месяца', self.queued('send')[0]['message'])
        self.assertGreater(first - self.now, 59 * 86400)
        self.assertLess(first - self.now, 63 * 86400)
        bot.handle_new_message(
            self.vk, self.conn, self.message('/подписка + 2 @id2', uid=99, mid=2)
        )
        second = db.get_manual_premium_until(self.conn, 2)
        self.assertGreater(second - first, 58 * 86400)
        self.assertLess(second - first, 63 * 86400)
        bot.handle_new_message(
            self.vk, self.conn, self.message('/подписка + 0 @id2', uid=99, mid=3)
        )
        self.assertEqual(db.get_manual_premium_until(self.conn, 2), second)

    def test_non_admin_cannot_grant_premium(self):
        bot.handle_new_message(
            self.vk, self.conn, self.message('/подписка + @id2', uid=1)
        )
        self.assertFalse(db.is_premium_user(self.conn, 2, now=self.now))
        self.assertIn(
            'только администраторам',
            self.queued('send')[0]['message'],
        )

    def test_profile_daily_limits_separate_self_and_other_and_delete_excess_command(self):
        for index in range(2):
            bot.handle_new_message(self.vk, self.conn, self.message('/profile', uid=1, mid=index + 1))
        for index in range(2):
            bot.handle_new_message(self.vk, self.conn, self.message('/profile @id2', uid=1, mid=index + 3))
        bot.handle_new_message(self.vk, self.conn, self.message('/profile', uid=1, mid=5))

        self.assertEqual(len(self.queued('send')), 4)
        deletes = self.queued('delete')
        self.assertEqual(len(deletes), 1)
        self.assertEqual(deletes[0]['params']['message_ids'], '5')

    def test_premium_characteristic_commands_limit_daily_and_per_target(self):
        event = {
            'event_id': 'premium-traits', 'type': 'donut_subscription_create',
            'object': {'user_id': 1, 'amount': config.PREMIUM_DONUT_MIN_AMOUNT_RUB},
        }
        db.process_donut_event(self.conn, event, config.PREMIUM_DONUT_MIN_AMOUNT_RUB, now=self.now)

        bot.handle_new_message(self.vk, self.conn, self.message('/токсик + @id2', uid=1, mid=1))
        bot.handle_new_message(self.vk, self.conn, self.message('/интеллект - @id2', uid=1, mid=2))
        bot.handle_new_message(self.vk, self.conn, self.message('/токсик - @id2', uid=1, mid=3))
        self.assertEqual(len(self.queued('delete')), 2)  # any second trait to the same recipient is blocked that day
        bot.handle_new_message(self.vk, self.conn, self.message('/токсик - @id3', uid=1, mid=4))
        bot.handle_new_message(self.vk, self.conn, self.message('/токсик + @id4', uid=1, mid=5))
        self.assertEqual(len(self.queued('delete')), 2)
        self.assertEqual(db.get_user_characteristics(self.conn, 2), {'токсик': 1})
        comments = [item['message'] for item in self.queued('send')]
        self.assertEqual(len(comments), 3)
        self.assertIn('💀 «Токсик»', comments[0])
        self.assertIn('(+1)', comments[0])
        self.assertIn('(−1)', comments[1])

        bot.handle_new_message(self.vk, self.conn, self.message('/profile @id2', uid=99, mid=6))
        profile = self.queued('send')[-1]['message']
        self.assertIn('💀 Токсик: +1', profile)
        self.assertNotIn('🧠 Интеллект: -1', profile)

    def test_regular_user_can_assign_one_characteristic_per_week(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/гений + @id2', uid=1, mid=1))
        bot.handle_new_message(self.vk, self.conn, self.message('/токсик - @id3', uid=1, mid=2))
        self.assertEqual(len(self.queued('delete')), 1)
        self.assertEqual(db.get_user_characteristics(self.conn, 2), {'гений': 1})

    def test_characteristic_cannot_be_assigned_to_self_even_by_admin(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/токсик + @id99', uid=99, mid=1))
        self.assertEqual(db.get_user_characteristics(self.conn, 99), {})
        self.assertIn('самому себе', self.queued('send')[0]['message'])

    def test_common_misspelling_of_gentleman_command_uses_same_trait(self):
        bot.handle_new_message(
            self.vk, self.conn,
            self.message('/джентельмен + @id2', uid=1, mid=1),
        )
        self.assertEqual(db.get_user_characteristics(self.conn, 2), {'джентльмен': 1})
        comment = self.queued('send')[0]['message']
        self.assertIn('🎩 «Джентльмен»', comment)
        self.assertIn('(+1)', comment)

    def test_flirt_and_heartbreaker_characteristic_commands(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/флиртёр + @id2', uid=99, mid=1))
        bot.handle_new_message(self.vk, self.conn, self.message('/сердцеед - @id3', uid=99, mid=2))
        bot.handle_new_message(self.vk, self.conn, self.message('/серцеед + @id4', uid=99, mid=3))
        bot.handle_new_message(self.vk, self.conn, self.message('/актёр + @id5', uid=99, mid=4))

        self.assertEqual(db.get_user_characteristics(self.conn, 2), {'флиртёр': 1})
        self.assertEqual(db.get_user_characteristics(self.conn, 3), {'сердцеед': -1})
        self.assertEqual(db.get_user_characteristics(self.conn, 4), {'сердцеед': 1})
        self.assertEqual(db.get_user_characteristics(self.conn, 5), {'актер': 1})
        comments = [item['message'] for item in self.queued('send')]
        self.assertIn('😏 «Флиртёр»', comments[0])
        self.assertIn('💘 «Сердцеед»', comments[1])
        self.assertIn('💘 «Сердцеед»', comments[2])
        self.assertIn('🎭 «Актёр»', comments[3])

    def test_new_characteristic_commands_from_updated_list(self):
        commands = (
            ('приколист', 'приколист'), ('шоумен', 'шоумен'),
            ('миротворец', 'миротворец'), ('хитрец', 'хитрец'),
            ('альфа', 'альфа'), ('бизнесмен', 'бизнесмен'),
            ('лизун', 'лизун'), ('дрочун', 'дрочун'), ('скуф', 'скуф'),
        )
        for index, (command, trait) in enumerate(commands, start=2):
            bot.handle_new_message(
                self.vk, self.conn,
                self.message(f'/{command} + @id{index}', uid=99, mid=index),
            )
            self.assertEqual(db.get_user_characteristics(self.conn, index), {trait: 1})

    def test_new_characteristic_commands_and_sex_machine_alias(self):
        traits = (
            ("дуралей", "дуралей", "🤪", "Дуралей"),
            ("босс", "босс", "🕶️", "Босс"),
            ("диктатор", "диктатор", "🪖", "Диктатор"),
            ("гомункул", "гомункул", "🧪", "Гомункул"),
            ("машина", "машина", "🤖", "Секс-машина"),
            ("геймер", "геймер", "🎮", "Геймер"),
        )
        for index, (command, trait, emoji, title) in enumerate(traits, start=2):
            bot.handle_new_message(
                self.vk, self.conn,
                self.message(f"/{command} + @id{index}", uid=99, mid=index),
            )
            self.assertEqual(db.get_user_characteristics(self.conn, index), {trait: 1})
            self.assertIn(f"{emoji} «{title}»", self.queued("send")[-1]["message"])

        bot.handle_new_message(self.vk, self.conn, self.message("/profile @id6", uid=99, mid=10))
        profile = self.queued("send")[-1]["message"]
        self.assertIn("🤖 Секс-машина: +1", profile)

    def test_new_traits_have_commands_and_flag_alias(self):
        traits = (
            ("нормис", "нормис", "😐", "Нормис"),
            ("подпивас", "подпивас", "🍺", "Подпивас"),
            ("ловилас", "ловилас", "😏", "Ловилас"),
            ("котик", "котик", "🐈", "Котик"),
            ("игнорщик", "игнорщик", "👻", "Игнорщик"),
            ("бабник", "бабник", "💔", "Бабник"),
            ("качок", "качок", "💪", "Качок"),
            ("суетолог", "суетолог", "🏃", "Суетолог"),
            ("гадалка", "гадалка", "🔮", "Гадалка"),
            ("флаг", "редфлаг", "🚩", "Ред флаг"),
            ("рэпер", "рэпер", "🎤", "Рэпер"),
            ("рокер", "рокер", "🤘", "Рокер"),
            ("чибик", "чибик", "🐶", "Чибик"),
            ("мажор", "мажор", "💸", "Мажор"),
            ("анимэшник", "анимэшник", "🎌", "Анимэшник"),
            ("тролль", "тролль", "🧌", "Тролль"),
            ("леди", "леди", "👒", "Леди"),
            ("красотка", "красотка", "💄", "Красотка"),
            ("хабалка", "хабалка", "🗣️", "Хабалка"),
            ("вертихвостка", "вертихвостка", "🦋", "Вертихвостка"),
            ("фитоняшка", "фитоняшка", "🏋️‍♀️", "Фитоняшка"),
            ("содержанка", "содержанка", "💎", "Содержанка"),
        )
        for index, (command, trait, emoji, title) in enumerate(traits, start=2):
            bot.handle_new_message(
                self.vk, self.conn,
                self.message(f"/{command} + @id{index}", uid=99, mid=index),
            )
            self.assertEqual(db.get_user_characteristics(self.conn, index), {trait: 1})
            self.assertIn(f"{emoji} «{title}»", self.queued("send")[-1]["message"])

    def test_donut_longpoll_events_activate_cancel_and_expire_status(self):
        def event(event_type, event_id, **obj):
            raw = {
                'type': event_type,
                'event_id': event_id,
                'group_id': config.GROUP_ID,
                'object': obj,
            }
            return SimpleNamespace(type=event_type, raw=raw)

        created = event('donut_subscription_create', 'lp-1', user_id=77,
                        amount=config.PREMIUM_DONUT_MIN_AMOUNT_RUB)
        self.assertTrue(bot.handle_donut_event(self.conn, created))
        self.assertTrue(db.is_premium_user(self.conn, 77))
        self.assertTrue(bot.handle_donut_event(self.conn, created))
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM processed_donut_events').fetchone()[0], 1)

        cancelled = event('donut_subscription_cancelled', 'lp-2', user_id=77)
        bot.handle_donut_event(self.conn, cancelled)
        self.assertTrue(db.is_premium_user(self.conn, 77))

        expired = event('donut_subscription_expired', 'lp-3', user_id=77)
        bot.handle_donut_event(self.conn, expired)
        self.assertFalse(db.is_premium_user(self.conn, 77))

    def test_donut_longpoll_event_from_wrong_group_is_ignored(self):
        event = SimpleNamespace(type='donut_subscription_create', raw={
            'type': 'donut_subscription_create', 'event_id': 'wrong-group',
            'group_id': config.GROUP_ID + 1,
            'object': {'user_id': 88, 'amount': 50},
        })
        self.assertTrue(bot.handle_donut_event(self.conn, event))
        self.assertFalse(db.is_premium_user(self.conn, 88))

    def test_message_rank_thresholds_are_inclusive_and_non_overlapping(self):
        cases = (
            (0, 'Новичок'),
            (9_999, 'Новичок'),
            (10_000, 'Участник'),
            (20_000, 'Читатель'),
            (30_000, 'Болтун'),
            (40_000, 'Активный'),
            (50_000, 'Флирт-мастер'),
            (60_000, 'Душа чата'),
            (70_000, 'Опытный'),
            (80_000, 'Ветеран любви'),
            (99_999, 'Ветеран любви'),
            (100_000, 'Легенда чата'),
            (250_000, 'Легенда чата'),
        )
        for total, expected in cases:
            with self.subTest(total=total):
                self.assertEqual(bot.chat_rank_for_messages(total), expected)

    def test_profile_rank_display_includes_tier_number_and_title(self):
        cases = (
            (0, '🥉 Ранг:  1 · Новичок'),
            (10_000, '🥉 Ранг:  2 · Участник'),
            (20_000, '🥉 Ранг:  3 · Читатель'),
            (30_000, '🥈 Ранг:  4 · Болтун'),
            (40_000, '🥈 Ранг:  5 · Активный'),
            (50_000, '🥈 Ранг:  6 · Флирт-мастер'),
            (60_000, '🥇 Ранг:  7 · Душа чата'),
            (70_000, '🥇 Ранг:  8 · Опытный'),
            (80_000, '🥇 Ранг:  9 · Ветеран любви'),
            (100_000, '👑 Ранг:  10 · Легенда чата'),
        )
        for total, expected in cases:
            with self.subTest(total=total):
                self.assertEqual(bot.format_chat_rank(total), expected)

    def test_rank_up_is_announced_once_when_message_crosses_threshold(self):
        self.conn.execute(
            "INSERT INTO daily_user_stats(stat_date, user_id, messages) VALUES ('2025-01-01', 1, 9999)"
        )
        self.conn.commit()
        bot.handle_new_message(self.vk, self.conn, self.message('новое сообщение'))

        sends = self.queued('send')
        self.assertEqual(len(sends), 1)
        self.assertEqual(sends[0]['peer_id'], config.CHAT_PEER_ID)
        self.assertIn('🎖️ [id1|Test User] достиг ранга «Участник»!', sends[0]['message'])
        self.assertIn('мут нарушителя на 2 часа', sends[0]['message'])
        self.assertIn('1 раз за всё время на этом ранге', sends[0]['message'])

        bot.handle_new_message(self.vk, self.conn, self.message('ещё одно сообщение', mid=2))
        self.assertEqual(len(self.queued('send')), 1)

    def test_user_with_existing_rank_gets_no_retroactive_announcement(self):
        self.conn.execute(
            "INSERT INTO daily_user_stats(stat_date, user_id, messages) VALUES ('2025-01-01', 1, 20000)"
        )
        self.conn.commit()
        bot.handle_new_message(self.vk, self.conn, self.message('я давно в чате'))
        self.assertEqual(self.queued('send'), [])

    def test_legend_rank_announcement_includes_ten_hour_mute_right(self):
        self.conn.execute(
            "INSERT INTO daily_user_stats(stat_date, user_id, messages) VALUES ('2025-01-01', 1, 99999)"
        )
        self.conn.commit()
        bot.handle_new_message(self.vk, self.conn, self.message('ещё одно сообщение'))
        notice = self.queued('send')[0]['message']
        self.assertIn('«Легенда чата»', notice)
        self.assertIn('мут нарушителя на 10 часов', notice)

    def test_nonhero_without_rank_right_has_mute_command_deleted_silently(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/мут @id2'))
        self.assertEqual(self.queued('send'), [])
        self.assertEqual(len(self.queued('delete')), 1)
        self.assertEqual(self.queued('mute'), [])

    def test_rank_mute_is_one_time_per_rank_and_uses_hourly_segments(self):
        self.conn.execute(
            "INSERT INTO daily_user_stats(stat_date, user_id, messages) VALUES ('2025-01-01', 1, 10000)"
        )
        self.conn.commit()
        bot.handle_new_message(self.vk, self.conn, self.message('/мут @id2'))
        mutes = self.queued('mute')
        self.assertEqual(len(mutes), 2)
        self.assertEqual([item['until'] - item['requested_at'] for item in mutes], [3600, 3600])
        self.assertEqual([item['rank_notice'] for item in mutes], [True, False])
        self.assertEqual(db.get_command_cooldown(self.conn, 1, 'rank_mute:Участник'), 0)

        bot.deliver_outbox(self.vk, self.conn, self.now)
        self.assertEqual(db.get_command_cooldown(self.conn, 1, 'rank_mute:Участник'), self.now)
        bot.handle_new_message(self.vk, self.conn, self.message('/мут @id3', mid=2))
        self.assertEqual(len(self.queued('mute')), 2)
        self.assertTrue(any(
            'Вы уже использовали мут на этом ранге. Дождитесь повышения.' in item['message']
            for item in self.queued('send')
        ))

    def test_unconfirmed_old_rank_mute_burns_when_user_advances(self):
        self.conn.execute(
            "INSERT INTO daily_user_stats(stat_date, user_id, messages) VALUES ('2025-01-01', 1, 19999)"
        )
        self.conn.commit()
        bot.apply_mute(
            self.vk, config.CHAT_PEER_ID, 2, now=self.now,
            rank_user_id=1, rank_title='Участник',
            rank_cooldown_key='rank_mute:Участник', hourly_segments=2,
        )

        bot.handle_new_message(self.vk, self.conn, self.message('порог нового ранга'))

        statuses = [row['status'] for row in self.conn.execute(
            "SELECT status FROM outbox WHERE kind = 'mute' ORDER BY id"
        )]
        self.assertEqual(statuses, ['cancelled', 'cancelled'])
        self.assertEqual(db.get_command_cooldown(self.conn, 1, 'rank_mute:Участник'), 0)
        self.assertIn('мут нарушителя на 3 часа', self.queued('send')[0]['message'])

    def test_rank_cannot_mute_higher_rank_or_current_hero(self):
        self.conn.execute(
            "INSERT INTO daily_user_stats(stat_date, user_id, messages) VALUES "
            "('2025-01-01', 1, 10000), ('2025-01-01', 2, 20000)"
        )
        self.conn.commit()
        bot.handle_new_message(self.vk, self.conn, self.message('/мут @id2'))
        self.assertEqual(self.queued('mute'), [])

        today = datetime.fromtimestamp(self.now, config.CHAT_TZ).date()
        db.save_hero_title(self.conn, 'day', today.isoformat(), 3, 100)
        bot.handle_new_message(self.vk, self.conn, self.message('/мут @id3', mid=2))
        self.assertEqual(self.queued('mute'), [])
        self.assertTrue(any('участника с более высоким рангом' in item['message']
                            for item in self.queued('send')))
        self.assertTrue(any('Нельзя мутить действующего Героя' in item['message']
                            for item in self.queued('send')))

    def test_admin_can_add_and_remove_social_chat_blacklist_entry(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/чс @kenaya', uid=99))
        self.assertTrue(db.is_chat_blacklisted(self.conn, 10))
        self.vk.messages.removeChatUser.assert_called_once_with(chat_id=2, user_id=10)
        self.assertIn('добавлен в ЧС', self.queued('send')[0]['message'])
        self.assertEqual(self.queued('send')[0]['delay'], 300)

        bot.handle_new_message(self.vk, self.conn, self.message('/чс снять @kenaya', uid=99, mid=2))
        self.assertFalse(db.is_chat_blacklisted(self.conn, 10))
        self.assertIn('удалён из чёрного списка', self.queued('send')[-1]['message'])
        self.assertEqual(self.queued('send')[-1]['delay'], 120)

    def test_admin_ban_unban_and_list_commands(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/бан @kenaya', uid=99))
        self.assertTrue(db.is_chat_blacklisted(self.conn, 10))
        self.vk.messages.removeChatUser.assert_called_once_with(chat_id=2, user_id=10)
        self.assertIn('забанен и удалён из чата', self.queued('send')[-1]['message'])

        bot.handle_new_message(self.vk, self.conn, self.message('/баны', uid=99, mid=2))
        self.assertIn('@id10', self.queued('send')[-1]['message'])

        bot.handle_new_message(self.vk, self.conn, self.message('/разбан @kenaya', uid=99, mid=3))
        self.assertFalse(db.is_chat_blacklisted(self.conn, 10))
        self.assertIn('@id10 разбанен', self.queued('send')[-1]['message'])

    def test_ban_commands_are_admin_only(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/бан @kenaya', uid=1))
        self.assertFalse(db.is_chat_blacklisted(self.conn, 10))
        self.vk.messages.removeChatUser.assert_not_called()
        self.assertIn('только администраторам', self.queued('send')[0]['message'])

    def test_non_admin_cannot_change_blacklist(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/чс @kenaya', uid=1))
        self.assertFalse(db.is_chat_blacklisted(self.conn, 10))
        self.vk.messages.removeChatUser.assert_not_called()
        self.assertIn('только администраторам', self.queued('send')[0]['message'])

    def test_four_identical_messages_mute_only_in_social_chat(self):
        for mid in range(1, 4):
            bot.handle_new_message(
                self.vk, self.conn,
                self.message('одно и то же', mid=mid, peer=config.CHAT_PEER_ID),
            )
        self.assertEqual(self.queued('mute'), [])

        bot.handle_new_message(
            self.vk, self.conn,
            self.message('одно и то же', mid=4, peer=config.CHAT_PEER_ID),
        )
        mute = self.queued('mute')[0]
        self.assertEqual(mute['peer_id'], config.CHAT_PEER_ID)
        self.assertEqual(mute['until'] - self.now, 3600)
        self.assertEqual(
            mute['reason'],
            'Спам запрещен! Сообщение удалено! Доступ ограничен на 1 час!',
        )
        self.assertEqual(len(self.queued('delete')), 1)
        self.drain()
        self.assertTrue(any(
            item['message'] == (
                'Test User, Спам запрещен! Сообщение удалено! '
                'Доступ ограничен на 1 час!'
            )
            for item in self.queued('send')
        ))

        self.vk.messages.delete.reset_mock()
        bot.handle_new_message(
            self.vk, self.conn,
            self.message('одно и то же', peer=config.MODERATION_CHAT_PEER_ID, mid=5),
        )
        self.assertEqual(len(self.queued('mute')), 1)

    def test_links_are_deleted_and_muted_only_in_strict_chat_with_reason(self):
        message = self.message(
            'Переходите сюда https://example.com/page',
            peer=config.MODERATION_CHAT_PEER_ID,
        )
        bot.handle_new_message(self.vk, self.conn, message)
        mute = self.queued('mute')[0]
        self.assertEqual(mute['peer_id'], config.MODERATION_CHAT_PEER_ID)
        self.assertEqual(mute['until'] - self.now, 3600)
        self.assertEqual(mute['reason'], config.LINK_MUTE_REASON)
        self.assertEqual(len(self.queued('delete')), 1)

        bot.handle_new_message(
            self.vk, self.conn,
            self.message('https://example.com', peer=config.CHAT_PEER_ID, mid=2),
        )
        self.assertEqual(len(self.queued('mute')), 1)

    def test_strict_chat_mute_notice_stays_visible_for_one_hour(self):
        bot.send_mute_reason(
            self.vk, 1, config.PROHIBITED_WORDS_MUTE_REASON,
            config.MODERATION_CHAT_PEER_ID,
        )
        notice = self.queued('send')[0]
        self.assertEqual(notice['peer_id'], config.MODERATION_CHAT_PEER_ID)
        self.assertTrue(notice['temporary'])
        self.assertEqual(notice['delay'], 3600)

    def test_link_attachment_is_moderated_in_strict_chat(self):
        bot.handle_new_message(self.vk, self.conn, self.message(
            '', peer=config.MODERATION_CHAT_PEER_ID,
            attachments=[{'type': 'link', 'link': {'url': 'https://example.com'}}],
        ))
        self.assertEqual(self.queued('mute')[0]['reason'], config.LINK_MUTE_REASON)

    def test_requested_prohibited_phrases_mute_in_strict_chat(self):
        self.assertEqual(
            config.PROHIBITED_WORDS_MUTE_REASON,
            "Пожалуйста, избегайте обсуждения финансовых вопросов в этом чате.",
        )
        for mid, text in enumerate(
            ('Без предоплат', 'расход', 'на коммерческой основе', 'деньги'), 1
        ):
            bot.handle_new_message(self.vk, self.conn, self.message(
                text, uid=mid, peer=config.MODERATION_CHAT_PEER_ID, mid=mid,
            ))
        mutes = self.queued('mute')
        self.assertEqual(len(mutes), 4)
        self.assertTrue(all(item['until'] - self.now == 3600 for item in mutes))
        self.assertTrue(all(
            item['reason'] == config.PROHIBITED_WORDS_MUTE_REASON for item in mutes
        ))

    def test_different_message_breaks_identical_message_streak(self):
        for mid in (1, 2):
            bot.handle_new_message(self.vk, self.conn, self.message('повтор', mid=mid))
        bot.handle_new_message(self.vk, self.conn, self.message('другое', mid=3))
        for mid in (4, 5):
            bot.handle_new_message(self.vk, self.conn, self.message('повтор', mid=mid))
        self.assertEqual(self.queued('mute'), [])

    def test_at_all_message_is_deleted_without_mute(self):
        bot.handle_new_message(self.vk, self.conn, self.message('всем привет @all'))
        self.assertEqual(len(self.queued('delete')), 1)
        self.assertEqual(self.queued('mute'), [])

    def test_four_identical_consecutive_stickers_mute_and_queue_reason(self):
        for mid in range(1, 5):
            bot.handle_new_message(self.vk, self.conn, self.message(
                '', mid=mid,
                attachments=[{'type': 'sticker', 'sticker': {'sticker_id': 77, 'product_id': 1}}],
            ))
        mute = self.queued('mute')[0]
        self.assertEqual(
            mute['reason'],
            'Спам запрещен! Сообщение удалено! Доступ ограничен на 1 час!',
        )
        self.assertEqual(mute['until'] - self.now, 3600)
        self.assertEqual(len(self.queued('delete')), 1)
        self.drain()
        self.assertTrue(any(
            item['message'] == (
                'Test User, Спам запрещен! Сообщение удалено! '
                'Доступ ограничен на 1 час!'
            )
            for item in self.queued('send')
        ))
        self.assertEqual(
            self.conn.execute('SELECT delete_at FROM bot_messages').fetchone()[0],
            self.now + 300,
        )

    def test_non_sticker_breaks_repeated_sticker_streak(self):
        sticker = [{'type': 'sticker', 'sticker': {'sticker_id': 77}}]
        for mid in (1, 2):
            bot.handle_new_message(self.vk, self.conn, self.message('', mid=mid, attachments=sticker))
        bot.handle_new_message(self.vk, self.conn, self.message('обычное сообщение', mid=3))
        for mid in (4, 5):
            bot.handle_new_message(self.vk, self.conn, self.message('', mid=mid, attachments=sticker))
        self.assertEqual(self.queued('mute'), [])

    def test_blacklist_is_kept_when_vk_does_not_confirm_removal(self):
        self.vk.messages.removeChatUser.return_value = 0
        bot.handle_new_message(self.vk, self.conn, self.message('/чс @kenaya', uid=99))
        self.assertTrue(db.is_chat_blacklisted(self.conn, 10))
        self.assertIn('VK пока не подтвердил удаление', self.queued('send')[0]['message'])

    def test_blacklisted_user_is_removed_on_message_and_reinvite(self):
        db.add_chat_blacklist(self.conn, 10, 99, self.now)
        bot.handle_new_message(self.vk, self.conn, self.message('hello', uid=10))
        self.vk.messages.removeChatUser.assert_called_once_with(chat_id=2, user_id=10)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM daily_user_stats').fetchone()[0], 0)

        event = SimpleNamespace(obj={
            'peer_id': config.CHAT_PEER_ID,
            'action': {'type': 'chat_invite_user', 'member_id': 10},
        })
        bot.handle_chat_update(self.vk, event, self.conn)
        self.assertEqual(self.vk.messages.removeChatUser.call_count, 2)
        self.assertEqual(self.queued('send'), [])

    def test_startup_scan_removes_blacklisted_members(self):
        db.add_chat_blacklist(self.conn, 10, 99, self.now)
        self.vk.messages.getConversationMembers.return_value = {
            'items': [{'member_id': 10}, {'member_id': 11}],
        }
        bot.scan_chat_blacklist(self.vk, self.conn)
        self.vk.messages.getConversationMembers.assert_called_once_with(
            peer_id=config.CHAT_PEER_ID, member_ids='10', count=1,
        )
        self.vk.messages.removeChatUser.assert_called_once_with(chat_id=2, user_id=10)

    def test_public_menu_has_profile_and_user_guide_buttons(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/menu', uid=1))
        payload = self.queued('send')[0]
        self.assertIn('/профиль @username', payload['message'])
        self.assertTrue(payload['temporary'])
        self.assertEqual(payload['delay'], 120)
        self.assertEqual(payload['keyboard']['buttons'][0][0]['action'], {
            'type': 'text', 'label': '👤 Мой профиль',
        })
        self.assertEqual(payload['keyboard']['buttons'][0][1]['action'], {
            'type': 'open_link',
            'link': 'https://vk.ru/topic-234090559_68552562?offset=0',
            'label': '📖 Руководство',
        })
        bot.deliver_outbox(self.vk, self.conn, self.now)
        keyboard = json.loads(self.vk.messages.send.call_args.kwargs['keyboard'])
        self.assertTrue(keyboard['inline'])
        self.assertEqual(keyboard, payload['keyboard'])
        bot.handle_new_message(self.vk, self.conn, self.message('👤 Мой профиль', mid=2))
        self.assertTrue(self.queued('send')[-1]['message'].startswith('👤 [id1|Test User]'))

    def test_menu_is_limited_to_one_call_per_local_day(self):
        for message_id in range(1, 3):
            bot.handle_new_message(self.vk, self.conn, self.message('/menu', mid=message_id))
        sends = self.queued('send')
        self.assertEqual(len(sends), 2)  # One menu and one limit notice.
        self.assertEqual(sum(bool(item['keyboard']) for item in sends), 1)
        self.assertTrue(all(item['temporary'] and item['delay'] == 120 for item in sends))

        bot.handle_new_message(self.vk, self.conn, self.message('/menu', mid=3))
        self.assertEqual(len(self.queued('send')), 2)  # No repeated limit notices.

        next_day_now = self.now + 24 * 60 * 60
        with patch('bot.time.time', return_value=next_day_now):
            bot.handle_new_message(self.vk, self.conn, self.message('/menu', mid=4))
        sends = self.queued('send')
        self.assertEqual(sum(bool(item['keyboard']) for item in sends), 2)

    def test_reputation_without_sign_and_duplicate_silence(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/rep @kenaya'))
        self.assertEqual(db.get_reputation(self.conn, 10), 1)
        bot.handle_new_message(self.vk, self.conn, self.message('/rep - @kenaya', mid=2))
        self.assertEqual(db.get_reputation(self.conn, 10), 1)
        self.assertEqual(len(self.queued('send')), 1)

    def test_reputation_top_lists_highest_net_scores_first(self):
        votes = ((10, 2, 1), (11, 2, 1), (12, 3, 1), (15, 3, 1),
                 (16, 3, 1), (13, 4, 1), (14, 4, 1), (17, 5, -1),
                 (18, 6, 1), (19, 7, 1), (20, 8, 1))
        self.conn.executemany(
            'INSERT INTO reputation_votes(giver_id, receiver_id, week_key, value, created_at) '
            'VALUES (?, ?, ?, ?, ?)',
            [(giver, receiver, f'2026-W{giver}', score, self.now)
             for giver, receiver, score in votes],
        )

        bot.handle_new_message(self.vk, self.conn, self.message('/топ'))

        report = self.queued('send')[-1]['message']
        self.assertLess(report.index('[id3|'), report.index('[id2|'))
        self.assertLess(report.index('[id2|'), report.index('[id4|'))
        self.assertIn('ТОП-5', report)
        self.assertIn('[id7|', report)
        self.assertNotIn('[id8|', report)
        self.assertIn('⭐ +3', report)
        self.assertNotIn('[id5|', report)

    def test_reputation_top_has_empty_state(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/топ'))
        self.assertIn('нет участников с положительной репутацией', self.queued('send')[-1]['message'])

    def test_premium_reputation_allows_five_people_per_day_and_each_once_per_day(self):
        event = {
            'event_id': 'premium-reputation', 'type': 'donut_subscription_create',
            'object': {'user_id': 1, 'amount': config.PREMIUM_DONUT_MIN_AMOUNT_RUB},
        }
        db.process_donut_event(self.conn, event, config.PREMIUM_DONUT_MIN_AMOUNT_RUB, now=self.now)
        bot.handle_new_message(self.vk, self.conn, self.message('/rep + @id2', uid=1, mid=1))
        bot.handle_new_message(self.vk, self.conn, self.message('/rep - @id2', uid=1, mid=2))
        bot.handle_new_message(self.vk, self.conn, self.message('/rep - @id3', uid=1, mid=3))
        bot.handle_new_message(self.vk, self.conn, self.message('/rep @id4', uid=1, mid=4))
        bot.handle_new_message(self.vk, self.conn, self.message('/rep @id5', uid=1, mid=5))
        bot.handle_new_message(self.vk, self.conn, self.message('/rep @id1', uid=1, mid=6))

        self.assertEqual(db.get_reputation(self.conn, 2), 1)
        self.assertEqual(db.get_reputation(self.conn, 3), -1)
        self.assertEqual(db.get_reputation(self.conn, 4), 1)
        bot.handle_new_message(self.vk, self.conn, self.message('/rep @id6', uid=1, mid=7))
        bot.handle_new_message(self.vk, self.conn, self.message('/rep @id7', uid=1, mid=8))
        self.assertEqual(db.get_reputation(self.conn, 5), 1)
        self.assertEqual(db.get_reputation(self.conn, 6), 1)
        self.assertEqual(db.get_reputation(self.conn, 7), 0)
        self.assertEqual(db.get_reputation(self.conn, 1), 0)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM reputation_votes WHERE giver_id = 1').fetchone()[0], 5)
        self.assertEqual(len(self.queued('send')), 6)

    def test_admin_reputation_is_unlimited_but_self_vote_is_forbidden(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/rep + @id2', uid=99, mid=1))
        bot.handle_new_message(self.vk, self.conn, self.message('/rep - @id2', uid=99, mid=2))
        bot.handle_new_message(self.vk, self.conn, self.message('/rep + @id99', uid=99, mid=3))
        self.assertEqual(db.get_reputation(self.conn, 2), 0)
        self.assertEqual(db.get_reputation(self.conn, 99), 0)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM reputation_votes WHERE giver_id = 99').fetchone()[0], 2)

    def test_commands_cannot_bypass_moderation(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/profile @all +79991234567'))
        self.assertEqual(len(self.queued('delete')), 1)
        self.assertEqual(len(self.queued('mute')), 1)
        self.assertEqual(db.get_command_cooldown(self.conn, 1, 'profile'), 0)

    def test_conversation_deletion_uses_cmid_and_peer_id(self):
        event = self.message(
            text='мп',
            peer=config.MODERATION_CHAT_PEER_ID,
            conversation_message_id=77,
        )
        bot.delete_message(self.vk, event)
        params = self.queued('delete')[0]['params']
        self.assertEqual(params, {
            'peer_id': config.MODERATION_CHAT_PEER_ID,
            'cmids': '77',
            'delete_for_all': 1,
        })

    def test_global_id_deletion_still_includes_peer_id(self):
        event = self.message(
            text='мп',
            peer=config.MODERATION_CHAT_PEER_ID,
            conversation_message_id=0,
            mid=123,
        )
        bot.delete_message(self.vk, event)
        params = self.queued('delete')[0]['params']
        self.assertEqual(params, {
            'peer_id': config.MODERATION_CHAT_PEER_ID,
            'message_ids': '123',
            'delete_for_all': 1,
        })

    def test_violations_commands_service_events_not_in_activity(self):
        events = [self.message('/день', mid=1), self.message('+79991234567', mid=2),
                  self.message('', mid=3, action={'type': 'chat_invite_user'}),
                  self.message('/unknown', mid=4)]
        for event in events:
            bot.handle_new_message(self.vk, self.conn, event)
        self.assertEqual(db.get_daily_stats(self.conn, datetime.fromtimestamp(self.now, config.CHAT_TZ).date())['messages'], 0)

    def test_message_stats_and_cmid_deduplication(self):
        event = self.message(mid=0, conversation_message_id=7, attachments=[{'type': 'photo'}])
        bot.handle_new_message(self.vk, self.conn, event)
        bot.handle_new_message(self.vk, self.conn, event)
        stats = db.get_daily_stats(self.conn, datetime.fromtimestamp(self.now, config.CHAT_TZ).date())
        self.assertEqual((stats['messages'], stats['photos']), (1, 1))

    def test_night_mode_blocks_attachments_for_regular_users_only(self):
        night_now = int(datetime(2026, 10, 9, 2, 0, tzinfo=config.CHAT_TZ).timestamp())
        db.grant_manual_premium_month(self.conn, 2, now=night_now)
        with patch('time.time', return_value=night_now):
            bot.handle_new_message(
                self.vk, self.conn,
                self.message('', uid=1, mid=1, attachments=[{'type': 'photo'}]),
            )
            bot.handle_new_message(
                self.vk, self.conn,
                self.message('', uid=2, mid=2, attachments=[{'type': 'sticker'}]),
            )
            bot.handle_new_message(
                self.vk, self.conn,
                self.message('', uid=99, mid=3, attachments=[{'type': 'audio_message'}]),
            )
            bot.handle_new_message(
                self.vk, self.conn,
                self.message('Обычный текст разрешён', uid=1, mid=4),
            )
        self.assertEqual(len(self.queued('delete')), 1)
        stats = db.get_daily_stats(self.conn, date(2026, 10, 9))
        self.assertEqual((stats['messages'], stats['photos'], stats['voices']), (3, 0, 1))

    def test_active_heroes_of_all_levels_can_send_media_in_night_mode(self):
        night_now = int(datetime(2026, 10, 9, 2, 0, tzinfo=config.CHAT_TZ).timestamp())
        monday = date(2026, 10, 9) - timedelta(days=date(2026, 10, 9).weekday())
        for period_type, period_key, user_id in (
            ('day', '2026-10-09', 3),
            ('week', monday.isoformat(), 4),
            ('month', '2026-10', 5),
            ('year', '2026', 6),
        ):
            db.save_hero_title(self.conn, period_type, period_key, user_id, 100)

        with patch('time.time', return_value=night_now):
            for user_id in (3, 4, 5, 6):
                bot.handle_new_message(
                    self.vk, self.conn,
                    self.message('', uid=user_id, mid=user_id,
                                 attachments=[{'type': 'photo'}]),
                )
                for index in (1, 2):
                    bot.handle_new_message(
                        self.vk, self.conn,
                        self.message('', uid=user_id, mid=user_id * 10 + index,
                                     attachments=[{'type': 'audio'}]),
                    )
            bot.handle_new_message(
                self.vk, self.conn,
                self.message('', uid=7, mid=7, attachments=[{'type': 'photo'}]),
            )

        self.assertEqual(len(self.queued('delete')), 1)
        self.assertEqual(self.queued('delete')[0]['params']['message_ids'], '7')
        stats = db.get_daily_stats(self.conn, date(2026, 10, 9))
        self.assertEqual((stats['messages'], stats['photos'], stats['music']), (12, 4, 8))

    def test_regular_user_can_send_one_audio_track_per_hour_silently(self):
        track = [{'type': 'audio', 'audio': {'artist': 'Artist', 'title': 'Track'}}]
        with patch('time.time', return_value=self.now):
            bot.handle_new_message(self.vk, self.conn,
                                   self.message('', uid=1, mid=1, attachments=track))
        with patch('time.time', return_value=self.now + 30):
            bot.handle_new_message(self.vk, self.conn,
                                   self.message('', uid=1, mid=2, attachments=track))
        with patch('time.time', return_value=self.now + 1800):
            bot.handle_new_message(self.vk, self.conn,
                                   self.message('', uid=1, mid=3, attachments=track))

        self.assertEqual(len(self.queued('delete')), 2)
        self.assertEqual([item['params']['message_ids'] for item in self.queued('delete')], ['2', '3'])
        self.assertEqual(self.queued('send'), [])
        stats = db.get_daily_stats(self.conn, datetime.fromtimestamp(self.now, config.CHAT_TZ).date())
        self.assertEqual((stats['messages'], stats['music']), (1, 1))

    def test_audio_track_limit_does_not_apply_to_voice_messages_premium_or_admins(self):
        db.grant_manual_premium_month(self.conn, 2, now=self.now)
        track = [{'type': 'audio'}]
        voice = [{'type': 'audio_message'}]
        for mid, user_id, attachments in (
            (1, 1, voice), (2, 1, voice),
            (3, 2, track), (4, 2, track),
            (5, 99, track), (6, 99, track),
        ):
            bot.handle_new_message(
                self.vk, self.conn,
                self.message('', uid=user_id, mid=mid, attachments=attachments),
            )
        self.assertEqual(self.queued('delete'), [])
        self.assertEqual(self.queued('send'), [])

    def test_night_mode_window_uses_moscow_midnight_to_eight(self):
        for hour, minute, expected in ((0, 0, True), (7, 59, True), (8, 0, False), (23, 59, False)):
            timestamp = int(datetime(2026, 10, 9, hour, minute, tzinfo=config.CHAT_TZ).timestamp())
            self.assertEqual(bot.is_night_mode_active(timestamp), expected)

    def test_daily_report_publishes_active_users_and_activity_percent(self):
        stat_date = datetime.fromtimestamp(self.now, config.CHAT_TZ).date()
        stats = {
            'date': stat_date.isoformat(), 'messages': 120, 'active_users': 18,
            'activity_percent': 150, 'activity_average_messages': 80,
            'photos': 0, 'videos': 0, 'music': 0, 'voices': 0, 'top_users': [],
        }
        self.conn.executemany(
            "INSERT INTO chat_stat_records(metric, record_value, stat_date) VALUES (?, ?, ?)",
            [
                ('active_users', 72, '2026-10-16'),
                ('daily_messages', 1900, '2026-10-07'),
            ],
        )
        self.conn.commit()
        with patch.object(db, 'get_daily_stats', return_value=stats):
            self.assertTrue(bot.publish_daily_stats(
                self.vk, self.conn, stat_date, include_records=True,
                include_night_mode_notice=True,
            ))

        report = self.queued('send')[0]['message']
        self.assertIn('👥 Активных участников: 18', report)
        self.assertIn('⚡ Активность чата: 150% от среднего за 7 дней', report)
        self.assertIn('👥 Рекорд активных участников: 72 (16.10.2026)', report)
        self.assertIn('⚡ Рекорд активности чата: 1900 сообщений за день (07.10.2026)', report)
        self.assertIn('🌙 Ночной режим чата включён!', report)
        self.assertIn(
            'Don-премиум и действующие Герои дня, недели, месяца и года '
            'могут отправлять сообщения любого типа.',
            report,
        )

    def test_intraday_daily_report_does_not_include_all_time_records(self):
        stat_date = datetime.fromtimestamp(self.now, config.CHAT_TZ).date()
        stats = {
            'date': stat_date.isoformat(), 'messages': 3, 'active_users': 1,
            'activity_percent': None, 'activity_average_messages': 0,
            'photos': 0, 'videos': 0, 'music': 0, 'voices': 0, 'top_users': [],
        }
        with patch.object(db, 'get_daily_stats', return_value=stats):
            self.assertTrue(bot.publish_daily_stats(self.vk, self.conn, stat_date))
        report = self.queued('send')[0]['message']
        self.assertNotIn('Рекорд активных участников:', report)
        self.assertNotIn('Рекорд активности чата:', report)

    def test_failed_inbox_transaction_rolls_back_all_effects_and_retries(self):
        original = bot.process_message
        def fail(vk, conn, message):
            original(vk, conn, message)
            raise RuntimeError('failure after all local effects')
        with patch.object(bot, 'process_message', side_effect=fail):
            bot.handle_new_message(self.vk, self.conn, self.message('/rep @kenaya'))
        self.assertEqual(db.get_reputation(self.conn, 10), 0)
        self.assertEqual(len(self.queued()), 0)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM processed_messages').fetchone()[0], 0)
        self.conn.execute('UPDATE inbox SET next_attempt = 0')
        self.conn.commit()
        bot.process_inbox(self.vk, self.conn)
        self.assertEqual(db.get_reputation(self.conn, 10), 1)
        self.assertEqual(self.conn.execute('SELECT done_at FROM inbox').fetchone()[0], self.now)

    def test_send_retry_uses_stable_random_id_and_no_repeated_vote(self):
        bot.handle_new_message(self.vk, self.conn, self.message('/rep @kenaya'))
        self.vk.messages.send.side_effect = [OSError('timeout'), 100]
        bot.deliver_outbox(self.vk, self.conn, self.now)
        bot.deliver_outbox(self.vk, self.conn, self.now + 5)
        calls = self.vk.messages.send.call_args_list
        self.assertEqual(calls[0].kwargs['random_id'], calls[1].kwargs['random_id'])
        self.assertNotEqual(calls[0].kwargs['random_id'], 0)
        self.assertEqual(db.get_reputation(self.conn, 10), 1)

    def test_mute_is_confirmed_only_after_vk_success_and_never_extended(self):
        peer = config.MODERATION_CHAT_PEER_ID
        bot.handle_new_message(self.vk, self.conn, self.message(peer=peer))
        bot.handle_new_message(self.vk, self.conn, self.message(mid=2, peer=peer))
        self.assertEqual(self.conn.execute('SELECT mute_until FROM users').fetchone()[0], 0)
        self.vk.messages.changeConversationMemberRestrictions.side_effect = [OSError('timeout'), 1]
        bot.deliver_outbox(self.vk, self.conn, self.now)
        self.assertEqual(self.conn.execute('SELECT mute_until FROM users').fetchone()[0], 0)
        bot.handle_new_message(self.vk, self.conn, self.message(mid=3, peer=peer))
        self.assertEqual(len(self.queued('mute')), 1)
        bot.deliver_outbox(self.vk, self.conn, self.now + 5)
        self.assertEqual(self.conn.execute('SELECT mute_until FROM users').fetchone()[0], self.now + 3600)
        self.assertEqual(self.vk.messages.changeConversationMemberRestrictions.call_args.kwargs['for'], 3595)
        self.assertEqual(self.conn.execute('SELECT SUM(mutes) FROM chat_mute_stats').fetchone()[0], 1)

    def test_failed_delete_delays_reason_but_not_mute(self):
        bot.handle_new_message(self.vk, self.conn, self.message('мп', peer=config.MODERATION_CHAT_PEER_ID))
        self.vk.messages.delete.side_effect = OSError('timeout')
        self.drain()
        self.assertEqual(self.vk.messages.changeConversationMemberRestrictions.call_count, 1)
        self.assertEqual(self.vk.messages.send.call_count, 0)
        self.vk.messages.delete.side_effect = None
        self.drain(self.now + 5)
        self.assertEqual(self.vk.messages.send.call_count, 1)
        self.assertIn('Test User,', self.vk.messages.send.call_args.kwargs['message'])
        self.assertEqual(self.conn.execute('SELECT delete_at FROM bot_messages').fetchone()[0], self.now + 3605)

    def test_restriction_expiry_does_not_lift_an_admin_mute(self):
        db.confirm_mute(self.conn, config.MODERATION_CHAT_PEER_ID, 1, self.now - 1)
        bot.handle_new_message(self.vk, self.conn, self.message(peer=config.MODERATION_CHAT_PEER_ID))
        self.vk.messages.changeConversationMemberRestrictions.assert_not_called()

    def test_chat_mute_statistics_are_separate_and_legacy_preserved(self):
        today = datetime.fromtimestamp(self.now, config.CHAT_TZ).date()
        db.record_mute(self.conn, 1, self.now)  # Preserve old, ambiguous data.
        db.record_mute(self.conn, 1, self.now, peer_id=config.MODERATION_CHAT_PEER_ID)
        db.record_mute(self.conn, 1, self.now, peer_id=config.CHAT_PEER_ID)
        self.assertEqual(db.get_weekly_stats(self.conn, today, today + timedelta(days=1))['mutes'], 1)
        self.assertEqual(self.conn.execute('SELECT mutes FROM daily_stats').fetchone()[0], 1)

    def test_stat_failure_stays_pending_then_access_is_cached(self):
        self.vk.users.get.side_effect = OSError('timeout')
        bot.handle_new_message(self.vk, self.conn, self.message('/день', uid=10))
        self.assertEqual(self.conn.execute('SELECT done_at FROM inbox').fetchone()[0], 0)
        self.vk.users.get.side_effect = self.profiles
        self.conn.execute('UPDATE inbox SET next_attempt = 0')
        self.conn.commit()
        bot.process_inbox(self.vk, self.conn)
        self.assertEqual(len(self.queued('send')), 1)
        bot.handle_new_message(self.vk, self.conn, self.message('/день', uid=20, mid=2))
        self.assertEqual(len(self.queued('send')), 2)
        self.assertEqual(self.vk.users.get.call_count, 2)

    def test_stat_numeric_ids_no_lookup_and_unapproved_user_silent(self):
        with patch.object(config, 'STAT_ALLOWED_IDS', {10, 20, 1122341522}):
            bot.handle_new_message(self.vk, self.conn, self.message('/день', uid=10))
            bot.handle_new_message(self.vk, self.conn, self.message('/день', uid=30, mid=2))
        self.assertEqual(len(self.queued('send')), 1)
        self.vk.users.get.assert_not_called()

    def test_king_one_pending_and_one_confirmed_mute_per_day(self):
        today = datetime.fromtimestamp(self.now, config.CHAT_TZ).date()
        db.save_king(self.conn, today - timedelta(days=1), 1, 20)
        bot.handle_new_message(self.vk, self.conn, self.message('/мут @id2'))
        bot.handle_new_message(self.vk, self.conn, self.message('/мут @id3', mid=2))
        self.assertEqual(len(self.queued('mute')), 1)
        self.assertEqual(db.get_command_cooldown(self.conn, 1, 'king_mute'), 0)
        self.drain()
        self.assertEqual(db.get_command_cooldown(self.conn, 1, 'king_mute'), self.now)
        king_notice = next(item for item in self.queued('send')
                           if item['message'].startswith('🏅 Герой дня выдал мут'))
        self.assertTrue(king_notice['temporary'])
        self.assertEqual(king_notice['delay'], 300)
        self.assertEqual(king_notice['peer_id'], config.CHAT_PEER_ID)
        bot.handle_new_message(self.vk, self.conn, self.message('/мут @id4', mid=3))
        self.assertEqual(len(self.queued('mute')), 1)

    def test_week_hero_applies_four_hourly_mutes_and_announces_once(self):
        today = datetime.fromtimestamp(self.now, config.CHAT_TZ).date()
        monday = today - timedelta(days=today.weekday())
        db.save_hero_title(self.conn, 'week', monday.isoformat(), 1, 40)
        bot.handle_new_message(self.vk, self.conn, self.message('/мут @id2'))
        mutes = self.queued('mute')
        self.assertEqual(len(mutes), 4)
        self.assertEqual([item['until'] - item['requested_at'] for item in mutes], [3600] * 4)
        self.assertEqual([item['hero_notice'] for item in mutes], [True, False, False, False])

        bot.deliver_outbox(self.vk, self.conn, self.now)
        self.assertEqual(self.vk.messages.changeConversationMemberRestrictions.call_count, 1)
        bot.deliver_outbox(self.vk, self.conn, self.now + 5)
        self.assertEqual(self.vk.messages.send.call_count, 1)
        for hour in (1, 2, 3):
            bot.deliver_outbox(self.vk, self.conn, self.now + hour * 3600)
        self.assertEqual(self.vk.messages.changeConversationMemberRestrictions.call_count, 4)
        self.assertEqual(self.vk.messages.send.call_count, 1)
        self.assertEqual(db.mute_deadline(self.conn, config.CHAT_PEER_ID, 2), self.now + 4 * 3600)

    def test_senior_hero_status_overrides_junior_mute_right(self):
        today = datetime.fromtimestamp(self.now, config.CHAT_TZ).date()
        monday = today - timedelta(days=today.weekday())
        for period_type, period_key in (
            ('day', today.isoformat()), ('week', monday.isoformat()),
            ('month', today.strftime('%Y-%m')),
        ):
            db.save_hero_title(self.conn, period_type, period_key, 1, 20)
        bot.handle_new_message(self.vk, self.conn, self.message('/мут @id2'))
        mutes = self.queued('mute')
        self.assertEqual(len(mutes), 1)
        payload = mutes[0]
        self.assertEqual(payload['hero_period_type'], 'month')
        self.assertEqual(payload['until'] - self.now, 8 * 3600)

    def test_hero_mute_rights_stack_and_use_longest_available_first(self):
        today = datetime.fromtimestamp(self.now, config.CHAT_TZ).date()
        monday = today - timedelta(days=today.weekday())
        titles = (
            ('year', today.strftime('%Y'), 24),
            ('month', today.strftime('%Y-%m'), 8),
            ('week', monday.isoformat(), 4),
            ('day', today.isoformat(), 1),
        )
        for period_type, period_key, _ in titles:
            db.save_hero_title(self.conn, period_type, period_key, 1, 20)

        for index, (period_type, period_key, hours) in enumerate(titles):
            bot.handle_new_message(
                self.vk, self.conn, self.message('/мут @id2', mid=100 + index)
            )
            pending = [json.loads(row['payload']) for row in self.conn.execute("SELECT payload FROM outbox WHERE kind = 'mute' AND status = 'pending' ORDER BY id")]
            self.assertEqual(pending[0]['hero_period_type'], period_type)
            if period_type == 'week':
                self.assertEqual(pending[0]['until'] - self.now, 3600)
                self.assertEqual(len(pending), 4)
                self.assertEqual(pending[-1]['until'] - self.now, hours * 3600)
            else:
                self.assertEqual(pending[0]['until'] - self.now, hours * 3600)
            db.set_command_cooldown(
                self.conn, 1, f'hero_mute:{period_type}:{period_key}', 0, self.now
            )
            with db.atomic(self.conn):
                self.conn.execute(
                    "UPDATE outbox SET status = 'done' WHERE kind = 'mute' AND status = 'pending'"
                )
            # Each right is independent; the next command uses the next title.

        bot.handle_new_message(self.vk, self.conn, self.message('/мут @id2', mid=200))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM outbox WHERE kind = 'mute' AND status = 'pending'").fetchone()[0], 0)

    def test_premium_hero_can_mute_another_premium_user(self):
        today = datetime.fromtimestamp(self.now, config.CHAT_TZ).date()
        db.save_king(self.conn, today - timedelta(days=1), 1, 20)
        for user_id, event_id in ((1, 'don-hero'), (2, 'don-target')):
            event = {
                'event_id': event_id,
                'type': 'donut_subscription_create',
                'object': {'user_id': user_id, 'amount': config.PREMIUM_DONUT_MIN_AMOUNT_RUB},
            }
            self.assertEqual(
                db.process_donut_event(self.conn, event, config.PREMIUM_DONUT_MIN_AMOUNT_RUB,
                                       now=self.now),
                'activated',
            )

        bot.handle_new_message(self.vk, self.conn, self.message('/мут @id2'))

        self.assertEqual(len(self.queued('mute')), 1)
        self.assertEqual(len(self.queued('send')), 0)
        self.drain()
        self.assertEqual(self.vk.messages.changeConversationMemberRestrictions.call_count, 1)
        notice = self.queued('send')[0]
        self.assertIn('Герой дня выдал мут пользователю [id2|Test User]', notice['message'])

    def test_hero_can_mute_an_administrator(self):
        today = datetime.fromtimestamp(self.now, config.CHAT_TZ).date()
        db.save_king(self.conn, today - timedelta(days=1), 1, 20)
        bot.handle_new_message(self.vk, self.conn, self.message('/мут @id99'))
        self.assertEqual(len(self.queued('mute')), 1)

    def test_nonpremium_hero_can_mute_premium_user(self):
        today = datetime.fromtimestamp(self.now, config.CHAT_TZ).date()
        db.save_king(self.conn, today - timedelta(days=1), 1, 20)
        event = {
            'event_id': 'don-target-only',
            'type': 'donut_subscription_create',
            'object': {'user_id': 2, 'amount': config.PREMIUM_DONUT_MIN_AMOUNT_RUB},
        }
        db.process_donut_event(self.conn, event, config.PREMIUM_DONUT_MIN_AMOUNT_RUB, now=self.now)

        bot.handle_new_message(self.vk, self.conn, self.message('/мут @id2'))

        self.assertEqual(len(self.queued('mute')), 1)
        self.assertEqual(len(self.queued('send')), 0)

    def test_expired_mute_job_does_not_apply_or_spend_king_right(self):
        bot.apply_mute(self.vk, config.CHAT_PEER_ID, 2, king_id=1, now=self.now)
        self.drain(self.now + 3601)
        self.vk.messages.changeConversationMemberRestrictions.assert_not_called()
        self.assertEqual(db.get_command_cooldown(self.conn, 1, 'king_mute'), 0)

    def test_restart_keeps_pending_delivery_and_deduplication(self):
        event = self.message('/rep @kenaya')
        bot.handle_new_message(self.vk, self.conn, event)
        self.conn.close()
        self.conn = db.connect(self.path)
        bot.ACTIVE_CONN = self.conn
        bot.handle_new_message(self.vk, self.conn, event)
        self.drain()
        self.assertEqual(self.vk.messages.send.call_count, 1)
        self.assertEqual(db.get_reputation(self.conn, 10), 1)

    def test_pruning_preserves_pending_jobs_and_user_history(self):
        ancient = self.now - config.HISTORY_RETENTION_SECONDS - 100
        db.add_reputation_vote(self.conn, 1, 2, 1, '2025-01-01', ancient)
        db.enqueue(self.conn, 'send', {'message': 'pending'})
        self.conn.execute('UPDATE outbox SET created_at = ?', (ancient,))
        self.conn.commit()
        db.claim_processed_message(self.conn, config.CHAT_PEER_ID, 9, ancient)
        db.prune_operational_history(self.conn, self.now)
        self.assertEqual(db.get_reputation(self.conn, 2), 1)
        self.assertEqual(len(self.queued()), 1)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM processed_messages').fetchone()[0], 0)

    def test_scheduler_recovers_missed_hour_and_deduplicates(self):
        today = datetime.fromtimestamp(self.now, config.CHAT_TZ).date()
        before = datetime.combine(today, datetime.min.time(), config.CHAT_TZ).replace(hour=11)
        after = before.replace(hour=14)
        bot.scheduler_tick(self.vk, self.conn, before)
        count = len(self.queued('send'))
        bot.scheduler_tick(self.vk, self.conn, after)
        self.assertEqual(len(self.queued('send')), count + 1)
        bot.scheduler_tick(self.vk, self.conn, after)
        self.assertEqual(len(self.queued('send')), count + 1)

    def test_daily_statistics_are_published_at_ten_fourteen_and_nineteen(self):
        day = datetime(2026, 10, 9, tzinfo=config.CHAT_TZ)
        db.claim_scheduler_event(self.conn, 'checkpoint', int(day.replace(hour=9).timestamp()))
        for hour, minute in ((9, 55), (10, 5), (14, 5), (19, 5)):
            bot.scheduler_tick(self.vk, self.conn, day.replace(hour=hour, minute=minute))
        reports = [item['message'] for item in self.queued('send')
                   if item['message'].startswith('📊 СТАТИСТИКА ЧАТА')]
        self.assertEqual(len(reports), 3)
        scheduled = {row['event_key'] for row in self.conn.execute(
            "SELECT event_key FROM scheduler_state WHERE event_key LIKE 'daily:%-__'"
        )}
        self.assertTrue({
            'daily:2026-10-09-10', 'daily:2026-10-09-14', 'daily:2026-10-09-19',
        }.issubset(scheduled))
        self.assertFalse(any(key.endswith(('-06', '-12', '-18')) for key in scheduled))

    def test_donut_promo_is_posted_once_at_noon_with_subscription_button(self):
        noon = datetime(2026, 10, 9, 12, 5, tzinfo=config.CHAT_TZ)
        bot.scheduler_tick(self.vk, self.conn, noon)
        bot.scheduler_tick(self.vk, self.conn, noon + timedelta(minutes=1))
        promos = [item for item in self.queued('send')
                  if item['message'].startswith('💎 Стань Don-премиум')]
        self.assertEqual(len(promos), 1)
        self.assertIn('100 ₽/месяц', promos[0]['message'])
        self.assertIn('\n\n', promos[0]['message'])
        self.assertIn('5 разным участникам', promos[0]['message'])
        action = promos[0]['keyboard']['buttons'][0][0]['action']
        self.assertEqual(action['link'],
                         'https://vk.ru/vlgchat?analytics_screen=group&levelId=2482&source=donut_banner&w=donut_payment-234090559')
        self.assertEqual(action['label'], '💎 Оформить Don-подписку')

    def test_donut_promo_missed_by_more_than_30_minutes_is_skipped(self):
        late = datetime(2026, 10, 9, 12, 40, tzinfo=config.CHAT_TZ)
        bot.scheduler_tick(self.vk, self.conn, late)
        self.assertFalse(any(item['message'].startswith('💎 Стань Don-премиум')
                             for item in self.queued('send')))

    def test_weekly_chat_ad_once_on_tuesday_at_15(self):
        tuesday = datetime(2026, 10, 13, 15, 5, tzinfo=config.CHAT_TZ)
        bot.scheduler_tick(self.vk, self.conn, tuesday)
        bot.scheduler_tick(self.vk, self.conn, tuesday + timedelta(minutes=1))
        bot.scheduler_tick(self.vk, self.conn, tuesday + timedelta(days=1))
        ads = [item for item in self.queued('send') if item['message'].startswith('🔥 За обычным чатом')]
        self.assertEqual(len(ads), 1)
        self.assertIn('\n\n', ads[0]['message'])
        self.assertEqual(ads[0]['keyboard'], bot.chat_donation_keyboard())

    def test_scheduler_catches_midnight_king_without_weekly_report(self):
        sunday = datetime(2026, 10, 11, 23, 30, tzinfo=config.CHAT_TZ)
        db.record_message(self.conn, 42, int(sunday.timestamp()))
        # Establish checkpoint without generating first-start catchup output.
        db.claim_scheduler_event(self.conn, 'checkpoint', int(sunday.timestamp()))
        monday = sunday + timedelta(hours=14)
        bot.scheduler_tick(self.vk, self.conn, monday)
        self.assertEqual(db.get_king(self.conn, sunday.date()), (42, 1))
        self.assertEqual(db.get_hero_title(self.conn, 'week', '2026-10-12'), (42, 1))
        reports = [p['message'] for p in self.queued('send')]
        self.assertTrue(any('ГЕРОЙ ДНЯ' in text for text in reports))
        self.assertFalse(any('ИТОГИ НЕДЕЛИ' in text for text in reports))
        count = len(reports)
        bot.scheduler_tick(self.vk, self.conn, monday)
        self.assertEqual(len(self.queued('send')), count)
        hero_report = next(text for text in reports if 'ГЕРОЙ ДНЯ' in text)
        daily_report = next(text for text in reports if 'СТАТИСТИКА ЧАТА' in text)
        self.assertNotIn('Рекорд активных участников:', hero_report)
        self.assertNotIn('Рекорд активности чата:', hero_report)
        self.assertIn('Рекорд активных участников:', daily_report)
        self.assertIn('Рекорд активности чата:', daily_report)

    def test_scheduler_assigns_month_and_year_heroes_on_period_boundaries(self):
        previous_day = date(2025, 12, 31)
        for user_id, count, stat_day in (
            (42, 1, previous_day), (42, 8, date(2025, 6, 1)),
            (43, 3, date(2025, 8, 1)),
        ):
            start = int(datetime.combine(stat_day, datetime.min.time(), config.CHAT_TZ).timestamp())
            for offset in range(count):
                db.record_message(self.conn, user_id, start + 12 * 3600 + offset)
        before = datetime(2025, 12, 31, 23, 59, tzinfo=config.CHAT_TZ)
        db.claim_scheduler_event(self.conn, 'checkpoint', int(before.timestamp()))
        jan_first = datetime(2026, 1, 1, 0, 5, tzinfo=config.CHAT_TZ)
        bot.scheduler_tick(self.vk, self.conn, jan_first)
        self.assertEqual(db.get_hero_title(self.conn, 'month', '2026-01'), (42, 1))
        self.assertEqual(db.get_hero_title(self.conn, 'year', '2026'), (42, 9))

    def test_week_hero_uses_monday_through_sunday_and_resets_each_monday(self):
        def add_messages(user_id, day, count):
            start = int(datetime.combine(day, datetime.min.time(), config.CHAT_TZ).timestamp())
            for offset in range(count):
                db.record_message(self.conn, user_id, start + 12 * 3600 + offset)

        first_monday = date(2026, 10, 12)
        add_messages(90, first_monday - timedelta(days=8), 100)  # outside the week
        add_messages(42, first_monday - timedelta(days=7), 2)  # Monday
        add_messages(43, first_monday - timedelta(days=1), 5)  # Sunday
        add_messages(44, first_monday, 200)  # new Monday

        self.assertTrue(bot.publish_period_hero(self.vk, self.conn, 'week', first_monday))
        self.assertEqual(db.get_hero_title(self.conn, 'week', first_monday.isoformat()), (43, 5))

        next_monday = first_monday + timedelta(days=7)
        add_messages(45, next_monday + timedelta(days=6), 4)
        self.assertTrue(bot.publish_period_hero(self.vk, self.conn, 'week', next_monday))
        self.assertEqual(db.get_hero_title(self.conn, 'week', next_monday.isoformat()), (44, 200))
        self.assertIsNone(db.get_active_hero_title(self.conn, 43, next_monday))
        self.assertEqual(db.get_active_hero_title(self.conn, 44, next_monday)['period_type'], 'week')

    def test_month_hero_uses_previous_full_calendar_month(self):
        def add_messages(user_id, day, count):
            start = int(datetime.combine(day, datetime.min.time(), config.CHAT_TZ).timestamp())
            for offset in range(count):
                db.record_message(self.conn, user_id, start + 12 * 3600 + offset)

        add_messages(90, date(2026, 9, 30), 100)  # outside October
        add_messages(42, date(2026, 10, 1), 2)
        add_messages(43, date(2026, 10, 31), 5)
        add_messages(44, date(2026, 11, 1), 200)  # current month, not counted

        self.assertTrue(bot.publish_period_hero(self.vk, self.conn, 'month', date(2026, 11, 1)))
        self.assertEqual(db.get_hero_title(self.conn, 'month', '2026-11'), (43, 5))

    def test_scheduler_does_not_assign_period_heroes_mid_period_on_first_install(self):
        today = datetime.fromtimestamp(self.now, config.CHAT_TZ).date()
        for offset in range(5):
            db.record_message(self.conn, 42, self.now - offset)
        bot.scheduler_tick(self.vk, self.conn, datetime.fromtimestamp(self.now, config.CHAT_TZ))
        monday = today - timedelta(days=today.weekday())
        self.assertIsNone(db.get_hero_title(self.conn, 'week', monday.isoformat()))
        self.assertIsNone(db.get_hero_title(self.conn, 'month', today.strftime('%Y-%m')))
        self.assertIsNone(db.get_hero_title(self.conn, 'year', today.strftime('%Y')))

    def test_midnight_hero_announcement_always_publishes_existing_records(self):
        stat_date = datetime.fromtimestamp(self.now, config.CHAT_TZ).date() - timedelta(days=1)
        record_date = stat_date - timedelta(days=1)
        db.save_king(self.conn, record_date, 42, 12)
        self.conn.execute(
            "INSERT INTO chat_stat_records(metric, record_value, stat_date) VALUES (?, ?, ?)",
            ('active_users', 9, record_date.isoformat()),
        )
        self.conn.execute(
            "INSERT INTO chat_stat_records(metric, record_value, stat_date) VALUES (?, ?, ?)",
            ('daily_messages', 175, record_date.isoformat()),
        )
        self.conn.commit()
        for _ in range(3):
            db.record_message(self.conn, 1, self.now - 24 * 60 * 60)

        self.assertTrue(bot.publish_king(self.vk, self.conn, stat_date))

        report = self.queued('send')[0]['message']
        self.assertNotIn('Рекорд активных участников:', report)
        self.assertNotIn('Рекорд активности чата:', report)
        self.assertIn('Рекорд Героя дня: [id42|Test User] — 12 сообщ. за день', report)
        self.assertNotIn('новый рекорд', report)

        self.assertTrue(bot.publish_daily_stats(self.vk, self.conn, stat_date, include_records=True))
        stats_report = self.queued('send')[1]['message']
        self.assertIn('Рекорд активных участников: 9', stats_report)
        self.assertIn('Рекорд активности чата: 175 сообщений за день', stats_report)

    def test_scheduler_rollback_retries_without_duplicate_king(self):
        yesterday = datetime.fromtimestamp(self.now, config.CHAT_TZ).date() - timedelta(days=1)
        db.record_message(self.conn, 42, int(datetime.combine(yesterday, datetime.min.time(), config.CHAT_TZ).timestamp()))
        with patch.object(bot, 'publish_daily_stats', side_effect=RuntimeError('failure')):
            with self.assertRaises(RuntimeError):
                bot.scheduler_tick(self.vk, self.conn, datetime.fromtimestamp(self.now, config.CHAT_TZ))
        self.assertIsNone(db.get_king(self.conn, yesterday))
        self.assertEqual(len(self.queued()), 0)
        bot.scheduler_tick(self.vk, self.conn, datetime.fromtimestamp(self.now, config.CHAT_TZ))
        self.assertEqual(db.get_king(self.conn, yesterday), (42, 1))
        self.assertEqual(sum('ГЕРОЙ ДНЯ' in p['message'] for p in self.queued('send')), 1)

    def test_cleanup_survives_vk_failure_and_restart(self):
        db.queue_bot_message(self.conn, 777, config.MODERATION_CHAT_PEER_ID, self.now)
        bot.cleanup_tick(self.conn, self.now)
        bot.cleanup_tick(self.conn, self.now)
        self.assertEqual(len(self.queued('delete')), 1)
        self.vk.messages.delete.side_effect = OSError('timeout')
        bot.deliver_outbox(self.vk, self.conn, self.now)
        self.conn.close()
        self.conn = db.connect(self.path)
        bot.ACTIVE_CONN = self.conn
        self.vk.messages.delete.side_effect = None
        bot.deliver_outbox(self.vk, self.conn, self.now + 5)
        self.assertEqual(self.conn.execute('SELECT done_at FROM outbox').fetchone()[0], self.now + 5)

    def test_migration_failure_is_atomic_and_retryable(self):
        self.conn.execute('DELETE FROM schema_migrations WHERE version >= 10')
        self.conn.commit()
        original = db._migration_10
        def fail(conn):
            original(conn)
            conn.execute('CREATE TABLE temporary_migration_probe(id INTEGER)')
            raise RuntimeError('migration failed')
        with patch.object(db, '_migration_10', side_effect=fail):
            with self.assertRaises(RuntimeError):
                db.connect(self.path)
        self.assertIsNone(self.conn.execute("SELECT name FROM sqlite_master WHERE name = 'temporary_migration_probe'").fetchone())
        retry = db.connect(self.path)
        self.assertEqual(retry.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0], db.SCHEMA_VERSION)
        retry.close()

    def test_confirmed_mute_survives_crash_before_db_commit(self):
        bot.apply_mute(self.vk, config.MODERATION_CHAT_PEER_ID, 2, reason='reason')
        with patch.object(db, 'confirm_mute', side_effect=RuntimeError('DB failure after VK')):
            bot.deliver_outbox(self.vk, self.conn, self.now)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM chat_mute_stats').fetchone()[0], 0)
        bot.deliver_outbox(self.vk, self.conn, self.now + 5)
        self.assertEqual(self.vk.messages.changeConversationMemberRestrictions.call_args.kwargs['for'], 3595)
        self.assertEqual(self.conn.execute('SELECT SUM(mutes) FROM chat_mute_stats').fetchone()[0], 1)
        self.assertEqual(len(self.queued('send')), 1)

    def test_backup_api_preserves_wal_rows(self):
        self.conn.execute('PRAGMA journal_mode=WAL')
        self.conn.execute('INSERT INTO users(user_id, peer_id, warnings) VALUES (77, 2000000001, 5)')
        self.conn.execute('DELETE FROM schema_migrations WHERE version >= 10')
        self.conn.commit()
        migrated = db.connect(self.path)
        migrated.close()
        backup = next((Path(self.tmp.name) / 'backups').glob('*.db'))
        import sqlite3
        with sqlite3.connect(backup) as reader:
            self.assertEqual(reader.execute('SELECT warnings FROM users WHERE user_id = 77').fetchone()[0], 5)

    def test_startup_constructs_supported_vk_session_and_workers(self):
        class FakeLongPoll:
            def __init__(self, session, group_id):
                self.session = session
            def listen(self):
                raise KeyboardInterrupt
        handle = MagicMock()
        with patch.object(bot, 'acquire_instance_lock', return_value=handle), \
             patch.object(db, 'connect', return_value=self.conn), \
             patch.object(bot.threading, 'Thread') as thread, \
             patch.object(bot, 'VkBotLongPoll', FakeLongPoll):
            with self.assertRaises(KeyboardInterrupt):
                bot.run_forever()
            self.assertEqual(thread.call_count, 8)
            self.assertIn("astra-daily-quote", [call.kwargs.get("name") for call in thread.call_args_list])
            self.assertIn("astra-news-editor", [call.kwargs.get("name") for call in thread.call_args_list])
            self.assertIn("astra-memory-engine", [call.kwargs.get("name") for call in thread.call_args_list])
            timeout_workers = [call for call in thread.call_args_list
                               if call.kwargs.get("name") == "astra-timeout-watchdog"]
            self.assertEqual(len(timeout_workers), 1)
            self.assertIs(timeout_workers[0].kwargs["target"], bot.astra_ai.run_timeout_watchdog)
            self.assertTrue(timeout_workers[0].kwargs["daemon"])

    def operation(self, kind, payload):
        operation_id = db.enqueue(self.conn, kind, payload)
        return self.conn.execute('SELECT * FROM outbox WHERE id = ?', (operation_id,)).fetchone()

    def test_structured_send_with_zero_global_id_cleans_up_by_cmid(self):
        bot.handle_new_message(self.vk, self.conn, self.message('мп', peer=config.MODERATION_CHAT_PEER_ID))
        self.vk.messages.send.return_value = [{'peer_id': config.MODERATION_CHAT_PEER_ID,
            'message_id': 0, 'conversation_message_id': 77}]
        self.drain()
        task = self.conn.execute('SELECT * FROM cleanup_tasks').fetchone()
        self.assertEqual((task['peer_id'], task['cmid']), (config.MODERATION_CHAT_PEER_ID, 77))
        self.assertEqual(self.vk.messages.send.call_args.kwargs['peer_ids'], str(config.MODERATION_CHAT_PEER_ID))
        self.assertEqual(self.vk.messages.send.call_count, 1)
        bot.cleanup_tick(self.conn, task['delete_at'])
        self.vk.messages.delete.return_value = [{'peer_id': config.MODERATION_CHAT_PEER_ID,
            'conversation_message_id': 77, 'message_id': 0, 'response': 1}]
        bot.deliver_outbox(self.vk, self.conn, task['delete_at'])
        self.assertTrue(any(call.kwargs.get('cmids') == '77' for call in self.vk.messages.delete.call_args_list))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM outbox WHERE status = 'pending'").fetchone()[0], 0)

    def test_zero_send_is_quarantined_without_resend(self):
        self.operation('send', {'peer_id': config.CHAT_PEER_ID, 'message': 'test', 'temporary': False, 'delay': 60})
        self.vk.messages.send.return_value = 0
        self.drain()
        row = self.conn.execute("SELECT * FROM outbox WHERE kind = 'send'").fetchone()
        self.assertEqual(row['status'], 'failed')
        self.assertIn('Неоднозначный', row['last_error'])
        self.assertEqual(self.vk.messages.send.call_count, 1)

    def test_send_nested_access_error_is_terminal(self):
        self.operation('send', {'peer_id': config.CHAT_PEER_ID, 'message': 'test', 'temporary': False, 'delay': 60})
        self.vk.messages.send.return_value = [{'peer_id': config.CHAT_PEER_ID, 'message_id': 0,
            'conversation_message_id': 0, 'error': {'code': 917, 'message': 'no access'}}]
        self.drain()
        row = self.conn.execute('SELECT * FROM outbox').fetchone()
        self.assertEqual(row['status'], 'failed')
        self.assertIn('917', row['last_error'])
        self.assertEqual(self.vk.messages.send.call_count, 1)

    def test_failed_delete_blocks_reason(self):
        bot.handle_new_message(self.vk, self.conn, self.message('мп', peer=config.MODERATION_CHAT_PEER_ID))
        self.vk.messages.delete.return_value = [{'peer_id': config.MODERATION_CHAT_PEER_ID,
            'message_id': 1, 'conversation_message_id': 7, 'response': 0,
            'error': {'code': 924, 'message': 'cannot delete'}}]
        self.drain()
        self.vk.messages.send.assert_not_called()
        self.assertEqual(self.conn.execute("SELECT status FROM outbox WHERE kind = 'delete'").fetchone()[0], 'failed')
        self.assertEqual(self.conn.execute("SELECT status FROM outbox WHERE kind = 'send'").fetchone()[0], 'failed')

    def test_partial_delete_does_not_confirm_whole_request(self):
        row = self.operation('delete', {'params': {'message_ids': '1,2', 'delete_for_all': 1}})
        self.vk.messages.delete.return_value = [{'message_id': 1, 'response': 1}]
        with self.assertRaises(bot.DeliveryError):
            bot.execute_operation(self.vk, self.conn, row, self.now)
        self.assertEqual(self.conn.execute('SELECT done_at FROM outbox').fetchone()[0], 0)

    def test_legacy_cmid_parameter_is_normalized(self):
        row = self.operation('delete', {'params': {'peer_id': config.CHAT_PEER_ID,
            'conversation_message_ids': '77', 'delete_for_all': 1}})
        self.vk.messages.delete.return_value = [{'peer_id': config.CHAT_PEER_ID,
            'conversation_message_id': 77, 'response': 1}]
        bot.execute_operation(self.vk, self.conn, row, self.now)
        self.assertEqual(self.vk.messages.delete.call_args.kwargs['cmids'], '77')
        self.assertNotIn('conversation_message_ids', self.vk.messages.delete.call_args.kwargs)

    def test_missing_dependency_fails_without_notification(self):
        self.operation('send', {'peer_id': config.CHAT_PEER_ID, 'message': 'test',
            'temporary': False, 'delay': 60, 'depends_on': 9999})
        self.drain()
        self.vk.messages.send.assert_not_called()
        self.assertEqual(self.conn.execute('SELECT status FROM outbox').fetchone()[0], 'failed')

    def test_wrong_chat_jobs_are_cancelled_not_retargeted(self):
        self.operation('send', {'peer_id': 2000000387, 'message': 'old', 'temporary': False, 'delay': 60})
        self.drain()
        self.vk.messages.send.assert_not_called()
        self.assertEqual(self.conn.execute('SELECT status FROM outbox').fetchone()[0], 'cancelled')

    def test_existing_hundreds_of_retries_are_stopped(self):
        row = self.operation('send', {'peer_id': config.CHAT_PEER_ID, 'message': 'old', 'temporary': False, 'delay': 60})
        self.conn.execute('UPDATE outbox SET attempts = 333 WHERE id = ?', (row['id'],))
        self.conn.commit()
        self.drain()
        self.vk.messages.send.assert_not_called()
        self.assertEqual(self.conn.execute('SELECT status FROM outbox').fetchone()[0], 'failed')

    def test_retry_budget_is_bounded(self):
        self.operation('send', {'peer_id': config.CHAT_PEER_ID, 'message': 'test', 'temporary': False, 'delay': 60})
        self.vk.messages.send.side_effect = OSError('timeout')
        for attempt in range(config.DELIVERY_MAX_ATTEMPTS + 3):
            bot.deliver_outbox(self.vk, self.conn, self.now + attempt * 300)
        row = self.conn.execute('SELECT * FROM outbox').fetchone()
        self.assertEqual(row['status'], 'failed')
        self.assertEqual(row['attempts'], config.DELIVERY_MAX_ATTEMPTS)
        self.assertEqual(self.vk.messages.send.call_count, config.DELIVERY_MAX_ATTEMPTS)

    def test_stale_notifications_are_not_sent(self):
        self.operation('send', {'peer_id': config.CHAT_PEER_ID, 'message': 'old', 'temporary': False, 'delay': 60})
        self.drain(self.now + config.SEND_MAX_AGE_SECONDS + 1)
        self.vk.messages.send.assert_not_called()
        self.assertEqual(self.conn.execute('SELECT status FROM outbox').fetchone()[0], 'cancelled')

    def test_failed_king_request_releases_pending_right(self):
        today = datetime.fromtimestamp(self.now, config.CHAT_TZ).date()
        db.save_king(self.conn, today - timedelta(days=1), 1, 20)
        bot.handle_new_message(self.vk, self.conn, self.message('/мут @id2'))
        self.vk.messages.changeConversationMemberRestrictions.return_value = {'error': {'code': 935, 'message': 'not member'}}
        self.drain()
        self.assertFalse(bot.pending_king_mute(self.conn, 1, today))
        self.assertEqual(db.get_command_cooldown(self.conn, 1, 'king_mute'), 0)
        self.vk.messages.changeConversationMemberRestrictions.return_value = 1
        bot.handle_new_message(self.vk, self.conn, self.message('/мут @id3', mid=2))
        self.drain()
        self.assertEqual(db.get_command_cooldown(self.conn, 1, 'king_mute'), self.now)
        self.assertEqual(self.conn.execute('SELECT SUM(mutes) FROM chat_mute_stats').fetchone()[0], 1)

    def test_forwarded_content_cannot_bypass_rules(self):
        nested = {'text': '', 'fwd_messages': [{'text': '', 'attachments': [{'type': 'video'}]}]}
        bot.handle_new_message(self.vk, self.conn, self.message(peer=config.MODERATION_CHAT_PEER_ID, fwd_messages=[nested]))
        self.assertEqual(len(self.queued('delete')), 1)
        self.assertEqual(len(self.queued('mute')), 1)

    def test_quoted_reply_does_not_punish_author(self):
        bot.handle_new_message(self.vk, self.conn, self.message(peer=config.MODERATION_CHAT_PEER_ID,
            reply_message={'text': 'мп'}))
        self.assertEqual(len(self.queued('mute')), 0)

    def test_cleanup_survives_reopen_with_conversation_ids(self):
        db.queue_cleanup(self.conn, config.CHAT_PEER_ID, 0, 9, self.now)
        self.conn.close()
        self.conn = db.connect(self.path)
        bot.ACTIVE_CONN = self.conn
        bot.cleanup_tick(self.conn, self.now)
        self.vk.messages.delete.return_value = [{'peer_id': config.CHAT_PEER_ID, 'conversation_message_id': 9, 'response': 1}]
        self.drain()
        self.assertEqual(self.conn.execute('SELECT status FROM outbox').fetchone()[0], 'done')

    def test_second_local_instance_is_rejected(self):
        with patch.object(config, 'BASE_DIR', Path(self.tmp.name)):
            handle = bot.acquire_instance_lock()
            try:
                with self.assertRaises(SystemExit):
                    bot.acquire_instance_lock()
            finally:
                handle.close()
