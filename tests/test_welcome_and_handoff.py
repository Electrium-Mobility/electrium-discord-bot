import asyncio
import types

import discord
import pytest

import config
import cogs.agent as agent_cog
from agent.core import Tool
from cogs.agent import WELCOME_TEXT, Agent


class FakeNewMember:
    def __init__(self, user_id, bot=False, dms_closed=False):
        self.id, self.bot, self.dms_closed, self.dms = user_id, bot, dms_closed, []

    async def send(self, text):
        if self.dms_closed:
            raise discord.Forbidden(types.SimpleNamespace(status=403, reason="Forbidden"), "closed")  # type: ignore[arg-type]
        self.dms.append(text)


@pytest.fixture
def cog(tmp_db, monkeypatch):
    monkeypatch.setattr(config, "LLM_API_KEY", "k")
    monkeypatch.setattr(config, "OUTLINE_API_URL", "https://docs.example.com")
    monkeypatch.setattr(config, "OUTLINE_API_TOKEN", "t")
    monkeypatch.setattr(agent_cog, "WELCOME_DELAY_SECONDS", 0)
    return Agent(bot=None)  # type: ignore[arg-type]


def join(cog, member):
    asyncio.run(Agent.on_member_join(cog, member))  # type: ignore[arg-type]


def newcomer(db, user_id):
    with db._connect() as conn:
        return conn.execute("SELECT * FROM agent_newcomers WHERE user_id = ?", (user_id,)).fetchone()


def test_new_member_gets_intro_dm(cog, tmp_db):
    member = FakeNewMember(1)
    join(cog, member)
    assert member.dms == [WELCOME_TEXT]
    assert newcomer(tmp_db, 1)["welcomed"] == 1
    for item in ("safety training", "Bike team", "lead"):
        assert item in WELCOME_TEXT


def test_closed_dms_still_count_as_newcomer(cog, tmp_db):
    join(cog, FakeNewMember(2, dms_closed=True))
    assert newcomer(tmp_db, 2)["welcomed"] == 0


def test_bots_and_disabled_welcome_are_skipped(cog, tmp_db, monkeypatch):
    join(cog, FakeNewMember(3, bot=True))
    assert newcomer(tmp_db, 3) is None
    monkeypatch.setattr(config, "AGENT_WELCOME_DM", False)
    member = FakeNewMember(4)
    join(cog, member)
    assert member.dms == [] and newcomer(tmp_db, 4) is not None


def test_handoff_pings_only_the_lead_role(cog, monkeypatch):
    sent = []

    class Channel(discord.abc.Messageable):
        async def _get_channel(self):
            return self

        async def send(self, content=None, **kw):  # type: ignore[override]
            sent.append((content, kw))

    monkeypatch.setattr(config, "AGENT_ESCALATION_CHANNEL_ID", 555)
    monkeypatch.setattr(config, "AGENT_ESCALATION_ROLES", {"default": 900})
    cog.bot = types.SimpleNamespace(get_channel=lambda cid: Channel())
    asyncio.run(cog.post_escalation(42, "How do I get lab access? @everyone", "default", "Needs lab access"))
    content, kw = sent[0]
    assert content.startswith("<@&900>") and "<@42>" in content and "Needs lab access" in content
    mentions = kw["allowed_mentions"]
    assert mentions.everyone is False and mentions.users is False
    assert [r.id for r in mentions.roles] == [900]


def test_ask_flow_sends_a_confirm_button_for_a_role_offer(cog, tmp_db, monkeypatch):
    from tests.fakes import FakeGuild

    monkeypatch.setattr(config, "AGENT_CHANNEL_IDS", {111})
    monkeypatch.setattr(config, "AGENT_ASSIGNABLE_ROLES", ["Bike-F25"])
    guild = FakeGuild()
    member = guild.add_member(42)

    class LLM:
        async def complete(self, messages, tools, tool_choice=None):
            if not any(m["role"] == "tool" for m in messages):
                return {"role": "assistant", "content": None, "tool_calls": [{
                    "id": "c1", "type": "function",
                    "function": {"name": "propose_role", "arguments": '{"role": "Bike-F25"}'}}]}
            return {"role": "assistant", "content": "Click the button below to join Bike-F25."}

    cog.llm = LLM()  # type: ignore[assignment]
    cog.tools = {}
    monkeypatch.setattr(cog, "find_member", lambda uid: member)

    sent = []

    class Rec:
        async def defer(self, **kw):
            pass

        async def send(self, text, **kw):
            sent.append((text, kw))

    interaction = types.SimpleNamespace(
        guild=object(), channel_id=111, user=types.SimpleNamespace(id=42), response=Rec(), followup=Rec()
    )
    asyncio.run(Agent.ask.callback(cog, interaction, "I want to join the bike team"))  # type: ignore[arg-type]

    assert len(sent) == 2
    offer_text, offer_kw = sent[1]
    assert "Bike-F25" in offer_text
    assert [c.custom_id for c in offer_kw["view"].children] == ["rolecf:1:yes", "rolecf:1:no"]
    assert guild.role("Bike-F25") not in member.roles  # still needs the click
    assert tmp_db.get_agent_query(1)["outcome"] == "handled"


def test_rejoining_member_is_not_welcomed_twice(cog, tmp_db):
    member = FakeNewMember(8)
    join(cog, member)
    join(cog, member)
    assert member.dms == [WELCOME_TEXT]
