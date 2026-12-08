"""Minimal client for an OpenAI-compatible chat completions API (DeepSeek by default)."""

from __future__ import annotations

from typing import Any

import aiohttp


class LLMError(Exception):
    """The LLM API failed. The message never includes the API key."""


class ChatClient:
    def __init__(self, base_url: str, api_key: str, model: str, timeout: float = 30) -> None:
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.model = model
        self._api_key = api_key
        self._timeout = aiohttp.ClientTimeout(total=timeout)

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str | None = None,
    ) -> dict[str, Any]:
        """Send the conversation + tool definitions, return the assistant message dict.

        tool_choice="none" keeps the tools visible but forbids calling them.
        """
        payload: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": 0.2}
        if tools:  # some APIs reject an empty tools list
            payload["tools"] = tools
            if tool_choice:
                payload["tool_choice"] = tool_choice
        data = await self._post(payload)
        try:
            return data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as e:
            raise LLMError("Unexpected response shape from the LLM API") from e

    async def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self._api_key}"}
        async with aiohttp.ClientSession(timeout=self._timeout) as session:
            async with session.post(self.url, json=payload, headers=headers) as resp:
                if resp.status != 200:
                    raise LLMError(f"LLM API returned HTTP {resp.status}")
                return await resp.json()
