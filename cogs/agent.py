"""Onboarding agent: /ask, DM questions, 👍/👎 feedback, role confirmations,
hand-offs to leads, a welcome DM for new members, and /agent-stats.

Only loaded when AGENT_ENABLED=true (see bot.py). The LLM logic lives in agent/.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands
from discord.ext import commands, tasks

import config
import db
from agent.core import AgentResult, build_doc_tools, run_agent
from agent.limits import (
    LIMIT_MESSAGES,
    MEMORY_TURNS,
    MEMORY_WINDOW,
    history_messages,
    limit_windows,
)
from agent.llm import ChatClient
from agent.members import CHECKLIST, MemberContext, build_member_tools, check_assignable
from agent.outline import OutlineClient
from agent.privacy import PRIVACY_NOTE, redact

logger = logging.getLogger("electrium-bot.agent")

MAX_QUESTION_CHARS = 1000
MAX_REPLY_CHARS = 1900  # Discord's limit is 2000
PROPOSAL_TTL = timedelta(hours=24)
WELCOME_DELAY_SECONDS = 5  # let the onboarding cog's welcome DM arrive first


class FeedbackButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"agentfb:(?P<query_id>\d+):(?P<vote>up|down)",
):
    """👍 or 👎 under an answer. The custom_id carries the query id, so it survives restarts."""

    def __init__(self, query_id: int, vote: str) -> None:
        super().__init__(
            discord.ui.Button(
                emoji="👍" if vote == "up" else "👎",
                style=discord.ButtonStyle.secondary,
                custom_id=f"agentfb:{query_id}:{vote}",
            )
        )
        self.query_id = query_id
        self.vote = vote

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> FeedbackButton:
        return cls(int(match["query_id"]), match["vote"])

    async def callback(self, interaction: discord.Interaction) -> None:
        row = db.get_agent_query(self.query_id)
        if row is None:
            await interaction.response.send_message("That answer no longer exists.", ephemeral=True)
            return
        # Only the person who asked can rate, so the 👍 rate means something.
        if row["user_id"] != interaction.user.id:
            await interaction.response.send_message(
                "Only the person who asked can rate this answer.", ephemeral=True
            )
            return
        db.set_agent_feedback(
            self.query_id, 1 if self.vote == "up" else -1, datetime.now(timezone.utc).isoformat()
        )
        await interaction.response.send_message("Thanks for the feedback!", ephemeral=True)


class RoleConfirmButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"rolecf:(?P<proposal_id>\d+):(?P<action>yes|no)",
):
    """Confirm or cancel a role the agent offered. Only the person it was offered to can click.

    The role checks run again here, so a change in config (or a tampered offer)
    can't slip through between the offer and the click.
    """

    def __init__(self, proposal_id: int, action: str) -> None:
        super().__init__(
            discord.ui.Button(
                label="Add role" if action == "yes" else "Cancel",
                style=discord.ButtonStyle.success if action == "yes" else discord.ButtonStyle.secondary,
                custom_id=f"rolecf:{proposal_id}:{action}",
            )
        )
        self.proposal_id = proposal_id
        self.action = action

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> RoleConfirmButton:
        return cls(int(match["proposal_id"]), match["action"])

    async def callback(self, interaction: discord.Interaction) -> None:
        row = db.get_role_proposal(self.proposal_id)
        if row is None:
            await interaction.response.send_message("That offer no longer exists.", ephemeral=True)
            return
        if interaction.user.id != row["user_id"]:
            await interaction.response.send_message(
                "Only the person this role was offered to can confirm it.", ephemeral=True
            )
            return
        if row["status"] != "pending":
            await interaction.response.send_message(f"This offer is already {row['status']}.", ephemeral=True)
            return

        now = datetime.now(timezone.utc)
        if now - datetime.fromisoformat(row["created_at"]) > PROPOSAL_TTL:
            db.decide_role_proposal(self.proposal_id, "expired", now.isoformat())
            await interaction.response.edit_message(
                content="This offer expired. Ask the assistant again if you still want the role.", view=None
            )
            return
        if self.action == "no":
            db.decide_role_proposal(self.proposal_id, "declined", now.isoformat())
            await interaction.response.edit_message(content="Cancelled. No role was added.", view=None)
            return

        guild = interaction.client.get_guild(row["guild_id"])
        member = None
        if guild is not None:
            member = guild.get_member(row["user_id"])
            if member is None:
                try:
                    member = await guild.fetch_member(row["user_id"])
                except discord.HTTPException:  # left the server since the offer
                    member = None
        role, problem = check_assignable(guild, row["role_name"]) if guild else (None, "Server not found.")
        if member is None or role is None or role.id != row["role_id"]:
            db.decide_role_proposal(self.proposal_id, "failed", now.isoformat())
            await interaction.response.edit_message(
                content=f"Couldn't add the role: {problem or 'the role changed since it was offered.'}", view=None
            )
            return
        try:
            await member.add_roles(role, reason="Onboarding agent: member confirmed")
        except discord.Forbidden:
            db.decide_role_proposal(self.proposal_id, "failed", now.isoformat())
            await interaction.response.edit_message(
                content="I don't have permission to add that role. Please ask an admin.", view=None
            )
            return
        db.decide_role_proposal(self.proposal_id, "accepted", now.isoformat())
        db.set_sub_team(member.id, role.name, now.isoformat())
        db.mark_checklist_item(member.id, "picked_team", now.isoformat())
        await interaction.response.edit_message(
            content=f"✅ Added **{role.name}**. Your team channels should be visible now.", view=None
        )


def build_role_view(proposal_id: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(RoleConfirmButton(proposal_id, "yes"))
    view.add_item(RoleConfirmButton(proposal_id, "no"))
    return view


def build_feedback_view(query_id: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(FeedbackButton(query_id, "up"))
    view.add_item(FeedbackButton(query_id, "down"))
    return view


def _trim(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


class Agent(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        assert config.LLM_API_KEY and config.OUTLINE_API_URL and config.OUTLINE_API_TOKEN
        self.llm = ChatClient(config.LLM_BASE_URL, config.LLM_API_KEY, config.LLM_MODEL)
        self.tools = build_doc_tools(OutlineClient(
            config.OUTLINE_API_URL, config.OUTLINE_API_TOKEN,
            allowed_collections=config.OUTLINE_COLLECTION_IDS,
        ))

    async def cog_load(self) -> None:
        self.purge_old_text.start()

    async def cog_unload(self) -> None:
        self.purge_old_text.cancel()

    @tasks.loop(hours=24)
    async def purge_old_text(self) -> None:
        """Forget question/answer text after AGENT_RETENTION_DAYS. Stats stay."""
        cutoff = datetime.now(timezone.utc) - timedelta(days=config.AGENT_RETENTION_DAYS)
        cleared = db.purge_old_agent_text(cutoff.isoformat())
        if cleared:
            logger.info("Cleared text of %d agent questions older than %d days", cleared, config.AGENT_RETENTION_DAYS)

    def start(self, user_id: int, channel_id: int | None, question: str) -> int | str:
        """Check rate limits and log the question. Returns a query id, or a limit message."""
        now, minute_ago, day_start = limit_windows(datetime.now(timezone.utc))
        started = db.start_agent_query(
            user_id, channel_id, question, now, minute_ago, day_start,
            config.AGENT_USER_PER_MINUTE, config.AGENT_USER_PER_DAY, config.AGENT_GLOBAL_PER_DAY,
        )
        return LIMIT_MESSAGES[started] if isinstance(started, str) else started

    def find_member(self, user_id: int) -> discord.Member | None:
        """The user as a server member (needed for DMs, which have no server)."""
        guilds = list(getattr(self.bot, "guilds", []) or [])
        guilds.sort(key=lambda g: g.id != config.GUILD_ID)  # the configured server first
        for guild in guilds:
            member = guild.get_member(user_id)
            if member is not None:
                return member
        return None

    async def post_escalation(self, user_id: int, question: str, team: str, reason: str) -> None:
        """Post a hand-off in the leads' channel, pinging only that team's lead role."""
        channel_id = config.AGENT_ESCALATION_CHANNEL_ID
        assert channel_id is not None
        channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
        if not isinstance(channel, discord.abc.Messageable):
            raise RuntimeError("AGENT_ESCALATION_CHANNEL_ID is not a text channel")
        role_id = config.AGENT_ESCALATION_ROLES[team]
        await channel.send(
            f"<@&{role_id}> 🙋 <@{user_id}> could use a hand (via the onboarding assistant).\n"
            f"**What they need:** {reason}\n**They asked:** {_trim(question, 500)}",
            # Ping the lead role only; never @everyone or the member.
            allowed_mentions=discord.AllowedMentions(
                everyone=False, users=False, roles=[discord.Object(id=role_id)]
            ),
            suppress_embeds=True,
        )

    async def run(
        self, query_id: int, user_id: int, question: str, member: discord.Member | None = None
    ) -> tuple[str, list[int]]:
        """Run the agent for a logged question and record how it went.

        Returns the reply and the ids of any role offers that need a confirm button.
        """
        async def escalate(team: str, reason: str) -> None:
            await self.post_escalation(user_id, question, team, reason)

        ctx = MemberContext(
            user_id=user_id,
            member=member or self.find_member(user_id),
            question=question,
            escalate=escalate if config.AGENT_ESCALATION_CHANNEL_ID else None,
        )
        tools = {**self.tools, **build_member_tools(ctx)}
        since = (datetime.now(timezone.utc) - MEMORY_WINDOW).isoformat()
        history = history_messages(db.get_recent_turns(user_id, since, MEMORY_TURNS))
        result: AgentResult = await run_agent(
            self.llm, tools, question, history, timeout=config.AGENT_TIMEOUT_SECONDS,
        )
        db.finish_agent_query(
            query_id, result.outcome, bool(result.links), result.tools_used,
            result.rounds, result.latency_ms,
            prompt_tokens=result.prompt_tokens, completion_tokens=result.completion_tokens,
            answer=result.answer,
        )
        logger.info(
            "Agent query %s: %s, tools=%s, %d ms", query_id, result.outcome,
            ",".join(result.tools_used) or "-", result.latency_ms,
        )
        reply = result.answer
        if db.count_finished_queries(user_id) == 1:  # their first question
            reply += "\n\n" + PRIVACY_NOTE.format(days=config.AGENT_RETENTION_DAYS)
        return _trim(reply, MAX_REPLY_CHARS), ctx.proposals

    @app_commands.command(name="ask", description="Ask the onboarding assistant about the team docs.")
    @app_commands.describe(question="Your question, e.g. Where is the safety training doc?")
    async def ask(self, interaction: discord.Interaction, question: str) -> None:
        in_dm = interaction.guild is None
        if not in_dm and interaction.channel_id not in config.AGENT_CHANNEL_IDS:
            await interaction.response.send_message(
                "I don't answer in this channel. Try the help channel, or DM me.", ephemeral=True
            )
            return
        question = redact(_trim(question.strip(), MAX_QUESTION_CHARS))
        started = self.start(interaction.user.id, None if in_dm else interaction.channel_id, question)
        if isinstance(started, str):  # rate limited: tell only them
            await interaction.response.send_message(started, ephemeral=True)
            return
        await interaction.response.defer(thinking=True)
        member = interaction.user if isinstance(interaction.user, discord.Member) else None
        reply, proposals = await self.run(started, interaction.user.id, question, member)
        await interaction.followup.send(
            reply,
            view=build_feedback_view(started),
            allowed_mentions=discord.AllowedMentions.none(),
            suppress_embeds=True,  # no link preview cards; the links stay clickable
        )
        for proposal_id in proposals:
            await interaction.followup.send(
                _offer_text(proposal_id), view=build_role_view(proposal_id),
                allowed_mentions=discord.AllowedMentions.none(),
            )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        """Plain DMs to the bot are treated as questions."""
        if message.author.bot or message.guild is not None or not message.content.strip():
            return
        question = redact(_trim(message.content.strip(), MAX_QUESTION_CHARS))
        started = self.start(message.author.id, None, question)
        if isinstance(started, str):
            await message.channel.send(started)
            return
        async with message.channel.typing():
            reply, proposals = await self.run(started, message.author.id, question)
        await message.channel.send(
            reply,
            view=build_feedback_view(started),
            allowed_mentions=discord.AllowedMentions.none(),
            suppress_embeds=True,
        )
        for proposal_id in proposals:
            await message.channel.send(_offer_text(proposal_id), view=build_role_view(proposal_id))

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        """Record the newcomer and DM them an intro to the assistant."""
        if member.bot:
            return
        first_time = db.record_newcomer(member.id, datetime.now(timezone.utc).isoformat())
        if not first_time or not config.AGENT_WELCOME_DM:
            return  # no repeat intro for people who leave and rejoin
        await asyncio.sleep(WELCOME_DELAY_SECONDS)  # after the onboarding cog's welcome
        try:
            await member.send(WELCOME_TEXT)
        except discord.Forbidden:
            logger.info("Could not DM the agent intro to %s (DMs closed).", member)
            return
        db.mark_newcomer_welcomed(member.id)

    @app_commands.command(name="agent-stats", description="Usage numbers for the onboarding assistant.")
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.guild_only()
    async def agent_stats(self, interaction: discord.Interaction) -> None:
        db.expire_role_proposals((datetime.now(timezone.utc) - PROPOSAL_TTL).isoformat())
        embed = build_stats_embed(db.get_agent_stats(), db.get_onboarding_stats(list(CHECKLIST)))
        await interaction.response.send_message(embed=embed, ephemeral=True)

    async def cog_app_command_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        if isinstance(error, app_commands.MissingPermissions):
            msg = "Only server admins can use that command."
        else:
            msg = "Something went wrong handling that command."
            logger.exception("Unhandled app command error", exc_info=error)
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)


WELCOME_TEXT = (
    "Hi! I'm Electrium's onboarding assistant 🤖 You can DM me questions any time, "
    "or use `/ask` in the help channel. For example:\n"
    "• *What should I do first as a new member?*\n"
    "• *Where is the safety training doc?*\n"
    "• *What's left on my onboarding checklist?*\n"
    "• *I want to join the Bike team.* (I'll offer the role; you confirm it.)\n"
    "• *Can I talk to a lead?*\n\n"
    "Your checklist: " + " · ".join(CHECKLIST.values()) + ".\n\n"
    "Questions are sent to an AI service and kept for a while to improve the assistant, "
    "so please don't share personal info like your student number or phone."
)


def _offer_text(proposal_id: int) -> str:
    row = db.get_role_proposal(proposal_id)
    name = row["role_name"] if row else "this role"
    return f"Add the **{name}** role to your account? Only you can confirm. (Expires in 24 h.)"


def _cost(prompt_tokens: float, completion_tokens: float) -> float:
    return (prompt_tokens * config.LLM_PRICE_INPUT_PER_M
            + completion_tokens * config.LLM_PRICE_OUTPUT_PER_M) / 1_000_000


def _cost_text(s: dict, total: int) -> str:
    if not (config.LLM_PRICE_INPUT_PER_M or config.LLM_PRICE_OUTPUT_PER_M):
        return "set LLM_PRICE_* to show"
    spent = _cost(s.get("total_prompt_tokens") or 0, s.get("total_completion_tokens") or 0)
    per_q = spent / total if total else 0
    return f"${spent:.2f} total, ${per_q:.4f} / question"


def _pct(part: int, whole: int) -> str:
    return f"{part / whole:.0%} ({part}/{whole})" if whole else "—"


def build_stats_embed(s: dict, o: dict | None = None) -> discord.Embed:
    total = int(s["total"] or 0)
    rated = int(s["thumbs_up"] or 0) + int(s["thumbs_down"] or 0)
    avg = s["avg_latency_ms"]
    embed = discord.Embed(title="Onboarding assistant stats", color=discord.Color.blurple())
    embed.add_field(name="Questions", value=str(total))
    embed.add_field(name="People who asked", value=str(s["unique_users"] or 0))
    answered, handled = int(s["answered"] or 0), int(s.get("handled") or 0)
    embed.add_field(name="Answered from docs", value=_pct(answered, total))
    embed.add_field(name="Handled with member tools", value=_pct(handled, total))
    embed.add_field(name="Resolved (either)", value=_pct(answered + handled, total))
    embed.add_field(name="Cited a doc link", value=_pct(int(s["with_link"] or 0), total))
    embed.add_field(name="👍 rate", value=_pct(int(s["thumbs_up"] or 0), rated))
    embed.add_field(name="Avg response time", value=f"{avg / 1000:.1f} s" if avg is not None else "—")
    avg_in, avg_out = s.get("avg_prompt_tokens"), s.get("avg_completion_tokens")
    embed.add_field(
        name="Avg tokens / question",
        value=f"{avg_in:,.0f} in + {avg_out:,.0f} out" if avg_in is not None and avg_out is not None else "—",
    )
    embed.add_field(name="Est. LLM cost", value=_cost_text(s, total))
    if o is not None:
        newcomers = int(o["newcomers"] or 0)
        avg_done = o["avg_checklist_done"]
        embed.add_field(name="New members who used it", value=_pct(int(o["newcomers_who_asked"] or 0), newcomers))
        embed.add_field(
            name="Avg checklist done (new members)",
            value=f"{avg_done:.1f} / {o['checklist_size']}" if avg_done is not None else "—",
        )
        decided = int(o["roles_proposed"] or 0) - int(o.get("roles_pending") or 0)
        embed.add_field(name="Role offers accepted", value=_pct(int(o["roles_accepted"] or 0), decided))
        embed.add_field(name="Handed to a lead", value=str(o["escalations"] or 0))
    if s["since"]:
        embed.set_footer(text=f"Since {s['since'][:10]} (UTC). Rate-limited requests are not counted.")
    return embed


async def setup(bot: commands.Bot) -> None:
    missing = [
        name for name, value in (
            ("DEEPSEEK_API_KEY", config.LLM_API_KEY),
            ("OUTLINE_API_URL", config.OUTLINE_API_URL),
            ("OUTLINE_API_TOKEN", config.OUTLINE_API_TOKEN),
        ) if not value
    ]
    if missing:
        logger.error("Agent not loaded: missing %s", ", ".join(missing))
        return
    if not config.OUTLINE_COLLECTION_IDS:
        logger.warning(
            "OUTLINE_COLLECTION_IDS is not set: the agent can read every doc its token can see, "
            "and will repeat them to anyone who asks."
        )
    await bot.add_cog(Agent(bot))
    bot.add_dynamic_items(FeedbackButton, RoleConfirmButton)
