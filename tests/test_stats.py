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
