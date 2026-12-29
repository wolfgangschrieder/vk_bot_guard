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


def recall(conn, peer, query, now, start_at=None, end_at=None, *, broad=False):
    """Return only relevant dated summaries with surviving same-chat evidence."""
    start = max(now-TTL, start_at or 0)
    end = min(now+1, end_at if end_at is not None else now+1)
    rows = conn.execute("""
        SELECT * FROM astra_episodes WHERE peer_id=? AND source_from>=? AND source_to<?
        ORDER BY source_to DESC,id DESC LIMIT ?
    """, (peer, start, end, MAX_EVENTS)).fetchall()
    broad = broad or astra_cortex.overview_request(query)
    scored = []
    for row in rows:
        score = astra_cortex.match_score(query, row["topic"]+" "+row["summary"])
        if not score and not broad:
            continue
        try:
            ids = json.loads(row["source_ids_json"])
        except (ValueError, TypeError):
            continue
        if not isinstance(ids, list) or not ids or any(type(i) is not int or i <= 0 for i in ids):
            continue
        scored.append((score, row, ids))
    scored.sort(key=lambda x: (x[0], x[1]["source_to"], x[1]["id"]), reverse=True)
    # Check source survival in batches, never one query per candidate note.
    all_ids = sorted({i for _, _, ids in scored for i in ids})
    surviving = set()
    for offset in range(0, len(all_ids), 400):
        batch = all_ids[offset:offset+400]
        marks = ",".join("?" for _ in batch)
        surviving.update(x[0] for x in conn.execute(
            f"SELECT id FROM astra_messages WHERE peer_id=? AND created_at>=? AND created_at<? AND id IN ({marks})",
            (peer, start, end, *batch)))
    result = []
    for _, row, ids in scored:
        if not set(ids).issubset(surviving):
            continue
        result.append({"topic": row["topic"], "summary": row["summary"],
                       "discussion_from_unix": row["source_from"], "discussion_to_unix": row["source_to"],
                       "source_count": len(ids), "source_message_ids": ids})
        if len(result) >= 6:
            break
    return json.dumps(result, ensure_ascii=False) if result else ""
