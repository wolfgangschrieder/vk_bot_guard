"""Source-linked community event memory, using the existing hourly analysis.
No additional model calls. Source time is the time of discussion, not proof an
event occurred. No person-level events or dossiers are stored here.
"""
from __future__ import annotations

import json

import astra_cortex

TTL = 90 * 86400
MAX_EVENTS = 500


def remember(conn, peer, topic, summary, source_ids, now):
    ids = sorted(set(source_ids))
    if not ids or len(ids) > 12 or any(type(i) is not int or i <= 0 for i in ids):
        return False
    marks = ",".join("?" for _ in ids)
    count, start, end = conn.execute(
        f"SELECT COUNT(*),MIN(created_at),MAX(created_at) FROM astra_messages "
        f"WHERE peer_id=? AND id IN ({marks})", (peer, *ids)
    ).fetchone()
    if count != len(ids):
        return False
    conn.execute("""
        INSERT INTO astra_episodes
        (peer_id,topic,summary,source_ids_json,source_from,source_to,updated_at)
        VALUES (?,?,?,?,?,?,?)
        ON CONFLICT(peer_id,source_ids_json) DO UPDATE SET
        topic=excluded.topic,summary=excluded.summary,
        source_from=excluded.source_from,source_to=excluded.source_to,
        updated_at=excluded.updated_at
    """, (peer, topic, summary, json.dumps(ids), start, end, now))
    return True


def maintain(conn, peer, now):
    conn.execute("DELETE FROM astra_episodes WHERE peer_id=? AND source_to<?", (peer, now-TTL))
    conn.execute("""
        DELETE FROM astra_episodes WHERE peer_id=? AND id NOT IN (
            SELECT id FROM astra_episodes WHERE peer_id=? ORDER BY source_to DESC,id DESC LIMIT ?
        )
    """, (peer, peer, MAX_EVENTS))


def recall(conn, peer, query, now, start_at=None, end_at=None):
    """Return only relevant dated summaries with surviving same-chat evidence."""
    start = max(now-TTL, start_at or 0)
    end = min(now+1, end_at if end_at is not None else now+1)
    rows = conn.execute("""
        SELECT * FROM astra_episodes WHERE peer_id=? AND source_from>=? AND source_to<?
        ORDER BY source_to DESC,id DESC LIMIT ?
    """, (peer, start, end, MAX_EVENTS)).fetchall()
    broad = astra_cortex.overview_request(query)
    scored = []
    for row in rows:
        score = astra_cortex.match_score(query, row["topic"]+" "+row["summary"])
        if not score and not broad:
            continue
        ids = json.loads(row["source_ids_json"])
        if not ids:
            continue
        marks = ",".join("?" for _ in ids)
        count = conn.execute(f"SELECT COUNT(*) FROM astra_messages WHERE peer_id=? AND id IN ({marks})",
                             (peer, *ids)).fetchone()[0]
        if count != len(ids):
            continue
        scored.append((score, row))
    scored.sort(key=lambda x: (x[0], x[1]["source_to"], x[1]["id"]), reverse=True)
    result = [{"topic": row["topic"], "summary": row["summary"],
               "discussion_from_unix": row["source_from"], "discussion_to_unix": row["source_to"],
               "source_count": len(json.loads(row["source_ids_json"]))}
              for _, row in scored[:6]]
    return json.dumps(result, ensure_ascii=False) if result else ""
