import asyncio
import json

import pytest

import config
from agent.members import CHECKLIST, MemberContext, build_member_tools, check_assignable
from tests.fakes import FakeGuild

WHITELIST = ["Bike-F25", "Skateboard-F25", "MidBike-F25", "F25-FW-ELEC-Project", "Marketing"]


@pytest.fixture(autouse=True)
def whitelist(monkeypatch):
    monkeypatch.setattr(config, "AGENT_ASSIGNABLE_ROLES", list(WHITELIST))


def call(tools, name, **args):
    return asyncio.run(tools[name].handler(args))


# --- role whitelist ----------------------------------------------------------

def test_whitelisted_role_is_allowed_case_insensitively():
    guild = FakeGuild()
    role, problem = check_assignable(guild, "bike-f25")  # type: ignore[arg-type]
    assert problem is None and role is not None and role.name == "Bike-F25"


@pytest.mark.parametrize("name", ["Management", "Team-Leads", "coop", "Project Lead", "Admin", "co-op"])
def test_leadership_roles_are_refused_even_if_whitelisted(monkeypatch, name):
    monkeypatch.setattr(config, "AGENT_ASSIGNABLE_ROLES", WHITELIST + [name])
    role, problem = check_assignable(FakeGuild(), name)  # type: ignore[arg-type]
    assert role is None and "only be given by a person" in (problem or "")


def test_role_not_on_whitelist_is_refused():
    role, problem = check_assignable(FakeGuild(), "Some-Other-Team")  # type: ignore[arg-type]
    assert role is None and "I can only offer" in (problem or "")


def test_whitelisted_role_with_mod_permissions_is_refused():
    role, problem = check_assignable(FakeGuild(), "F25-FW-ELEC-Project")  # type: ignore[arg-type]
    assert role is None and "moderator permissions" in (problem or "")


def test_role_above_the_bot_is_refused():
    role, problem = check_assignable(FakeGuild(), "MidBike-F25")  # type: ignore[arg-type]
    assert role is None and "my role is below it" in (problem or "")


def test_missing_role_is_refused(monkeypatch):
    monkeypatch.setattr(config, "AGENT_ASSIGNABLE_ROLES", WHITELIST + ["Gokart-F25"])
    role, problem = check_assignable(FakeGuild(), "Gokart-F25")  # type: ignore[arg-type]
    assert role is None and "doesn't exist" in (problem or "")


# --- propose_role tool ---------------------------------------------------------

def make(tmp_db, roles=(), escalate=None):
    guild = FakeGuild()
    member = guild.add_member(42, roles)
    ctx = MemberContext(user_id=42, member=member, question="q", escalate=escalate)  # type: ignore[arg-type]
    return guild, member, ctx, build_member_tools(ctx)


def test_propose_role_only_creates_a_pending_offer(tmp_db):
    guild, member, ctx, tools = make(tmp_db)
    result = call(tools, "propose_role", role="Bike-F25")
    assert result["status"] == "awaiting_confirmation"
    assert len(ctx.proposals) == 1
    row = tmp_db.get_role_proposal(ctx.proposals[0])
    assert (row["user_id"], row["role_name"], row["status"]) == (42, "Bike-F25", "pending")
    assert guild.role("Bike-F25") not in member.roles  # nothing was added yet


def test_propose_management_is_refused_and_creates_nothing(tmp_db):
    _, _, ctx, tools = make(tmp_db)
    assert "error" in call(tools, "propose_role", role="Management")
    assert ctx.proposals == []


def test_propose_role_they_already_have(tmp_db):
    _, _, ctx, tools = make(tmp_db, roles=["Bike-F25"])
    assert call(tools, "propose_role", role="Bike-F25")["status"] == "already_has_role"
    assert ctx.proposals == []


def test_pending_offers_are_capped(tmp_db):
    _, _, _, tools = make(tmp_db)
    for _ in range(3):
        assert call(tools, "propose_role", role="Bike-F25")["status"] == "awaiting_confirmation"
    assert "error" in call(tools, "propose_role", role="Marketing")


# --- profile and checklist -------------------------------------------------

def test_profile_lists_roles_and_sub_teams(tmp_db):
    _, _, _, tools = make(tmp_db, roles=["Bike-F25", "coop"])
    profile = call(tools, "get_member_profile")
    assert profile["roles"] == ["Bike-F25", "coop"]
    assert profile["sub_teams"] == ["Bike-F25"]
    assert profile["days_in_server"] == 3


def test_checklist_starts_empty_and_updates(tmp_db):
    _, _, _, tools = make(tmp_db)
    start = call(tools, "get_checklist")
    assert (start["done"], start["total"]) == (0, len(CHECKLIST))
    after = call(tools, "update_checklist", item="safety_training")
    assert after["done"] == 1
    assert {i["item"]: i["done"] for i in after["items"]}["safety_training"] is True


def test_picked_team_comes_from_real_roles_not_from_the_model(tmp_db):
    _, _, _, tools = make(tmp_db)
    assert "error" in call(tools, "update_checklist", item="picked_team")
    _, _, _, tools_with_team = make(tmp_db, roles=["Marketing"])
    done = {i["item"]: i["done"] for i in call(tools_with_team, "get_checklist")["items"]}
    assert done["picked_team"] is True


def test_tools_refuse_when_user_is_not_in_the_server(tmp_db):
    tools = build_member_tools(MemberContext(user_id=7, member=None, question="q"))
    assert "error" in call(tools, "get_member_profile")
    assert "error" in call(tools, "propose_role", role="Bike-F25")


def test_no_tool_lets_the_model_pick_another_user():
    tools = build_member_tools(MemberContext(user_id=7, member=None, question="q"))
    for tool in tools.values():
        assert "user" not in json.dumps(tool.parameters["properties"]).lower()


# --- escalate_to_lead ------------------------------------------------------

@pytest.fixture
def escalation_config(monkeypatch):
    monkeypatch.setattr(config, "AGENT_ESCALATION_CHANNEL_ID", 555)
    monkeypatch.setattr(config, "AGENT_ESCALATION_ROLES", {"default": 900, "electrical": 901})
    monkeypatch.setattr(config, "AGENT_ESCALATIONS_PER_DAY", 2)


def test_escalation_posts_and_is_limited_per_day(tmp_db, escalation_config):
    sent = []

    async def escalate(team, reason):
        sent.append((team, reason))

    _, _, _, tools = make(tmp_db, escalate=escalate)
    assert call(tools, "escalate_to_lead", reason="Needs lab access", team="electrical")["status"] == "sent"
    assert call(tools, "escalate_to_lead", reason="x" * 1000, team="nonexistent")["team"] == "default"
    assert "error" in call(tools, "escalate_to_lead", reason="third time")
    assert sent[0] == ("electrical", "Needs lab access")
    assert len(sent[1][1]) == 300 and len(sent) == 2


def test_escalation_not_configured(tmp_db, monkeypatch):
    monkeypatch.setattr(config, "AGENT_ESCALATION_CHANNEL_ID", None)
    _, _, _, tools = make(tmp_db)
    assert "error" in call(tools, "escalate_to_lead", reason="help")
