import asyncio
import types

import discord
import pytest

import config
from agent.core import Tool
from cogs.agent import Agent

DOC = "https://docs.example.com/doc/safety-AbC"


class FakeLLM:
    async def complete(self, messages, tools, tool_choice=None):
        if not any(m["role"] == "tool" for m in messages):
            return {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "search_docs", "arguments": '{"query": "x"}'}}]}
        return {"role": "assistant", "content": f"See {DOC} @everyone"}


async def fake_search(args):
    return {"results": [{"id": "1", "title": "Safety", "snippet": "", "url": DOC}]}


class Recorder:
    def __init__(self):
        self.events = []

    async def send_message(self, text, **kw):
        self.events.append(("send_message", text, kw))

    async def defer(self, **kw):
        self.events.append(("defer", None, kw))

    async def send(self, text, **kw):
        self.events.append(("followup", text, kw))


@pytest.fixture
def cog(tmp_db, monkeypatch):
    monkeypatch.setattr(config, "LLM_API_KEY", "k")
    monkeypatch.setattr(config, "OUTLINE_API_URL", "https://docs.example.com")
    monkeypatch.setattr(config, "OUTLINE_API_TOKEN", "t")
    monkeypatch.setattr(config, "AGENT_CHANNEL_IDS", {111})
    monkeypatch.setattr(config, "AGENT_USER_PER_MINUTE", 1)
    agent = Agent(bot=None)  # type: ignore[arg-type]
    agent.llm = FakeLLM()  # type: ignore[assignment]
    agent.tools = {"search_docs": Tool("search_docs", "", {"type": "object"}, fake_search)}
    return agent


def run_ask(cog, channel_id, user_id=1):
    rec = Recorder()
    interaction = types.SimpleNamespace(
        guild=object(), channel_id=channel_id, user=types.SimpleNamespace(id=user_id),
        response=rec, followup=rec,
    )
    asyncio.run(Agent.ask.callback(cog, interaction, "How do I start?"))  # type: ignore[arg-type]
    return rec.events


def test_wrong_channel_is_refused_privately(cog, tmp_db):
    events = run_ask(cog, channel_id=999)
    assert events[0][0] == "send_message" and events[0][2]["ephemeral"] is True
    assert tmp_db.get_agent_stats()["total"] == 0


def test_answer_has_feedback_buttons_and_pings_nobody(cog, tmp_db):
    events = run_ask(cog, channel_id=111)
    assert [e[0] for e in events] == ["defer", "followup"]
    _, text, kw = events[1]
    assert DOC in text
    assert kw["allowed_mentions"].everyone is False
    assert kw["suppress_embeds"] is True
    assert [c.custom_id for c in kw["view"].children] == ["agentfb:1:up", "agentfb:1:down"]
    row = tmp_db.get_agent_query(1)
    assert row["outcome"] == "answered" and row["has_link"] == 1 and row["tools_used"] == "search_docs"


def test_rate_limited_reply_is_private(cog, tmp_db):
    run_ask(cog, channel_id=111)
    events = run_ask(cog, channel_id=111)  # limit is 1/minute in this test
    assert events == [("send_message", events[0][1], {"ephemeral": True})]
    assert "wait a minute" in events[0][1]


def test_question_is_redacted_and_first_answer_has_privacy_note(cog, tmp_db):
    rec = Recorder()
    interaction = types.SimpleNamespace(
        guild=object(), channel_id=111, user=types.SimpleNamespace(id=5), response=rec, followup=rec,
    )
    asyncio.run(Agent.ask.callback(cog, interaction, "my email is a@b.com, where do I start?"))  # type: ignore[arg-type]
    row = tmp_db.get_agent_query(1)
    assert row["question"] == "my email is [email], where do I start?"
    assert "AI service" in rec.events[-1][1]
    assert row["answer"] is not None and "AI service" not in row["answer"]  # note isn't stored
