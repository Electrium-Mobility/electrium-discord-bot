import asyncio
import types

from cogs.agent import FeedbackButton, build_stats_embed
from agent.limits import limit_windows
from datetime import datetime, timezone

NOW = datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc)


def add(db, user, outcome, has_link, latency, feedback=None):
    now, minute_ago, day_start = limit_windows(NOW)
    qid = db.start_agent_query(user, None, "q", now, minute_ago, day_start, 100, 100, 100)
    db.finish_agent_query(qid, outcome, has_link, ["search_docs"], 2, latency)
    if feedback is not None:
        db.set_agent_feedback(qid, feedback, now)
    return qid


def test_stats_are_exact(tmp_db):
    add(tmp_db, 1, "answered", True, 1000, feedback=1)
    add(tmp_db, 1, "answered", True, 2000, feedback=-1)
    add(tmp_db, 2, "no_answer", False, 3000, feedback=1)
    add(tmp_db, 3, "timeout", False, 6000)
    # A question still running is not counted.
    now, m, d = limit_windows(NOW)
    tmp_db.start_agent_query(4, None, "q", now, m, d, 100, 100, 100)

    s = tmp_db.get_agent_stats()
    assert s["total"] == 4
    assert s["answered"] == 2
    assert s["with_link"] == 2
    assert s["thumbs_up"] == 2 and s["thumbs_down"] == 1
    assert s["avg_latency_ms"] == 3000
    assert s["unique_users"] == 3

    fields = {f.name: f.value for f in build_stats_embed(s).fields}
    assert fields["Questions"] == "4"
    assert fields["Answered from docs"] == "50% (2/4)"
    assert fields["Cited a doc link"] == "50% (2/4)"
    assert fields["👍 rate"] == "67% (2/3)"
    assert fields["Avg response time"] == "3.0 s"
    assert fields["People who asked"] == "3"


def test_empty_stats_do_not_divide_by_zero(tmp_db):
    fields = {f.name: f.value for f in build_stats_embed(tmp_db.get_agent_stats()).fields}
    assert fields["Answered from docs"] == "—" and fields["Avg response time"] == "—"


class FakeResponse:
    def __init__(self):
        self.sent = []

    async def send_message(self, text, ephemeral=False):
        self.sent.append(text)


def click(button, user_id):
    interaction = types.SimpleNamespace(user=types.SimpleNamespace(id=user_id), response=FakeResponse())
    asyncio.run(button.callback(interaction))
    return interaction.response.sent[0]


def test_only_the_asker_can_rate_and_last_vote_wins(tmp_db):
    qid = add(tmp_db, 1, "answered", True, 1000)
    assert "Only the person who asked" in click(FeedbackButton(qid, "up"), user_id=2)
    assert tmp_db.get_agent_query(qid)["feedback"] is None

    click(FeedbackButton(qid, "up"), user_id=1)
    click(FeedbackButton(qid, "down"), user_id=1)
    assert tmp_db.get_agent_query(qid)["feedback"] == -1


def test_feedback_button_id_survives_restart():
    button = FeedbackButton(42, "down")
    assert button.item.custom_id == "agentfb:42:down"
    match = FeedbackButton.__discord_ui_compiled_template__.fullmatch("agentfb:42:down")
    rebuilt = asyncio.run(FeedbackButton.from_custom_id(None, None, match))  # type: ignore[arg-type]
    assert (rebuilt.query_id, rebuilt.vote) == (42, "down")


def test_onboarding_stats_are_exact(tmp_db):
    from agent.members import CHECKLIST

    now = NOW.isoformat()
    for uid in (10, 11, 12, 13):
        tmp_db.record_newcomer(uid, now)
    add(tmp_db, 10, "answered", True, 1000)           # newcomer who asked
    add(tmp_db, 11, "handled", False, 1000)           # newcomer who asked
    add(tmp_db, 99, "answered", True, 1000)           # not a newcomer
    tmp_db.mark_checklist_item(10, "read_welcome", now)
    tmp_db.mark_checklist_item(10, "picked_team", now)
    tmp_db.mark_checklist_item(11, "safety_training", now)
    tmp_db.mark_checklist_item(99, "read_welcome", now)  # not a newcomer: ignored
    p1 = tmp_db.create_role_proposal(10, 1, 101, "Bike-F25", now)
    tmp_db.create_role_proposal(11, 1, 103, "Marketing", now)
    tmp_db.decide_role_proposal(p1, "accepted", now)
    tmp_db.add_escalation(12, "default", "needs access", now)

    o = tmp_db.get_onboarding_stats(list(CHECKLIST))
    assert o["newcomers"] == 4
    assert o["newcomers_who_asked"] == 2
    assert o["avg_checklist_done"] == 3 / 4
    assert (o["roles_proposed"], o["roles_accepted"], o["escalations"]) == (2, 1, 1)

    s = tmp_db.get_agent_stats()
    fields = {f.name: f.value for f in build_stats_embed(s, o).fields}
    assert fields["Answered from docs"] == "67% (2/3)"
    assert fields["Handled with member tools"] == "33% (1/3)"
    assert fields["Resolved (either)"] == "100% (3/3)"
    assert fields["New members who used it"] == "50% (2/4)"
    assert fields["Avg checklist done (new members)"] == "0.8 / 3"
    assert fields["Role offers accepted"] == "100% (1/1)"  # the other offer is still open
    assert fields["Handed to a lead"] == "1"


def test_decide_role_proposal_is_one_shot(tmp_db):
    now = NOW.isoformat()
    pid = tmp_db.create_role_proposal(1, 1, 101, "Bike-F25", now)
    assert tmp_db.decide_role_proposal(pid, "accepted", now) is True
    assert tmp_db.decide_role_proposal(pid, "declined", now) is False
    assert tmp_db.get_role_proposal(pid)["status"] == "accepted"


def test_old_database_gets_new_columns_without_losing_rows(tmp_path, monkeypatch):
    import sqlite3

    import db

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)  # agent_queries exactly as phase 1 created it
    conn.execute(
        "CREATE TABLE agent_queries (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, "
        "user_id INTEGER NOT NULL, channel_id INTEGER, question TEXT NOT NULL, "
        "outcome TEXT NOT NULL DEFAULT 'pending', has_link INTEGER NOT NULL DEFAULT 0, "
        "tools_used TEXT NOT NULL DEFAULT '', rounds INTEGER NOT NULL DEFAULT 0, latency_ms INTEGER, "
        "feedback INTEGER, feedback_at TEXT)"
    )
    conn.execute("INSERT INTO agent_queries (created_at, user_id, question, outcome) VALUES ('t', 1, 'old q', 'answered')")
    conn.commit()
    conn.close()

    monkeypatch.setattr(db, "DB_PATH", path)
    db.init_db()
    db.init_db()  # running twice is fine
    row = db.get_agent_query(1)
    assert row is not None
    assert row["question"] == "old q" and row["prompt_tokens"] is None and row["answer"] is None


def test_tokens_and_cost_in_stats(tmp_db, monkeypatch):
    import config

    now, m, d = limit_windows(NOW)
    for tokens in ((3000, 200), (1000, 600)):
        qid = tmp_db.start_agent_query(1, None, "q", now, m, d, 100, 100, 100)
        tmp_db.finish_agent_query(qid, "answered", True, [], 2, 1000, *tokens)
    s = tmp_db.get_agent_stats()
    assert (s["avg_prompt_tokens"], s["avg_completion_tokens"]) == (2000, 400)

    fields = {f.name: f.value for f in build_stats_embed(s).fields}
    assert fields["Avg tokens / question"] == "2,000 in + 400 out"
    assert fields["Est. LLM cost"] == "set LLM_PRICE_* to show"

    monkeypatch.setattr(config, "LLM_PRICE_INPUT_PER_M", 0.5)
    monkeypatch.setattr(config, "LLM_PRICE_OUTPUT_PER_M", 2.0)
    fields = {f.name: f.value for f in build_stats_embed(s).fields}
    # 4000 in * 0.5/M + 800 out * 2/M = 0.002 + 0.0016 = $0.0036 total, $0.0018 each
    assert fields["Est. LLM cost"] == "$0.00 total, $0.0018 / question"


def test_unclicked_offers_expire_and_are_left_out_of_the_rate(tmp_db):
    from datetime import timedelta

    from agent.members import CHECKLIST

    old = (NOW - timedelta(hours=30)).isoformat()
    fresh = NOW.isoformat()
    accepted = tmp_db.create_role_proposal(1, 1, 101, "Bike-F25", fresh)
    tmp_db.decide_role_proposal(accepted, "accepted", fresh)
    tmp_db.create_role_proposal(2, 1, 101, "Bike-F25", old)    # never clicked, old
    tmp_db.create_role_proposal(3, 1, 101, "Bike-F25", fresh)  # never clicked, still open

    assert tmp_db.expire_role_proposals((NOW - timedelta(hours=24)).isoformat()) == 1
    o = tmp_db.get_onboarding_stats(list(CHECKLIST))
    assert (o["roles_proposed"], o["roles_accepted"], o["roles_pending"]) == (3, 1, 1)
    fields = {f.name: f.value for f in build_stats_embed(tmp_db.get_agent_stats(), o).fields}
    assert fields["Role offers accepted"] == "50% (1/2)"  # the open one isn't counted yet
