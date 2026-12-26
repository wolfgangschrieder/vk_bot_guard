import sqlite3
import unittest
from astra_evaluation import report

class EvaluationTests(unittest.TestCase):
    def test_report(self):
        with sqlite3.connect(":memory:") as c:
            c.execute("CREATE TABLE astra_ai_runs(prompt_version,status,created_at,completed_at,response_text)")
            c.executemany("INSERT INTO astra_ai_runs VALUES(?,?,?,?,?)",[("v","done",1,3,"abc"),("v","failed",2,6,"")])
            self.assertEqual(report(c),[dict(version="v",runs=2,done=1,failed=1,mean_duration_seconds=3,mean_answer_chars=3)])
