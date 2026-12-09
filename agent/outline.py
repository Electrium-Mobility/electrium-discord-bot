"""Outline wiki API: search and read team docs."""

from __future__ import annotations

import html
import re
from typing import Any

import aiohttp

from agent.http import post_json

_TAG = re.compile(r"<[^>]+>")


class OutlineError(Exception):
    """The Outline API failed. The message never includes the token."""


def clean_snippet(text: str, max_chars: int = 300) -> str:
    """Outline's search context has <b> highlight tags and HTML entities; strip them."""
    text = html.unescape(_TAG.sub("", text or ""))
    text = " ".join(text.split())
    return text if len(text) <= max_chars else text[: max_chars - 1] + "…"


NOT_ALLOWED = {"error": "That document isn't available to the assistant."}


class OutlineClient:
    """Search and read Outline docs.

    allowed_collections: if set, only documents in these collections are ever
    returned, so the assistant can't leak docs a newcomer shouldn't see.
    """

    def __init__(
        self,
        base_url: str,
        token: str,
        timeout: float = 15,
        allowed_collections: set[str] | None = None,
    ) -> None:
        # Accept both "https://docs.x.com" and "https://docs.x.com/api".
        base = base_url.rstrip("/")
        if base.endswith("/api"):
            base = base[: -len("/api")]
        self.base_url = base
        self._token = token
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self.allowed = set(allowed_collections or ())

    def _allowed(self, doc: dict[str, Any]) -> bool:
        return not self.allowed or doc.get("collectionId") in self.allowed

    def full_url(self, path: str) -> str:
        """Outline returns document urls like '/doc/co-ops-cg69S8p64Y'."""
        if path.startswith("http"):
            return path
        return self.base_url + "/" + path.lstrip("/")

    async def search(self, query: str, limit: int = 5) -> list[dict[str, str]]:
        limit = max(1, min(int(limit), 10))
        # Ask for more when filtering, so filtered-out docs don't leave us empty.
        fetch = 25 if self.allowed else limit
        data = await self._post("documents.search", {"query": query, "limit": fetch})
        results = []
        for item in data.get("data") or []:
            doc = item.get("document") or {}
            if not doc.get("id") or not self._allowed(doc):
                continue
            if len(results) >= limit:
                break
            results.append({
                "id": doc["id"],
                "title": doc.get("title", ""),
                "snippet": clean_snippet(item.get("context", "")),
                "url": self.full_url(doc.get("url", "")),
            })
        return results

    async def read(self, doc_id: str, start: int = 0, max_chars: int = 6000) -> dict[str, Any]:
        """Read part of a document. Long docs come in pages: pass next_start to continue."""
        data = (await self._post("documents.info", {"id": doc_id})).get("data") or {}
        if not data:
            return {"error": "Document not found."}
        if not self._allowed(data):
            return dict(NOT_ALLOWED)
        text = data.get("text", "")
        start = max(0, int(start))
        end = start + max_chars
        return {
            "id": data.get("id", doc_id),
            "title": data.get("title", ""),
            "url": self.full_url(data.get("url", "")),
            "text": text[start:end],
            "total_chars": len(text),
            "next_start": end if end < len(text) else None,
        }

    async def _post(self, method: str, payload: dict[str, Any]) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self._token}"}
        try:
            status, body = await post_json(
                f"{self.base_url}/api/{method}", payload, headers, self._timeout, retries=1
            )
        except aiohttp.ClientError as e:
            raise OutlineError(f"Could not reach Outline ({type(e).__name__})") from None
        if status == 404:
            return {"data": None}
        if status != 200 or body is None:
            raise OutlineError(f"Outline API {method} returned HTTP {status}")
        return body
