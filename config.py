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

# Outline wiki, e.g. https://docs.electriummobility.com
OUTLINE_API_URL: str | None = os.getenv("OUTLINE_API_URL")
OUTLINE_API_TOKEN: str | None = os.getenv("OUTLINE_API_TOKEN")

# Channels where /ask works. DMs always work. Empty = /ask only in DMs.
AGENT_CHANNEL_IDS: set[int] = _id_list_env("AGENT_CHANNEL_IDS")

# Limits.
AGENT_USER_PER_MINUTE: int = _int_env("AGENT_USER_PER_MINUTE", 5)
AGENT_USER_PER_DAY: int = _int_env("AGENT_USER_PER_DAY", 50)
AGENT_GLOBAL_PER_DAY: int = _int_env("AGENT_GLOBAL_PER_DAY", 300)
AGENT_TIMEOUT_SECONDS: int = _int_env("AGENT_TIMEOUT_SECONDS", 45)
