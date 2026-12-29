"""Deterministic reply-thread evidence and delivered dialogue history."""
from __future__ import annotations

import json
import astra_memory


def _positive(value):
    try:
        number = int(value)
        return number if number > 0 else None
    except (TypeError, ValueError):
        return None


def _reference(ref):
    return (_positive(ref.get("cmid") or ref.get("conversation_message_id")),
            _positive(ref.get("id")))


def _by_reference(conn, table, peer, reference, *, author_id=None):
    # Callers use only the two fixed table names. Never interpret a cmid as a
    # global VK id or search another conversation. If both IDs exist, reject
    # contradictions instead of choosing an unrelated row.
    if table not in ("astra_public_replies", "astra_messages"):
        raise ValueError("invalid reference table")
    cmid, mid = _reference(reference)
    if not (cmid or mid):
        return None
    field, value = ("cmid", cmid) if cmid else ("vk_message_id", mid)
    where, params = f"peer_id=? AND {field}=?", [peer, value]
    if author_id is not None:
        where += " AND author_id=?"
        params.append(author_id)
    if cmid and mid:
        where += " AND (vk_message_id IS NULL OR vk_message_id=?)"
        params.append(mid)
    rows = conn.execute(f"SELECT * FROM {table} WHERE {where} LIMIT 2", params).fetchall()
    if len(rows) == 1:
        return dict(rows[0])
    # A global ID is an independent, exact fallback if older rows have no cmid.
    if not rows and cmid and mid:
        where, params = "peer_id=? AND vk_message_id=? AND cmid IS NULL", [peer, mid]
        if author_id is not None:
            where += " AND author_id=?"
            params.append(author_id)
        rows = conn.execute(f"SELECT * FROM {table} WHERE {where} LIMIT 2", params).fetchall()
        if len(rows) == 1:
            return dict(rows[0])
    return None


def public_reply(conn, peer, reference, bot_id):
    if not isinstance(reference, dict) or reference.get("from_id") != bot_id:
        return None
    return _by_reference(conn, "astra_public_replies", peer, reference)


def thread(conn, peer, reference, bot_id, limit=4):
    """Trace actual reply links; never infer social relationships from them."""
    result, seen = [], set()
    current = reference if isinstance(reference, dict) else {}
    for _ in range(max(1, min(limit, 4))):
        author = current.get("from_id")
        if author == bot_id:
            reply = public_reply(conn, peer, current, bot_id)
            if reply:
                run = conn.execute("SELECT command FROM astra_ai_runs WHERE peer_id=? AND id=?",
                                   (peer, reply["run_id"])).fetchone()
                result.append({"author_id": bot_id, "display_name": "ASTRA",
                               "text": reply["body"][:1200],
                               "astra_question": str(run["command"] or "")[:500] if run else "",
                               "created_at": reply["published_at"]})
            break
        if type(author) is not int or author <= 0:
            break
        row = _by_reference(conn, "astra_messages", peer, current, author_id=author)
        if not row or row["id"] in seen:
            break
        seen.add(row["id"])
        row = astra_memory._attach_transcripts(conn, [row])[0]
        result.append({"author_id": author, "text": row["text"][:1000],
                       "transcripts": row["transcripts"][:1000], "created_at": row["created_at"]})
        try:
            current = json.loads(row["reply_context_json"])
        except (TypeError, ValueError):
            break
        if not isinstance(current, dict):
            break
    return result


def confirmed_history(conn, peer, user, before_id, now, ttl, limit, access="admin"):
    rows = conn.execute("""
        SELECT r.id,r.command,r.request_json FROM astra_ai_runs r
        WHERE r.peer_id=? AND r.requested_by=? AND r.id<? AND r.status='done'
          AND r.completed_at>=?
          AND CASE WHEN json_valid(r.request_json) THEN json_extract(r.request_json,'$.access') END=?
          AND EXISTS (SELECT 1 FROM astra_public_replies p WHERE p.run_id=r.id AND p.peer_id=r.peer_id)
        ORDER BY r.id DESC LIMIT ?
    """, (peer, user, before_id, now-ttl, access, limit)).fetchall()
    items = []
    for row in reversed(rows):
        request = json.loads(row["request_json"])
        delivered = conn.execute("""
            SELECT body FROM astra_public_replies WHERE run_id=? AND peer_id=?
            ORDER BY outbox_id LIMIT 6
        """, (row["id"], peer)).fetchall()
        body = "\n".join(x["body"] for x in delivered)[:1800]
        items.extend([{"role": "user", "content": str(request.get("query") or row["command"])[:1500]},
                      {"role": "assistant", "content": body}])
    return items
