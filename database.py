import calendar
import json
from contextlib import closing, contextmanager
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

import config
import astra_memory
import astra_news
import astra_daily_quote

_lock = threading.RLock()
SCHEMA_VERSION = 23


class Connection(sqlite3.Connection):
    atomic_depth = 0

    def commit(self):
        if not self.atomic_depth:
            with _lock:
                try:
                    super().commit()
                except BaseException:
                    super().rollback()
                    raise


@contextmanager
def atomic(conn):
    """Serialize shared-connection access and commit all local effects together."""
    with _lock:
        if conn.atomic_depth:
            yield
            return
        if conn.in_transaction:
            conn.rollback()
        conn.execute("BEGIN IMMEDIATE")
        conn.atomic_depth = 1
        try:
            yield
            sqlite3.Connection.commit(conn)
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.atomic_depth = 0


def connect(db_path: str | None = None) -> sqlite3.Connection:
    path = db_path or str(config.DB_PATH)
    existed = Path(path).exists()
    conn = sqlite3.connect(path, check_same_thread=False, factory=Connection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 15000")
    try:
        with _lock:
            conn.execute("PRAGMA journal_mode = WAL")
            _ensure_schema(conn, path if existed else None)
            astra_memory.ensure_schema(conn)
            astra_news.ensure_schema(conn)
            astra_daily_quote.ensure_schema(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def _backup_before_migration(path: str) -> None:
    source = Path(path)
    backup_dir = source.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = f"{time.strftime('%Y%m%d_%H%M%S')}_{time.time_ns()}"
    destination = backup_dir / f"{source.stem}_{stamp}.db"
    with closing(sqlite3.connect(source)) as reader, closing(sqlite3.connect(destination)) as writer:
        reader.backup(writer)


def _ensure_schema(conn: sqlite3.Connection, db_path: str | None = None) -> None:
    with atomic(conn):
        migration_table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
        ).fetchone()

        if migration_table:
            row = conn.execute(
                "SELECT MAX(version) AS version FROM schema_migrations"
            ).fetchone()
            current = int((row["version"] if row else 0) or 0)
        else:
            current = 0

        if current > SCHEMA_VERSION:
            raise RuntimeError("База создана более новой версией бота; обновите код.")

        if db_path and current < SCHEMA_VERSION:
            _backup_before_migration(db_path)

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER NOT NULL,
                peer_id INTEGER NOT NULL,
                last_message_time INTEGER NOT NULL DEFAULT 0,
                warnings INTEGER NOT NULL DEFAULT 0,
                mute_until INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (user_id, peer_id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at INTEGER NOT NULL
            )
            """
        )

        if current == 0:
            conn.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                (1, int(time.time())),
            )
            current = 1

        if current < 2:
            _migration_2(conn)
            conn.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                (2, int(time.time())),
            )
            current = 2

        if current < 3:
            _migration_3(conn)
            conn.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                (3, int(time.time())),
            )
            current = 3

        if current < 4:
            _migration_4(conn)
            conn.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                (4, int(time.time())),
            )
            current = 4

        # Repair databases created by the previous migration path: schema
        # version 4 could exist even though migration 3 was skipped.
        _migration_3(conn)

        if current < 5:
            _migration_5(conn)
            conn.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                (5, int(time.time())),
            )

        if current < 6:
            _migration_6(conn)
            conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                         (6, int(time.time())))

        if current < 7:
            _migration_7(conn)
            conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                         (7, int(time.time())))
            current = 7

        if current < 8:
            _migration_8(conn)
            conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                         (8, int(time.time())))
            current = 8

        if current < 9:
            _migration_9(conn)
            conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                         (9, int(time.time())))
            current = 9

        if current < 10:
            _migration_10(conn)
            conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                         (10, int(time.time())))
            current = 10

        if current < 11:
            _migration_11(conn)
            conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                         (11, int(time.time())))
            current = 11

        if current < 12:
            _migration_12(conn)
            conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                         (12, int(time.time())))
            current = 12

        if current < 13:
            _migration_13(conn)
            conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                         (13, int(time.time())))
            current = 13

        if current < 14:
            _migration_14(conn)
            conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                         (14, int(time.time())))
            current = 14

        if current < 15:
            _migration_15(conn)
            conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                         (15, int(time.time())))
            current = 15

        if current < 16:
            _migration_16(conn)
            conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                         (16, int(time.time())))
            current = 16

        if current < 17:
            _migration_17(conn)
            conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                         (17, int(time.time())))
            current = 17

        if current < 18:
            _migration_18(conn)
            conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                         (18, int(time.time())))
            current = 18

        if current < 19:
            _migration_19(conn)
            conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                         (19, int(time.time())))
            current = 19

        if current < 20:
            _migration_20(conn)
            conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                         (20, int(time.time())))
            current = 20

        if current < 21:
            _migration_21(conn)
            conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                         (21, int(time.time())))
            current = 21

        if current < 22:
            _migration_22(conn)
            conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                         (22, int(time.time())))
            current = 22

        if current < 23:
            _migration_23(conn)
            conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                         (23, int(time.time())))

        conn.commit()


def _migration_2(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS daily_user_stats (
            stat_date TEXT NOT NULL,
            user_id INTEGER NOT NULL,
            messages INTEGER NOT NULL DEFAULT 0,
            mutes INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (stat_date, user_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS daily_stats (
            stat_date TEXT PRIMARY KEY,
            messages INTEGER NOT NULL DEFAULT 0,
            mutes INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS king_history (
            stat_date TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            messages INTEGER NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS reputation_votes (
            giver_id INTEGER NOT NULL,
            receiver_id INTEGER NOT NULL,
            week_key TEXT NOT NULL,
            value INTEGER NOT NULL CHECK(value IN (-1, 1)),
            created_at INTEGER NOT NULL,
            PRIMARY KEY (giver_id, week_key)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS command_cooldowns (
            user_id INTEGER NOT NULL,
            command TEXT NOT NULL,
            target_user_id INTEGER NOT NULL DEFAULT 0,
            last_used_at INTEGER NOT NULL,
            PRIMARY KEY (user_id, command, target_user_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS bot_messages (
            message_id INTEGER PRIMARY KEY,
            peer_id INTEGER NOT NULL,
            delete_at INTEGER NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS scheduler_state (
            event_key TEXT PRIMARY KEY,
            created_at INTEGER NOT NULL
        )
        """
    )


def _migration_3(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS processed_messages (
            peer_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            processed_at INTEGER NOT NULL,
            PRIMARY KEY (peer_id, message_id)
        )
        """
    )


def _migration_4(conn: sqlite3.Connection) -> None:
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(daily_stats)")}
    for column in ("photos", "videos", "music", "voices"):
        if column not in existing:
            conn.execute(
            f"ALTER TABLE daily_stats ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0"
            )


def _migration_5(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS inbox (
        event_key TEXT PRIMARY KEY, payload TEXT NOT NULL,
        created_at INTEGER NOT NULL, done_at INTEGER NOT NULL DEFAULT 0,
        attempts INTEGER NOT NULL DEFAULT 0, next_attempt INTEGER NOT NULL DEFAULT 0
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS outbox (
        id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
        payload TEXT NOT NULL, created_at INTEGER NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0, next_attempt INTEGER NOT NULL DEFAULT 0,
        done_at INTEGER NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT ''
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS outbox_due ON outbox(done_at, next_attempt)")
    conn.execute("CREATE INDEX IF NOT EXISTS inbox_due ON inbox(done_at, next_attempt)")
    conn.execute("CREATE INDEX IF NOT EXISTS processed_age ON processed_messages(processed_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS bot_messages_due ON bot_messages(delete_at)")
    # Historical mute aggregates cannot be assigned to a chat reliably.
    # Keep them intact; new reports use the chat-scoped table below.
    conn.execute("""CREATE TABLE IF NOT EXISTS chat_mute_stats (
        stat_date TEXT NOT NULL, peer_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
        mutes INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(stat_date, peer_id, user_id)
    )""")


def _migration_6(conn):
    columns = {row['name'] for row in conn.execute('PRAGMA table_info(outbox)')}
    if 'status' not in columns:
        conn.execute("ALTER TABLE outbox ADD COLUMN status TEXT NOT NULL DEFAULT 'pending'")
    conn.execute("UPDATE outbox SET status = 'done' WHERE done_at > 0")
    conn.execute("CREATE INDEX IF NOT EXISTS outbox_status_due ON outbox(status, next_attempt, id)")
    conn.execute("""CREATE TABLE IF NOT EXISTS cleanup_tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT, peer_id INTEGER NOT NULL,
        message_id INTEGER NOT NULL DEFAULT 0, cmid INTEGER NOT NULL DEFAULT 0,
        delete_at INTEGER NOT NULL,
        UNIQUE(peer_id, message_id, cmid)
    )""")


def _migration_7(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS chat_blacklist (
        user_id INTEGER PRIMARY KEY,
        added_by INTEGER NOT NULL,
        added_at INTEGER NOT NULL
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS chat_blacklist_added_at ON chat_blacklist(added_at)")


def _migration_8(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS spam_sticker_streak (
        peer_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        sticker_key TEXT NOT NULL,
        streak INTEGER NOT NULL DEFAULT 1,
        last_at INTEGER NOT NULL,
        PRIMARY KEY (peer_id, user_id)
    )""")


def _migration_9(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS chat_stat_records (
        metric TEXT PRIMARY KEY,
        record_value REAL NOT NULL,
        stat_date TEXT NOT NULL
    )""")

    active = conn.execute(
        "SELECT stat_date, COUNT(*) AS value FROM daily_user_stats "
        "WHERE messages > 0 GROUP BY stat_date ORDER BY stat_date"
    ).fetchall()
    if active:
        best_active = max(active, key=lambda row: int(row["value"]))
        conn.execute(
            "INSERT INTO chat_stat_records(metric, record_value, stat_date) VALUES (?, ?, ?)",
            ("active_users", int(best_active["value"]), best_active["stat_date"]),
        )

    daily_rows = conn.execute(
        "SELECT stat_date, messages FROM daily_stats ORDER BY stat_date"
    ).fetchall()
    messages_by_date = {row["stat_date"]: int(row["messages"] or 0) for row in daily_rows}
    best_activity = None
    for row in daily_rows:
        current_date = date.fromisoformat(row["stat_date"])
        previous_messages = sum(
            messages_by_date.get((current_date - timedelta(days=offset)).isoformat(), 0)
            for offset in range(1, 8)
        )
        if previous_messages <= 0:
            continue
        activity = round(int(row["messages"] or 0) * 700 / previous_messages)
        if best_activity is None or activity > best_activity["value"]:
            best_activity = {"value": activity, "stat_date": row["stat_date"]}
    if best_activity is not None:
        conn.execute(
            "INSERT INTO chat_stat_records(metric, record_value, stat_date) VALUES (?, ?, ?)",
            ("activity_percent", best_activity["value"], best_activity["stat_date"]),
        )


def _migration_10(conn):
    """Replace the relative activity record with the all-time daily message high."""
    best_messages = conn.execute(
        "SELECT stat_date, messages FROM daily_stats WHERE messages > 0 "
        "ORDER BY messages DESC, stat_date ASC LIMIT 1"
    ).fetchone()
    conn.execute("DELETE FROM chat_stat_records WHERE metric = 'activity_percent'")
    if best_messages:
        conn.execute(
            "INSERT INTO chat_stat_records(metric, record_value, stat_date) VALUES (?, ?, ?) "
            "ON CONFLICT(metric) DO UPDATE SET record_value = excluded.record_value, "
            "stat_date = excluded.stat_date",
            ("daily_messages", int(best_messages["messages"]), best_messages["stat_date"]),
        )


def _migration_11(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS premium_subscriptions (
        user_id INTEGER PRIMARY KEY,
        active INTEGER NOT NULL DEFAULT 0,
        cancelled INTEGER NOT NULL DEFAULT 0,
        amount_rub INTEGER NOT NULL DEFAULT 0,
        updated_at INTEGER NOT NULL DEFAULT 0,
        last_event_id TEXT NOT NULL DEFAULT ''
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS processed_donut_events (
        event_id TEXT PRIMARY KEY,
        event_type TEXT NOT NULL,
        processed_at INTEGER NOT NULL
    )""")


def _migration_12(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS user_characteristics (
        user_id INTEGER NOT NULL,
        trait_key TEXT NOT NULL,
        score INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(user_id, trait_key)
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS characteristic_gives (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        giver_id INTEGER NOT NULL,
        target_id INTEGER NOT NULL,
        trait_key TEXT NOT NULL,
        delta INTEGER NOT NULL CHECK(delta IN (-1, 1)),
        week_key TEXT NOT NULL,
        day_key TEXT NOT NULL,
        created_at INTEGER NOT NULL
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS characteristic_giver_week "
                 "ON characteristic_gives(giver_id, week_key)")
    conn.execute("CREATE INDEX IF NOT EXISTS characteristic_giver_day "
                 "ON characteristic_gives(giver_id, day_key)")
    conn.execute("CREATE INDEX IF NOT EXISTS characteristic_pair_week "
                 "ON characteristic_gives(giver_id, target_id, week_key)")
    conn.execute("""CREATE TABLE IF NOT EXISTS profile_view_usage (
        user_id INTEGER NOT NULL,
        day_key TEXT NOT NULL,
        view_type TEXT NOT NULL CHECK(view_type IN ('self', 'other')),
        used INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(user_id, day_key, view_type)
    )""")


def _migration_13(conn):
    # Premium members may vote for two different people in a week. Rebuild the
    # old one-row-per-giver/week table so both votes can be retained.
    conn.execute("ALTER TABLE reputation_votes RENAME TO reputation_votes_v12")
    conn.execute("""CREATE TABLE reputation_votes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        giver_id INTEGER NOT NULL,
        receiver_id INTEGER NOT NULL,
        week_key TEXT NOT NULL,
        value INTEGER NOT NULL CHECK(value IN (-1, 1)),
        created_at INTEGER NOT NULL
    )""")
    conn.execute("""INSERT INTO reputation_votes(giver_id, receiver_id, week_key, value, created_at)
        SELECT giver_id, receiver_id, week_key, value, created_at FROM reputation_votes_v12""")
    conn.execute("DROP TABLE reputation_votes_v12")
    conn.execute("CREATE INDEX reputation_giver_week ON reputation_votes(giver_id, week_key)")
    conn.execute("CREATE INDEX reputation_pair_week ON reputation_votes(giver_id, receiver_id, week_key)")


def _migration_14(conn):
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(premium_subscriptions)")}
    if "manual_until" not in columns:
        conn.execute(
            "ALTER TABLE premium_subscriptions ADD COLUMN manual_until INTEGER NOT NULL DEFAULT 0"
        )


def _migration_15(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS hero_titles (
        period_type TEXT NOT NULL CHECK(period_type IN ('day', 'week', 'month', 'year')),
        period_key TEXT NOT NULL,
        user_id INTEGER NOT NULL,
        messages INTEGER NOT NULL,
        PRIMARY KEY(period_type, period_key)
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS hero_titles_user ON hero_titles(user_id, period_type)")
    # Legacy king_history records the day whose messages selected the hero.
    # The title begins the following local calendar day.
    conn.execute("""INSERT OR IGNORE INTO hero_titles(period_type, period_key, user_id, messages)
        SELECT 'day', date(stat_date, '+1 day'), user_id, messages FROM king_history""")


def _migration_16(conn, today: date | None = None):
    """Remove the erroneous simultaneous mid-period hero seeding from v15."""
    today = today or datetime.now(config.CHAT_TZ).date()
    if today.weekday() == 0 or today.day == 1 or (today.month, today.day) == (1, 1):
        return
    keys = {
        "week": (today - timedelta(days=today.weekday())).isoformat(),
        "month": today.strftime("%Y-%m"),
        "year": today.strftime("%Y"),
    }
    events = [f"hero:{period_type}:{period_key}" for period_type, period_key in keys.items()]
    with _lock:
        rows = conn.execute(
            "SELECT period_type, period_key FROM hero_titles WHERE "
            "(period_type = 'week' AND period_key = ?) OR "
            "(period_type = 'month' AND period_key = ?) OR "
            "(period_type = 'year' AND period_key = ?)",
            (keys["week"], keys["month"], keys["year"]),
        ).fetchall()
        claims = conn.execute(
            "SELECT event_key, created_at FROM scheduler_state WHERE event_key IN (?, ?, ?)",
            events,
        ).fetchall()
    if len(rows) < 2 or len(claims) != len(rows):
        return
    claim_times = [int(row["created_at"]) for row in claims]
    if max(claim_times) - min(claim_times) > 5:
        return
    with _lock:
        conn.executemany("DELETE FROM hero_titles WHERE period_type = ? AND period_key = ?",
                         [(row["period_type"], row["period_key"]) for row in rows])
        conn.executemany("DELETE FROM scheduler_state WHERE event_key = ?",
                         [(event,) for event in events])


def _migration_17(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS morning_content_history (
        content_type TEXT NOT NULL CHECK(content_type IN ('advice', 'question')),
        content_key TEXT NOT NULL,
        shown_on TEXT NOT NULL,
        PRIMARY KEY(content_type, content_key)
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS morning_content_history_date "
                 "ON morning_content_history(content_type, shown_on)")


def _migration_18(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS marriages (
        user_id INTEGER PRIMARY KEY,
        partner_id INTEGER NOT NULL UNIQUE,
        married_at INTEGER NOT NULL,
        CHECK(user_id > 0 AND partner_id > 0 AND user_id != partner_id)
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS marriages_partner ON marriages(partner_id)")
    conn.execute("""CREATE TABLE IF NOT EXISTS marriage_proposals (
        proposal_id INTEGER PRIMARY KEY AUTOINCREMENT,
        proposer_id INTEGER NOT NULL,
        target_id INTEGER NOT NULL,
        created_at INTEGER NOT NULL,
        expires_at INTEGER NOT NULL,
        CHECK(proposer_id > 0 AND target_id > 0 AND proposer_id != target_id),
        UNIQUE(proposer_id, target_id)
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS marriage_proposals_expiry "
                 "ON marriage_proposals(expires_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS marriage_proposals_target "
                 "ON marriage_proposals(target_id, expires_at)")



def _migration_19(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS chat_trials (
        trial_id INTEGER PRIMARY KEY AUTOINCREMENT,
        peer_id INTEGER NOT NULL,
        target_id INTEGER NOT NULL,
        admin_id INTEGER NOT NULL,
        started_at INTEGER NOT NULL,
        expires_at INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'closed')),
        finalized_at INTEGER NOT NULL DEFAULT 0
    )""")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS chat_trials_one_active "
                 "ON chat_trials(peer_id) WHERE status = 'active'")
    conn.execute("""CREATE TABLE IF NOT EXISTS chat_trial_votes (
        trial_id INTEGER NOT NULL REFERENCES chat_trials(trial_id) ON DELETE CASCADE,
        user_id INTEGER NOT NULL,
        vote INTEGER NOT NULL CHECK(vote IN (-1, 1)),
        voted_at INTEGER NOT NULL,
        PRIMARY KEY(trial_id, user_id)
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS chat_trial_votes_trial "
                 "ON chat_trial_votes(trial_id, vote, user_id)")


def create_chat_trial(conn: sqlite3.Connection, peer_id: int, target_id: int,
                      admin_id: int, started_at: int, expires_at: int):
    with atomic(conn):
        active = conn.execute(
            "SELECT trial_id FROM chat_trials WHERE peer_id = ? AND status = 'active'",
            (int(peer_id),),
        ).fetchone()
        if active:
            return None
        cursor = conn.execute(
            "INSERT INTO chat_trials(peer_id, target_id, admin_id, started_at, expires_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (int(peer_id), int(target_id), int(admin_id), int(started_at), int(expires_at)),
        )
        return int(cursor.lastrowid)


def get_active_chat_trial(conn: sqlite3.Connection, peer_id: int):
    with _lock:
        row = conn.execute(
            "SELECT * FROM chat_trials WHERE peer_id = ? AND status = 'active' "
            "ORDER BY trial_id DESC LIMIT 1",
            (int(peer_id),),
        ).fetchone()
    return dict(row) if row else None


def cast_chat_trial_vote(conn: sqlite3.Connection, peer_id: int, user_id: int,
                         vote: int, now: int) -> str:
    vote = int(vote)
    if vote not in (-1, 1):
        return "invalid"
    with atomic(conn):
        trial = conn.execute(
            "SELECT trial_id, target_id, started_at, expires_at FROM chat_trials "
            "WHERE peer_id = ? AND status = 'active' ORDER BY trial_id DESC LIMIT 1",
            (int(peer_id),),
        ).fetchone()
        if not trial or not int(trial["started_at"]) <= int(now) < int(trial["expires_at"]):
            return "closed"
        if int(trial["target_id"]) == int(user_id):
            return "target"
        conn.execute(
            "INSERT INTO chat_trial_votes(trial_id, user_id, vote, voted_at) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(trial_id, user_id) DO UPDATE SET "
            "vote = excluded.vote, voted_at = excluded.voted_at",
            (int(trial["trial_id"]), int(user_id), vote, int(now)),
        )
        return "accepted"


def due_chat_trials(conn: sqlite3.Connection, now: int):
    with _lock:
        rows = conn.execute(
            "SELECT * FROM chat_trials WHERE status = 'active' AND expires_at <= ? "
            "ORDER BY trial_id",
            (int(now),),
        ).fetchall()
    return [dict(row) for row in rows]



def create_chat_duel(conn: sqlite3.Connection, peer_id: int, challenger_id: int,
                     opponent_id: int, now: int, accept_until: int,
                     day_key: str, *, is_admin: bool) -> tuple[str, int | None]:
    with atomic(conn):
        # Count challenge commands per Moscow day, including attempts made
        # while an invitation or another duel is already active.
        if not is_admin and not try_consume_daily_command(
            conn, challenger_id, "duel_challenge", day_key, 5
        ):
            return "limit", None
        # An active duel takes precedence over the daily participation limit:
        # users should be told they are busy while that duel is in progress.
        active = conn.execute(
            "SELECT duel_id FROM chat_duels WHERE peer_id = ? AND status IN ('pending', 'active') "
            "AND (challenger_id IN (?, ?) OR opponent_id IN (?, ?)) LIMIT 1",
            (int(peer_id), int(challenger_id), int(opponent_id),
             int(challenger_id), int(opponent_id)),
        ).fetchone()
        if active:
            return "busy", None
        if not is_admin:
            participation = conn.execute(
                "SELECT used FROM daily_command_usage WHERE user_id = ? "
                "AND command = 'duel_started' AND day_key = ?",
                (int(challenger_id), str(day_key)),
            ).fetchone()
            if participation and int(participation["used"]) >= 1:
                return "participated", int(challenger_id)
        cursor = conn.execute(
            "INSERT INTO chat_duels(peer_id, challenger_id, opponent_id, status, created_at, accept_until) "
            "VALUES (?, ?, ?, 'pending', ?, ?)",
            (int(peer_id), int(challenger_id), int(opponent_id), int(now), int(accept_until)),
        )
        return "created", int(cursor.lastrowid)


def get_chat_duel(conn: sqlite3.Connection, duel_id: int):
    with _lock:
        row = conn.execute(
            "SELECT * FROM chat_duels WHERE duel_id = ?", (int(duel_id),)
        ).fetchone()
    return dict(row) if row else None


def accept_chat_duel(conn: sqlite3.Connection, peer_id: int, user_id: int,
                     now: int, guess_until: int, day_key: str,
                     *, is_admin: bool) -> tuple[str, int | None]:
    with atomic(conn):
        duel = conn.execute(
            "SELECT * FROM chat_duels WHERE peer_id = ? AND opponent_id = ? "
            "AND game_type = 'duel' AND status = 'pending' ORDER BY duel_id DESC LIMIT 1",
            (int(peer_id), int(user_id)),
        ).fetchone()
        if not duel or int(duel["accept_until"]) <= int(now):
            return "missing", None
        active = conn.execute(
            "SELECT duel_id FROM chat_duels WHERE peer_id = ? AND status IN ('pending', 'active') "
            "AND (challenger_id = ? OR opponent_id = ?) AND duel_id != ? LIMIT 1",
            (int(peer_id), int(user_id), int(user_id), int(duel["duel_id"])),
        ).fetchone()
        if active:
            return "busy", None
        challenger_id = int(duel["challenger_id"])
        if challenger_id not in config.ADMIN_IDS:
            used = conn.execute(
                "SELECT used FROM daily_command_usage WHERE user_id = ? "
                "AND command = 'duel_started' AND day_key = ?",
                (challenger_id, str(day_key)),
            ).fetchone()
            if used and int(used["used"]) >= 1:
                return "limit", None
            try_consume_daily_command(conn, challenger_id, "duel_started", day_key, 1)
        conn.execute(
            "UPDATE chat_duels SET status = 'active', guess_until = ? WHERE duel_id = ?",
            (int(guess_until), int(duel["duel_id"])),
        )
        return "accepted", int(duel["duel_id"])


def submit_chat_duel_guess(conn: sqlite3.Connection, peer_id: int, user_id: int,
                           guess: int, now: int):
    if not 0 <= int(guess) <= 100:
        return None
    with atomic(conn):
        duel = conn.execute(
            "SELECT * FROM chat_duels WHERE peer_id = ? AND status = 'active' AND game_type = 'duel' "
            "AND guess_until > ? AND (challenger_id = ? OR opponent_id = ?) "
            "ORDER BY duel_id DESC LIMIT 1",
            (int(peer_id), int(now), int(user_id), int(user_id)),
        ).fetchone()
        if not duel:
            return None
        column = "challenger_guess" if int(duel["challenger_id"]) == int(user_id) else "opponent_guess"
        if duel[column] is not None:
            return None
        other_column = "opponent_guess" if column == "challenger_guess" else "challenger_guess"
        if duel[other_column] is not None and int(duel[other_column]) == int(guess):
            result = dict(duel)
            result["guess_occupied"] = True
            return result
        conn.execute(f"UPDATE chat_duels SET {column} = ? WHERE duel_id = ?",
                     (int(guess), int(duel["duel_id"])))
        return dict(conn.execute(
            "SELECT * FROM chat_duels WHERE duel_id = ?", (int(duel["duel_id"]),)
        ).fetchone())


def finish_chat_duel(conn: sqlite3.Connection, duel_id: int, target_number: int,
                     loser_id: int | None, now: int, winner_bonus: int = 1):
    with atomic(conn):
        duel = conn.execute(
            "SELECT * FROM chat_duels WHERE duel_id = ? AND status = 'active'",
            (int(duel_id),),
        ).fetchone()
        if not duel or duel["challenger_guess"] is None or duel["opponent_guess"] is None:
            return None
        conn.execute(
            "UPDATE chat_duels SET status = 'completed', target_number = ?, loser_id = ?, completed_at = ? "
            "WHERE duel_id = ?",
            (int(target_number), int(loser_id) if loser_id is not None else None,
             int(now), int(duel_id)),
        )
        if loser_id is not None:
            local_day = datetime.fromtimestamp(int(now), config.CHAT_TZ).date()
            week_key = f"duel:{int(duel_id)}:{local_day.isoformat()}"
            loser_id = int(loser_id)
            winner_id = (
                int(duel["opponent_id"]) if loser_id == int(duel["challenger_id"])
                else int(duel["challenger_id"])
            )
            conn.execute(
                "INSERT INTO reputation_votes(giver_id, receiver_id, week_key, value, created_at) "
                "VALUES (?, ?, ?, -1, ?)",
                (-int(duel_id), loser_id, week_key, int(now)),
            )
            conn.execute(
                "INSERT INTO reputation_votes(giver_id, receiver_id, week_key, value, created_at) "
                "VALUES (?, ?, ?, 1, ?)",
                (-int(duel_id), winner_id, week_key, int(now)),
            )
            if int(winner_bonus) > 1:
                conn.execute(
                    "INSERT INTO reputation_votes(giver_id, receiver_id, week_key, value, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (-int(duel_id), winner_id, f"{week_key}:bonus", int(winner_bonus) - 1, int(now)),
                )
        return dict(conn.execute(
            "SELECT * FROM chat_duels WHERE duel_id = ?", (int(duel_id),)
        ).fetchone())


def get_chat_duel_record(conn: sqlite3.Connection, user_id: int,
                         peer_id: int | None = None) -> tuple[int, int]:
    peer_id = int(config.CHAT_PEER_ID if peer_id is None else peer_id)
    with _lock:
        row = conn.execute(
            "SELECT "
            "COALESCE(SUM(CASE WHEN loser_id IS NOT NULL AND "
            "((challenger_id = ? AND loser_id = opponent_id) OR "
            "(opponent_id = ? AND loser_id = challenger_id)) THEN 1 ELSE 0 END), 0) AS wins, "
            "COALESCE(SUM(CASE WHEN loser_id = ? THEN 1 ELSE 0 END), 0) AS losses "
            "FROM chat_duels WHERE peer_id = ? AND status = 'completed' AND loser_id IS NOT NULL "
            "AND (challenger_id = ? OR opponent_id = ?)",
            (int(user_id), int(user_id), int(user_id), peer_id, int(user_id), int(user_id)),
        ).fetchone()
    return int(row["wins"] or 0), int(row["losses"] or 0)


def expire_chat_duels(conn: sqlite3.Connection, now: int) -> int:
    with atomic(conn):
        return conn.execute(
            "UPDATE chat_duels SET status = 'expired' WHERE status = 'pending' AND accept_until <= ?",
            (int(now),),
        ).rowcount + conn.execute(
            "UPDATE chat_duels SET status = 'expired' WHERE status = 'active' AND guess_until <= ?",
            (int(now),),
        ).rowcount



def _migration_20(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS chat_nominations (
        nomination_id INTEGER PRIMARY KEY AUTOINCREMENT,
        peer_id INTEGER NOT NULL,
        target_id INTEGER NOT NULL,
        admin_id INTEGER NOT NULL,
        category TEXT NOT NULL,
        started_at INTEGER NOT NULL,
        expires_at INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'closed')),
        finalized_at INTEGER NOT NULL DEFAULT 0
    )""")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS chat_nominations_one_active "
                 "ON chat_nominations(peer_id) WHERE status = 'active'")
    conn.execute("""CREATE TABLE IF NOT EXISTS chat_nomination_votes (
        nomination_id INTEGER NOT NULL REFERENCES chat_nominations(nomination_id) ON DELETE CASCADE,
        user_id INTEGER NOT NULL,
        vote INTEGER NOT NULL CHECK(vote IN (-1, 1)),
        voted_at INTEGER NOT NULL,
        PRIMARY KEY(nomination_id, user_id)
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS chat_nomination_votes_poll "
                 "ON chat_nomination_votes(nomination_id, vote, user_id)")
    conn.execute("""CREATE TABLE IF NOT EXISTS chat_nomination_awards (
        award_id INTEGER PRIMARY KEY AUTOINCREMENT,
        nomination_id INTEGER NOT NULL UNIQUE REFERENCES chat_nominations(nomination_id),
        user_id INTEGER NOT NULL,
        category TEXT NOT NULL,
        awarded_at INTEGER NOT NULL
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS chat_nomination_awards_user "
                 "ON chat_nomination_awards(user_id, category, awarded_at)")


def create_chat_nomination(conn: sqlite3.Connection, peer_id: int, target_id: int,
                           admin_id: int, category: str, started_at: int,
                           expires_at: int):
    with atomic(conn):
        active = conn.execute(
            "SELECT nomination_id FROM chat_nominations WHERE peer_id = ? AND status = 'active'",
            (int(peer_id),),
        ).fetchone()
        if active:
            return None
        cursor = conn.execute(
            "INSERT INTO chat_nominations(peer_id, target_id, admin_id, category, started_at, expires_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (int(peer_id), int(target_id), int(admin_id), str(category),
             int(started_at), int(expires_at)),
        )
        return int(cursor.lastrowid)


def get_active_chat_nomination(conn: sqlite3.Connection, peer_id: int):
    with _lock:
        row = conn.execute(
            "SELECT * FROM chat_nominations WHERE peer_id = ? AND status = 'active' "
            "ORDER BY nomination_id DESC LIMIT 1",
            (int(peer_id),),
        ).fetchone()
    return dict(row) if row else None


def cast_chat_nomination_vote(conn: sqlite3.Connection, peer_id: int, user_id: int,
                              vote: int, now: int) -> str:
    vote = int(vote)
    if vote not in (-1, 1):
        return "invalid"
    with atomic(conn):
        nomination = conn.execute(
            "SELECT nomination_id, target_id, expires_at FROM chat_nominations "
            "WHERE peer_id = ? AND status = 'active' ORDER BY nomination_id DESC LIMIT 1",
            (int(peer_id),),
        ).fetchone()
        if not nomination or int(nomination["expires_at"]) <= int(now):
            return "closed"
        if int(nomination["target_id"]) == int(user_id):
            return "target"
        conn.execute(
            "INSERT INTO chat_nomination_votes(nomination_id, user_id, vote, voted_at) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(nomination_id, user_id) DO UPDATE SET "
            "vote = excluded.vote, voted_at = excluded.voted_at",
            (int(nomination["nomination_id"]), int(user_id), vote, int(now)),
        )
        return "accepted"


def due_chat_nominations(conn: sqlite3.Connection, now: int):
    with _lock:
        rows = conn.execute(
            "SELECT * FROM chat_nominations WHERE status = 'active' AND expires_at <= ? "
            "ORDER BY nomination_id",
            (int(now),),
        ).fetchall()
    return [dict(row) for row in rows]


def get_chat_nomination_wins(conn: sqlite3.Connection, user_id: int,
                             category: str = "👑 Народная номинация") -> int:
    with _lock:
        row = conn.execute(
            "SELECT COUNT(*) AS wins FROM chat_nomination_awards "
            "WHERE user_id = ? AND category = ?",
            (int(user_id), str(category)),
        ).fetchone()
    return int(row["wins"] or 0)


def get_marriage(conn: sqlite3.Connection, user_id: int):
    with _lock:
        row = conn.execute(
            "SELECT partner_id, married_at FROM marriages WHERE user_id = ?",
            (int(user_id),),
        ).fetchone()
    return (int(row["partner_id"]), int(row["married_at"])) if row else None


def create_marriage_proposal(conn: sqlite3.Connection, proposer_id: int, target_id: int,
                             now: int, lifetime_seconds: int) -> str:
    proposer_id, target_id, now = int(proposer_id), int(target_id), int(now)
    if proposer_id <= 0 or target_id <= 0 or proposer_id == target_id:
        return "self"
    with atomic(conn):
        conn.execute("DELETE FROM marriage_proposals WHERE expires_at <= ?", (now,))
        married = conn.execute(
            "SELECT 1 FROM marriages WHERE user_id IN (?, ?) LIMIT 1",
            (proposer_id, target_id),
        ).fetchone()
        if married:
            return "married"
        pending = conn.execute(
            "SELECT 1 FROM marriage_proposals WHERE proposer_id IN (?, ?) "
            "OR target_id IN (?, ?) LIMIT 1",
            (proposer_id, target_id, proposer_id, target_id),
        ).fetchone()
        if pending:
            return "pending"
        conn.execute(
            "INSERT INTO marriage_proposals(proposer_id, target_id, created_at, expires_at) "
            "VALUES (?, ?, ?, ?)",
            (proposer_id, target_id, now, now + int(lifetime_seconds)),
        )
        return "created"


def get_marriage_proposal(conn: sqlite3.Connection, proposer_id: int, target_id: int,
                          now: int):
    with _lock:
        return conn.execute(
            "SELECT proposal_id, proposer_id, target_id, created_at, expires_at "
            "FROM marriage_proposals WHERE proposer_id = ? AND target_id = ? AND expires_at > ?",
            (int(proposer_id), int(target_id), int(now)),
        ).fetchone()


def accept_marriage_proposal(conn: sqlite3.Connection, proposer_id: int, target_id: int,
                             now: int) -> str:
    proposer_id, target_id, now = int(proposer_id), int(target_id), int(now)
    with atomic(conn):
        conn.execute("DELETE FROM marriage_proposals WHERE expires_at <= ?", (now,))
        proposal = conn.execute(
            "SELECT proposal_id FROM marriage_proposals "
            "WHERE proposer_id = ? AND target_id = ? AND expires_at > ?",
            (proposer_id, target_id, now),
        ).fetchone()
        if not proposal:
            return "not_found"
        married = conn.execute(
            "SELECT 1 FROM marriages WHERE user_id IN (?, ?) LIMIT 1",
            (proposer_id, target_id),
        ).fetchone()
        if married:
            conn.execute("DELETE FROM marriage_proposals WHERE proposal_id = ?",
                         (proposal["proposal_id"],))
            return "married"
        conn.executemany(
            "INSERT INTO marriages(user_id, partner_id, married_at) VALUES (?, ?, ?)",
            [(proposer_id, target_id, now), (target_id, proposer_id, now)],
        )
        conn.execute("DELETE FROM marriage_proposals WHERE proposal_id = ?",
                     (proposal["proposal_id"],))
        return "married_now"


def cancel_marriage_proposal(conn: sqlite3.Connection, proposer_id: int):
    with atomic(conn):
        row = conn.execute(
            "SELECT target_id FROM marriage_proposals WHERE proposer_id = ?",
            (int(proposer_id),),
        ).fetchone()
        if not row:
            return None
        conn.execute("DELETE FROM marriage_proposals WHERE proposer_id = ?",
                     (int(proposer_id),))
        return int(row["target_id"])


def get_marriage_pairs(conn: sqlite3.Connection, limit: int = 20, offset: int = 0):
    with _lock:
        return [(int(row["user_id"]), int(row["partner_id"]), int(row["married_at"]))
                for row in conn.execute(
                    "SELECT user_id, partner_id, married_at FROM marriages "
                    "WHERE user_id < partner_id ORDER BY married_at, user_id "
                    "LIMIT ? OFFSET ?", (int(limit), int(offset)))]


def count_marriage_pairs(conn: sqlite3.Connection) -> int:
    with _lock:
        return int(conn.execute(
            "SELECT COUNT(*) FROM marriages WHERE user_id < partner_id"
        ).fetchone()[0])


def divorce_marriage(conn: sqlite3.Connection, initiator_id: int, target_id: int,
                    allow_any: bool = False):
    initiator_id, target_id = int(initiator_id), int(target_id)
    with atomic(conn):
        # Regular users may only end their own marriage. For administrators,
        # target_id identifies either spouse in any registered pair.
        lookup_id = target_id if allow_any else initiator_id
        row = conn.execute(
            "SELECT partner_id, married_at FROM marriages WHERE user_id = ?",
            (lookup_id,),
        ).fetchone()
        if not row or (not allow_any and int(row["partner_id"]) != target_id):
            return None
        partner_id = int(row["partner_id"])
        conn.execute("DELETE FROM marriages WHERE user_id IN (?, ?)",
                     (lookup_id, partner_id))
        return partner_id, int(row["married_at"])


def try_consume_profile_view(conn: sqlite3.Connection, user_id: int, day_key: str,
                             view_type: str, limit: int) -> bool:
    if view_type not in {"self", "other"} or int(limit) < 1:
        return False
    with atomic(conn):
        row = conn.execute(
            "SELECT used FROM profile_view_usage WHERE user_id = ? AND day_key = ? AND view_type = ?",
            (int(user_id), str(day_key), view_type),
        ).fetchone()
        if row and int(row["used"]) >= int(limit):
            return False
        conn.execute(
            "INSERT INTO profile_view_usage(user_id, day_key, view_type, used) VALUES (?, ?, ?, 1) "
            "ON CONFLICT(user_id, day_key, view_type) DO UPDATE SET used = used + 1",
            (int(user_id), str(day_key), view_type),
        )
        return True


def try_consume_daily_command(conn: sqlite3.Connection, user_id: int,
                              command: str, day_key: str, limit: int) -> bool:
    if int(limit) < 1:
        return False
    with atomic(conn):
        row = conn.execute(
            "SELECT used FROM daily_command_usage "
            "WHERE user_id = ? AND command = ? AND day_key = ?",
            (int(user_id), str(command), str(day_key)),
        ).fetchone()
        if row and int(row["used"]) >= int(limit):
            return False
        conn.execute(
            "INSERT INTO daily_command_usage(user_id, command, day_key, used) "
            "VALUES (?, ?, ?, 1) "
            "ON CONFLICT(user_id, command, day_key) DO UPDATE SET used = used + 1",
            (int(user_id), str(command), str(day_key)),
        )
        return True

def claim_interval_cooldown(conn: sqlite3.Connection, user_id: int,
                            command: str, now: int, interval_seconds: int) -> bool:
    """Claim a command slot unless the same user used it within the interval."""
    timestamp = int(now)
    interval = max(0, int(interval_seconds))
    with atomic(conn):
        row = conn.execute(
            "SELECT last_used_at FROM command_cooldowns "
            "WHERE user_id = ? AND command = ? AND target_user_id = 0",
            (int(user_id), str(command)),
        ).fetchone()
        if row and timestamp - int(row["last_used_at"]) < interval:
            return False
        conn.execute(
            "INSERT INTO command_cooldowns(user_id, command, target_user_id, last_used_at) "
            "VALUES (?, ?, 0, ?) ON CONFLICT(user_id, command, target_user_id) "
            "DO UPDATE SET last_used_at = excluded.last_used_at",
            (int(user_id), str(command), timestamp),
        )
        return True


def give_characteristic(conn: sqlite3.Connection, giver_id: int, target_id: int,
                        trait_key: str, delta: int, *, is_admin: bool,
                        is_premium: bool, week_key: str, day_key: str,
                        regular_weekly_limit: int, premium_daily_limit: int,
                        now=None) -> str:
    """Apply one characteristic and enforce role-based quotas atomically."""
    timestamp = int(time.time()) if now is None else int(now)
    giver_id, target_id, delta = int(giver_id), int(target_id), int(delta)
    if giver_id <= 0 or target_id <= 0 or delta not in {-1, 1} or not trait_key:
        return "invalid"

    with atomic(conn):
        if giver_id == target_id:
            return "self"
        if not is_admin:
            if is_premium:
                # One characteristic per recipient per local day, regardless of trait or sign.
                already_gave_today = conn.execute(
                    "SELECT 1 FROM characteristic_gives "
                    "WHERE giver_id = ? AND target_id = ? AND day_key = ? LIMIT 1",
                    (giver_id, target_id, str(day_key)),
                ).fetchone()
                if already_gave_today:
                    return "target_day_limit"
                existing_pair = conn.execute(
                    "SELECT 1 FROM characteristic_gives "
                    "WHERE giver_id = ? AND target_id = ? AND trait_key = ? AND week_key = ? LIMIT 1",
                    (giver_id, target_id, str(trait_key), str(week_key)),
                ).fetchone()
                if existing_pair:
                    return "target_week_limit"
                daily_count = conn.execute(
                    "SELECT COUNT(DISTINCT target_id) FROM characteristic_gives "
                    "WHERE giver_id = ? AND day_key = ?",
                    (giver_id, str(day_key)),
                ).fetchone()[0]
                if int(daily_count) >= int(premium_daily_limit):
                    return "daily_limit"
            else:
                weekly_count = conn.execute(
                    "SELECT COUNT(*) FROM characteristic_gives WHERE giver_id = ? AND week_key = ?",
                    (giver_id, str(week_key)),
                ).fetchone()[0]
                if int(weekly_count) >= int(regular_weekly_limit):
                    return "weekly_limit"

        conn.execute(
            "INSERT INTO characteristic_gives(giver_id, target_id, trait_key, delta, week_key, day_key, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (giver_id, target_id, str(trait_key), delta, str(week_key), str(day_key), timestamp),
        )
        conn.execute(
            "INSERT INTO user_characteristics(user_id, trait_key, score) VALUES (?, ?, ?) "
            "ON CONFLICT(user_id, trait_key) DO UPDATE SET score = score + excluded.score",
            (target_id, str(trait_key), delta),
        )
        return "applied"


def get_user_characteristics(conn: sqlite3.Connection, user_id: int) -> dict[str, int]:
    with _lock:
        rows = conn.execute(
            "SELECT trait_key, score FROM user_characteristics WHERE user_id = ? AND score != 0",
            (int(user_id),),
        ).fetchall()
    return {str(row["trait_key"]): int(row["score"]) for row in rows}


def process_donut_event(conn: sqlite3.Connection, event: dict, minimum_amount: int, now=None) -> str:
    """Apply a verified VK Donut callback once; return its handling result."""
    timestamp = int(time.time()) if now is None else int(now)
    event_id = str(event.get("event_id", "")).strip()
    event_type = str(event.get("type", "")).strip()
    obj = event.get("object") or {}
    try:
        user_id = int(obj.get("user_id", 0))
    except (TypeError, ValueError):
        user_id = 0
    if not event_id or user_id <= 0:
        return "invalid"
    if event_type not in {
        "donut_subscription_create",
        "donut_subscription_prolonged",
        "donut_subscription_cancelled",
        "donut_subscription_expired",
    }:
        return "ignored"

    amount = 0
    if event_type in {"donut_subscription_create", "donut_subscription_prolonged"}:
        try:
            amount = int(obj.get("amount", 0))
        except (TypeError, ValueError):
            return "invalid"

    with atomic(conn):
        try:
            conn.execute(
                "INSERT INTO processed_donut_events(event_id, event_type, processed_at) VALUES (?, ?, ?)",
                (event_id, event_type, timestamp),
            )
        except sqlite3.IntegrityError:
            return "duplicate"

        if event_type in {"donut_subscription_create", "donut_subscription_prolonged"}:
            if amount < int(minimum_amount):
                return "below_minimum"
            conn.execute(
                "INSERT INTO premium_subscriptions(user_id, active, cancelled, amount_rub, updated_at, last_event_id) "
                "VALUES (?, 1, 0, ?, ?, ?) ON CONFLICT(user_id) DO UPDATE SET "
                "active = 1, cancelled = 0, amount_rub = excluded.amount_rub, "
                "updated_at = excluded.updated_at, last_event_id = excluded.last_event_id",
                (user_id, amount, timestamp, event_id),
            )
            return "activated"

        if event_type == "donut_subscription_cancelled":
            # Cancellation stops the next renewal; premium remains until VK's
            # subscription_expired callback confirms the paid term has ended.
            conn.execute(
                "INSERT INTO premium_subscriptions(user_id, active, cancelled, updated_at, last_event_id) "
                "VALUES (?, 0, 1, ?, ?) ON CONFLICT(user_id) DO UPDATE SET "
                "cancelled = 1, updated_at = excluded.updated_at, last_event_id = excluded.last_event_id",
                (user_id, timestamp, event_id),
            )
            return "cancelled"

        conn.execute(
            "INSERT INTO premium_subscriptions(user_id, active, cancelled, updated_at, last_event_id) "
            "VALUES (?, 0, 1, ?, ?) ON CONFLICT(user_id) DO UPDATE SET "
            "active = 0, cancelled = 1, updated_at = excluded.updated_at, last_event_id = excluded.last_event_id",
            (user_id, timestamp, event_id),
        )
        return "expired"


def is_donut_premium_user(conn: sqlite3.Connection, user_id: int) -> bool:
    with _lock:
        row = conn.execute(
            "SELECT active FROM premium_subscriptions WHERE user_id = ?",
            (int(user_id),),
        ).fetchone()
    return bool(row and row["active"])


def get_manual_premium_until(conn: sqlite3.Connection, user_id: int) -> int:
    with _lock:
        row = conn.execute(
            "SELECT manual_until FROM premium_subscriptions WHERE user_id = ?",
            (int(user_id),),
        ).fetchone()
    return int(row["manual_until"] or 0) if row else 0


def grant_manual_premium_month(conn: sqlite3.Connection, user_id: int, now=None, *, months: int = 1) -> int:
    """Grant or extend calendar months of admin-managed premium access."""
    if type(months) is not int or not 1 <= months <= 120:
        raise ValueError("months must be an integer from 1 to 120")
    timestamp = int(time.time()) if now is None else int(now)
    user_id = int(user_id)
    with atomic(conn):
        row = conn.execute(
            "SELECT manual_until FROM premium_subscriptions WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        current_until = int(row["manual_until"] or 0) if row else 0
        base = max(timestamp, current_until)
        local_base = datetime.fromtimestamp(base, config.CHAT_TZ)
        month_index = local_base.year * 12 + local_base.month - 1 + months
        target_year, zero_based_month = divmod(month_index, 12)
        target_month = zero_based_month + 1
        target_day = min(local_base.day, calendar.monthrange(target_year, target_month)[1])
        expiry = local_base.replace(
            year=target_year,
            month=target_month,
            day=target_day,
        )
        until = int(expiry.timestamp())
        conn.execute(
            "INSERT INTO premium_subscriptions(user_id, manual_until, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET manual_until = excluded.manual_until, "
            "updated_at = excluded.updated_at",
            (user_id, until, timestamp),
        )
        return until


def revoke_manual_premium(conn: sqlite3.Connection, user_id: int, now=None) -> bool:
    """Revoke only admin-granted access; never modify a paid VK Donut subscription."""
    timestamp = int(time.time()) if now is None else int(now)
    with atomic(conn):
        row = conn.execute(
            "SELECT manual_until FROM premium_subscriptions WHERE user_id = ?",
            (int(user_id),),
        ).fetchone()
        if not row or int(row["manual_until"] or 0) <= timestamp:
            return False
        conn.execute(
            "UPDATE premium_subscriptions SET manual_until = 0, updated_at = ? WHERE user_id = ?",
            (timestamp, int(user_id)),
        )
        return True


def is_premium_user(conn: sqlite3.Connection, user_id: int, now=None) -> bool:
    timestamp = int(time.time()) if now is None else int(now)
    with _lock:
        row = conn.execute(
            "SELECT active, manual_until FROM premium_subscriptions WHERE user_id = ?",
            (int(user_id),),
        ).fetchone()
    return bool(row and (row["active"] or int(row["manual_until"] or 0) > timestamp))


def track_spam_streak(conn: sqlite3.Connection, peer_id: int, user_id: int,
                      content_key: str | None, now=None) -> int:
    """Track consecutive identical text or sticker messages by a user in one chat."""
    timestamp = int(time.time()) if now is None else int(now)
    with atomic(conn):
        if not content_key:
            conn.execute(
                "DELETE FROM spam_sticker_streak WHERE peer_id = ? AND user_id = ?",
                (int(peer_id), int(user_id)),
            )
            return 0

        row = conn.execute(
            "SELECT sticker_key, streak, last_at FROM spam_sticker_streak "
            "WHERE peer_id = ? AND user_id = ?",
            (int(peer_id), int(user_id)),
        ).fetchone()
        if row and row["sticker_key"] == content_key and timestamp - row["last_at"] <= 600:
            streak = int(row["streak"]) + 1
        else:
            streak = 1
        conn.execute(
            "INSERT INTO spam_sticker_streak(peer_id, user_id, sticker_key, streak, last_at) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(peer_id, user_id) DO UPDATE SET "
            "sticker_key = excluded.sticker_key, streak = excluded.streak, last_at = excluded.last_at",
            (int(peer_id), int(user_id), str(content_key), streak, timestamp),
        )
        return streak


def add_chat_blacklist(conn: sqlite3.Connection, user_id: int, added_by: int, now=None) -> bool:
    timestamp = int(time.time()) if now is None else int(now)
    with atomic(conn):
        cursor = conn.execute(
            "INSERT OR IGNORE INTO chat_blacklist(user_id, added_by, added_at) VALUES (?, ?, ?)",
            (int(user_id), int(added_by), timestamp),
        )
        conn.commit()
        return cursor.rowcount == 1


def remove_chat_blacklist(conn: sqlite3.Connection, user_id: int) -> bool:
    with atomic(conn):
        cursor = conn.execute("DELETE FROM chat_blacklist WHERE user_id = ?", (int(user_id),))
        conn.commit()
        return cursor.rowcount == 1


def is_chat_blacklisted(conn: sqlite3.Connection, user_id: int) -> bool:
    with _lock:
        return conn.execute(
            "SELECT 1 FROM chat_blacklist WHERE user_id = ?", (int(user_id),)
        ).fetchone() is not None


def get_chat_blacklist(conn: sqlite3.Connection) -> list[int]:
    with _lock:
        return [int(row["user_id"]) for row in conn.execute(
            "SELECT user_id FROM chat_blacklist ORDER BY added_at, user_id"
        )]


def _get_or_create(
    conn: sqlite3.Connection,
    user_id: int,
    peer_id: int,
) -> sqlite3.Row:
    conn.execute(
        """
        INSERT OR IGNORE INTO users (user_id, peer_id)
        VALUES (?, ?)
        """,
        (user_id, peer_id),
    )
    return conn.execute(
        "SELECT * FROM users WHERE user_id = ? AND peer_id = ?",
        (user_id, peer_id),
    ).fetchone()


def register_message(
    conn: sqlite3.Connection,
    user_id: int,
    peer_id: int,
    now: Optional[int] = None,
    defer_mute: bool = False,
) -> dict:
    """Register a message using a sliding ten-minute window."""
    now = int(time.time()) if now is None else int(now)

    with _lock:
        row = _get_or_create(conn, user_id, peer_id)
        last = int(row["last_message_time"])
        warnings = int(row["warnings"])
        mute_until = int(row["mute_until"])

        if mute_until > now:
            max_mute_until = now + config.MUTE_SECONDS
            if mute_until > max_mute_until:
                mute_until = max_mute_until
                conn.execute(
                    """
                    UPDATE users
                    SET mute_until = ?
                    WHERE user_id = ? AND peer_id = ?
                    """,
                    (mute_until, user_id, peer_id),
                )
                conn.commit()

            return {
                "should_mute": False,
                "already_muted": True,
                "seconds_left": mute_until - now,
                "warnings": warnings,
                "mute_until": mute_until,
            }

        if last == 0 or now - last >= config.RATE_LIMIT_SECONDS:
            conn.execute(
                """
                UPDATE users
                SET last_message_time = ?
                WHERE user_id = ? AND peer_id = ?
                """,
                (now, user_id, peer_id),
            )
            conn.commit()
            return {
                "should_mute": False,
                "already_muted": False,
                "seconds_left": 0,
                "warnings": warnings,
                "mute_until": 0,
            }

        if defer_mute:
            return {"should_mute": True, "already_muted": False,
                    "seconds_left": config.RATE_LIMIT_SECONDS - (now - last),
                    "warnings": warnings + 1, "mute_until": now + config.MUTE_SECONDS}

        warnings += 1
        mute_until = now + config.MUTE_SECONDS
        conn.execute(
            """
            UPDATE users
            SET last_message_time = ?, warnings = ?, mute_until = ?
            WHERE user_id = ? AND peer_id = ?
            """,
            (now, warnings, mute_until, user_id, peer_id),
        )
        conn.commit()
        return {
            "should_mute": True,
            "already_muted": False,
            "seconds_left": config.RATE_LIMIT_SECONDS - (now - last),
            "warnings": warnings,
            "mute_until": mute_until,
        }


def clear_expired_mutes(
    conn: sqlite3.Connection,
    now: Optional[int] = None,
) -> list[tuple[int, int]]:
    now = int(time.time()) if now is None else int(now)

    with _lock:
        rows = conn.execute(
            """
            SELECT user_id, peer_id
            FROM users
            WHERE mute_until > 0 AND mute_until <= ?
            """,
            (now,),
        ).fetchall()

        expired = [(int(row["user_id"]), int(row["peer_id"])) for row in rows]

        if expired:
            conn.execute(
                """
                UPDATE users
                SET mute_until = 0
                WHERE mute_until > 0 AND mute_until <= ?
                """,
                (now,),
            )
            conn.commit()

        return expired


def record_message(
    conn: sqlite3.Connection,
    user_id: int,
    message_time: Optional[int] = None,
    media_counts: Optional[dict[str, int]] = None,
) -> None:
    """Increment daily chat and per-user message counters."""
    timestamp = int(time.time()) if message_time is None else int(message_time)
    stat_date = datetime.fromtimestamp(
        timestamp, config.CHAT_TZ
    ).date().isoformat()
    media_counts = media_counts or {}
    photos = max(0, int(media_counts.get("image", 0)))
    videos = max(0, int(media_counts.get("video", 0)))
    music = max(0, int(media_counts.get("audio", 0)))
    voices = max(0, int(media_counts.get("voice", 0)))

    with _lock:
        conn.execute(
            """
            INSERT INTO daily_user_stats(stat_date, user_id, messages, mutes)
            VALUES (?, ?, 1, 0)
            ON CONFLICT(stat_date, user_id)
            DO UPDATE SET messages = messages + 1
            """,
            (stat_date, user_id),
        )
        conn.execute(
            """
            INSERT INTO daily_stats(
                stat_date, messages, mutes, photos, videos, music, voices
            )
            VALUES (?, 1, 0, ?, ?, ?, ?)
            ON CONFLICT(stat_date)
            DO UPDATE SET
                messages = messages + 1,
                photos = photos + excluded.photos,
                videos = videos + excluded.videos,
                music = music + excluded.music,
                voices = voices + excluded.voices
            """,
            (stat_date, photos, videos, music, voices),
        )
        conn.commit()


def get_total_message_count(conn: sqlite3.Connection, user_id: int) -> int:
    """Return all recorded social-chat messages for one user."""
    with _lock:
        row = conn.execute(
            "SELECT COALESCE(SUM(messages), 0) FROM daily_user_stats WHERE user_id = ?",
            (user_id,),
        ).fetchone()
    return int(row[0] or 0)


def get_chat_legends(conn: sqlite3.Connection, min_messages: int = 100_000) -> list[tuple[int, int]]:
    """Return all users at or above the legend threshold, ordered by lifetime messages."""
    with _lock:
        rows = conn.execute(
            "SELECT user_id, SUM(messages) AS total FROM daily_user_stats "
            "GROUP BY user_id HAVING SUM(messages) >= ? "
            "ORDER BY total DESC, user_id ASC",
            (int(min_messages),),
        ).fetchall()
    return [(int(row["user_id"]), int(row["total"])) for row in rows]


def get_morning_content_history(conn: sqlite3.Connection, content_type: str) -> dict[str, str]:
    if content_type not in {"advice", "question"}:
        raise ValueError("Invalid morning content type")
    with _lock:
        rows = conn.execute(
            "SELECT content_key, shown_on FROM morning_content_history WHERE content_type = ?",
            (content_type,),
        ).fetchall()
    return {str(row["content_key"]): str(row["shown_on"]) for row in rows}


def record_morning_content(conn: sqlite3.Connection, content_type: str,
                           content_key: str, shown_on: date) -> None:
    if content_type not in {"advice", "question"}:
        raise ValueError("Invalid morning content type")
    with _lock:
        conn.execute(
            "INSERT INTO morning_content_history(content_type, content_key, shown_on) "
            "VALUES (?, ?, ?) ON CONFLICT(content_type, content_key) "
            "DO UPDATE SET shown_on = excluded.shown_on",
            (content_type, str(content_key), shown_on.isoformat()),
        )
        conn.commit()


def record_mute(
    conn: sqlite3.Connection,
    user_id: int,
    mute_time: Optional[int] = None,
    peer_id: int | None = None,
) -> None:
    """Increment only aggregate mute counters; no per-mute history is stored."""
    timestamp = int(time.time()) if mute_time is None else int(mute_time)
    stat_date = datetime.fromtimestamp(
        timestamp, config.CHAT_TZ
    ).date().isoformat()

    with _lock:
        if peer_id is not None:
            conn.execute("""INSERT INTO chat_mute_stats(stat_date, peer_id, user_id, mutes)
                VALUES (?, ?, ?, 1) ON CONFLICT(stat_date, peer_id, user_id)
                DO UPDATE SET mutes = mutes + 1""", (stat_date, peer_id, user_id))
            conn.commit()
            return
        conn.execute(
            """
            INSERT INTO daily_user_stats(stat_date, user_id, messages, mutes)
            VALUES (?, ?, 0, 1)
            ON CONFLICT(stat_date, user_id)
            DO UPDATE SET mutes = mutes + 1
            """,
            (stat_date, user_id),
        )
        conn.execute(
            """
            INSERT INTO daily_stats(stat_date, messages, mutes)
            VALUES (?, 0, 1)
            ON CONFLICT(stat_date)
            DO UPDATE SET mutes = mutes + 1
            """,
            (stat_date,),
        )
        conn.commit()


def get_daily_user_stats(
    conn: sqlite3.Connection,
    stat_date: date,
    user_ids: list[int],
) -> dict[int, dict[str, int]]:
    if not user_ids:
        return {}

    key = stat_date.isoformat()
    unique_ids = list(dict.fromkeys(int(uid) for uid in user_ids if int(uid) > 0))
    if not unique_ids:
        return {}

    placeholders = ",".join("?" for _ in unique_ids)
    with _lock:
        rows = conn.execute(
            f"""
            SELECT user_id, messages, mutes
            FROM daily_user_stats
            WHERE stat_date = ? AND user_id IN ({placeholders})
            """,
            (key, *unique_ids),
        ).fetchall()

    result = {
        user_id: {"messages": 0, "mutes": 0}
        for user_id in unique_ids
    }
    for row in rows:
        user_id = int(row["user_id"])
        result[user_id] = {
            "messages": int(row["messages"] or 0),
            "mutes": int(row["mutes"] or 0),
        }
    return result


def get_daily_stats(
    conn: sqlite3.Connection,
    stat_date: date,
) -> dict:
    key = stat_date.isoformat()
    history_start = (stat_date - timedelta(days=7)).isoformat()
    with _lock:
        total = conn.execute(
            "SELECT messages, mutes, photos, videos, music, voices FROM daily_stats WHERE stat_date = ?",
            (key,),
        ).fetchone()
        top = conn.execute(
            """
            SELECT user_id, messages
            FROM daily_user_stats
            WHERE stat_date = ? AND messages > 0
            ORDER BY messages DESC, user_id ASC
            LIMIT 5
            """,
            (key,),
        ).fetchall()
        active_users = conn.execute(
            "SELECT COUNT(*) FROM daily_user_stats "
            "WHERE stat_date = ? AND messages > 0",
            (key,),
        ).fetchone()[0]
        history_messages = conn.execute(
            "SELECT COALESCE(SUM(messages), 0) FROM daily_stats "
            "WHERE stat_date >= ? AND stat_date < ?",
            (history_start, key),
        ).fetchone()[0]

    messages = int(total["messages"]) if total else 0
    average_messages = int(history_messages or 0) / 7
    activity_percent = round(messages / average_messages * 100) if average_messages else None

    return {
        "date": key,
        "messages": messages,
        "active_users": int(active_users or 0),
        "activity_percent": activity_percent,
        "activity_average_messages": average_messages,
        "mutes": int(total["mutes"]) if total else 0,
        "photos": int(total["photos"]) if total else 0,
        "videos": int(total["videos"]) if total else 0,
        "music": int(total["music"]) if total else 0,
        "voices": int(total["voices"]) if total else 0,
        "top_users": [
            (int(row["user_id"]), int(row["messages"])) for row in top
        ],
    }


def record_daily_chat_stats(conn: sqlite3.Connection, stat_date: date) -> dict[str, int]:
    """Persist new all-time highs for active users and daily message count."""
    stats = get_daily_stats(conn, stat_date)
    candidates = {
        "active_users": stats["active_users"],
        "daily_messages": stats["messages"],
    }
    new_records = {}
    with atomic(conn):
        for metric, value in candidates.items():
            if value is None or value <= 0:
                continue
            row = conn.execute(
                "SELECT record_value FROM chat_stat_records WHERE metric = ?",
                (metric,),
            ).fetchone()
            if row is None or value > row["record_value"]:
                conn.execute(
                    "INSERT INTO chat_stat_records(metric, record_value, stat_date) "
                    "VALUES (?, ?, ?) ON CONFLICT(metric) DO UPDATE SET "
                    "record_value = excluded.record_value, stat_date = excluded.stat_date",
                    (metric, value, stat_date.isoformat()),
                )
                new_records[metric] = int(value)
    return new_records


def get_chat_stat_records(conn: sqlite3.Connection) -> dict[str, dict]:
    with _lock:
        rows = conn.execute(
            "SELECT metric, record_value, stat_date FROM chat_stat_records"
        ).fetchall()
    return {
        row["metric"]: {
            "value": int(row["record_value"]),
            "stat_date": row["stat_date"],
        }
        for row in rows
    }


def get_hero_message_record(conn: sqlite3.Connection, candidate=None):
    """Return the all-time daily message record, including an uncommitted candidate."""
    with _lock:
        row = conn.execute(
            "SELECT stat_date, user_id, messages FROM king_history "
            "ORDER BY messages DESC, stat_date ASC, user_id ASC LIMIT 1"
        ).fetchone()
    record = (
        (row["stat_date"], int(row["user_id"]), int(row["messages"]))
        if row else None
    )
    if candidate and (record is None or candidate[2] > record[2]):
        record = candidate
    return record


def get_weekly_stats(
    conn: sqlite3.Connection,
    start_date: date,
    end_date: date,
) -> dict:
    with _lock:
        totals = conn.execute(
            """
            SELECT COALESCE(SUM(messages), 0) AS messages,
                   COALESCE(SUM(mutes), 0) AS mutes,
                   COALESCE(SUM(photos), 0) AS photos,
                   COALESCE(SUM(videos), 0) AS videos,
                   COALESCE(SUM(music), 0) AS music,
                   COALESCE(SUM(voices), 0) AS voices
            FROM daily_stats
            WHERE stat_date >= ? AND stat_date < ?
            """,
            (start_date.isoformat(), end_date.isoformat()),
        ).fetchone()

        top = conn.execute(
            """
            SELECT user_id, SUM(messages) AS messages
            FROM daily_user_stats
            WHERE stat_date >= ? AND stat_date < ?
            GROUP BY user_id
            HAVING SUM(messages) > 0
            ORDER BY messages DESC, user_id ASC
            LIMIT 5
            """,
            (start_date.isoformat(), end_date.isoformat()),
        ).fetchall()

        scoped_mutes = conn.execute("""SELECT COALESCE(SUM(mutes), 0)
            FROM chat_mute_stats WHERE stat_date >= ? AND stat_date < ? AND peer_id = ?""",
            (start_date.isoformat(), end_date.isoformat(), config.CHAT_PEER_ID)).fetchone()[0]

    return {
        "messages": int(totals["messages"] or 0),
        "mutes": int(scoped_mutes),
        "photos": int(totals["photos"] or 0),
        "videos": int(totals["videos"] or 0),
        "music": int(totals["music"] or 0),
        "voices": int(totals["voices"] or 0),
        "top_users": [
            (int(row["user_id"]), int(row["messages"])) for row in top
        ],
    }


def get_king(
    conn: sqlite3.Connection,
    stat_date: date,
) -> Optional[tuple[int, int]]:
    key = stat_date.isoformat()
    with _lock:
        row = conn.execute(
            """
            SELECT user_id, messages
            FROM king_history
            WHERE stat_date = ?
            """,
            (key,),
        ).fetchone()
    if not row:
        return None
    return int(row["user_id"]), int(row["messages"])


def save_king(
    conn: sqlite3.Connection,
    stat_date: date,
    user_id: int,
    messages: int,
) -> bool:
    key = stat_date.isoformat()
    with _lock:
        existing = conn.execute(
            "SELECT 1 FROM king_history WHERE stat_date = ?",
            (key,),
        ).fetchone()
        if existing:
            return False
        conn.execute(
            """
            INSERT INTO king_history(stat_date, user_id, messages)
            VALUES (?, ?, ?)
            """,
            (key, user_id, messages),
        )
        conn.commit()
        return True


def save_hero_title(
    conn: sqlite3.Connection,
    period_type: str,
    period_key: str,
    user_id: int,
    messages: int,
) -> bool:
    if period_type not in {"day", "week", "month", "year"}:
        raise ValueError(f"Unsupported hero period: {period_type}")
    with _lock:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO hero_titles(period_type, period_key, user_id, messages) "
            "VALUES (?, ?, ?, ?)",
            (period_type, str(period_key), int(user_id), int(messages)),
        )
        conn.commit()
        return cursor.rowcount == 1


def get_hero_title(conn: sqlite3.Connection, period_type: str, period_key: str):
    with _lock:
        row = conn.execute(
            "SELECT user_id, messages FROM hero_titles WHERE period_type = ? AND period_key = ?",
            (period_type, str(period_key)),
        ).fetchone()
    return (int(row["user_id"]), int(row["messages"])) if row else None


def get_active_hero_title(conn: sqlite3.Connection, user_id: int, today: date):
    week_start = (today - timedelta(days=today.weekday())).isoformat()
    keys = {
        "day": today.isoformat(),
        "week": week_start,
        "month": today.strftime("%Y-%m"),
        "year": today.strftime("%Y"),
    }
    priority = {"day": 1, "week": 2, "month": 3, "year": 4}
    conditions = " OR ".join("(period_type = ? AND period_key = ?)" for _ in keys)
    params = [int(user_id)] + [item for pair in keys.items() for item in pair]
    with _lock:
        rows = conn.execute(
            f"SELECT period_type, period_key, user_id, messages FROM hero_titles "
            f"WHERE user_id = ? AND ({conditions})",
            params,
        ).fetchall()
    if not rows:
        return None
    row = max(rows, key=lambda item: priority[item["period_type"]])
    return {
        "period_type": row["period_type"],
        "period_key": row["period_key"],
        "user_id": int(row["user_id"]),
        "messages": int(row["messages"]),
    }


def get_user_hero_title_stats(conn: sqlite3.Connection, user_id: int) -> dict[str, tuple[int, str | None]]:
    with _lock:
        rows = conn.execute(
            "SELECT period_type, COUNT(*) AS total, MAX(period_key) AS last_key "
            "FROM hero_titles WHERE user_id = ? GROUP BY period_type",
            (int(user_id),),
        ).fetchall()
    result = {name: (0, None) for name in ("day", "week", "month", "year")}
    for row in rows:
        result[row["period_type"]] = (int(row["total"]), row["last_key"])
    with _lock:
        legacy = conn.execute(
            "SELECT COUNT(*) AS total, MAX(date(k.stat_date, '+1 day')) AS last_key "
            "FROM king_history k WHERE k.user_id = ? AND NOT EXISTS ("
            "SELECT 1 FROM hero_titles h WHERE h.period_type = 'day' "
            "AND h.period_key = date(k.stat_date, '+1 day'))",
            (int(user_id),),
        ).fetchone()
    if legacy and int(legacy["total"] or 0):
        current_count, current_last = result["day"]
        legacy_last = legacy["last_key"]
        result["day"] = (
            current_count + int(legacy["total"]),
            max(item for item in (current_last, legacy_last) if item),
        )
    return result


def get_top_user_messages(
    conn: sqlite3.Connection,
    start_date: date,
    end_date: date,
    limit: int = 5,
) -> list[tuple[int, int]]:
    with _lock:
        rows = conn.execute(
            "SELECT user_id, SUM(messages) AS messages FROM daily_user_stats "
            "WHERE stat_date >= ? AND stat_date < ? GROUP BY user_id "
            "HAVING SUM(messages) > 0 ORDER BY messages DESC, user_id ASC LIMIT ?",
            (start_date.isoformat(), end_date.isoformat(), max(1, int(limit))),
        ).fetchall()
    return [(int(row["user_id"]), int(row["messages"])) for row in rows]


def get_top_reputation(conn: sqlite3.Connection, limit: int = 10) -> list[tuple[int, int]]:
    """Return users with positive net reputation, highest first."""
    with _lock:
        rows = conn.execute(
            "SELECT receiver_id, SUM(value) AS reputation FROM reputation_votes "
            "GROUP BY receiver_id HAVING SUM(value) > 0 "
            "ORDER BY reputation DESC, receiver_id ASC LIMIT ?",
            (max(1, int(limit)),),
        ).fetchall()
    return [(int(row["receiver_id"]), int(row["reputation"])) for row in rows]


def has_reputation_vote(
    conn: sqlite3.Connection,
    giver_id: int,
    week_key: str,
) -> bool:
    with _lock:
        row = conn.execute(
            "SELECT 1 FROM reputation_votes WHERE giver_id = ? AND week_key = ? LIMIT 1",
            (giver_id, week_key),
        ).fetchone()
    return row is not None


def get_reputation(conn: sqlite3.Connection, user_id: int) -> int:
    with _lock:
        row = conn.execute(
            """
            SELECT COALESCE(SUM(value), 0) AS reputation
            FROM reputation_votes
            WHERE receiver_id = ?
            """,
            (user_id,),
        ).fetchone()
    return int(row["reputation"] or 0)


def get_user_profile_stats(
    conn: sqlite3.Connection, user_id: int, today: date
) -> dict[str, int | tuple[str, int] | None]:
    """Return social-chat profile activity and all-time hero count for a user."""
    today_key = today.isoformat()
    week_start = (today - timedelta(days=6)).isoformat()
    with _lock:
        activity = conn.execute(
            """
            SELECT COALESCE(SUM(CASE WHEN stat_date = ? THEN messages ELSE 0 END), 0) AS today,
                   COALESCE(SUM(messages), 0) AS last_7_days
            FROM daily_user_stats
            WHERE user_id = ? AND stat_date >= ? AND stat_date <= ?
            """,
            (today_key, user_id, week_start, today_key),
        ).fetchone()
        all_time_messages = conn.execute(
            "SELECT COALESCE(SUM(messages), 0) FROM daily_user_stats WHERE user_id = ?",
            (user_id,),
        ).fetchone()[0]
        best_day = conn.execute(
            """
            SELECT stat_date, messages FROM daily_user_stats
            WHERE user_id = ? AND messages > 0
            ORDER BY messages DESC, stat_date ASC LIMIT 1
            """,
            (user_id,),
        ).fetchone()

    hero_titles = get_user_hero_title_stats(conn, user_id)
    return {
        "today": int(activity["today"] or 0),
        "last_7_days": int(activity["last_7_days"] or 0),
        "all_time_messages": int(all_time_messages or 0),
        "best_day": (best_day["stat_date"], int(best_day["messages"])) if best_day else None,
        "hero_count": hero_titles["day"][0],
        "hero_titles": hero_titles,
    }


def add_reputation_vote(
    conn: sqlite3.Connection,
    giver_id: int,
    receiver_id: int,
    value: int,
    week_key: str,
    now: Optional[int] = None,
    *,
    is_admin: bool = False,
    is_premium: bool = False,
    premium_daily_limit: int = 5,
) -> bool:
    if giver_id == receiver_id or value not in (-1, 1):
        return False

    timestamp = int(time.time()) if now is None else int(now)
    with atomic(conn):
        if not is_admin:
            if is_premium:
                local_date = datetime.fromtimestamp(timestamp, config.CHAT_TZ).date()
                day_start = int(datetime.combine(
                    local_date, datetime.min.time(), tzinfo=config.CHAT_TZ
                ).timestamp())
                day_end = int(datetime.combine(
                    local_date + timedelta(days=1), datetime.min.time(), tzinfo=config.CHAT_TZ
                ).timestamp())
                if conn.execute(
                    "SELECT 1 FROM reputation_votes WHERE giver_id = ? AND receiver_id = ? AND created_at >= ? AND created_at < ? LIMIT 1",
                    (giver_id, receiver_id, day_start, day_end),
                ).fetchone():
                    return False
                distinct_receivers_today = conn.execute(
                    "SELECT COUNT(DISTINCT receiver_id) FROM reputation_votes "
                    "WHERE giver_id = ? AND created_at >= ? AND created_at < ?",
                    (giver_id, day_start, day_end),
                ).fetchone()[0]
                if int(distinct_receivers_today) >= int(premium_daily_limit):
                    return False
            else:
                existing = conn.execute(
                    "SELECT 1 FROM reputation_votes WHERE giver_id = ? AND week_key = ? LIMIT 1",
                    (giver_id, week_key),
                ).fetchone()
                if existing:
                    return False
        try:
            conn.execute(
                "INSERT INTO reputation_votes(giver_id, receiver_id, week_key, value, created_at) VALUES (?, ?, ?, ?, ?)",
                (giver_id, receiver_id, week_key, value, timestamp),
            )
            return True
        except sqlite3.IntegrityError:
            return False


def claim_processed_message(
    conn: sqlite3.Connection,
    peer_id: int,
    message_id: int,
    processed_at: Optional[int] = None,
) -> bool:
    if peer_id <= 0 or message_id <= 0:
        return True

    timestamp = int(time.time()) if processed_at is None else int(processed_at)
    with _lock:
        try:
            conn.execute(
                """
                INSERT INTO processed_messages(peer_id, message_id, processed_at)
                VALUES (?, ?, ?)
                """,
                (peer_id, message_id, timestamp),
            )
            conn.commit()
            return True
        except sqlite3.IntegrityError:
            return False


def get_command_cooldown(
    conn: sqlite3.Connection,
    user_id: int,
    command: str,
    target_user_id: int = 0,
) -> int:
    with _lock:
        row = conn.execute(
            """
            SELECT last_used_at
            FROM command_cooldowns
            WHERE user_id = ? AND command = ? AND target_user_id = ?
            """,
            (user_id, command, target_user_id),
        ).fetchone()
    return int(row["last_used_at"]) if row else 0


def claim_daily_command_slot(
    conn: sqlite3.Connection,
    user_id: int,
    command: str,
    slot_count: int,
    day_start: int,
    day_end: int,
    now: int,
) -> int:
    """Claim one of a bounded number of daily slots without adding a schema table."""
    if slot_count < 1 or day_start >= day_end:
        return 0
    with atomic(conn):
        for slot in range(1, slot_count + 1):
            row = conn.execute(
                "SELECT last_used_at FROM command_cooldowns "
                "WHERE user_id = ? AND command = ? AND target_user_id = ?",
                (user_id, command, slot),
            ).fetchone()
            if row and day_start <= int(row["last_used_at"]) < day_end:
                continue
            if row:
                conn.execute(
                    "UPDATE command_cooldowns SET last_used_at = ? "
                    "WHERE user_id = ? AND command = ? AND target_user_id = ?",
                    (now, user_id, command, slot),
                )
            else:
                conn.execute(
                    "INSERT INTO command_cooldowns(user_id, command, target_user_id, last_used_at) "
                    "VALUES (?, ?, ?, ?)",
                    (user_id, command, slot, now),
                )
            conn.commit()
            return slot
    return 0


def set_command_cooldown(
    conn: sqlite3.Connection,
    user_id: int,
    command: str,
    target_user_id: int,
    now: Optional[int] = None,
) -> None:
    timestamp = int(time.time()) if now is None else int(now)
    with _lock:
        conn.execute(
            """
            INSERT INTO command_cooldowns(user_id, command, target_user_id, last_used_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id, command, target_user_id)
            DO UPDATE SET last_used_at = excluded.last_used_at
            """,
            (user_id, command, target_user_id, timestamp),
        )
        conn.commit()


def queue_bot_message(
    conn: sqlite3.Connection,
    message_id: int,
    peer_id: int,
    delete_at: int,
) -> None:
    if message_id <= 0:
        return
    with _lock:
        conn.execute(
            """
            INSERT OR REPLACE INTO bot_messages(message_id, peer_id, delete_at)
            VALUES (?, ?, ?)
            """,
            (message_id, peer_id, delete_at),
        )
        conn.commit()


def get_due_bot_messages(
    conn: sqlite3.Connection,
    now: Optional[int] = None,
) -> list[tuple[int, int]]:
    timestamp = int(time.time()) if now is None else int(now)
    with _lock:
        rows = conn.execute(
            """
            SELECT message_id, peer_id
            FROM bot_messages
            WHERE delete_at <= ?
            ORDER BY delete_at ASC
            """,
            (timestamp,),
        ).fetchall()
    return [(int(row["message_id"]), int(row["peer_id"])) for row in rows]


def remove_bot_message(conn: sqlite3.Connection, message_id: int) -> None:
    with _lock:
        conn.execute(
            "DELETE FROM bot_messages WHERE message_id = ?",
            (message_id,),
        )
        conn.commit()


def scheduler_event_claimed(
    conn: sqlite3.Connection,
    event_key: str,
) -> bool:
    with _lock:
        row = conn.execute(
            "SELECT 1 FROM scheduler_state WHERE event_key = ? LIMIT 1",
            (event_key,),
        ).fetchone()
    return row is not None


def claim_scheduler_event(
    conn: sqlite3.Connection,
    event_key: str,
    now: Optional[int] = None,
) -> bool:
    timestamp = int(time.time()) if now is None else int(now)
    with _lock:
        try:
            conn.execute(
                """
                INSERT INTO scheduler_state(event_key, created_at)
                VALUES (?, ?)
                """,
                (event_key, timestamp),
            )
            conn.commit()
            return True
        except sqlite3.IntegrityError:
            return False


def enqueue(conn, kind, payload, next_attempt=None):
    timestamp = int(time.time()) if next_attempt is None else int(next_attempt)
    with _lock:
        cursor = conn.execute(
            'INSERT INTO outbox(kind, payload, created_at, next_attempt) VALUES (?, ?, ?, ?)',
            (kind, json.dumps(payload, ensure_ascii=False), int(time.time()), timestamp),
        )
        conn.commit()
        return cursor.lastrowid


def due_operations(conn, now=None):
    now = int(time.time()) if now is None else now
    with _lock:
        return conn.execute(
            "SELECT * FROM outbox WHERE status = 'pending' AND next_attempt <= ? ORDER BY id LIMIT 100",
            (now,),
        ).fetchall()


def finish_operation(conn, operation_id, now=None):
    with _lock:
        conn.execute("UPDATE outbox SET done_at = ?, status = 'done' WHERE id = ?",
                     (int(time.time()) if now is None else now, operation_id))
        conn.commit()


def retry_operation(conn, operation_id, error, now=None):
    now = int(time.time()) if now is None else now
    with _lock:
        row = conn.execute('SELECT attempts FROM outbox WHERE id = ?', (operation_id,)).fetchone()
        delay = min(300, 5 * 2 ** min(row['attempts'], 6))
        conn.execute('UPDATE outbox SET attempts = attempts + 1, next_attempt = ?, last_error = ? WHERE id = ?',
                     (now + delay, str(error)[:500], operation_id))
        conn.commit()


def stop_operation(conn, operation_id, error, status='failed', *, attempted=False):
    if status not in {'failed', 'cancelled'}:
        raise ValueError(status)
    with _lock:
        conn.execute('UPDATE outbox SET status = ?, last_error = ?, attempts = attempts + ? WHERE id = ?',
                     (status, str(error)[:500], int(attempted), operation_id))
        conn.commit()


def cancel_pending_rank_mute(conn, user_id: int, rank_title: str) -> int:
    """Burn an unconfirmed rank mute when its owner advances to another rank."""
    with _lock:
        rows = conn.execute(
            "SELECT id, payload FROM outbox WHERE kind = 'mute' AND status = 'pending'"
        ).fetchall()
    matching = []
    first_segment_pending = False
    for row in rows:
        payload = json.loads(row['payload'])
        if (payload.get('rank_user_id') != int(user_id) or
                payload.get('rank_title') != rank_title):
            continue
        matching.append(int(row['id']))
        if payload.get('segment_index', 0) == 0:
            first_segment_pending = True
    if not first_segment_pending:
        return 0
    for operation_id in matching:
        stop_operation(
            conn, operation_id,
            'Право ранга сгорело при повышении до подтверждения мута.',
            status='cancelled',
        )
    return len(matching)


def queue_cleanup(conn, peer_id, message_id, cmid, delete_at):
    if message_id <= 0 and cmid <= 0:
        raise ValueError('A message identifier is required for cleanup')
    with _lock:
        conn.execute('INSERT OR IGNORE INTO cleanup_tasks(peer_id, message_id, cmid, delete_at) '
                     'VALUES (?, ?, ?, ?)', (peer_id, message_id, cmid, delete_at))
        conn.commit()


def confirmed_mute_deadline(conn, peer_id, user_id):
    with _lock:
        row = conn.execute(
            "SELECT mute_until FROM users WHERE peer_id = ? AND user_id = ?",
            (int(peer_id), int(user_id)),
        ).fetchone()
        return int(row["mute_until"]) if row else 0


def clear_confirmed_mute(conn, peer_id, user_id, expected_until):
    with _lock:
        conn.execute(
            "UPDATE users SET mute_until = 0 WHERE peer_id = ? AND user_id = ? AND mute_until <= ?",
            (int(peer_id), int(user_id), int(expected_until)),
        )
        conn.commit()


def mute_deadline(conn, peer_id, user_id):
    with _lock:
        row = conn.execute('SELECT mute_until FROM users WHERE peer_id = ? AND user_id = ?',
                           (peer_id, user_id)).fetchone()
        deadline = int(row['mute_until']) if row else 0
        # Include queued restrictions, without treating them as confirmed VK mutes.
        for row in conn.execute("SELECT payload FROM outbox WHERE kind = 'mute' AND status = 'pending'"):
            payload = json.loads(row['payload'])
            if payload['peer_id'] == peer_id and payload['user_id'] == user_id:
                deadline = max(deadline, payload['until'])
        return deadline


def confirm_mute(conn, peer_id, user_id, until):
    with _lock:
        _get_or_create(conn, user_id, peer_id)
        conn.execute('UPDATE users SET mute_until = MAX(mute_until, ?), warnings = warnings + 1 '
                     'WHERE peer_id = ? AND user_id = ?', (until, peer_id, user_id))
        conn.commit()


def store_inbox(conn, event_key, message, now=None):
    timestamp = int(time.time()) if now is None else now
    with _lock:
        conn.execute('INSERT OR IGNORE INTO inbox(event_key, payload, created_at) VALUES (?, ?, ?)',
                     (event_key, json.dumps(message, ensure_ascii=False), timestamp))
        conn.commit()


def due_inbox(conn, now=None):
    timestamp = int(time.time()) if now is None else now
    with _lock:
        return conn.execute('SELECT * FROM inbox WHERE done_at = 0 AND next_attempt <= ? '
                            'ORDER BY created_at, event_key LIMIT 100', (timestamp,)).fetchall()


def finish_inbox(conn, event_key):
    with _lock:
        conn.execute('UPDATE inbox SET done_at = ? WHERE event_key = ?', (int(time.time()), event_key))
        conn.commit()


def retry_inbox(conn, event_key):
    with _lock:
        row = conn.execute('SELECT attempts FROM inbox WHERE event_key = ?', (event_key,)).fetchone()
        delay = min(300, 5 * 2 ** min(row['attempts'], 6))
        conn.execute('UPDATE inbox SET attempts = attempts + 1, next_attempt = ? WHERE event_key = ?',
                     (int(time.time()) + delay, event_key))
        conn.commit()


def prune_operational_history(conn, now=None):
    cutoff = (int(time.time()) if now is None else now) - config.HISTORY_RETENTION_SECONDS
    with _lock:
        conn.execute('DELETE FROM processed_messages WHERE processed_at < ?', (cutoff,))
        conn.execute('DELETE FROM inbox WHERE done_at > 0 AND done_at < ?', (cutoff,))
        conn.execute('DELETE FROM outbox WHERE done_at > 0 AND done_at < ?', (cutoff,))
        conn.execute('DELETE FROM scheduler_state WHERE created_at < ?', (cutoff,))
        conn.commit()



def _migration_21(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS daily_command_usage (
            user_id INTEGER NOT NULL,
            command TEXT NOT NULL,
            day_key TEXT NOT NULL,
            used INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (user_id, command, day_key)
        )
    """)



def _migration_22(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chat_duels (
            duel_id INTEGER PRIMARY KEY AUTOINCREMENT,
            peer_id INTEGER NOT NULL,
            challenger_id INTEGER NOT NULL,
            opponent_id INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK(status IN ('pending', 'active', 'completed', 'expired')),
            created_at INTEGER NOT NULL,
            accept_until INTEGER NOT NULL,
            guess_until INTEGER NOT NULL DEFAULT 0,
            challenger_guess INTEGER,
            opponent_guess INTEGER,
            target_number INTEGER,
            loser_id INTEGER,
            completed_at INTEGER NOT NULL DEFAULT 0
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS chat_duels_participants "
                 "ON chat_duels(peer_id, status, challenger_id, opponent_id)")


def _migration_23(conn: sqlite3.Connection) -> None:
    existing = {row[1] for row in conn.execute("PRAGMA table_info(chat_duels)")}
    if "game_type" not in existing:
        conn.execute("ALTER TABLE chat_duels ADD COLUMN game_type TEXT NOT NULL DEFAULT 'duel'")
    if "opened_boxes" not in existing:
        conn.execute("ALTER TABLE chat_duels ADD COLUMN opened_boxes TEXT NOT NULL DEFAULT '[]'")
    if "next_player_id" not in existing:
        conn.execute("ALTER TABLE chat_duels ADD COLUMN next_player_id INTEGER NOT NULL DEFAULT 0")
    conn.execute("CREATE INDEX IF NOT EXISTS chat_duels_game ON chat_duels(peer_id, game_type, status)")


def create_chat_roulette(conn, peer_id, challenger_id, opponent_id, now, accept_until, day_key, *, is_admin):
    with atomic(conn):
        if not is_admin and not try_consume_daily_command(
            conn, challenger_id, "roulette_challenge", day_key, 5
        ):
            return "limit", None
        active = conn.execute(
            "SELECT duel_id FROM chat_duels WHERE peer_id=? AND status IN ('pending','active') "
            "AND (challenger_id IN (?,?) OR opponent_id IN (?,?)) LIMIT 1",
            (peer_id, challenger_id, opponent_id, challenger_id, opponent_id),
        ).fetchone()
        if active:
            return "busy", None
        if not is_admin:
            used = conn.execute(
                "SELECT used FROM daily_command_usage WHERE user_id=? "
                "AND command='roulette_started' AND day_key=?",
                (challenger_id, day_key),
            ).fetchone()
            if used and used["used"] >= 1:
                return "participated", challenger_id
        cursor = conn.execute(
            "INSERT INTO chat_duels(peer_id,challenger_id,opponent_id,status,created_at,"
            "accept_until,game_type) VALUES (?,?,?,'pending',?,?,'roulette')",
            (peer_id, challenger_id, opponent_id, now, accept_until),
        )
        return "created", cursor.lastrowid


def accept_chat_roulette(conn, peer_id, user_id, now, turn_until, day_key):
    with atomic(conn):
        row = conn.execute(
            "SELECT * FROM chat_duels WHERE peer_id=? AND opponent_id=? "
            "AND game_type='roulette' AND status='pending' ORDER BY duel_id DESC LIMIT 1",
            (peer_id, user_id),
        ).fetchone()
        if row is None or row["accept_until"] <= now:
            return "missing", None
        challenger_id = row["challenger_id"]
        if challenger_id not in config.ADMIN_IDS:
            if not try_consume_daily_command(conn, challenger_id, "roulette_started", day_key, 1):
                return "limit", None
        from secrets import randbelow
        fatal_box = randbelow(6) + 1
        first = challenger_id  # The challenger always opens the first box.
        conn.execute(
            "UPDATE chat_duels SET status='active',guess_until=?,target_number=?,"
            "next_player_id=? WHERE duel_id=?",
            (turn_until, fatal_box, first, row["duel_id"]),
        )
        return "accepted", row["duel_id"]


def get_active_chat_roulette(conn, peer_id, user_id):
    with _lock:
        row = conn.execute(
            "SELECT * FROM chat_duels WHERE peer_id=? AND game_type='roulette' "
            "AND status='active' AND (challenger_id=? OR opponent_id=?) LIMIT 1",
            (peer_id, user_id, user_id),
        ).fetchone()
        return dict(row) if row else None


def open_chat_roulette_box(conn, peer_id, user_id, box, now):
    if type(box) is not int or not 1 <= box <= 6:
        return "invalid", None
    with atomic(conn):
        row = conn.execute(
            "SELECT * FROM chat_duels WHERE peer_id=? AND game_type='roulette' "
            "AND status='active' AND (challenger_id=? OR opponent_id=?) LIMIT 1",
            (peer_id, user_id, user_id),
        ).fetchone()
        if row is None:
            return "missing", None
        duel = dict(row)
        if duel["guess_until"] <= now:
            return "expired", duel
        if duel["next_player_id"] != user_id:
            return "turn", duel
        opened = json.loads(duel["opened_boxes"])
        if box in opened:
            return "occupied", duel
        opened.append(box)
        loser = user_id if box == duel["target_number"] else None
        other = duel["opponent_id"] if user_id == duel["challenger_id"] else duel["challenger_id"]
        if loser is not None:
            winner_bonus = 2 if other not in config.ADMIN_IDS and user_id in config.ADMIN_IDS else 1
            # Reuse the shared reputation and profile record system.
            conn.execute(
                "UPDATE chat_duels SET opened_boxes=?,status='completed',loser_id=?,"
                "completed_at=? WHERE duel_id=?",
                (json.dumps(opened), loser, now, duel["duel_id"]),
            )
            local_day = datetime.fromtimestamp(now, config.CHAT_TZ).date()
            key = f"roulette:{duel['duel_id']}:{local_day.isoformat()}"
            conn.execute(
                "INSERT INTO reputation_votes(giver_id,receiver_id,week_key,value,created_at) "
                "VALUES (?,?,?,?,?)",
                (-duel["duel_id"], loser, key, -1, now),
            )
            conn.execute(
                "INSERT INTO reputation_votes(giver_id,receiver_id,week_key,value,created_at) "
                "VALUES (?,?,?,?,?)",
                (-duel["duel_id"], other, key, 1, now),
            )
            if winner_bonus > 1:
                conn.execute(
                    "INSERT INTO reputation_votes(giver_id,receiver_id,week_key,value,created_at) "
                    "VALUES (?,?,?,?,?)",
                    (-duel["duel_id"], other, key + ":bonus", winner_bonus - 1, now),
                )
            duel.update(status="completed", loser_id=loser, winner_id=other,
                        winner_bonus=winner_bonus)
            outcome = "lost"
        else:
            conn.execute(
                "UPDATE chat_duels SET opened_boxes=?,next_player_id=?,guess_until=? "
                "WHERE duel_id=?",
                (json.dumps(opened), other, now + 300, duel["duel_id"]),
            )
            duel["next_player_id"] = other
            outcome = "safe"
        duel["opened_boxes"] = json.dumps(opened)
        return outcome, duel
