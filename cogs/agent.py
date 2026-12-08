"""Onboarding agent: /ask, DM questions, 👍/👎 feedback and /agent-stats.

Only loaded when AGENT_ENABLED=true (see bot.py). The LLM logic lives in agent/.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands

import config
import db
from agent.core import AgentResult, build_doc_tools, run_agent
from agent.limits import LIMIT_MESSAGES, ConversationMemory, limit_windows
from agent.llm import ChatClient
from agent.outline import OutlineClient

logger = logging.getLogger("electrium-bot.agent")

MAX_QUESTION_CHARS = 1000
MAX_REPLY_CHARS = 1900  # Discord's limit is 2000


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
        self.tools = build_doc_tools(OutlineClient(config.OUTLINE_API_URL, config.OUTLINE_API_TOKEN))
        self.memory = ConversationMemory()

    def start(self, user_id: int, channel_id: int | None, question: str) -> int | str:
        """Check rate limits and log the question. Returns a query id, or a limit message."""
        now, minute_ago, day_start = limit_windows(datetime.now(timezone.utc))
        started = db.start_agent_query(
            user_id, channel_id, question, now, minute_ago, day_start,
            config.AGENT_USER_PER_MINUTE, config.AGENT_USER_PER_DAY, config.AGENT_GLOBAL_PER_DAY,
        )
        return LIMIT_MESSAGES[started] if isinstance(started, str) else started

    async def run(self, query_id: int, user_id: int, question: str) -> str:
        """Run the agent for a logged question and record how it went."""
        result: AgentResult = await run_agent(
            self.llm, self.tools, question, self.memory.get(user_id),
            timeout=config.AGENT_TIMEOUT_SECONDS,
        )
        db.finish_agent_query(
            query_id, result.outcome, bool(result.links), result.tools_used,
            result.rounds, result.latency_ms,
        )
        logger.info(
            "Agent query %s: %s, tools=%s, %d ms", query_id, result.outcome,
            ",".join(result.tools_used) or "-", result.latency_ms,
        )
        self.memory.add_turn(user_id, question, result.answer)
        return _trim(result.answer, MAX_REPLY_CHARS)

    @app_commands.command(name="ask", description="Ask the onboarding assistant about the team docs.")
    @app_commands.describe(question="Your question, e.g. Where is the safety training doc?")
    async def ask(self, interaction: discord.Interaction, question: str) -> None:
        in_dm = interaction.guild is None
        if not in_dm and interaction.channel_id not in config.AGENT_CHANNEL_IDS:
            await interaction.response.send_message(
                "I don't answer in this channel. Try the help channel, or DM me.", ephemeral=True
            )
            return
        question = _trim(question.strip(), MAX_QUESTION_CHARS)
        started = self.start(interaction.user.id, None if in_dm else interaction.channel_id, question)
        if isinstance(started, str):  # rate limited: tell only them
            await interaction.response.send_message(started, ephemeral=True)
            return
        await interaction.response.defer(thinking=True)
        reply = await self.run(started, interaction.user.id, question)
        await interaction.followup.send(
            reply,
            view=build_feedback_view(started),
            allowed_mentions=discord.AllowedMentions.none(),
            suppress_embeds=True,  # no link preview cards; the links stay clickable
        )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        """Plain DMs to the bot are treated as questions."""
        if message.author.bot or message.guild is not None or not message.content.strip():
            return
        question = _trim(message.content.strip(), MAX_QUESTION_CHARS)
        started = self.start(message.author.id, None, question)
        if isinstance(started, str):
            await message.channel.send(started)
            return
        async with message.channel.typing():
            reply = await self.run(started, message.author.id, question)
        await message.channel.send(
            reply,
            view=build_feedback_view(started),
            allowed_mentions=discord.AllowedMentions.none(),
            suppress_embeds=True,
        )

    @app_commands.command(name="agent-stats", description="Usage numbers for the onboarding assistant.")
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.guild_only()
    async def agent_stats(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(embed=build_stats_embed(db.get_agent_stats()), ephemeral=True)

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


def _pct(part: int, whole: int) -> str:
    return f"{part / whole:.0%} ({part}/{whole})" if whole else "—"


def build_stats_embed(s: dict) -> discord.Embed:
    total = int(s["total"] or 0)
    rated = int(s["thumbs_up"] or 0) + int(s["thumbs_down"] or 0)
    avg = s["avg_latency_ms"]
    embed = discord.Embed(title="Onboarding assistant stats", color=discord.Color.blurple())
    embed.add_field(name="Questions", value=str(total))
    embed.add_field(name="People who asked", value=str(s["unique_users"] or 0))
    embed.add_field(name="Answered from docs", value=_pct(int(s["answered"] or 0), total))
    embed.add_field(name="Cited a doc link", value=_pct(int(s["with_link"] or 0), total))
    embed.add_field(name="👍 rate", value=_pct(int(s["thumbs_up"] or 0), rated))
    embed.add_field(name="Avg response time", value=f"{avg / 1000:.1f} s" if avg is not None else "—")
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
    await bot.add_cog(Agent(bot))
    bot.add_dynamic_items(FeedbackButton)
