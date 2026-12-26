"""Reproducible dense-chat benchmark; creates only a transient in-memory database."""
import argparse
import sqlite3
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import astra_memory as memory

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=20_000)
    parser.add_argument("--runs", type=int, default=3)
    args = parser.parse_args()
    if not 100 <= args.rows <= 200_000 or not 1 <= args.runs <= 10:
        parser.error("rows: 100–200000; runs: 1–10")
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    memory.ensure_schema(conn)
    conn.executemany(
        "INSERT INTO astra_messages(peer_id,identity,author_id,created_at,text,archived_at) VALUES (?,?,?,?,?,?)",
        ((1,str(i),i%50+1,1700000000+i//4,"встреча обсуждение" if i%7==0 else "обычный разговор",1700000000)
         for i in range(args.rows)))
    conn.commit()
    elapsed = []
    for _ in range(args.runs):
        start = time.perf_counter()
        rows = memory.build_context(conn, 1, "встреча", limit=80)
        elapsed.append(time.perf_counter()-start)
    print(f"rows={args.rows} selected={len(rows)} hits={sum(x['evidence_match'] for x in rows)} "
          f"median_seconds={statistics.median(elapsed):.4f}")
    conn.close()

if __name__ == "__main__":
    main()
