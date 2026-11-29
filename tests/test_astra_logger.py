import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

import unittest

import astra_logger as logger


class AstraLoggerTests(unittest.TestCase):
    def test_period_today_and_date(self):
        now = datetime(2026, 11, 29, 20, 0, tzinfo=ZoneInfo("Europe/Moscow"))
        start, end = logger.parse_period("13:45 - 16:00", now)
        assert (start.hour, start.minute, end.hour, end.minute) == (13, 45, 16, 0)
        start, end = logger.parse_period("28.11 23:00 - 01:00", now)
        assert start.day == 28 and end.day == 29
        assert logger.parse_period("24ч", now)[0].day == 28
    
    
    def test_invalid_period(self):
        now = datetime(2026, 11, 29, 20, tzinfo=ZoneInfo("Europe/Moscow"))
        try:
            logger.parse_period("garbage", now)
            assert False, 'Expected ValueError'
        except ValueError:
            pass
        try:
            logger.parse_period("30.11 13:00 - 14:00", now)
            assert False, 'Expected ValueError'
        except ValueError:
            pass
    
    
    def test_archive_deduplicates_and_exports_voice_transcript(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        logger.ensure_schema(conn)
        msg = {"id": 11, "from_id": 123, "date": 1795950000, "text": "Привет",
               "attachments": [{"type": "audio_message", "audio_message": {"transcript": "Как дела?"}}]}
        logger.archive(conn, msg, 2000000002)
        logger.archive(conn, msg, 2000000002)
        assert conn.execute("SELECT count(*) FROM astra_messages").fetchone()[0] == 1
        start = datetime.fromtimestamp(1795940000, logger.TIMEZONE)
        end = datetime.fromtimestamp(1795960000, logger.TIMEZONE)
        report, count = logger.render_history(conn, 2000000002, start, end)
        assert count == 1
        assert "Привет" in report
        assert "Как дела?" in report
    