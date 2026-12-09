import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from agent.limits import limit_windows
from agent.privacy import redact


@pytest.mark.parametrize("text, expected", [
    ("my email is jane.doe+ev@uwaterloo.ca thanks", "my email is [email] thanks"),
    ("call me at (519) 555-0123", "call me at [phone]"),
    ("text +1 519 555 0123 please", "text [phone] please"),
    ("my student number is 20871234", "my student number is [number]"),
    ("key sk-abcdefghijklmnopqrstuv123 oops", "key [key] oops"),
    ("token ol_api_ABCDEFGHIJKLMNOPQRST", "token [key]"),
    ("MTIzNDU2Nzg5MDEyMzQ1Njc4" + ".GAbcDe." + "x" * 38 + " leaked",
     "[token] leaked"),
])
def test_redacts_personal_data_and_secrets(text, expected):
    assert redact(text) == expected


@pytest.mark.parametrize("text", [
    "What battery does the 48V 12S3P pack use?",
    "Is the meeting in E7 room 4053 at 6:30?",
    "See https://docs.electriummobility.com/doc/co-ops-cg69S8p64Y",
    "Our 2026 budget",
    "/event create when: 2026-10-30 18:00",
    "Is there a meeting on 2026-1-5 9:30?",
    "Order #12345 from the store",
])
def test_leaves_normal_questions_alone(text):
    assert redact(text) == text


def test_purge_clears_old_text_but_keeps_stats(tmp_db):
    old = datetime.now(timezone.utc) - timedelta(days=100)
    new = datetime.now(timezone.utc)
    ids = []
    for when in (old, new):
        now, m, d = limit_windows(when)
        qid = tmp_db.start_agent_query(1, None, "my question", now, m, d, 100, 100, 100)
        tmp_db.finish_agent_query(qid, "answered", True, ["search_docs"], 2, 1000, 10, 5, "an answer")
        ids.append(qid)
    tmp_db.add_escalation(1, "default", "needs access", old.isoformat())

    cutoff = (new - timedelta(days=90)).isoformat()
    assert tmp_db.purge_old_agent_text(cutoff) == 1
    assert tmp_db.purge_old_agent_text(cutoff) == 0  # already cleared
    old_row, new_row = tmp_db.get_agent_query(ids[0]), tmp_db.get_agent_query(ids[1])
    assert old_row["question"] == "[deleted]" and old_row["answer"] is None
    assert old_row["outcome"] == "answered" and old_row["prompt_tokens"] == 10  # stats kept
    assert new_row["question"] == "my question" and new_row["answer"] == "an answer"
    assert tmp_db.get_agent_stats()["total"] == 2
    with tmp_db._connect() as conn:
        assert conn.execute("SELECT reason FROM agent_escalations").fetchone()[0] == "[deleted]"
