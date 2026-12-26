"""Read-only operational quality report. No user text or identifiers exported."""
import argparse
import json
import sqlite3
from pathlib import Path

def report(conn):
    rows = conn.execute("""
        SELECT prompt_version, COUNT(*),
        SUM(CASE WHEN status='done' THEN 1 ELSE 0 END),
        SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END),
        AVG(CASE WHEN completed_at>=created_at THEN completed_at-created_at END),
        AVG(CASE WHEN status='done' THEN length(response_text) END)
        FROM astra_ai_runs GROUP BY prompt_version ORDER BY prompt_version
    """)
    keys = ("version","runs","done","failed","mean_duration_seconds","mean_answer_chars")
    return [dict(zip(keys,row)) for row in rows]

if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--db",default="moderator.db")
    args=parser.parse_args()
    with sqlite3.connect(Path(args.db).resolve().as_uri()+"?mode=ro",uri=True) as conn:
        print(json.dumps(report(conn),ensure_ascii=False,indent=2))
