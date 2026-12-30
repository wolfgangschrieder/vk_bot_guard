"""ASTRA MEMORY: durable, context-oriented archive for VK social conversations.

The module deliberately stores normalized message context rather than media files.
It is independent from the bot's moderation/inbox retention and can be queried by
future ASTRA/DeepSeek controllers.
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Iterable

log = logging.getLogger(__name__)

SCHEMA_VERSION = 5
MAX_FORWARD_DEPTH = 5
MAX_JSON_CHARS = 200_000


def _get(obj: Any, key: str, default=None):
    if isinstance(obj, dict):
        return obj.get(key, default)
    try:
        return obj.get(key, default)
    except Exception:
        return getattr(obj, key, default)


def _as_int(value, default=0) -> int:
    try:
        return int(value or default)
    except (TypeError, ValueError):
        return default


def _json(value) -> str:
    try:
        rendered = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        rendered = "{}"
    if len(rendered) <= MAX_JSON_CHARS:
        return rendered
    # Preserve valid JSON even when a VK forward tree is unusually large.
    return json.dumps(
        {"truncated": True, "preview": rendered[:MAX_JSON_CHARS - 200]},
        ensure_ascii=False, separators=(",", ":"),
    )


def _identity(message: Any) -> tuple[str, int, int]:
    message_id = _as_int(_get(message, "id"))
    cmid = _as_int(_get(message, "conversation_message_id"))
    if message_id:
        return f"id:{message_id}", message_id, cmid
    if cmid:
        return f"cmid:{cmid}", message_id, cmid
    return "", message_id, cmid


def _normalize_attachment(attachment: Any) -> dict:
    kind = str(_get(attachment, "type", "") or "")
    payload = _get(attachment, kind, {}) if kind else {}
    if not isinstance(payload, dict):
        try:
            payload = dict(payload)
        except Exception:
            payload = {}
    # Keep metadata useful for context, but do not copy binary content or tokens.
    safe = {}
    for key, value in payload.items():
        lowered = str(key).lower()
        # Signed media URLs are short-lived bearer-like links. Keep them only
        # in the in-memory event handed to the optional STT worker, never in SQLite.
        if any(part in lowered for part in ("token", "access_key", "secret", "auth", "link_", "url")):
            continue
        if isinstance(value, (str, int, float, bool)) or value is None:
            safe[key] = value
        elif isinstance(value, dict):
            safe[key] = {
                str(k): v for k, v in value.items()
                if isinstance(v, (str, int, float, bool)) or v is None
                if not any(part in str(k).lower() for part in ("token", "access_key", "secret", "auth", "link_", "url"))
            }
    return {"type": kind, "metadata": safe}


def _normalize_message(message: Any, depth: int = 0) -> dict:
    attachments = _get(message, "attachments", []) or []
    forwards = _get(message, "fwd_messages", []) or _get(message, "forwarded_messages", []) or []
    reply = _get(message, "reply_message", {}) or {}
    normalized = {
        "id": _as_int(_get(message, "id")),
        "cmid": _as_int(_get(message, "conversation_message_id")),
        "from_id": _as_int(_get(message, "from_id")),
        "date": _as_int(_get(message, "date")),
        "text": str(_get(message, "text", "") or ""),
        "attachments": [_normalize_attachment(item) for item in attachments],
    }
    if reply:
        normalized["reply"] = _normalize_message(reply, depth + 1) if depth < MAX_FORWARD_DEPTH else {
            "id": _as_int(_get(reply, "id")),
            "cmid": _as_int(_get(reply, "conversation_message_id")),
            "from_id": _as_int(_get(reply, "from_id")),
            "text": str(_get(reply, "text", "") or ""),
        }
    if forwards and depth < MAX_FORWARD_DEPTH:
        normalized["forwards"] = [_normalize_message(item, depth + 1) for item in forwards]
    elif forwards:
        normalized["forwards"] = [{"truncated": True, "count": len(forwards)}]
    return normalized


def _voice_transcripts(attachments: Iterable[Any]) -> list[dict]:
    found = []
    for index, attachment in enumerate(attachments or []):
        if str(_get(attachment, "type", "") or "") != "audio_message":
            continue
        payload = _get(attachment, "audio_message", {}) or {}
        transcript = str(_get(payload, "transcript", "") or "").strip()
        found.append({
            "attachment_index": index,
            "transcript": transcript,
            "status": "done" if transcript else "pending",
            "provider": "vk" if transcript else None,
        })
    return found


def _prepare_legacy_schema(conn) -> bool:
    """Preserve and migrate the first ASTRA LOGGER table layout if it exists."""
    table = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='astra_messages'"
    ).fetchone()
    if not table:
        return False
    columns = {row[1] for row in conn.execute("PRAGMA table_info(astra_messages)")}
    if "id" in columns and "attachments_json" in columns:
        return False
    legacy_name = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='astra_messages_legacy_v1'"
    ).fetchone()
    if legacy_name:
        raise RuntimeError(
            "ASTRA MEMORY: legacy archive and migration backup both exist; manual review required"
        )
    conn.execute("ALTER TABLE astra_messages RENAME TO astra_messages_legacy_v1")
    return True


def _import_legacy_archive(conn) -> None:
    marker = conn.execute(
        "SELECT 1 FROM astra_schema_migrations WHERE version=2"
    ).fetchone()
    if marker:
        return
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='astra_messages_legacy_v1'"
    ).fetchone()
    if exists:
        rows = conn.execute("SELECT * FROM astra_messages_legacy_v1").fetchall()
        now = int(time.time())
        for row in rows:
            old = dict(row)
            peer_id = _as_int(old.get("peer_id"))
            identity = str(old.get("identity") or "")
            author_id = _as_int(old.get("author_id"))
            created_at = _as_int(old.get("created_at"), now)
            if peer_id <= 0 or not identity or author_id <= 0:
                continue
            try:
                old_kinds = json.loads(old.get("attachments") or "[]")
            except (TypeError, ValueError):
                old_kinds = []
            attachments = [
                {"type": str(kind), "metadata": {}}
                for kind in old_kinds if isinstance(kind, (str, int))
            ]
            text_value = str(old.get("text") or "")
            reply_id = _as_int(old.get("reply_id")) or None
            payload = {
                "id": _as_int(old.get("message_id")),
                "cmid": _as_int(old.get("cmid")),
                "from_id": author_id,
                "date": created_at,
                "text": text_value,
                "attachments": attachments,
            }
            conn.execute("""
                INSERT OR IGNORE INTO astra_messages(
                    peer_id, identity, vk_message_id, cmid, author_id, created_at, text,
                    reply_to_id, attachments_json, payload_json, archived_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                peer_id, identity, _as_int(old.get("message_id")) or None,
                _as_int(old.get("cmid")) or None, author_id, created_at, text_value,
                reply_id, _json(attachments), _json(payload), now,
            ))
            conn.execute("""
                INSERT INTO astra_users(peer_id, user_id, first_seen_at, last_seen_at, message_count)
                VALUES (?, ?, ?, ?, 1)
                ON CONFLICT(peer_id, user_id) DO UPDATE SET
                    first_seen_at=MIN(astra_users.first_seen_at, excluded.first_seen_at),
                    last_seen_at=MAX(astra_users.last_seen_at, excluded.last_seen_at),
                    message_count=astra_users.message_count + 1
            """, (peer_id, author_id, created_at, created_at))
            transcript = str(old.get("voice_transcript") or "").strip()
            if transcript:
                conn.execute("""
                    INSERT OR IGNORE INTO astra_transcripts(
                        peer_id, message_identity, attachment_index, status, transcript,
                        provider, created_at, updated_at
                    ) VALUES (?, ?, 0, 'done', ?, 'vk_legacy', ?, ?)
                """, (peer_id, identity, transcript, created_at, now))
    conn.execute(
        "INSERT OR IGNORE INTO astra_schema_migrations(version, applied_at) VALUES (2, ?)",
        (int(time.time()),),
    )


def ensure_schema(conn) -> None:
    """Create ASTRA tables idempotently; does not touch the main migration version."""
    _prepare_legacy_schema(conn)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS astra_schema_migrations (
            version INTEGER PRIMARY KEY,
            applied_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS astra_users (
            peer_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            first_seen_at INTEGER NOT NULL,
            last_seen_at INTEGER NOT NULL,
            message_count INTEGER NOT NULL DEFAULT 0,
            display_name TEXT NOT NULL DEFAULT '',
            PRIMARY KEY(peer_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS astra_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            peer_id INTEGER NOT NULL,
            identity TEXT NOT NULL,
            vk_message_id INTEGER,
            cmid INTEGER,
            author_id INTEGER NOT NULL,
            created_at INTEGER NOT NULL,
            text TEXT NOT NULL DEFAULT '',
            reply_to_id INTEGER,
            reply_context_json TEXT NOT NULL DEFAULT '{}',
            forwards_json TEXT NOT NULL DEFAULT '[]',
            attachments_json TEXT NOT NULL DEFAULT '[]',
            payload_json TEXT NOT NULL DEFAULT '{}',
            archived_at INTEGER NOT NULL,
            UNIQUE(peer_id, identity)
        );
        CREATE INDEX IF NOT EXISTS idx_astra_messages_peer_time
            ON astra_messages(peer_id, created_at, id);
        CREATE INDEX IF NOT EXISTS idx_astra_messages_author_time
            ON astra_messages(peer_id, author_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_astra_messages_reply
            ON astra_messages(peer_id, reply_to_id);
        CREATE TABLE IF NOT EXISTS astra_transcripts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            peer_id INTEGER NOT NULL,
            message_identity TEXT NOT NULL,
            attachment_index INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            transcript TEXT NOT NULL DEFAULT '',
            provider TEXT NOT NULL DEFAULT '',
            language TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL,
            UNIQUE(peer_id, message_identity, attachment_index)
        );
        CREATE INDEX IF NOT EXISTS idx_astra_transcripts_status
            ON astra_transcripts(status, updated_at);
        CREATE TABLE IF NOT EXISTS astra_memory_notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            peer_id INTEGER NOT NULL,
            topic TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL,
            source_message_ids_json TEXT NOT NULL DEFAULT '[]',
            confidence REAL NOT NULL DEFAULT 0.0,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1
        );
        CREATE INDEX IF NOT EXISTS idx_astra_memory_notes_topic
            ON astra_memory_notes(peer_id, topic, is_active);
        CREATE TABLE IF NOT EXISTS astra_ai_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            peer_id INTEGER NOT NULL,
            requested_by INTEGER NOT NULL,
            command TEXT NOT NULL DEFAULT '',
            model TEXT NOT NULL DEFAULT '',
            prompt_version TEXT NOT NULL DEFAULT '',
            context_count INTEGER NOT NULL DEFAULT 0,
            context_from INTEGER,
            context_to INTEGER,
            status TEXT NOT NULL DEFAULT 'queued',
            request_json TEXT NOT NULL DEFAULT '{}',
            response_text TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL,
            completed_at INTEGER
        );
        CREATE INDEX IF NOT EXISTS idx_astra_ai_runs_created
            ON astra_ai_runs(peer_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_astra_messages_peer_id
            ON astra_messages(peer_id, id);
        CREATE INDEX IF NOT EXISTS idx_astra_ai_runs_user_id
            ON astra_ai_runs(peer_id, requested_by, id);
        CREATE TABLE IF NOT EXISTS astra_user_aliases (
            peer_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            alias TEXT NOT NULL,
            alias_key TEXT NOT NULL,
            added_by INTEGER NOT NULL,
            created_at INTEGER NOT NULL,
            PRIMARY KEY(peer_id, user_id, alias_key)
        );
        CREATE INDEX IF NOT EXISTS idx_astra_alias_lookup
            ON astra_user_aliases(peer_id, alias_key);
        CREATE TABLE IF NOT EXISTS astra_public_replies (
            outbox_id INTEGER PRIMARY KEY,
            run_id INTEGER NOT NULL,
            peer_id INTEGER NOT NULL,
            vk_message_id INTEGER,
            cmid INTEGER,
            body TEXT NOT NULL,
            search_text TEXT NOT NULL,
            published_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_astra_public_replies_peer
            ON astra_public_replies(peer_id, published_at, outbox_id);
        CREATE INDEX IF NOT EXISTS idx_astra_public_replies_run
            ON astra_public_replies(run_id);
        CREATE INDEX IF NOT EXISTS idx_astra_messages_cmid
            ON astra_messages(peer_id, cmid);
        CREATE INDEX IF NOT EXISTS idx_astra_messages_vk_id
            ON astra_messages(peer_id, vk_message_id);
        CREATE INDEX IF NOT EXISTS idx_astra_public_replies_cmid
            ON astra_public_replies(peer_id, cmid);
        CREATE INDEX IF NOT EXISTS idx_astra_public_replies_vk_id
            ON astra_public_replies(peer_id, vk_message_id);
        CREATE TABLE IF NOT EXISTS astra_episodes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            peer_id INTEGER NOT NULL,
            topic TEXT NOT NULL,
            summary TEXT NOT NULL,
            source_ids_json TEXT NOT NULL,
            source_from INTEGER NOT NULL,
            source_to INTEGER NOT NULL,
            updated_at INTEGER NOT NULL,
            UNIQUE(peer_id, source_ids_json)
        );
        CREATE INDEX IF NOT EXISTS idx_astra_episodes_peer_time
            ON astra_episodes(peer_id, source_to, id);
        CREATE TABLE IF NOT EXISTS astra_reply_feedback (
            peer_id INTEGER NOT NULL,
            run_id INTEGER NOT NULL,
            voter_id INTEGER NOT NULL,
            rating INTEGER NOT NULL CHECK(rating IN (-1,1)),
            updated_at INTEGER NOT NULL,
            PRIMARY KEY(peer_id, run_id, voter_id)
        );
        CREATE INDEX IF NOT EXISTS idx_astra_reply_feedback_run
            ON astra_reply_feedback(run_id);
        CREATE TABLE IF NOT EXISTS astra_request_charges (
            run_id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            day_key TEXT NOT NULL,
            refunded_at INTEGER
        );
        CREATE TABLE IF NOT EXISTS astra_memory_engine_state (
            peer_id INTEGER PRIMARY KEY,
            last_message_id INTEGER NOT NULL DEFAULT 0,
            last_attempt_at INTEGER NOT NULL DEFAULT 0,
            maintenance_day TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS astra_memory_consent (
            peer_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 0,
            since_message_id INTEGER NOT NULL DEFAULT 0,
            since_run_id INTEGER NOT NULL DEFAULT 0,
            updated_at INTEGER NOT NULL,
            PRIMARY KEY(peer_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS astra_memory_insights (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            peer_id INTEGER NOT NULL,
            subject_id INTEGER NOT NULL DEFAULT 0,
            kind TEXT NOT NULL,
            topic TEXT NOT NULL,
            note TEXT NOT NULL,
            source_ids_json TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1,
            UNIQUE(peer_id, subject_id, kind, topic)
        );
        CREATE INDEX IF NOT EXISTS idx_astra_memory_insights_subject
            ON astra_memory_insights(peer_id, subject_id, is_active, updated_at);
        CREATE TABLE IF NOT EXISTS astra_memory_analysis_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            peer_id INTEGER NOT NULL,
            month_key TEXT NOT NULL,
            cursor_start INTEGER NOT NULL,
            cursor_end INTEGER NOT NULL,
            message_count INTEGER NOT NULL,
            status TEXT NOT NULL,
            cost_nano_usd INTEGER NOT NULL,
            usage_json TEXT NOT NULL DEFAULT '{}',
            note_count INTEGER NOT NULL DEFAULT 0,
            error_code TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL,
            completed_at INTEGER
        );
        CREATE INDEX IF NOT EXISTS idx_astra_memory_analysis_month
            ON astra_memory_analysis_runs(month_key);

    """)
    try:
        conn.execute("""
            CREATE VIRTUAL TABLE IF NOT EXISTS astra_messages_fts
            USING fts5(text, content='astra_messages', content_rowid='id')
        """)
        conn.executescript("""
            CREATE TRIGGER IF NOT EXISTS astra_messages_ai AFTER INSERT ON astra_messages BEGIN
                INSERT INTO astra_messages_fts(rowid, text) VALUES (new.id, new.text);
            END;
            CREATE TRIGGER IF NOT EXISTS astra_messages_ad AFTER DELETE ON astra_messages BEGIN
                INSERT INTO astra_messages_fts(astra_messages_fts, rowid, text)
                VALUES ('delete', old.id, old.text);
            END;
            CREATE TRIGGER IF NOT EXISTS astra_messages_au AFTER UPDATE OF text ON astra_messages BEGIN
                INSERT INTO astra_messages_fts(astra_messages_fts, rowid, text)
                VALUES ('delete', old.id, old.text);
                INSERT INTO astra_messages_fts(rowid, text) VALUES (new.id, new.text);
            END;
        """)
    except Exception as exc:
        # LIKE-based search remains available on SQLite builds without FTS5.
        log.info("ASTRA MEMORY: FTS5 unavailable; using LIKE search: %s", exc)
    _import_legacy_archive(conn)
    conn.execute(
        "INSERT OR IGNORE INTO astra_schema_migrations(version, applied_at) VALUES (?, ?)",
        (SCHEMA_VERSION, int(time.time())),
    )
    # executescript() commits implicitly, while the final migration marker starts
    # a new implicit transaction. Do not leak it into the bot's shared connection.
    conn.commit()


def archive(conn, message: Any, peer_id: int) -> bool:
    """Archive one incoming VK message. Returns False for non-user/unidentifiable events."""
    author_id = _as_int(_get(message, "from_id"))
    if author_id <= 0 or _get(message, "out", 0) or _get(message, "action"):
        return False
    identity, message_id, cmid = _identity(message)
    if not identity:
        log.warning("ASTRA MEMORY: skipped event without message_id/cmid peer=%s", peer_id)
        return False

    created_at = _as_int(_get(message, "date"), int(time.time()))
    normalized = _normalize_message(message)
    reply = _get(message, "reply_message", {}) or {}
    reply_id = _as_int(_get(reply, "conversation_message_id")) or _as_int(_get(reply, "id")) or None
    reply_json = _json(normalized.get("reply", {}))
    forwards_json = _json(normalized.get("forwards", []))
    attachments_json = _json(normalized.get("attachments", []))
    payload_json = _json(normalized)
    text_value = str(_get(message, "text", "") or "")
    now = int(time.time())

    conn.execute("""
        INSERT INTO astra_messages(
            peer_id, identity, vk_message_id, cmid, author_id, created_at, text,
            reply_to_id, reply_context_json, forwards_json, attachments_json,
            payload_json, archived_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(peer_id, identity) DO NOTHING
    """, (
        int(peer_id), identity, message_id or None, cmid or None, author_id,
        created_at, text_value, reply_id, reply_json, forwards_json,
        attachments_json, payload_json, now,
    ))
    inserted = conn.execute("SELECT changes()").fetchone()[0] == 1
    if not inserted:
        # Long Poll retries and duplicate delivery must not inflate user activity.
        conn.execute("""
            UPDATE astra_messages SET
                vk_message_id=COALESCE(?, vk_message_id),
                cmid=COALESCE(?, cmid),
                text=CASE WHEN ? != '' THEN ? ELSE text END,
                reply_to_id=COALESCE(?, reply_to_id),
                reply_context_json=CASE WHEN ? != '{}' THEN ? ELSE reply_context_json END,
                forwards_json=CASE WHEN ? != '[]' THEN ? ELSE forwards_json END,
                attachments_json=CASE WHEN ? != '[]' THEN ? ELSE attachments_json END,
                payload_json=?
            WHERE peer_id=? AND identity=?
        """, (
            message_id or None, cmid or None, text_value, text_value, reply_id,
            reply_json, reply_json, forwards_json, forwards_json,
            attachments_json, attachments_json, payload_json, int(peer_id), identity,
        ))

    if inserted:
        conn.execute("""
        INSERT INTO astra_users(peer_id, user_id, first_seen_at, last_seen_at, message_count)
        VALUES (?, ?, ?, ?, 1)
        ON CONFLICT(peer_id, user_id) DO UPDATE SET
            first_seen_at=MIN(astra_users.first_seen_at, excluded.first_seen_at),
            last_seen_at=MAX(astra_users.last_seen_at, excluded.last_seen_at),
            message_count=astra_users.message_count + 1
    """, (int(peer_id), author_id, created_at, created_at))

    for item in _voice_transcripts(_get(message, "attachments", []) or []):
        conn.execute("""
            INSERT INTO astra_transcripts(
                peer_id, message_identity, attachment_index, status, transcript,
                provider, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(peer_id, message_identity, attachment_index) DO UPDATE SET
                status=CASE WHEN excluded.transcript != '' THEN 'done' ELSE astra_transcripts.status END,
                transcript=CASE WHEN excluded.transcript != '' THEN excluded.transcript ELSE astra_transcripts.transcript END,
                provider=CASE WHEN excluded.provider != '' THEN excluded.provider ELSE astra_transcripts.provider END,
                updated_at=excluded.updated_at
        """, (
            int(peer_id), identity, item["attachment_index"], item["status"],
            item["transcript"], item["provider"] or "", created_at, now,
        ))
    return True


def set_user_name(conn, peer_id: int, user_id: int, display_name: str) -> None:
    conn.execute(
        "UPDATE astra_users SET display_name=? WHERE peer_id=? AND user_id=?",
        (str(display_name or "")[:200], int(peer_id), int(user_id)),
    )


def save_transcript(conn, peer_id: int, identity: str, attachment_index: int,
                    transcript: str, provider: str, language: str = "") -> None:
    now = int(time.time())
    conn.execute("""
        INSERT INTO astra_transcripts(
            peer_id, message_identity, attachment_index, status, transcript,
            provider, language, created_at, updated_at
        ) VALUES (?, ?, ?, 'done', ?, ?, ?, ?, ?)
        ON CONFLICT(peer_id, message_identity, attachment_index) DO UPDATE SET
            status='done', transcript=excluded.transcript, provider=excluded.provider,
            language=excluded.language, error='', updated_at=excluded.updated_at
    """, (int(peer_id), identity, int(attachment_index), str(transcript or ""),
          str(provider or ""), str(language or ""), now, now))


def _attach_transcripts(conn, rows: Iterable[Any]) -> list[dict]:
    """Enrich an entire bounded batch, instead of one SQL query per record."""
    enriched = [dict(row) for row in rows]
    missing = {}
    for item in enriched:
        if "transcripts" not in item:
            missing.setdefault(int(item["peer_id"]), set()).add(item["identity"])
    transcripts = {}
    for peer, identities in missing.items():
        identities = sorted(identities)
        for offset in range(0, len(identities), 400):
            batch = identities[offset:offset+400]
            marks = ",".join("?" for _ in batch)
            for row in conn.execute(f"""
                SELECT message_identity, GROUP_CONCAT(transcript, char(10)) AS value
                FROM astra_transcripts
                WHERE peer_id=? AND message_identity IN ({marks}) AND status='done'
                GROUP BY message_identity
            """, (peer, *batch)):
                transcripts[(peer, row["message_identity"])] = row["value"] or ""
    for item in enriched:
        if "transcripts" not in item:
            item["transcripts"] = transcripts.get((int(item["peer_id"]), item["identity"]), "")
    return enriched


def search_messages(conn, peer_id: int, query: str, limit: int = 50,
                    start_at: int | None = None, end_at: int | None = None,
                    author_id: int | None = None) -> list[dict]:
    """Search message text and voice transcripts; always scope results to one chat."""
    query = str(query or "").strip()
    if not query:
        return []
    limit = max(1, min(int(limit), 200))
    clauses = ["m.peer_id=?"]
    params: list[Any] = [int(peer_id)]
    if start_at is not None:
        clauses.append("m.created_at>=?")
        params.append(int(start_at))
    if end_at is not None:
        clauses.append("m.created_at<?")
        params.append(int(end_at))
    if author_id is not None:
        clauses.append("m.author_id=?")
        params.append(int(author_id))
    where = " AND ".join(clauses)
    words = [w for w in re.findall(r"[\w-]+", query, flags=re.UNICODE) if w]
    if not words:
        return []
    match_query = " AND ".join('"' + word.replace('"', '""') + '"' for word in words)
    conn.create_function("astra_fold", 1, lambda v: str(v or "").casefold().replace("ё", "е"), deterministic=True)
    folded_words = [w.casefold().replace("ё", "е") for w in words]
    rows = []
    try:
        rows = conn.execute(f"""
            SELECT m.* FROM astra_messages_fts f
            JOIN astra_messages m ON m.id=f.rowid
            WHERE astra_messages_fts MATCH ? AND {where}
            ORDER BY f.rank ASC, m.created_at DESC, m.id DESC LIMIT ?
        """, (match_query, *params, limit)).fetchall()
        if not rows:
            import astra_cortex
            roots = [astra_cortex.word_root(word) for word in words]
            if roots != words:
                prefix_query = " AND ".join(
                    '"' + root.replace('"', '""') + '"' + ("*" if root != word and len(root) >= 5 else "")
                    for root, word in zip(roots, words)
                )
                rows = conn.execute(f"""
                    SELECT m.* FROM astra_messages_fts f
                    JOIN astra_messages m ON m.id=f.rowid
                    WHERE astra_messages_fts MATCH ? AND {where}
                    ORDER BY f.rank ASC,m.created_at DESC,m.id DESC LIMIT ?
                """, (prefix_query, *params, limit)).fetchall()
    except Exception:
        like_clauses = " AND ".join(["instr(astra_fold(m.text), ?) > 0"] * len(words))
        rows = conn.execute(f"""
            SELECT m.* FROM astra_messages m
            WHERE {where} AND {like_clauses}
            ORDER BY m.created_at DESC, m.id DESC LIMIT ?
        """, (*params, *folded_words, limit)).fetchall()

    # Voice transcripts are stored separately and searched independently from text.
    transcript_clauses = " AND ".join(["instr(astra_fold(t.transcript), ?) > 0"] * len(words))
    transcript_rows = conn.execute(f"""
        SELECT DISTINCT m.* FROM astra_messages m
        JOIN astra_transcripts t
          ON t.peer_id=m.peer_id AND t.message_identity=m.identity AND t.status='done'
        WHERE {where} AND {transcript_clauses}
        ORDER BY m.created_at DESC, m.id DESC LIMIT ?
    """, (*params, *folded_words, limit)).fetchall()
    if not transcript_rows:
        import astra_cortex
        roots = [astra_cortex.word_root(word) for word in folded_words]
        if roots != folded_words:
            transcript_rows = conn.execute(f"""
                SELECT DISTINCT m.* FROM astra_messages m JOIN astra_transcripts t
                ON t.peer_id=m.peer_id AND t.message_identity=m.identity AND t.status='done'
                WHERE {where} AND {transcript_clauses}
                ORDER BY m.created_at DESC,m.id DESC LIMIT ?
            """, (*params, *roots, limit)).fetchall()
    # Interleave the independently ranked streams; abundant text hits must
    # not hide matching voice messages. Deduplicate by real archive row.
    found = {}
    for i in range(max(len(rows), len(transcript_rows))):
        for stream in (rows, transcript_rows):
            if i < len(stream):
                row = stream[i]
                found.setdefault(int(row["id"]), row)
        if len(found) >= limit:
            break
    return _attach_transcripts(conn, list(found.values())[:limit])


def get_recent_context(conn, peer_id: int, limit: int = 100,
                       start_at: int | None = None, end_at: int | None = None,
                       author_id: int | None = None) -> list[dict]:
    limit = max(1, min(int(limit), 500))
    clauses = ["m.peer_id=?"]
    params: list[Any] = [int(peer_id)]
    if start_at is not None:
        clauses.append("m.created_at>=?")
        params.append(int(start_at))
    if end_at is not None:
        clauses.append("m.created_at<?")
        params.append(int(end_at))
    if author_id is not None:
        clauses.append("m.author_id=?")
        params.append(int(author_id))
    # Apply LIMIT before the joins. The old GROUP BY sorted the entire
    # matching interval (including transcript joins) to obtain a tiny tail.
    rows = conn.execute(f"""
        WITH recent AS (
            SELECT m.* FROM astra_messages m
            WHERE {" AND ".join(clauses)}
            ORDER BY m.created_at DESC, m.id DESC LIMIT ?
        )
        SELECT recent.*, u.display_name
        FROM recent LEFT JOIN astra_users u
          ON u.peer_id=recent.peer_id AND u.user_id=recent.author_id
        ORDER BY recent.created_at, recent.id
    """, (*params, limit)).fetchall()
    return _attach_transcripts(conn, rows)


def communication_examples(conn, peer_id: int, author_id: int,
                           start_at: int, end_at: int, limit: int = 8) -> list[dict]:
    """Bounded examples of one author's public communication across a period.

    This is a transient sample, not a stored profile. Skip commands, empty
    media and duplicate text. Prefer substantive text and voice transcripts.
    """
    limit = max(1, min(int(limit), 12))
    filters = """
        m.peer_id=? AND m.author_id=? AND m.created_at>=? AND m.created_at<?
        AND (TRIM(m.text)='' OR substr(ltrim(m.text),1,1)!='/')
        AND (TRIM(m.text)<>'' OR EXISTS (
            SELECT 1 FROM astra_transcripts t
            WHERE t.peer_id=m.peer_id AND t.message_identity=m.identity
              AND t.status='done' AND TRIM(t.transcript)<>''
        ))
    """
    peer, author = int(peer_id), int(author_id)
    first, last = conn.execute(
        f"SELECT MIN(m.created_at),MAX(m.created_at) FROM astra_messages m WHERE {filters}",
        (peer, author, int(start_at), int(end_at)),
    ).fetchone()
    if first is None:
        return []

    # Split the actual span into three buckets rather than sending only the
    # latest remarks (which may all belong to one topic).
    span = last - first + 1
    edges = sorted({first, first + span // 3, first + (2 * span) // 3, last + 1})
    buckets = []
    for lo, hi in zip(edges, edges[1:]):
        rows = conn.execute(f"""
            SELECT m.* FROM astra_messages m WHERE {filters}
            ORDER BY m.created_at DESC,m.id DESC LIMIT 32
        """, (peer, author, lo, hi)).fetchall()
        enriched = _attach_transcripts(conn, rows)
        # Prefer messages with actual content, but allow short reactions if
        # that's all the author has written in this interval.
        enriched.sort(key=lambda row: (
            len((row["text"]+" "+row["transcripts"]).strip()) >= 12,
            row["created_at"], row["id"]), reverse=True)
        buckets.append(iter(enriched))

    selected, seen = [], set()
    while buckets and len(selected) < limit:
        remaining = []
        for bucket in buckets:
            for row in bucket:
                key = " ".join((row["text"]+" "+row["transcripts"]).casefold().split())[:600]
                if not key or key in seen:
                    continue
                seen.add(key)
                selected.append(row)
                remaining.append(bucket)
                break
            if len(selected) >= limit:
                break
        buckets = remaining
    return sorted(selected, key=lambda row: (row["created_at"],row["id"]))


def build_context(conn, peer_id: int, query: str = "", limit: int = 80,
                  start_at: int | None = None, end_at: int | None = None,
                  author_id: int | None = None) -> list[dict]:
    """Return query-relevant messages; recent context is used when query is empty."""
    if query and query.strip():
        import astra_cortex
        rows = search_messages(conn, peer_id, query, limit, start_at, end_at, author_id)
        if len(rows) < min(limit, 6):
            found = {int(row["id"]): row for row in rows}
            exact_order = {row["id"]: index for index, row in enumerate(rows)}
            for variant in astra_cortex.search_variants(query)[1:]:
                for row in search_messages(conn, peer_id, variant, min(limit, 20), start_at, end_at, author_id):
                    found.setdefault(int(row["id"]), row)
            rows = sorted(found.values(), key=lambda row: (
                row["id"] in exact_order, -exact_order.get(row["id"], 999),
                astra_cortex.match_score(query, str(row.get("text") or "") + " " +
                                        str(row.get("transcripts") or "")),
                row["created_at"], row["id"]), reverse=True)[:limit]
        # Add nearby context around matches so replies and conversational tone survive.
        ids = [row["id"] for row in rows]
        if not ids:
            return []
        # Bounded index range seeks on both sides of each hit. Do not join
        # every message in a dense chat to every hit (quadratic fan-out).
        # Each hit retains nearby context even when far from other hits.
        neighbor_limit = max(3, min(12, (limit * 2) // max(1, len(ids))))
        neighbors = {}
        hit_ids = set(ids)
        for hit in rows:
            stamp, mid = int(hit["created_at"]), int(hit["id"])
            lower = max(stamp - 300, start_at if start_at is not None else stamp - 300)
            upper = min(stamp + 301, end_at if end_at is not None else stamp + 301)
            for operator, direction in (("<", "DESC"), (">", "ASC")):
                # The row-value comparison preserves adjacency even when
                # many VK messages have exactly the same timestamp.
                candidates = conn.execute(f"""
                    SELECT m.* FROM astra_messages m INDEXED BY idx_astra_messages_peer_time
                    WHERE m.peer_id=? AND m.created_at>=? AND m.created_at<?
                      AND (m.created_at,m.id) {operator} (?,?)
                    ORDER BY m.created_at {direction},m.id {direction} LIMIT ?
                """, (int(peer_id), lower, upper, stamp, mid, neighbor_limit)).fetchall()
                for candidate in candidates:
                    cid = int(candidate["id"])
                    if cid in hit_ids:
                        continue
                    distance = abs(int(candidate["created_at"]) - stamp)
                    previous = neighbors.get(cid)
                    if previous is None or distance < previous["evidence_distance"]:
                        neighbors[cid] = dict(candidate, evidence_distance=distance)
        selected = astra_cortex.select_evidence(rows, list(neighbors.values()), min(200, limit * 2))
        result = _attach_transcripts(conn, selected)
        hit_ranks = {mid: index for index, mid in enumerate(ids)}
        for row in result:
            row["evidence_match"] = int(row["id"]) in hit_ranks
            row["evidence_rank"] = hit_ranks.get(int(row["id"]), 999)
        return result
    return get_recent_context(conn, peer_id, limit, start_at, end_at, author_id)


def source_messages(conn, peer_id, ids, start_at=None, end_at=None):
    """Fetch only specific source IDs in the requested chat and period."""
    identifiers = list(dict.fromkeys(i for i in ids if type(i) is int and i > 0))[:24]
    if not identifiers:
        return []
    marks = ",".join("?" for _ in identifiers)
    rows = conn.execute(f"""
        SELECT * FROM astra_messages
        WHERE peer_id=? AND id IN ({marks}) AND created_at>=? AND created_at<?
        ORDER BY created_at,id
    """, (int(peer_id), *identifiers, int(start_at or 0),
          int(end_at) if end_at is not None else int(time.time())+1)).fetchall()
    return _attach_transcripts(conn, rows)


def add_memory_note(conn, peer_id: int, topic: str, note: str,
                    source_message_ids: Iterable[int] = (), confidence: float = 0.0) -> int:
    now = int(time.time())
    cursor = conn.execute("""
        INSERT INTO astra_memory_notes(
            peer_id, topic, note, source_message_ids_json, confidence, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (int(peer_id), str(topic or "")[:200], str(note or "")[:10000],
          _json([int(value) for value in source_message_ids]), max(0.0, min(1.0, float(confidence))),
          now, now))
    return int(cursor.lastrowid)


def log_ai_run(conn, peer_id: int, requested_by: int, command: str,
               model: str = "", prompt_version: str = "", context_count: int = 0,
               context_from: int | None = None, context_to: int | None = None,
               status: str = "queued", request: dict | None = None,
               response_text: str = "", error: str = "") -> int:
    now = int(time.time())
    cursor = conn.execute("""
        INSERT INTO astra_ai_runs(
            peer_id, requested_by, command, model, prompt_version, context_count,
            context_from, context_to, status, request_json, response_text, error, created_at,
            completed_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (int(peer_id), int(requested_by), str(command or "")[:500],
          str(model or "")[:100], str(prompt_version or "")[:100], int(context_count),
          context_from, context_to, str(status or "queued"), _json(request or {}),
          str(response_text or ""), str(error or "")[:2000], now,
          now if status in {"done", "failed"} else None))
    return int(cursor.lastrowid)


def archive_stats(conn, peer_id: int) -> dict:
    messages = conn.execute(
        "SELECT COUNT(*) AS n, MIN(created_at) AS first_at, MAX(created_at) AS last_at FROM astra_messages WHERE peer_id=?",
        (int(peer_id),),
    ).fetchone()
    users = conn.execute(
        "SELECT COUNT(*) FROM astra_users WHERE peer_id=?", (int(peer_id),)
    ).fetchone()[0]
    transcripts = conn.execute(
        "SELECT COUNT(*) FROM astra_transcripts WHERE peer_id=? AND status='done'",
        (int(peer_id),),
    ).fetchone()[0]
    pending = conn.execute(
        "SELECT COUNT(*) FROM astra_transcripts WHERE peer_id=? AND status='pending'",
        (int(peer_id),),
    ).fetchone()[0]
    return {
        "messages": int(messages["n"] or 0),
        "users": int(users or 0),
        "transcripts_done": int(transcripts or 0),
        "transcripts_pending": int(pending or 0),
        "first_at": messages["first_at"],
        "last_at": messages["last_at"],
    }



def normalized_words(value: str) -> str:
    """Match whole words, including Cyrillic/ё, without fuzzy identity guesses."""
    return " ".join(re.findall(r"[^\W_]+", str(value or "").casefold().replace("ё", "е")))


def set_user_alias(conn, peer_id: int, user_id: int, alias: str, added_by: int) -> bool:
    alias = " ".join(str(alias or "").split())
    key = normalized_words(alias)
    if not 2 <= len(key) <= 80 or len(alias) > 80:
        raise ValueError("Прозвище должно содержать от 2 до 80 символов.")
    if not conn.execute("SELECT 1 FROM astra_users WHERE peer_id=? AND user_id=?",
                        (peer_id, user_id)).fetchone():
        raise ValueError("Участник ещё не найден в архиве этого чата.")
    return bool(conn.execute("""
        INSERT OR IGNORE INTO astra_user_aliases(peer_id,user_id,alias,alias_key,added_by,created_at)
        VALUES (?,?,?,?,?,?)
    """, (peer_id, user_id, alias, key, added_by, int(time.time()))).rowcount)


def remove_user_alias(conn, peer_id: int, user_id: int, alias: str) -> bool:
    return bool(conn.execute("DELETE FROM astra_user_aliases WHERE peer_id=? AND user_id=? AND alias_key=?",
                             (peer_id, user_id, normalized_words(alias))).rowcount)


def user_aliases(conn, peer_id: int, user_ids: Iterable[int]) -> dict[int, list[str]]:
    ids = sorted(set(int(uid) for uid in user_ids if uid and int(uid) > 0))
    result: dict[int, list[str]] = {}
    # SQLite installations can have low parameter limits.
    for start in range(0, len(ids), 400):
        batch = ids[start:start + 400]
        marks = ",".join("?" for _ in batch)
        for row in conn.execute(f"""
            SELECT user_id, alias FROM astra_user_aliases
            WHERE peer_id=? AND user_id IN ({marks}) ORDER BY alias_key
        """, (peer_id, *batch)):
            result.setdefault(row["user_id"], []).append(row["alias"])
    return result


def _name_word_forms(word):
    # Conservative Russian case endings, only for directory words with a
    # sufficiently long stem. This is not a fuzzy match or an inferred identity.
    if not re.fullmatch(r"[а-я]{4,}", word):
        return {word}
    forms = {word}
    if word.endswith(("а", "я")) and len(word) >= 4:
        stem = word[:-1]
        forms.update(stem + ending for ending in ("а", "я", "у", "ю", "е", "ы", "и", "ой", "ей"))
    elif word.endswith("й") and len(word) >= 5:
        stem = word[:-1]
        forms.update(stem + ending for ending in ("я", "ю", "ем", "е"))
    elif re.search(r"[бвгджзклмнпрстфхцчшщ]$", word):
        forms.update(word + ending for ending in ("а", "у", "ом", "е"))
    return forms


def match_user_names(conn, peer_id: int, query: str, *, inflected=False) -> list[dict]:
    """Return directory matches only. Prefer exact names, preserve ambiguity.
    Optional declension matching is reserved for participant-oriented requests.
    """
    q = normalized_words(query)
    if not q:
        return []
    entries: dict[str, dict[int, str]] = {}
    derived: dict[str, dict[int, str]] = {}
    users = conn.execute("SELECT user_id,display_name FROM astra_users WHERE peer_id=?", (peer_id,)).fetchall()
    aliases = user_aliases(conn, peer_id, (row["user_id"] for row in users))
    tokens = q.split()
    for row in users:
        name = str(row["display_name"] or "")
        forms = aliases.get(row["user_id"], []) + ([name, name.split()[0]] if name.strip() else [])
        for form in forms:
            key = normalized_words(form)
            if len(key) < 2:
                continue
            uid = int(row["user_id"])
            if f" {key} " in f" {q} ":
                entries.setdefault(key, {})[uid] = name or form
            elif inflected:
                words = key.split()
                for index in range(len(tokens) - len(words) + 1):
                    span = tokens[index:index+len(words)]
                    if all(token in _name_word_forms(word) for word, token in zip(words, span)):
                        derived.setdefault(" ".join(span), {})[uid] = name or form
    # An exact spelling and an inflected spelling of another identity may
    # coincide. Preserve ambiguity rather than silently choosing a person.
    for key, candidates in derived.items():
        entries.setdefault(key, {}).update(candidates)
    matches = []
    spans = []
    for key, candidates in sorted(entries.items(), key=lambda item: (-len(item[0]), item[0])):
        hits = [(m.start(), m.end()) for m in re.finditer(r"(?<!\w)" + re.escape(key) + r"(?!\w)", q)]
        if all(any(a <= x and y <= b for a, b in spans) for x, y in hits):
            continue
        spans.extend(hits)
        matches.append({"name": key, "users": [
            {"id": uid, "display_name": display} for uid, display in sorted(candidates.items())
        ]})
    return matches[:12]


def period_statistics(conn, peer_id: int, start_at: int, end_at: int,
                      author_id: int | None = None) -> dict:
    """Exact counts of stored incoming records, not moderation activity scores."""
    args = (int(peer_id), int(start_at), int(end_at))
    where = "peer_id=? AND created_at>=? AND created_at<?"
    if author_id is not None:
        where += " AND author_id=?"
        args += (int(author_id),)
    row = conn.execute(f"""
        SELECT COUNT(*) AS messages, COUNT(DISTINCT author_id) AS participants,
               COUNT(CASE WHEN TRIM(text)<>'' THEN 1 END) AS text_messages,
               MIN(created_at) AS first_message_at, MAX(created_at) AS last_message_at
        FROM astra_messages WHERE {where}
    """, args).fetchone()
    voice = conn.execute(f"""
        SELECT COUNT(*) AS voice_messages FROM astra_messages m WHERE {where}
        AND EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(m.attachments_json)
                     THEN m.attachments_json ELSE '[]' END) a
                    WHERE CASE WHEN a.type='object' THEN json_extract(a.value,'$.type') END='audio_message')
    """, args).fetchone()
    top = conn.execute(f"""
        SELECT author_id, COUNT(*) AS messages FROM astra_messages
        WHERE {where} GROUP BY author_id ORDER BY messages DESC, author_id LIMIT 10
    """, args).fetchall()
    coverage = conn.execute("SELECT MIN(created_at) FROM astra_messages WHERE peer_id=?", (peer_id,)).fetchone()[0]
    return {**dict(row), **dict(voice), "top": [dict(item) for item in top],
            "archive_starts_at": coverage, "start_at": start_at, "end_at": end_at}


def record_public_reply(conn, *, outbox_id: int, run_id: int, peer_id: int,
                        message_id: int, cmid: int, body: str, published_at: int) -> bool:
    """Only called after VK confirms delivery; duplicate outbox retries are harmless."""
    if not (message_id > 0 or cmid > 0):
        return False
    run = conn.execute("""
        SELECT command,request_json FROM astra_ai_runs
        WHERE id=? AND peer_id=? AND status='done'
          AND CASE WHEN json_valid(request_json)
              THEN json_extract(request_json,'$.access') END IN ('admin','donut')
    """, (run_id, peer_id)).fetchone()
    if not run:
        return False
    request = json.loads(run["request_json"])
    query = str(request.get("query") or run["command"] or "")
    return bool(conn.execute("""
        INSERT OR IGNORE INTO astra_public_replies
        (outbox_id,run_id,peer_id,vk_message_id,cmid,body,search_text,published_at)
        VALUES (?,?,?,?,?,?,?,?)
    """, (outbox_id, run_id, peer_id, message_id or None, cmid or None, body,
          normalized_words(query + " " + body), published_at)).rowcount)


def recall_public_replies(conn, peer_id: int, query: str, now: int) -> str:
    """Recent confirmed public replies + keyword-relevant older replies, across users."""
    columns = """p.outbox_id,p.published_at,p.body,r.command,r.request_json,
                 COALESCE(u.display_name,'') AS name"""
    source = """FROM astra_public_replies p JOIN astra_ai_runs r ON r.id=p.run_id
                AND r.peer_id=p.peer_id
                LEFT JOIN astra_users u ON u.peer_id=p.peer_id AND u.user_id=r.requested_by"""
    recent = conn.execute(f"""SELECT {columns} {source}
        WHERE p.peer_id=? AND p.published_at>=? AND p.published_at<=?
        ORDER BY p.published_at DESC,p.outbox_id DESC LIMIT 8""", (peer_id, now - 3600, now)).fetchall()
    import astra_cortex
    stop_words = {"астра", "что", "как", "это", "мне", "тебе", "твой", "тебя", "про", "свои",
                  "свое", "почему", "скажи", "помнишь", "расскажи", "было", "сегодня", "чат", "чате"}
    terms = list(dict.fromkeys(w for w in normalized_words(query).split()
                              if len(w) >= 3 and w not in stop_words))[:8]
    rows = {row["outbox_id"]: row for row in recent}
    if terms:
        # Match exact terms and conservative Russian prefixes; rank by actual
        # lexical overlap rather than only recency.
        patterns = list(dict.fromkeys(
            pattern for term in terms for pattern in (
                f"% {term} %", f"% {astra_cortex.word_root(term)}%"
                if len(astra_cortex.word_root(term)) >= 5 else f"% {term} %")))
        criteria = " OR ".join("(' ' || p.search_text || ' ') LIKE ?" for _ in patterns)
        relevant = conn.execute(f"""SELECT {columns} {source}
            WHERE p.peer_id=? AND p.published_at<=? AND ({criteria})
            ORDER BY p.published_at DESC,p.outbox_id DESC LIMIT 60""", (peer_id, now, *patterns)).fetchall()
        older = sorted(relevant, key=lambda r: (
            astra_cortex.match_score(query, r["command"] + " " + r["body"]),
            r["published_at"], r["outbox_id"]), reverse=True)
        for row in older:
            if row["outbox_id"] not in rows and astra_cortex.match_score(query, row["command"] + " " + row["body"]):
                rows[row["outbox_id"]] = row
                if len(rows) >= len(recent) + 4:
                    break
    records = []
    for row in sorted(rows.values(), key=lambda r: (r["published_at"], r["outbox_id"])):
        request = json.loads(row["request_json"])
        record = {"published_at": row["published_at"], "author_of_question": row["name"] or "участник",
                  "question": str(request.get("query") or row["command"])[:160],
                  "astra_reply": row["body"][:850]}
        negative = conn.execute("""
            SELECT 1 FROM astra_reply_feedback f JOIN astra_public_replies p ON p.run_id=f.run_id
            AND p.peer_id=f.peer_id
            WHERE p.outbox_id=? AND f.rating=-1 LIMIT 1
        """, (row["outbox_id"],)).fetchone()
        if negative:
            record["negative_feedback_exists"] = True
        records.append(record)
    # Keep valid JSON instead of cutting through text/markup at the limit.
    while records:
        rendered = json.dumps(records, ensure_ascii=False)
        if len(rendered) <= 6000:
            return rendered
        # Prefer retaining the newest conversation and the oldest relevant hit.
        records.pop(1 if len(records) > 2 else 0)
    return ""


def record_request_charge(conn, run_id: int, user_id: int, day_key: str) -> None:
    conn.execute("INSERT INTO astra_request_charges(run_id,user_id,day_key) VALUES (?,?,?)",
                 (run_id, user_id, day_key))


def refund_request_charge(conn, run_id: int) -> bool:
    """Must be in the caller's atomic transaction with terminal failure update."""
    row = conn.execute("""
        SELECT c.user_id,c.day_key FROM astra_request_charges c
        JOIN astra_ai_runs r ON r.id=c.run_id AND r.requested_by=c.user_id
        WHERE c.run_id=? AND c.refunded_at IS NULL AND r.status IN ('queued','running','failed')
    """, (run_id,)).fetchone()
    if not row:
        return False
    # A unique charge is the idempotency key. Never refund today's counter for
    # a request accepted yesterday, or create/increment another user's quota.
    changed = conn.execute("""
        UPDATE astra_request_charges SET refunded_at=? WHERE run_id=? AND refunded_at IS NULL
    """, (int(time.time()), run_id)).rowcount
    if not changed:
        return False
    changed = conn.execute("""
        UPDATE daily_command_usage SET used=used-1
        WHERE user_id=? AND command='astra' AND day_key=? AND used>0
    """, (row["user_id"], row["day_key"])).rowcount
    if not changed:
        # If historical counter was purged/reset, do not claim a credit was restored.
        log.warning("ASTRA charge %s has no positive original counter", run_id)
    return bool(changed)
