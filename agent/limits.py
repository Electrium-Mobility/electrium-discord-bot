"""Rate-limit time windows and short-term conversation memory."""

from __future__ import annotations

import time
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Callable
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


class ConversationMemory:
    """Last few messages per user, forgotten after a quiet period.

    Only the user's questions and the final answers are kept (not tool output),
    so old document text can't pile up in later prompts.
    """

    def __init__(self, max_messages: int = 10, ttl_seconds: float = 30 * 60,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.max_messages = max_messages
        self.ttl = ttl_seconds
        self._clock = clock
        self._data: dict[int, tuple[float, deque[dict[str, str]]]] = {}

    def get(self, user_id: int) -> list[dict[str, str]]:
        entry = self._data.get(user_id)
        if entry is None:
            return []
        last_seen, messages = entry
        if self._clock() - last_seen > self.ttl:
            del self._data[user_id]
            return []
        return list(messages)

    def add_turn(self, user_id: int, question: str, answer: str) -> None:
        messages = deque(self.get(user_id), maxlen=self.max_messages)
        messages.append({"role": "user", "content": question})
        messages.append({"role": "assistant", "content": answer})
        self._data[user_id] = (self._clock(), messages)
