"""Rate-limit time windows and short-term conversation memory."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

# "Per day" means a Toronto calendar day, so limits reset at local midnight.
LOCAL_TZ = ZoneInfo("America/Toronto")

LIMIT_MESSAGES = {
    "user_minute": "You're asking a bit fast. Please wait a minute and try again.",
    "user_day": "You've reached today's question limit. Please try again tomorrow.",
    "global_day": "The assistant has hit its daily limit for the server. Please try again tomorrow.",
}


def limit_windows(now: datetime) -> tuple[str, str, str]:
    """Return (now, one minute ago, start of today in Toronto) as ISO UTC strings."""
    now = now.astimezone(timezone.utc)
    local_midnight = now.astimezone(LOCAL_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    return (
        now.isoformat(),
        (now - timedelta(minutes=1)).isoformat(),
        local_midnight.astimezone(timezone.utc).isoformat(),
    )


# Short-term memory: the last few turns from the database, if recent.
MEMORY_TURNS = 5          # 5 questions + 5 answers = 10 messages
MEMORY_WINDOW = timedelta(minutes=30)


def history_messages(turns: list[tuple[str, str]]) -> list[dict[str, str]]:
    """Turn (question, answer) pairs into chat messages for the LLM."""
    messages: list[dict[str, str]] = []
    for question, answer in turns:
        messages.append({"role": "user", "content": question})
        messages.append({"role": "assistant", "content": answer})
    return messages
