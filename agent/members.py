"""Member tools: profile, onboarding checklist, role offers, and hand-off to a lead.

Every tool here only acts on the person talking to the agent: the user is fixed
by the code (MemberContext), never chosen by the LLM. Role checks live in code,
so nothing the model says can get past them.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

import discord

import config
import db
from agent.core import Tool
from agent.limits import limit_windows
from cogs.onboarding import SUBTEAM_ROLE_NAMES, bot_can_assign, find_role

logger = logging.getLogger("electrium-bot.agent")

# Onboarding checklist: key -> what it means. Change the list here.
CHECKLIST: dict[str, str] = {
    "read_welcome": "Read the new-member guide",
    "picked_team": "Joined a sub-team",
    "safety_training": "Read the safety training doc",
}
# Items the member can tick by telling the agent. picked_team comes from real roles.
SELF_REPORTED = ["read_welcome", "safety_training"]

# Never offered by the agent, even if someone adds them to AGENT_ASSIGNABLE_ROLES.
PROTECTED_ROLE = re.compile(
    r"\b(lead|leads|management|manager|coop|coops|co-op|co-ops|admin|administrator|"
    r"exec|executive|captain|president|director|moderator|mod)\b",
    re.IGNORECASE,
)
# A role with any of these permissions is a staff role, so a person has to give it.
ELEVATED_PERMISSIONS = (
    "administrator", "manage_guild", "manage_roles", "manage_channels", "manage_webhooks",
    "manage_messages", "manage_nicknames", "kick_members", "ban_members",
    "moderate_members", "mention_everyone",
)
MAX_PENDING_PROPOSALS = 3


def check_assignable(guild: discord.Guild, role_name: str) -> tuple[discord.Role | None, str | None]:
    """Can the agent offer this role? Returns (role, None) if yes, (None, reason) if not.

    Runs when the role is proposed AND again when the member clicks confirm.
    """
    name = role_name.strip()
    if PROTECTED_ROLE.search(name):
        return None, "Leadership, management and co-op roles can only be given by a person."
    allowed = {n.lower() for n in config.AGENT_ASSIGNABLE_ROLES}
    if name.lower() not in allowed:
        return None, f"I can only offer these roles: {', '.join(config.AGENT_ASSIGNABLE_ROLES)}."
    role = find_role(guild, name)
    if role is None:
        return None, f"The {name} role doesn't exist on the server yet."
    if PROTECTED_ROLE.search(role.name):
        return None, "Leadership, management and co-op roles can only be given by a person."
    if role.managed or any(getattr(role.permissions, p, False) for p in ELEVATED_PERMISSIONS):
        return None, f"{role.name} has moderator permissions, so a person has to give it."
    if not bot_can_assign(guild, role):
        return None, f"I can't assign {role.name} because my role is below it. Please ask an admin."
    return role, None


def is_team_role(name: str) -> bool:
    lowered = name.lower()
    return lowered in {n.lower() for n in config.AGENT_ASSIGNABLE_ROLES} or lowered in {
        n.lower() for n in SUBTEAM_ROLE_NAMES
    }


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


EscalateFn = Callable[[str, str], Awaitable[None]]  # (team, reason) -> posts the message


@dataclass
class MemberContext:
    """Who the agent is helping in this run. Built by the cog, never by the LLM."""

    user_id: int
    member: discord.Member | None  # None if they're not in a server the bot can see
    question: str
    escalate: EscalateFn | None = None
    proposals: list[int] = field(default_factory=list)  # role offers made in this run


def checklist_status(ctx: MemberContext) -> dict[str, Any]:
    done = db.get_checklist_done(ctx.user_id)
    # Already on a sub-team (e.g. via the role buttons)? Then that item is done.
    if "picked_team" not in done and ctx.member is not None and any(
        is_team_role(r.name) for r in ctx.member.roles
    ):
        db.mark_checklist_item(ctx.user_id, "picked_team", _now())
        done.add("picked_team")
    items = [{"item": k, "title": v, "done": k in done} for k, v in CHECKLIST.items()]
    remaining = [i["title"] for i in items if not i["done"]]
    return {
        "items": items,
        "done": len(items) - len(remaining),
        "total": len(items),
        "next": remaining[0] if remaining else None,
    }


def build_member_tools(ctx: MemberContext) -> dict[str, Tool]:
    def not_in_server() -> dict[str, str]:
        return {"error": "This person isn't in the team's Discord server, so I can't look them up."}

    async def get_member_profile(args: dict[str, Any]) -> Any:
        member = ctx.member
        if member is None:
            return not_in_server()
        joined = member.joined_at
        roles = [r.name for r in member.roles if r.name != "@everyone"]
        return {
            "display_name": member.display_name,
            "roles": roles,
            "sub_teams": [r for r in roles if is_team_role(r)],
            "joined_at": joined.date().isoformat() if joined else None,
            "days_in_server": (datetime.now(timezone.utc) - joined).days if joined else None,
        }

    async def get_checklist(args: dict[str, Any]) -> Any:
        return checklist_status(ctx)

    async def update_checklist(args: dict[str, Any]) -> Any:
        item = str(args.get("item", ""))
        if item not in SELF_REPORTED:
            return {"error": f"item must be one of {SELF_REPORTED}"}
        db.mark_checklist_item(ctx.user_id, item, _now())
        return checklist_status(ctx)

    async def propose_role(args: dict[str, Any]) -> Any:
        member = ctx.member
        if member is None:
            return not_in_server()
        role, problem = check_assignable(member.guild, str(args.get("role", "")))
        if role is None:
            return {"error": problem}
        if role in member.roles:
            return {"status": "already_has_role", "role": role.name}
        db.expire_role_proposals((datetime.now(timezone.utc) - timedelta(hours=24)).isoformat())
        if db.count_pending_proposals(ctx.user_id) >= MAX_PENDING_PROPOSALS:
            return {"error": "There are already unconfirmed role offers. Ask them to confirm or cancel those first."}
        proposal_id = db.create_role_proposal(ctx.user_id, member.guild.id, role.id, role.name, _now())
        ctx.proposals.append(proposal_id)
        return {
            "status": "awaiting_confirmation",
            "role": role.name,
            "note": "A confirm button appears under your answer. The role is only added "
                    "after this person clicks it. Do not say it was added.",
        }

    async def escalate_to_lead(args: dict[str, Any]) -> Any:
        if ctx.escalate is None or config.AGENT_ESCALATION_CHANNEL_ID is None:
            return {"error": "Handing off to a lead isn't set up on this server."}
        team = str(args.get("team", "default")).lower()
        if team not in config.AGENT_ESCALATION_ROLES:
            team = "default"
        if team not in config.AGENT_ESCALATION_ROLES:
            return {"error": "No lead is configured to receive hand-offs."}
        _, _, day_start = limit_windows(datetime.now(timezone.utc))
        if db.count_escalations_since(ctx.user_id, day_start) >= config.AGENT_ESCALATIONS_PER_DAY:
            return {"error": "This person was already handed to a lead today. Suggest they wait for a reply."}
        reason = " ".join(str(args.get("reason", "")).split())[:300] or "Needs help from a person."
        await ctx.escalate(team, reason)
        db.add_escalation(ctx.user_id, team, reason, _now())
        return {"status": "sent", "team": team}

    teams = sorted(config.AGENT_ESCALATION_ROLES) or ["default"]
    tools = [
        Tool(
            "get_member_profile",
            "The current user's roles, sub-teams and how long they've been in the server.",
            {"type": "object", "properties": {}},
            get_member_profile,
            kind="member",
        ),
        Tool(
            "get_checklist",
            "The current user's onboarding checklist and the next item to do.",
            {"type": "object", "properties": {}},
            get_checklist,
            kind="member",
        ),
        Tool(
            "update_checklist",
            "Mark a checklist item done for the current user. Only when they say they did it.",
            {
                "type": "object",
                "properties": {"item": {"type": "string", "enum": SELF_REPORTED}},
                "required": ["item"],
            },
            update_checklist,
            kind="member",
        ),
        Tool(
            "propose_role",
            "Offer the current user a sub-team role. They must click confirm before it is added. "
            f"Allowed roles: {', '.join(config.AGENT_ASSIGNABLE_ROLES)}.",
            {
                "type": "object",
                "properties": {"role": {"type": "string", "description": "Exact role name"}},
                "required": ["role"],
            },
            propose_role,
            kind="member",
        ),
        Tool(
            "escalate_to_lead",
            "Ask a human lead to help the current user. Posts in the leads' channel and pings them.",
            {
                "type": "object",
                "properties": {
                    "reason": {"type": "string", "description": "One sentence: what they need"},
                    "team": {"type": "string", "enum": teams},
                },
                "required": ["reason"],
            },
            escalate_to_lead,
            kind="member",
        ),
    ]
    return {t.name: t for t in tools}
