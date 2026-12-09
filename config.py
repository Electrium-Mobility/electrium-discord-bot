"""Configuration loaded from environment / .env.

Keeping this in one place means every other module imports settings from here
rather than reading os.environ scattered around the codebase.
"""

from __future__ import annotations

import os

from dotenv import load_dotenv

load_dotenv()

# Required: the bot's login token.
DISCORD_TOKEN: str | None = os.getenv("DISCORD_TOKEN")

# Optional: a single guild (server) ID. When set, slash commands sync to that
# server instantly — ideal for development. When unset, commands sync globally.
_guild_raw = os.getenv("GUILD_ID", "").strip()
GUILD_ID: int | None = int(_guild_raw) if _guild_raw.isdigit() else None

# Where the SQLite file lives.
DB_PATH: str = os.getenv("DB_PATH", "electrium_bot.db")


# --- Onboarding agent (LLM + Outline docs) ---------------------------------
# Off unless AGENT_ENABLED=true. When off, cogs/agent.py is not loaded at all.

def _bool_env(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    return int(raw) if raw.isdigit() else default


def _id_list_env(name: str) -> set[int]:
    """Comma-separated Discord ids, e.g. "123,456"."""
    return {int(p) for p in os.getenv(name, "").replace(" ", "").split(",") if p.isdigit()}


AGENT_ENABLED: bool = _bool_env("AGENT_ENABLED")

# Any OpenAI-compatible chat completions API. Defaults to DeepSeek.
LLM_API_KEY: str | None = os.getenv("DEEPSEEK_API_KEY")
LLM_BASE_URL: str = os.getenv("LLM_BASE_URL", "https://api.deepseek.com")
LLM_MODEL: str = os.getenv("LLM_MODEL", "deepseek-flash")


def _float_env(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


# Price in USD per 1M tokens, only used to estimate cost in /agent-stats.
# Copy from your provider's pricing page; 0 = don't show a cost estimate.
LLM_PRICE_INPUT_PER_M: float = _float_env("LLM_PRICE_INPUT_PER_M", 0)
LLM_PRICE_OUTPUT_PER_M: float = _float_env("LLM_PRICE_OUTPUT_PER_M", 0)

# Outline wiki, e.g. https://docs.electriummobility.com
OUTLINE_API_URL: str | None = os.getenv("OUTLINE_API_URL")
OUTLINE_API_TOKEN: str | None = os.getenv("OUTLINE_API_TOKEN")

# Outline collections the agent may read, comma-separated collection ids. Strongly
# recommended: anything the token can see would otherwise be readable by anyone
# who asks. List the ids with: python scripts/list_outline_collections.py
OUTLINE_COLLECTION_IDS: set[str] = {
    p.strip() for p in os.getenv("OUTLINE_COLLECTION_IDS", "").split(",") if p.strip()
}

# Channels where /ask works. DMs always work. Empty = /ask only in DMs.
AGENT_CHANNEL_IDS: set[int] = _id_list_env("AGENT_CHANNEL_IDS")

# Limits.
AGENT_USER_PER_MINUTE: int = _int_env("AGENT_USER_PER_MINUTE", 5)
AGENT_USER_PER_DAY: int = _int_env("AGENT_USER_PER_DAY", 50)
AGENT_GLOBAL_PER_DAY: int = _int_env("AGENT_GLOBAL_PER_DAY", 300)
AGENT_TIMEOUT_SECONDS: int = _int_env("AGENT_TIMEOUT_SECONDS", 45)
# Question/answer text is cleared after this many days; the counts for stats stay.
AGENT_RETENTION_DAYS: int = _int_env("AGENT_RETENTION_DAYS", 90)

# --- Onboarding agent, phase 2: actions for new members --------------------

def _list_env(name: str, default: str) -> list[str]:
    return [p.strip() for p in os.getenv(name, default).split(",") if p.strip()]


def _team_role_map_env(name: str) -> dict[str, int]:
    """"default=123,electrical=456" -> {"default": 123, "electrical": 456}."""
    result: dict[str, int] = {}
    for part in os.getenv(name, "").split(","):
        key, _, value = part.partition("=")
        if key.strip() and value.strip().isdigit():
            result[key.strip().lower()] = int(value.strip())
    return result


# Roles the agent may PROPOSE. The member still has to click confirm. Leadership
# roles are refused in code even if someone adds them here (see agent/members.py).
AGENT_ASSIGNABLE_ROLES: list[str] = _list_env(
    "AGENT_ASSIGNABLE_ROLES", "Bike-F25,Skateboard-F25,MidBike-F25,F25-FW-ELEC-Project,Marketing"
)

# Where escalate_to_lead posts, and which role to ping per team ("default" = fallback).
AGENT_ESCALATION_CHANNEL_ID: int | None = _int_env("AGENT_ESCALATION_CHANNEL_ID", 0) or None
AGENT_ESCALATION_ROLES: dict[str, int] = _team_role_map_env("AGENT_ESCALATION_ROLES")
AGENT_ESCALATIONS_PER_DAY: int = _int_env("AGENT_ESCALATIONS_PER_DAY", 2)

# DM new members an intro when they join the server.
AGENT_WELCOME_DM: bool = _bool_env("AGENT_WELCOME_DM", True)
