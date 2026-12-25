"""Administrative text export from the existing ASTRA MEMORY archive."""
import io
import json
import re
from datetime import datetime, timedelta

import requests

import config
import database as db
import astra_memory

COMMAND = re.compile(r"^/история(?:\s+(.*))?$", re.IGNORECASE)
PERIOD = re.compile(r"^(?:(\d{2})\.(\d{2})(?:\.(\d{4}))?\s+)?([01]\d|2[0-3]):([0-5]\d)\s*[-–—]\s*([01]\d|2[0-3]):([0-5]\d)$")


def parse_period(argument, now):
    if argument.strip() == "24ч":
        return now - timedelta(hours=24), now
    match = PERIOD.fullmatch(argument.strip())
    if not match:
        raise ValueError("Формат: /история 13:45 - 16:00 или /история 28.11 13:45 - 16:00 или /история 24ч")
    day, month, year, h1, m1, h2, m2 = match.groups()
    base = (datetime(int(year or now.year), int(month), int(day), tzinfo=config.CHAT_TZ)
            if day else now.replace(hour=0, minute=0, second=0, microsecond=0))
    start = base.replace(hour=int(h1), minute=int(m1))
    end = base.replace(hour=int(h2), minute=int(m2))
    if end <= start:
        end += timedelta(days=1)
    if start >= now:
        raise ValueError("Начало периода находится в будущем.")
    return start, min(end, now)


def render_history(conn, start, end):
    with db._lock:
        rows = conn.execute(
            "SELECT * FROM astra_messages WHERE peer_id=? AND created_at>=? AND created_at<? "
            "ORDER BY created_at,id", (config.CHAT_PEER_ID, int(start.timestamp()), int(end.timestamp()))
        ).fetchall()
        rows = astra_memory._attach_transcripts(conn, rows)
    lines = ["ASTRA MEMORY | История чата", f"Период: {start:%d.%m.%Y %H:%M} — {end:%d.%m.%Y %H:%M}",
             f"Сообщений: {len(rows)}", ""]
    for row in rows:
        dt = datetime.fromtimestamp(row["created_at"], config.CHAT_TZ)
        lines.append(f"[{dt:%d.%m %H:%M:%S}] id{row['author_id']}")
        if row["reply_to_id"]:
            lines.append(f"Ответ на сообщение {row['reply_to_id']}")
        lines.append(row["text"])
        for attachment in json.loads(row["attachments_json"]):
            lines.append(f"[Вложение: {attachment.get('type', 'unknown')}]")
        if row["transcripts"]:
            lines.append("Расшифровка: " + row["transcripts"])
        lines.append("")
    return "\n".join(lines), len(rows)


def handle_command(conn, user_id, text, now):
    match = COMMAND.fullmatch(text.strip())
    if not match:
        return False
    if user_id not in config.ADMIN_IDS:
        return True
    try:
        start, end = parse_period(match.group(1) or "", datetime.fromtimestamp(now, config.CHAT_TZ))
        report, count = render_history(conn, start, end)
        if not count:
            raise ValueError("За этот период в архиве нет сообщений.")
        if len(report.encode("utf-8")) > 5_000_000:
            raise ValueError("Архив слишком велик. Выбери более короткий период.")
        db.enqueue(conn, "astra_history", {
            "peer_id": user_id, "filename": f"astra_history_{start:%Y-%m-%d_%H%M}_{end:%H%M}.txt",
            "report": report,
        })
    except ValueError as exc:
        db.enqueue(conn, "send", {"peer_id": user_id, "message": str(exc),
                   "temporary": False, "private_admin": True})
    return True


def send_document(vk, payload, random_id):
    user_id = payload["peer_id"]
    server = vk.docs.getMessagesUploadServer(type="doc", peer_id=user_id)
    response = requests.post(server["upload_url"],
                             files={"file": (payload["filename"], io.BytesIO(payload["report"].encode("utf-8")), "text/plain")},
                             timeout=40)
    response.raise_for_status()
    saved = vk.docs.save(file=response.json()["file"], title=payload["filename"])
    doc = saved["doc"] if isinstance(saved, dict) else saved[0]
    attachment = f"doc{doc['owner_id']}_{doc['id']}"
    if doc.get("access_key"):
        attachment += f"_{doc['access_key']}"
    return vk.messages.send(peer_ids=str(user_id), random_id=random_id,
                            message="📚 ASTRA MEMORY: история чата", attachment=attachment)
