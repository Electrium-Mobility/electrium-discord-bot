from datetime import datetime, timedelta, timezone

from agent.limits import ConversationMemory, limit_windows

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


def test_memory_keeps_last_ten_and_expires():
    clock = [0.0]
    mem = ConversationMemory(max_messages=10, ttl_seconds=1800, clock=lambda: clock[0])
    for i in range(7):
        mem.add_turn(1, f"q{i}", f"a{i}")
    history = mem.get(1)
    assert len(history) == 10
    assert history[0]["content"] == "q2" and history[-1]["content"] == "a6"
    assert mem.get(2) == []
    clock[0] = 1801
    assert mem.get(1) == []
