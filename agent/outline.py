"""Outline wiki API: search and read team docs."""

from __future__ import annotations

import html
import re
from typing import Any

import aiohttp

_TAG = re.compile(r"<[^>]+>")


class OutlineError(Exception):
    """The Outline API failed. The message never includes the token."""


def clean_snippet(text: str, max_chars: int = 300) -> str:
    """Outline's search context has <b> highlight tags and HTML entities; strip them."""
    text = html.unescape(_TAG.sub("", text or ""))
    text = " ".join(text.split())
    return text if len(text) <= max_chars else text[: max_chars - 1] + "…"


class OutlineClient:
    def __init__(self, base_url: str, token: str, timeout: float = 15) -> None:
        # Accept both "https://docs.x.com" and "https://docs.x.com/api".
        base = base_url.rstrip("/")
        if base.endswith("/api"):
            base = base[: -len("/api")]
        self.base_url = base
        self._token = token
        self._timeout = aiohttp.ClientTimeout(total=timeout)

    def full_url(self, path: str) -> str:
        """Outline returns document urls like '/doc/co-ops-cg69S8p64Y'."""
        if path.startswith("http"):
            return path
        return self.base_url + "/" + path.lstrip("/")

    async def search(self, query: str, limit: int = 5) -> list[dict[str, str]]:
        limit = max(1, min(int(limit), 10))
        data = await self._post("documents.search", {"query": query, "limit": limit})
        results = []
        for item in data.get("data", [])[:limit]:
            doc = item.get("document") or {}
            if not doc.get("id"):
                continue
            results.append({
                "id": doc["id"],
                "title": doc.get("title", ""),
                "snippet": clean_snippet(item.get("context", "")),
                "url": self.full_url(doc.get("url", "")),
            })
        return results

    async def read(self, doc_id: str, max_chars: int = 6000) -> dict[str, Any]:
        data = (await self._post("documents.info", {"id": doc_id})).get("data") or {}
        text = data.get("text", "")
        truncated = len(text) > max_chars
        return {
            "id": data.get("id", doc_id),
            "title": data.get("title", ""),
            "url": self.full_url(data.get("url", "")),
            "text": text[:max_chars],
            "truncated": truncated,
        }

    async def _post(self, method: str, payload: dict[str, Any]) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self._token}"}
        url = f"{self.base_url}/api/{method}"
        async with aiohttp.ClientSession(timeout=self._timeout) as session:
            async with session.post(url, json=payload, headers=headers) as resp:
                if resp.status == 404:
                    return {"data": None}
                if resp.status != 200:
                    raise OutlineError(f"Outline API {method} returned HTTP {resp.status}")
                return await resp.json()
