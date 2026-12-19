"""Optional voice transcription worker for ASTRA MEMORY.

Audio is sent to OpenAI only when ASTRA_STT_ENABLED=true and a key is configured.
VK-provided transcripts are stored by astra_memory without any external request.
"""
from __future__ import annotations

import logging
import os
import threading
from urllib.parse import urlparse

import requests

import astra_memory
import database as db

log = logging.getLogger(__name__)
_LOCK = threading.Lock()
_ACTIVE: set[tuple[int, str, int]] = set()
_ALLOWED_SUFFIXES = (".vk.com", ".vkuseraudio.net", ".userapi.com", ".vkuseraudio.com", ".mycdn.me")


def _get(obj, key, default=None):
    if isinstance(obj, dict):
        return obj.get(key, default)
    try:
        return obj.get(key, default)
    except Exception:
        return getattr(obj, key, default)


def _enabled() -> bool:
    enabled = os.getenv("ASTRA_STT_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
    return enabled and bool((os.getenv("ASTRA_STT_API_KEY") or os.getenv("OPENAI_API_KEY") or "").strip())


def _voice_urls(message) -> list[tuple[int, str]]:
    result = []
    attachments = _get(message, "attachments", []) or []
    for index, attachment in enumerate(attachments):
        if str(_get(attachment, "type", "") or "") != "audio_message":
            continue
        audio = _get(attachment, "audio_message", {}) or {}
        if str(_get(audio, "transcript", "") or "").strip():
            continue
        for key in ("link_mp3", "link_ogg"):
            url = str(_get(audio, key, "") or "").strip()
            if url:
                result.append((index, url))
                break
    return result


def _allowed_audio_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        return parsed.scheme == "https" and any(host == suffix.lstrip(".") or host.endswith(suffix)
                                                for suffix in _ALLOWED_SUFFIXES)
    except Exception:
        return False


def _transcribe(peer_id: int, identity: str, attachment_index: int, url: str) -> None:
    conn = None
    try:
        if not _allowed_audio_url(url):
            raise RuntimeError("VK audio URL host is not in the transcription allowlist.")
        api_key = (os.getenv("ASTRA_STT_API_KEY") or os.getenv("OPENAI_API_KEY") or "").strip()
        audio = requests.get(url, timeout=(10, 45))
        audio.raise_for_status()
        if len(audio.content) > 25 * 1024 * 1024:
            raise RuntimeError("Voice message exceeds the 25 MB transcription limit.")
        content_type = audio.headers.get("Content-Type", "audio/ogg").split(";")[0]
        extension = "mp3" if "mpeg" in content_type or url.lower().split("?")[0].endswith(".mp3") else "ogg"
        model = os.getenv("ASTRA_STT_MODEL", "gpt-4o-mini-transcribe").strip()
        response = requests.post(
            os.getenv("ASTRA_STT_API_URL", "https://api.openai.com/v1/audio/transcriptions").strip(),
            headers={"Authorization": f"Bearer {api_key}"},
            data={"model": model, "language": "ru"},
            files={"file": (f"voice.{extension}", audio.content, content_type)},
            timeout=(10, 120),
        )
        response.raise_for_status()
        transcript = str(response.json().get("text", "") or "").strip()
        if not transcript:
            raise RuntimeError("Speech recognition returned an empty transcript.")
        conn = db.connect()
        astra_memory.save_transcript(conn, peer_id, identity, attachment_index,
                                     transcript, "openai", "ru")
        conn.commit()
        log.info("ASTRA STT transcript saved: peer=%s identity=%s attachment=%s",
                 peer_id, identity, attachment_index)
    except Exception as exc:
        log.warning("ASTRA STT failed: peer=%s identity=%s: %s", peer_id, identity, exc)
        try:
            if conn is None:
                conn = db.connect()
            conn.execute("""
                UPDATE astra_transcripts SET status='failed', error=?, updated_at=strftime('%s','now')
                WHERE peer_id=? AND message_identity=? AND attachment_index=?
            """, (str(exc)[:1000], peer_id, identity, attachment_index))
            conn.commit()
        except Exception:
            log.exception("ASTRA STT could not persist failure state")
    finally:
        if conn is not None:
            conn.close()
        with _LOCK:
            _ACTIVE.discard((peer_id, identity, attachment_index))


def schedule(message, peer_id: int, identity: str) -> None:
    if not _enabled():
        return
    for attachment_index, url in _voice_urls(message):
        key = (int(peer_id), str(identity), int(attachment_index))
        with _LOCK:
            if key in _ACTIVE:
                continue
            _ACTIVE.add(key)
        thread = threading.Thread(
            target=_transcribe, args=(key[0], key[1], key[2], url),
            name=f"astra-stt-{peer_id}-{attachment_index}", daemon=True,
        )
        thread.start()
