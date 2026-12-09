from datetime import datetime, timedelta, timezone

from agent.limits import MEMORY_TURNS, MEMORY_WINDOW, history_messages, limit_windows

T0 = datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc)  # 10:00 in Toronto


def ask(db, user, at, per_minute=5, per_day=50, global_per_day=300):
    now, minute_ago, day_start = limit_windows(at)
    return db.start_agent_query(user, None, "q", now, minute_ago, day_start, per_minute, per_day, global_per_day)


def test_five_per_minute_per_user(tmp_db):
    results = [ask(tmp_db, 1, T0 + timedelta(seconds=i)) for i in range(6)]
    assert all(isinstance(r, int) for r in results[:5])
    assert results[5] == "user_minute"
    # Another user is not affected.
    assert isinstance(ask(tmp_db, 2, T0 + timedelta(seconds=6)), int)
    # A minute later it works again.
    assert isinstance(ask(tmp_db, 1, T0 + timedelta(seconds=61)), int)


def test_daily_limit_per_user_resets_at_toronto_midnight(tmp_db):
    for i in range(3):
        assert isinstance(ask(tmp_db, 1, T0 + timedelta(minutes=2 * i), per_day=3), int)
    assert ask(tmp_db, 1, T0 + timedelta(minutes=10), per_day=3) == "user_day"
    # 23:59 Toronto is still the same day; 00:01 Toronto the next day is fine.
    same_day = datetime(2026, 12, 9, 4, 59, tzinfo=timezone.utc)
    next_day = datetime(2026, 12, 9, 5, 1, tzinfo=timezone.utc)
    assert ask(tmp_db, 1, same_day, per_day=3) == "user_day"
    assert isinstance(ask(tmp_db, 1, next_day, per_day=3), int)


def test_global_daily_limit(tmp_db):
    for user in range(4):
        assert isinstance(ask(tmp_db, user, T0 + timedelta(minutes=user), global_per_day=4), int)
    assert ask(tmp_db, 99, T0 + timedelta(minutes=5), global_per_day=4) == "global_day"


def test_limit_windows():
    now, minute_ago, day_start = limit_windows(T0)
    assert minute_ago == (T0 - timedelta(minutes=1)).isoformat()
    assert day_start == "2026-12-08T05:00:00+00:00"  # Toronto midnight in winter (UTC-5)


def finished(db, user, at, question, answer, outcome="answered"):
    now, m, d = limit_windows(at)
    qid = db.start_agent_query(user, None, question, now, m, d, 100, 100, 100)
    db.finish_agent_query(qid, outcome, True, [], 1, 100, answer=answer)


def test_memory_comes_from_the_database_and_survives_restarts(tmp_db):
    for i in range(7):
        finished(tmp_db, 1, T0 + timedelta(minutes=i), f"q{i}", f"a{i}")
    finished(tmp_db, 1, T0 + timedelta(minutes=8), "broken", "fallback", outcome="error")
    finished(tmp_db, 2, T0, "other user", "x")

    since = (T0 + timedelta(minutes=9) - MEMORY_WINDOW).isoformat()
    turns = tmp_db.get_recent_turns(1, since, MEMORY_TURNS)
    assert [q for q, _ in turns] == ["q2", "q3", "q4", "q5", "q6"]  # last 5, oldest first, no failures
    history = history_messages(turns)
    assert len(history) == 10 and history[0] == {"role": "user", "content": "q2"}


def test_memory_forgets_after_the_window(tmp_db):
    finished(tmp_db, 1, T0, "old q", "old a")
    later = T0 + MEMORY_WINDOW + timedelta(minutes=1)
    assert tmp_db.get_recent_turns(1, (later - MEMORY_WINDOW).isoformat(), MEMORY_TURNS) == []
