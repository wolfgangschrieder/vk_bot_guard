"""ASTRA Logger: durable social-chat archive and private moderator exports."""
import io
import json
import logging
import re
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

log = logging.getLogger(__name__)
TIMEZONE = ZoneInfo("Europe/Moscow")
HISTORY_RE = re.compile(r"^/история(?:\\s+(.*))?$", re.IGNORECASE)
RANGE_RE = re.compile(r"^(?:(\\d{2})\\.(\\d{2})(?:\\.(\\d{4}))?\\s+)?([01]\\d|2[0-3]):([0-5]\\d)\\s*[-–—]\\s*([01]\\d|2[0-3]):([0-5]\\d)$")
RETENTION_DAYS = 90
MAX_EXPORT_HOURS = 24


def field(obj, name, default=None):
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def ensure_schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS astra_messages (
        peer_id INTEGER NOT NULL,
        identity TEXT NOT NULL,
        message_id INTEGER,
        cmid INTEGER,
        author_id INTEGER NOT NULL,
        created_at INTEGER NOT NULL,
        text TEXT NOT NULL DEFAULT '',
        reply_id INTEGER,
        attachments TEXT NOT NULL DEFAULT '[]',
        voice_transcript TEXT NOT NULL DEFAULT '',
        PRIMARY KEY(peer_id, identity)
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_astra_history ON astra_messages(peer_id, created_at)")


def voice_info(message):
    kinds = []
    transcripts = []
    for attachment in field(message, "attachments", []) or []:
        kind = field(attachment, "type", "")
        if kind:
            kinds.append(kind)
        if kind == "audio_message":
            payload = field(attachment, "audio_message", {}) or {}
            transcript = field(payload, "transcript", "") or ""
            if transcript.strip():
                transcripts.append(transcript.strip())
    return kinds, "\\n".join(transcripts)


def archive(conn, message, peer_id):
    author = int(field(message, "from_id", 0) or 0)
    if author <= 0 or field(message, "out", 0) or field(message, "action"):
        return
    mid = int(field(message, "id", 0) or 0)
    cmid = int(field(message, "conversation_message_id", 0) or 0)
    if not mid and not cmid:
        log.warning("ASTRA Logger: message without stable id, skipped")
        return
    identity = f"id:{mid}" if mid else f"cmid:{cmid}"
    kinds, transcript = voice_info(message)
    reply = field(message, "reply_message", {}) or {}
    reply_id = int(field(reply, "id", 0) or field(reply, "conversation_message_id", 0) or 0)
    conn.execute("""INSERT INTO astra_messages
        (peer_id, identity, message_id, cmid, author_id, created_at, text, reply_id, attachments, voice_transcript)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(peer_id, identity) DO UPDATE SET
        text=excluded.text, attachments=excluded.attachments,
        voice_transcript=CASE WHEN excluded.voice_transcript != '' THEN excluded.voice_transcript ELSE astra_messages.voice_transcript END""",
        (peer_id, identity, mid, cmid, author,
         int(field(message, "date", 0) or time.time()),
         str(field(message, "text", "") or ""), reply_id,
         json.dumps(kinds, ensure_ascii=False), transcript))


def parse_period(argument, now=None):
    now = now or datetime.now(TIMEZONE)
    argument = argument.strip()
    if argument == "24ч":
        return now - timedelta(hours=24), now
    match = RANGE_RE.fullmatch(argument)
    if not match:
        raise ValueError("Формат: /история 13:45 - 16:00 или /история 28.11 13:45 - 16:00 или /история 24ч")
    day, month, year, h1, m1, h2, m2 = match.groups()
    if day:
        year = int(year or now.year)
        base = datetime(year, int(month), int(day), tzinfo=TIMEZONE)
    else:
        base = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start = base.replace(hour=int(h1), minute=int(m1))
    end = base.replace(hour=int(h2), minute=int(m2))
    if end <= start:
        end += timedelta(days=1)
    if end - start > timedelta(hours=MAX_EXPORT_HOURS):
        raise ValueError("Максимальный период выгрузки — 24 часа.")
    if start > now:
        raise ValueError("Начало периода находится в будущем.")
    if end > now:
        end = now
    if start < now - timedelta(days=RETENTION_DAYS):
        raise ValueError("Архив хранится 90 дней.")
    return start, end


def render_history(conn, peer_id, start, end, name_lookup=None):
    rows = conn.execute("""SELECT * FROM astra_messages
        WHERE peer_id=? AND created_at>=? AND created_at<?
        ORDER BY created_at, rowid""",
        (peer_id, int(start.timestamp()), int(end.timestamp()))).fetchall()
    names = name_lookup(set(row["author_id"] for row in rows)) if name_lookup and rows else {}
    lines = ["ASTRA LOGGER | Знакомства Волгоград",
             f"Период: {start:%d.%m.%Y %H:%M} — {end:%d.%m.%Y %H:%M} (МСК)",
             f"Сообщений: {len(rows)} | Участников: {len(set(r['author_id'] for r in rows))}", ""]
    for row in rows:
        timestamp = datetime.fromtimestamp(row["created_at"], TIMEZONE)
        name = names.get(row["author_id"], f"id{row['author_id']}") if names else f"id{row['author_id']}"
        lines.append(f"[{timestamp:%d.%m %H:%M:%S}] {name} (id{row['author_id']})")
        if row["reply_id"]:
            lines.append(f"↳ Ответ на сообщение {row['reply_id']}")
        if row["text"]:
            lines.append(row["text"])
        kinds = json.loads(row["attachments"])
        for kind in kinds:
            lines.append(f"[Вложение: {kind}]")
        if "audio_message" in kinds:
            lines.append("Расшифровка: " + (row["voice_transcript"] or "недоступна через VK API"))
        lines.append("")
    return "\\n".join(lines), len(rows)


def send_private_document(vk, user_id, filename, text):
    """Upload a document to the bot community and deliver only to requester's DM."""
    server = vk.docs.getMessagesUploadServer(type="doc", peer_id=user_id)
    upload_url = server["upload_url"]
    payload = io.BytesIO(text.encode("utf-8"))
    response = requests.post(upload_url, files={"file": (filename, payload, "text/plain")}, timeout=40)
    response.raise_for_status()
    file_token = response.json().get("file")
    if not file_token:
        raise RuntimeError("VK did not return a document upload token")
    saved = vk.docs.save(file=file_token, title=filename)
    doc = saved["doc"] if isinstance(saved, dict) and "doc" in saved else saved[0]
    attachment = f"doc{doc['owner_id']}_{doc['id']}"
    if doc.get("access_key"):
        attachment += f"_{doc['access_key']}"
    vk.messages.send(peer_id=user_id, random_id=0, message="📚 ASTRA Logger: история чата", attachment=attachment)


def cleanup(conn, now=None):
    threshold = int((now or time.time()) - RETENTION_DAYS * 86400)
    conn.execute("DELETE FROM astra_messages WHERE created_at < ?", (threshold,))
