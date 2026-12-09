"""Minimal client for an OpenAI-compatible chat completions API (DeepSeek by default)."""

from __future__ import annotations

from typing import Any

import aiohttp

from agent.http import post_json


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
            message = dict(data["choices"][0]["message"])
        except (KeyError, IndexError, TypeError) as e:
            raise LLMError("Unexpected response shape from the LLM API") from e
        if isinstance(data.get("usage"), dict):
            message["usage"] = data["usage"]  # popped by the agent loop, never sent back
        return message

    async def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self._api_key}"}
        try:
            status, body = await post_json(self.url, payload, headers, self._timeout)
        except aiohttp.ClientError as e:
            raise LLMError(f"Could not reach the LLM API ({type(e).__name__})") from None
        if status != 200 or body is None:
            raise LLMError(f"LLM API returned HTTP {status}")
        return body
