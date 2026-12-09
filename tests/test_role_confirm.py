"""The confirm button: only the member it was offered to can add the role."""

import asyncio
import types
from datetime import datetime, timedelta, timezone

import discord
import pytest

import config
from agent.members import MemberContext, build_member_tools
from cogs.agent import RoleConfirmButton
from tests.fakes import FakeGuild


class Response:
    def __init__(self):
        self.sent, self.edited = [], []

    async def send_message(self, text, **kw):
        self.sent.append(text)

    async def edit_message(self, **kw):
        self.edited.append(kw)


@pytest.fixture
def setup(tmp_db, monkeypatch):
    monkeypatch.setattr(config, "AGENT_ASSIGNABLE_ROLES", ["Bike-F25", "Marketing"])
    guild = FakeGuild()
    member = guild.add_member(42)
    ctx = MemberContext(user_id=42, member=member, question="join bike")  # type: ignore[arg-type]
    async def propose():
        await build_member_tools(ctx)["propose_role"].handler({"role": "Bike-F25"})

    asyncio.run(propose())
    return guild, member, ctx.proposals[0]


def click(guild, proposal_id, user_id, action="yes"):
    response = Response()
    interaction = types.SimpleNamespace(
        user=types.SimpleNamespace(id=user_id),
        client=types.SimpleNamespace(get_guild=lambda gid: guild if gid == guild.id else None),
        response=response,
    )
    asyncio.run(RoleConfirmButton(proposal_id, action).callback(interaction))  # type: ignore[arg-type]
    return response


def test_someone_else_cannot_confirm(setup, tmp_db):
    guild, member, pid = setup
    response = click(guild, pid, user_id=999)
    assert "Only the person" in response.sent[0]
    assert guild.role("Bike-F25") not in member.roles
    assert tmp_db.get_role_proposal(pid)["status"] == "pending"


def test_member_confirms_and_gets_the_role(setup, tmp_db):
    guild, member, pid = setup
    response = click(guild, pid, user_id=42)
    assert guild.role("Bike-F25") in member.roles
    assert tmp_db.get_role_proposal(pid)["status"] == "accepted"
    assert "picked_team" in tmp_db.get_checklist_done(42)
    assert response.edited[0]["view"] is None and "Added" in response.edited[0]["content"]
    # A second click does nothing.
    assert "already accepted" in click(guild, pid, user_id=42).sent[0]
    assert member.roles.count(guild.role("Bike-F25")) == 1


def test_cancel_adds_nothing(setup, tmp_db):
    guild, member, pid = setup
    click(guild, pid, user_id=42, action="no")
    assert guild.role("Bike-F25") not in member.roles
    assert tmp_db.get_role_proposal(pid)["status"] == "declined"


def test_offer_expires_after_a_day(setup, tmp_db):
    guild, member, pid = setup
    old = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
    with tmp_db._connect() as conn:
        conn.execute("UPDATE role_proposals SET created_at = ? WHERE id = ?", (old, pid))
    click(guild, pid, user_id=42)
    assert guild.role("Bike-F25") not in member.roles
    assert tmp_db.get_role_proposal(pid)["status"] == "expired"


def test_checks_run_again_at_click_time(setup, tmp_db, monkeypatch):
    guild, member, pid = setup
    monkeypatch.setattr(config, "AGENT_ASSIGNABLE_ROLES", ["Marketing"])  # Bike removed after the offer
    click(guild, pid, user_id=42)
    assert guild.role("Bike-F25") not in member.roles
    assert tmp_db.get_role_proposal(pid)["status"] == "failed"


def test_a_tampered_offer_for_a_leadership_role_is_refused(setup, tmp_db, monkeypatch):
    guild, member, _ = setup
    monkeypatch.setattr(config, "AGENT_ASSIGNABLE_ROLES", ["Management"])
    now = datetime.now(timezone.utc).isoformat()
    pid = tmp_db.create_role_proposal(42, guild.id, guild.role("Management").id, "Management", now)
    click(guild, pid, user_id=42)
    assert guild.role("Management") not in member.roles
    assert tmp_db.get_role_proposal(pid)["status"] == "failed"


def test_missing_permission_is_reported(setup, tmp_db):
    guild, member, pid = setup
    member.forbidden = True
    response = click(guild, pid, user_id=42)
    assert tmp_db.get_role_proposal(pid)["status"] == "failed"
    assert "permission" in response.edited[0]["content"]


def test_button_survives_restart():
    match = RoleConfirmButton.__discord_ui_compiled_template__.fullmatch("rolecf:7:yes")
    rebuilt = asyncio.run(RoleConfirmButton.from_custom_id(None, None, match))  # type: ignore[arg-type]
    assert (rebuilt.proposal_id, rebuilt.action) == (7, "yes")


def test_member_who_left_the_server(setup, tmp_db):
    guild, member, pid = setup
    del guild.members[42]

    async def gone(user_id):
        raise discord.NotFound(types.SimpleNamespace(status=404, reason="Not Found"), "gone")  # type: ignore[arg-type]

    guild.fetch_member = gone
    response = click(guild, pid, user_id=42)
    assert tmp_db.get_role_proposal(pid)["status"] == "failed"
    assert "Couldn't add the role" in response.edited[0]["content"]
