"""SQLite persistence layer.

The three MVP features share this small database:

  * members — who joined and which sub-team they picked
  * events  — scheduled meetings/events
  * rsvps   — one row per (event, user) response
  * agent_queries — one row per question asked to the onboarding agent

Synchronous sqlite3 is intentional. The queries here are tiny and hit a local
file, so they complete in well under a millisecond and don't meaningfully block
the bot's async event loop. If DB usage ever gets heavy, swap to aiosqlite.

All timestamps are stored as ISO-8601 strings in UTC. Callers format/parse with
datetime; this layer just stores the strings.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

import config

DB_PATH = Path(config.DB_PATH)


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    """Open a connection, commit on success, always close. Rows behave like dicts."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    """Create tables if they don't exist. Safe to call on every startup."""
    with _connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS members (
                user_id   INTEGER PRIMARY KEY,
                sub_team  TEXT,
                joined_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS events (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                title      TEXT    NOT NULL,
                starts_at  TEXT    NOT NULL,            -- ISO-8601 UTC
                location   TEXT,
                channel_id INTEGER,                     -- where the event message was posted
                message_id INTEGER,                     -- the event embed's message id
                reminded   INTEGER NOT NULL DEFAULT 0,  -- 0/1: has the reminder fired?
                created_by INTEGER NOT NULL,
                created_at TEXT    NOT NULL
            );

            CREATE TABLE IF NOT EXISTS rsvps (
                event_id     INTEGER NOT NULL,
                user_id      INTEGER NOT NULL,
                status       TEXT    NOT NULL,          -- 'going' | 'maybe' | 'cant'
                responded_at TEXT    NOT NULL,
                PRIMARY KEY (event_id, user_id),
                FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE
            );

            -- One row per question to the onboarding agent. Also used for rate limits.
            CREATE TABLE IF NOT EXISTS agent_queries (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at  TEXT    NOT NULL,            -- ISO-8601 UTC
                user_id     INTEGER NOT NULL,
                channel_id  INTEGER,                     -- NULL for DMs
                question    TEXT    NOT NULL,
                outcome     TEXT    NOT NULL DEFAULT 'pending',
                                -- answered | no_answer | max_rounds | timeout | error | pending
                has_link    INTEGER NOT NULL DEFAULT 0,  -- 0/1: cited a verified doc link
                tools_used  TEXT    NOT NULL DEFAULT '', -- comma-separated, in call order
                rounds      INTEGER NOT NULL DEFAULT 0,  -- LLM calls made
                latency_ms  INTEGER,
                feedback    INTEGER,                     -- 1 = 👍, -1 = 👎, NULL = none
                feedback_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_agent_queries_user_time
                ON agent_queries (user_id, created_at);
            """
        )


# --- members ----------------------------------------------------------------

def upsert_member(user_id: int, joined_at: str) -> None:
    """Record that a member exists. Leaves sub_team untouched if already present."""
    with _connect() as conn:
        conn.execute(
            "INSERT INTO members (user_id, joined_at) VALUES (?, ?) "
            "ON CONFLICT(user_id) DO NOTHING",
            (user_id, joined_at),
        )


def set_sub_team(user_id: int, sub_team: str, joined_at: str) -> None:
    """Set/replace a member's chosen sub-team (creates the row if needed)."""
    with _connect() as conn:
        conn.execute(
            "INSERT INTO members (user_id, sub_team, joined_at) VALUES (?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET sub_team = excluded.sub_team",
            (user_id, sub_team, joined_at),
        )


# --- events -----------------------------------------------------------------

def add_event(
    title: str,
    starts_at: str,
    location: Optional[str],
    created_by: int,
    created_at: str,
) -> int:
    """Insert an event and return its new id."""
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO events (title, starts_at, location, created_by, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (title, starts_at, location, created_by, created_at),
        )
        row_id = cur.lastrowid
        if row_id is None:  # shouldn't happen for an AUTOINCREMENT insert
            raise RuntimeError("INSERT did not return a row id for the new event")
        return row_id


def attach_message(event_id: int, channel_id: int, message_id: int) -> None:
    """Remember where an event's embed was posted, so reminders can reference it."""
    with _connect() as conn:
        conn.execute(
            "UPDATE events SET channel_id = ?, message_id = ? WHERE id = ?",
            (channel_id, message_id, event_id),
        )


def get_event(event_id: int) -> Optional[sqlite3.Row]:
    with _connect() as conn:
        return conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()


def get_unreminded_events_before(threshold: str) -> list[sqlite3.Row]:
    """Events that start at or before `threshold` (ISO UTC) and haven't been reminded.

    The reminder scheduler calls this with `now + reminder_window`.
    """
    with _connect() as conn:
        return conn.execute(
            "SELECT * FROM events WHERE reminded = 0 AND starts_at <= ? ORDER BY starts_at",
            (threshold,),
        ).fetchall()


def mark_reminded(event_id: int) -> None:
    with _connect() as conn:
        conn.execute("UPDATE events SET reminded = 1 WHERE id = ?", (event_id,))


# --- rsvps ------------------------------------------------------------------

def set_rsvp(event_id: int, user_id: int, status: str, responded_at: str) -> None:
    """Record or update one member's RSVP. One response per (event, user)."""
    with _connect() as conn:
        conn.execute(
            "INSERT INTO rsvps (event_id, user_id, status, responded_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(event_id, user_id) DO UPDATE SET "
            "status = excluded.status, responded_at = excluded.responded_at",
            (event_id, user_id, status, responded_at),
        )


def get_rsvp_counts(event_id: int) -> dict[str, int]:
    """Return {'going': n, 'maybe': n, 'cant': n} for an event."""
    counts = {"going": 0, "maybe": 0, "cant": 0}
    with _connect() as conn:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS n FROM rsvps WHERE event_id = ? GROUP BY status",
            (event_id,),
        ).fetchall()
    for row in rows:
        if row["status"] in counts:
            counts[row["status"]] = row["n"]
    return counts


def get_rsvps_by_status(event_id: int, status: str) -> list[int]:
    """Return the user ids who responded with a given status (for reminder pings)."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT user_id FROM rsvps WHERE event_id = ? AND status = ?",
            (event_id, status),
        ).fetchall()
    return [row["user_id"] for row in rows]


# --- onboarding agent -------------------------------------------------------

def start_agent_query(
    user_id: int,
    channel_id: Optional[int],
    question: str,
    now: str,
    minute_ago: str,
    day_start: str,
    per_minute: int,
    per_day: int,
    global_per_day: int,
) -> int | str:
    """Check rate limits and, if allowed, insert a 'pending' row.

    Returns the new query id, or one of 'user_minute' / 'user_day' / 'global_day'
    when a limit is hit. Check and insert share one connection with no await in
    between, so two quick requests can't both slip under the limit.
    """
    with _connect() as conn:
        def count(sql: str, params: tuple) -> int:
            return conn.execute(sql, params).fetchone()[0]

        if count("SELECT COUNT(*) FROM agent_queries WHERE created_at >= ?", (day_start,)) >= global_per_day:
            return "global_day"
        if count(
            "SELECT COUNT(*) FROM agent_queries WHERE user_id = ? AND created_at >= ?",
            (user_id, day_start),
        ) >= per_day:
            return "user_day"
        if count(
            "SELECT COUNT(*) FROM agent_queries WHERE user_id = ? AND created_at >= ?",
            (user_id, minute_ago),
        ) >= per_minute:
            return "user_minute"

        cur = conn.execute(
            "INSERT INTO agent_queries (created_at, user_id, channel_id, question) VALUES (?, ?, ?, ?)",
            (now, user_id, channel_id, question),
        )
        row_id = cur.lastrowid
        if row_id is None:
            raise RuntimeError("INSERT did not return a row id for the agent query")
        return row_id


def finish_agent_query(
    query_id: int,
    outcome: str,
    has_link: bool,
    tools_used: list[str],
    rounds: int,
    latency_ms: int,
) -> None:
    with _connect() as conn:
        conn.execute(
            "UPDATE agent_queries SET outcome = ?, has_link = ?, tools_used = ?, rounds = ?, "
            "latency_ms = ? WHERE id = ?",
            (outcome, int(has_link), ",".join(tools_used), rounds, latency_ms, query_id),
        )


def get_agent_query(query_id: int) -> Optional[sqlite3.Row]:
    with _connect() as conn:
        return conn.execute("SELECT * FROM agent_queries WHERE id = ?", (query_id,)).fetchone()


def set_agent_feedback(query_id: int, value: int, at: str) -> None:
    """value: 1 for 👍, -1 for 👎. A later click replaces the earlier one."""
    with _connect() as conn:
        conn.execute(
            "UPDATE agent_queries SET feedback = ?, feedback_at = ? WHERE id = ?",
            (value, at, query_id),
        )


def get_agent_stats() -> dict[str, float | int | str | None]:
    """Aggregate numbers for /agent-stats. Pending (unfinished) rows are excluded."""
    with _connect() as conn:
        row = conn.execute(
            """
            SELECT
                COUNT(*)                                        AS total,
                COALESCE(SUM(outcome = 'answered'), 0)          AS answered,
                COALESCE(SUM(has_link), 0)                      AS with_link,
                COALESCE(SUM(feedback = 1), 0)                  AS thumbs_up,
                COALESCE(SUM(feedback = -1), 0)                 AS thumbs_down,
                AVG(latency_ms)                                 AS avg_latency_ms,
                COUNT(DISTINCT user_id)                         AS unique_users,
                MIN(created_at)                                 AS since
            FROM agent_queries
            WHERE outcome != 'pending'
            """
        ).fetchone()
    return dict(row)
