"""SQLite persistence layer.

The three MVP features share this small database:

  * members — who joined and which sub-team they picked
  * events  — scheduled meetings/events
  * rsvps   — one row per (event, user) response
  * agent_queries — one row per question asked to the onboarding agent
  * agent_newcomers, onboarding_checklist, role_proposals, agent_escalations
    — onboarding agent phase 2 (welcomes, checklist, role offers, hand-offs)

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
                                -- answered | handled | no_answer | max_rounds | timeout | error | pending
                has_link    INTEGER NOT NULL DEFAULT 0,  -- 0/1: cited a verified doc link
                tools_used  TEXT    NOT NULL DEFAULT '', -- comma-separated, in call order
                rounds      INTEGER NOT NULL DEFAULT 0,  -- LLM calls made
                latency_ms  INTEGER,
                feedback    INTEGER,                     -- 1 = 👍, -1 = 👎, NULL = none
                feedback_at TEXT,
                prompt_tokens     INTEGER,               -- summed over all LLM calls
                completion_tokens INTEGER,
                answer      TEXT                         -- the reply (used as short-term memory)
            );
            CREATE INDEX IF NOT EXISTS idx_agent_queries_user_time
                ON agent_queries (user_id, created_at);

            -- Members who joined while the agent was on (for "did newcomers use it").
            CREATE TABLE IF NOT EXISTS agent_newcomers (
                user_id    INTEGER PRIMARY KEY,
                joined_at  TEXT    NOT NULL,
                welcomed   INTEGER NOT NULL DEFAULT 0   -- 0/1: intro DM was delivered
            );

            -- Onboarding checklist: one row per finished item.
            CREATE TABLE IF NOT EXISTS onboarding_checklist (
                user_id  INTEGER NOT NULL,
                item     TEXT    NOT NULL,
                done_at  TEXT    NOT NULL,
                PRIMARY KEY (user_id, item)
            );

            -- Roles the agent offered. Only the member's own click can accept one.
            CREATE TABLE IF NOT EXISTS role_proposals (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id     INTEGER NOT NULL,
                guild_id    INTEGER NOT NULL,
                role_id     INTEGER NOT NULL,
                role_name   TEXT    NOT NULL,
                created_at  TEXT    NOT NULL,
                status      TEXT    NOT NULL DEFAULT 'pending',
                                -- pending | accepted | declined | expired | failed
                decided_at  TEXT
            );

            -- Questions handed to a human lead.
            CREATE TABLE IF NOT EXISTS agent_escalations (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id     INTEGER NOT NULL,
                team        TEXT    NOT NULL,
                reason      TEXT    NOT NULL,
                created_at  TEXT    NOT NULL
            );
            """
        )
        _add_missing_columns(conn)


# Columns added after a table was first released. Existing databases get them on startup.
_LATER_COLUMNS = {
    "agent_queries": {
        "prompt_tokens": "INTEGER",
        "completion_tokens": "INTEGER",
        "answer": "TEXT",
    },
}


def _add_missing_columns(conn: sqlite3.Connection) -> None:
    for table, columns in _LATER_COLUMNS.items():
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, decl in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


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
    prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
    answer: str | None = None,
) -> None:
    with _connect() as conn:
        conn.execute(
            "UPDATE agent_queries SET outcome = ?, has_link = ?, tools_used = ?, rounds = ?, "
            "latency_ms = ?, prompt_tokens = ?, completion_tokens = ?, answer = ? WHERE id = ?",
            (outcome, int(has_link), ",".join(tools_used), rounds, latency_ms,
             prompt_tokens, completion_tokens, answer, query_id),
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
                COALESCE(SUM(outcome = 'handled'), 0)           AS handled,
                COALESCE(SUM(has_link), 0)                      AS with_link,
                COALESCE(SUM(feedback = 1), 0)                  AS thumbs_up,
                COALESCE(SUM(feedback = -1), 0)                 AS thumbs_down,
                AVG(latency_ms)                                 AS avg_latency_ms,
                AVG(prompt_tokens)                              AS avg_prompt_tokens,
                AVG(completion_tokens)                          AS avg_completion_tokens,
                COALESCE(SUM(prompt_tokens), 0)                 AS total_prompt_tokens,
                COALESCE(SUM(completion_tokens), 0)             AS total_completion_tokens,
                COUNT(DISTINCT user_id)                         AS unique_users,
                MIN(created_at)                                 AS since
            FROM agent_queries
            WHERE outcome != 'pending'
            """
        ).fetchone()
    return dict(row)


# --- onboarding agent: phase 2 ----------------------------------------------

def record_newcomer(user_id: int, joined_at: str) -> bool:
    """Record a first-time joiner. False if they were already recorded (a rejoin)."""
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO agent_newcomers (user_id, joined_at) VALUES (?, ?) "
            "ON CONFLICT(user_id) DO NOTHING",
            (user_id, joined_at),
        )
        return cur.rowcount == 1


def mark_newcomer_welcomed(user_id: int) -> None:
    with _connect() as conn:
        conn.execute("UPDATE agent_newcomers SET welcomed = 1 WHERE user_id = ?", (user_id,))


def get_checklist_done(user_id: int) -> set[str]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT item FROM onboarding_checklist WHERE user_id = ?", (user_id,)
        ).fetchall()
    return {r["item"] for r in rows}


def mark_checklist_item(user_id: int, item: str, at: str) -> None:
    """Mark an item done. Marking it again keeps the first time."""
    with _connect() as conn:
        conn.execute(
            "INSERT INTO onboarding_checklist (user_id, item, done_at) VALUES (?, ?, ?) "
            "ON CONFLICT(user_id, item) DO NOTHING",
            (user_id, item, at),
        )


def create_role_proposal(user_id: int, guild_id: int, role_id: int, role_name: str, at: str) -> int:
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO role_proposals (user_id, guild_id, role_id, role_name, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (user_id, guild_id, role_id, role_name, at),
        )
        row_id = cur.lastrowid
        if row_id is None:
            raise RuntimeError("INSERT did not return a row id for the role proposal")
        return row_id


def count_pending_proposals(user_id: int) -> int:
    with _connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM role_proposals WHERE user_id = ? AND status = 'pending'",
            (user_id,),
        ).fetchone()[0]


def get_role_proposal(proposal_id: int) -> Optional[sqlite3.Row]:
    with _connect() as conn:
        return conn.execute("SELECT * FROM role_proposals WHERE id = ?", (proposal_id,)).fetchone()


def decide_role_proposal(proposal_id: int, status: str, at: str) -> bool:
    """Move a pending proposal to its final status. False if it was already decided.

    The WHERE status = 'pending' makes this a one-shot switch, so a double click
    can't apply the same proposal twice.
    """
    with _connect() as conn:
        cur = conn.execute(
            "UPDATE role_proposals SET status = ?, decided_at = ? WHERE id = ? AND status = 'pending'",
            (status, at, proposal_id),
        )
        return cur.rowcount == 1


def count_escalations_since(user_id: int, since: str) -> int:
    with _connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM agent_escalations WHERE user_id = ? AND created_at >= ?",
            (user_id, since),
        ).fetchone()[0]


def add_escalation(user_id: int, team: str, reason: str, at: str) -> None:
    with _connect() as conn:
        conn.execute(
            "INSERT INTO agent_escalations (user_id, team, reason, created_at) VALUES (?, ?, ?, ?)",
            (user_id, team, reason, at),
        )


def get_onboarding_stats(checklist_items: list[str]) -> dict[str, float | int | None]:
    """Phase 2 numbers for /agent-stats. checklist_items: the item keys that count."""
    placeholders = ",".join("?" for _ in checklist_items) or "''"
    with _connect() as conn:
        newcomers = conn.execute("SELECT COUNT(*) FROM agent_newcomers").fetchone()[0]
        newcomers_who_asked = conn.execute(
            "SELECT COUNT(*) FROM agent_newcomers n WHERE EXISTS ("
            "  SELECT 1 FROM agent_queries q WHERE q.user_id = n.user_id AND q.outcome != 'pending')"
        ).fetchone()[0]
        items_done = conn.execute(
            f"SELECT COUNT(*) FROM onboarding_checklist c JOIN agent_newcomers n "
            f"ON n.user_id = c.user_id WHERE c.item IN ({placeholders})",
            tuple(checklist_items),
        ).fetchone()[0]
        proposals = conn.execute(
            "SELECT COUNT(*) AS total, COALESCE(SUM(status = 'accepted'), 0) AS accepted, "
            "COALESCE(SUM(status = 'pending'), 0) AS pending FROM role_proposals"
        ).fetchone()
        escalations = conn.execute("SELECT COUNT(*) FROM agent_escalations").fetchone()[0]
    return {
        "newcomers": newcomers,
        "newcomers_who_asked": newcomers_who_asked,
        "avg_checklist_done": (items_done / newcomers) if newcomers else None,
        "checklist_size": len(checklist_items),
        "roles_proposed": proposals["total"],
        "roles_accepted": proposals["accepted"],
        "roles_pending": proposals["pending"],
        "escalations": escalations,
    }


def purge_old_agent_text(before: str) -> int:
    """Clear question/answer/reason text older than `before`. Stats columns are kept."""
    with _connect() as conn:
        cur = conn.execute(
            "UPDATE agent_queries SET question = '[deleted]', answer = NULL "
            "WHERE created_at < ? AND question != '[deleted]'",
            (before,),
        )
        conn.execute(
            "UPDATE agent_escalations SET reason = '[deleted]' WHERE created_at < ? AND reason != '[deleted]'",
            (before,),
        )
        return cur.rowcount


def count_finished_queries(user_id: int) -> int:
    with _connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM agent_queries WHERE user_id = ? AND outcome != 'pending'",
            (user_id,),
        ).fetchone()[0]


def get_recent_turns(user_id: int, since: str, limit: int = 5) -> list[tuple[str, str]]:
    """The user's last few (question, answer) pairs since `since`, oldest first.

    Used as short-term memory, so it survives restarts. Failed runs are skipped.
    """
    with _connect() as conn:
        rows = conn.execute(
            "SELECT question, answer FROM agent_queries "
            "WHERE user_id = ? AND created_at >= ? AND answer IS NOT NULL "
            "AND outcome IN ('answered', 'handled', 'no_answer') AND question != '[deleted]' "
            "ORDER BY id DESC LIMIT ?",
            (user_id, since, limit),
        ).fetchall()
    return [(r["question"], r["answer"]) for r in reversed(rows)]


def expire_role_proposals(before: str) -> int:
    """Mark offers that were never clicked as expired."""
    with _connect() as conn:
        cur = conn.execute(
            "UPDATE role_proposals SET status = 'expired', decided_at = ? "
            "WHERE status = 'pending' AND created_at < ?",
            (before, before),
        )
        return cur.rowcount
