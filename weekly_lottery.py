"""Weekly ASTRA lottery: one earned ticket per member and idempotent Don Premium prizes."""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, time, timedelta

import config
import database as db

MESSAGES_FOR_TICKET = 1000
MAX_MESSAGES_PER_HOUR = 30
MIN_TEXT_LENGTH = 3
PREMIUM_PRIZE_SECONDS = 3 * 24 * 60 * 60


def ensure_schema(conn) -> None:
    """Create lottery-owned tables without altering existing bot tables."""
    with db.atomic(conn):
        conn.execute("""
            CREATE TABLE IF NOT EXISTS weekly_lottery_periods (
                period_key TEXT PRIMARY KEY,
                starts_at INTEGER NOT NULL,
                closes_at INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                created_at INTEGER NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS weekly_lottery_activity (
                period_key TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                messages INTEGER NOT NULL DEFAULT 0,
                last_text_hash TEXT NOT NULL DEFAULT '',
                hour_window_start INTEGER NOT NULL DEFAULT 0,
                hour_count INTEGER NOT NULL DEFAULT 0,
                ticket_issued_at INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (period_key, user_id)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS weekly_lottery_draws (
                period_key TEXT PRIMARY KEY,
                winner_id INTEGER NOT NULL DEFAULT 0,
                ticket_count INTEGER NOT NULL DEFAULT 0,
                prize_until INTEGER NOT NULL DEFAULT 0,
                drawn_at INTEGER NOT NULL,
                announced_at INTEGER NOT NULL DEFAULT 0,
                prize_type TEXT NOT NULL DEFAULT 'premium'
            )
        """)
        draw_columns = {row["name"] for row in conn.execute("PRAGMA table_info(weekly_lottery_draws)")}
        if "prize_type" not in draw_columns:
            conn.execute("ALTER TABLE weekly_lottery_draws ADD COLUMN prize_type TEXT NOT NULL DEFAULT 'premium'")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS weekly_lottery_bonus_mutes (
                period_key TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                available_from INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                used_at INTEGER NOT NULL DEFAULT 0,
                target_id INTEGER NOT NULL DEFAULT 0
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS weekly_lottery_ticket_lookup "
            "ON weekly_lottery_activity(period_key, ticket_issued_at, user_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS weekly_lottery_pending_draws "
            "ON weekly_lottery_draws(announced_at, drawn_at)"
        )


def period_bounds(timestamp: int) -> tuple[str, int, int]:
    local = datetime.fromtimestamp(int(timestamp), config.CHAT_TZ)
    monday = local.date() - timedelta(days=local.weekday())
    starts = datetime.combine(monday, time.min, config.CHAT_TZ)
    closes = datetime.combine(monday + timedelta(days=6), time(hour=21), config.CHAT_TZ)
    return monday.isoformat(), int(starts.timestamp()), int(closes.timestamp())


def ensure_period(conn, timestamp: int) -> str:
    ensure_schema(conn)
    key, starts_at, closes_at = period_bounds(timestamp)
    with db.atomic(conn):
        conn.execute(
            "INSERT OR IGNORE INTO weekly_lottery_periods"
            "(period_key, starts_at, closes_at, status, created_at) "
            "VALUES (?, ?, ?, 'open', ?)",
            (key, starts_at, closes_at, int(timestamp)),
        )
    return key


def record_message(conn, user_id: int, text: str, timestamp: int) -> bool:
    """Count one eligible text message. Return True only when a ticket is issued."""
    timestamp = int(timestamp)
    text = str(text or "").strip()
    if len(text) < MIN_TEXT_LENGTH or text.startswith("/"):
        return False
    normalized = " ".join(text.split()).casefold()
    if len(normalized) < MIN_TEXT_LENGTH:
        return False
    key, starts_at, closes_at = period_bounds(timestamp)
    if timestamp < starts_at or timestamp >= closes_at:
        return False
    ensure_schema(conn)
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    with db.atomic(conn):
        conn.execute(
            "INSERT OR IGNORE INTO weekly_lottery_periods"
            "(period_key, starts_at, closes_at, status, created_at) "
            "VALUES (?, ?, ?, 'open', ?)",
            (key, starts_at, closes_at, timestamp),
        )
        period = conn.execute(
            "SELECT status FROM weekly_lottery_periods WHERE period_key = ?", (key,)
        ).fetchone()
        if not period or period["status"] != "open":
            return False
        row = conn.execute(
            "SELECT messages, last_text_hash, hour_window_start, hour_count, ticket_issued_at "
            "FROM weekly_lottery_activity WHERE period_key = ? AND user_id = ?",
            (key, int(user_id)),
        ).fetchone()
        if row and row["last_text_hash"] == digest:
            return False
        if row:
            window_start = int(row["hour_window_start"] or timestamp)
            hour_count = int(row["hour_count"] or 0)
            if timestamp < window_start or timestamp - window_start >= 3600:
                window_start, hour_count = timestamp, 0
            if hour_count >= MAX_MESSAGES_PER_HOUR:
                return False
            count = int(row["messages"]) + 1
            ticket_issued_at = int(row["ticket_issued_at"] or 0)
            conn.execute(
                "UPDATE weekly_lottery_activity SET messages = ?, last_text_hash = ?, "
                "hour_window_start = ?, hour_count = ?, ticket_issued_at = ? "
                "WHERE period_key = ? AND user_id = ?",
                (count, digest, window_start, hour_count + 1,
                 ticket_issued_at or (timestamp if count >= MESSAGES_FOR_TICKET else 0),
                 key, int(user_id)),
            )
        else:
            count = 1
            conn.execute(
                "INSERT INTO weekly_lottery_activity"
                "(period_key, user_id, messages, last_text_hash, hour_window_start, "
                "hour_count, ticket_issued_at) VALUES (?, ?, 1, ?, ?, 1, 0)",
                (key, int(user_id), digest, timestamp),
            )
        return count == MESSAGES_FOR_TICKET


def user_status(conn, user_id: int, timestamp: int) -> dict:
    key = ensure_period(conn, timestamp)
    _, starts_at, closes_at = period_bounds(timestamp)
    with db.atomic(conn):
        row = conn.execute(
            "SELECT messages, ticket_issued_at FROM weekly_lottery_activity "
            "WHERE period_key = ? AND user_id = ?",
            (key, int(user_id)),
        ).fetchone()
    messages = int(row["messages"]) if row else 0
    ticket = bool(row and int(row["ticket_issued_at"] or 0))
    return {
        "period_key": key,
        "starts_at": starts_at,
        "closes_at": closes_at,
        "messages": messages,
        "remaining": max(0, MESSAGES_FOR_TICKET - messages),
        "ticket": ticket,
        "closed": int(timestamp) >= closes_at,
    }


def ticket_holders(conn, timestamp: int) -> list[dict]:
    key = ensure_period(conn, timestamp)
    with db.atomic(conn):
        rows = conn.execute(
            "SELECT user_id, messages, ticket_issued_at FROM weekly_lottery_activity "
            "WHERE period_key = ? AND ticket_issued_at > 0 ORDER BY ticket_issued_at, user_id",
            (key,),
        ).fetchall()
    return [dict(row) for row in rows]


def has_won(conn, user_id: int) -> bool:
    ensure_schema(conn)
    with db.atomic(conn):
        row = conn.execute(
            "SELECT 1 FROM weekly_lottery_draws WHERE winner_id = ? LIMIT 1",
            (int(user_id),),
        ).fetchone()
    return row is not None


def settle_due_periods(conn, timestamp: int) -> int:
    """Close every due period and award its prize once, inside one SQLite transaction."""
    ensure_schema(conn)
    settled = 0
    with db.atomic(conn):
        due = conn.execute(
            "SELECT period_key, starts_at FROM weekly_lottery_periods "
            "WHERE status = 'open' AND closes_at <= ? ORDER BY closes_at",
            (int(timestamp),),
        ).fetchall()
        for item in due:
            key = item["period_key"]
            existing = conn.execute(
                "SELECT 1 FROM weekly_lottery_draws WHERE period_key = ?", (key,)
            ).fetchone()
            if existing:
                conn.execute(
                    "UPDATE weekly_lottery_periods SET status = 'drawn' WHERE period_key = ?",
                    (key,),
                )
                continue
            tickets = conn.execute(
                "SELECT user_id FROM weekly_lottery_activity "
                "WHERE period_key = ? AND ticket_issued_at > 0 ORDER BY user_id",
                (key,),
            ).fetchall()
            winner_id = secrets.choice([int(row["user_id"]) for row in tickets]) if tickets else 0
            prize_until = 0
            prize_type = "none" if not winner_id else "premium"
            premium = None
            if winner_id:
                premium = conn.execute(
                    "SELECT active, manual_until FROM premium_subscriptions WHERE user_id = ?",
                    (winner_id,),
                ).fetchone()
            # Only an active VK Donut subscription receives the alternative mute.
            # Manually granted premium remains eligible for the regular 3-day extension.
            if winner_id and premium and bool(premium["active"]):
                prize_type = "bonus_mute"
                period_start = int(item["starts_at"])
                conn.execute(
                    "INSERT INTO weekly_lottery_bonus_mutes"
                    "(period_key, user_id, available_from, expires_at, used_at, target_id) "
                    "VALUES (?, ?, ?, ?, 0, 0)",
                    (key, winner_id, period_start + 7 * 86400, period_start + 14 * 86400),
                )
            elif winner_id:
                current_until = int(premium["manual_until"] or 0) if premium else 0
                prize_until = max(int(timestamp), current_until) + PREMIUM_PRIZE_SECONDS
                conn.execute(
                    "INSERT INTO premium_subscriptions(user_id, manual_until, updated_at) "
                    "VALUES (?, ?, ?) ON CONFLICT(user_id) DO UPDATE SET "
                    "manual_until = excluded.manual_until, updated_at = excluded.updated_at",
                    (winner_id, prize_until, int(timestamp)),
                )
            conn.execute(
                "INSERT INTO weekly_lottery_draws"
                "(period_key, winner_id, ticket_count, prize_until, drawn_at, announced_at, prize_type) "
                "VALUES (?, ?, ?, ?, ?, 0, ?)",
                (key, winner_id, len(tickets), prize_until, int(timestamp), prize_type),
            )
            conn.execute(
                "UPDATE weekly_lottery_periods SET status = 'drawn' WHERE period_key = ?",
                (key,),
            )
            settled += 1
    return settled


def pending_announcements(conn) -> list[dict]:
    ensure_schema(conn)
    with db.atomic(conn):
        rows = conn.execute(
            "SELECT period_key, winner_id, ticket_count, prize_until, drawn_at, prize_type "
            "FROM weekly_lottery_draws WHERE announced_at = 0 ORDER BY drawn_at, period_key"
        ).fetchall()
    return [dict(row) for row in rows]



def bonus_mute_status(conn, user_id: int, timestamp: int) -> dict | None:
    """Return the most recent lottery mute entitlement and its current state."""
    ensure_schema(conn)
    with db.atomic(conn):
        row = conn.execute(
            "SELECT period_key, user_id, available_from, expires_at, used_at, target_id "
            "FROM weekly_lottery_bonus_mutes WHERE user_id = ? "
            "ORDER BY available_from DESC LIMIT 1",
            (int(user_id),),
        ).fetchone()
    if row is None:
        return None
    result = dict(row)
    result["used"] = int(result["used_at"] or 0) > 0
    result["available"] = int(result["available_from"]) <= int(timestamp) < int(result["expires_at"])
    result["expired"] = int(timestamp) >= int(result["expires_at"])
    return result


def consume_bonus_mute(conn, period_key: str, user_id: int, target_id: int, timestamp: int) -> bool:
    """Spend a bonus mute only while it is valid and still unused."""
    ensure_schema(conn)
    with db.atomic(conn):
        cursor = conn.execute(
            "UPDATE weekly_lottery_bonus_mutes SET used_at = ?, target_id = ? "
            "WHERE period_key = ? AND user_id = ? AND used_at = 0 "
            "AND available_from <= ? AND expires_at > ?",
            (int(timestamp), int(target_id), str(period_key), int(user_id),
             int(timestamp), int(timestamp)),
        )
        return cursor.rowcount == 1


def mark_announced(conn, period_key: str, timestamp: int) -> None:
    ensure_schema(conn)
    with db.atomic(conn):
        conn.execute(
            "UPDATE weekly_lottery_draws SET announced_at = ? "
            "WHERE period_key = ? AND announced_at = 0",
            (int(timestamp), str(period_key)),
        )


def next_draw(timestamp: int) -> datetime:
    local = datetime.fromtimestamp(int(timestamp), config.CHAT_TZ)
    monday = local.date() - timedelta(days=local.weekday())
    draw = datetime.combine(monday + timedelta(days=6), time(hour=21), config.CHAT_TZ)
    if local >= draw:
        draw += timedelta(days=7)
    return draw
