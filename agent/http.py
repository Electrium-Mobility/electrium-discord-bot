"""One POST helper for the LLM and Outline clients, with retries on temporary errors."""

from __future__ import annotations

import asyncio
from typing import Any

import aiohttp

RETRY_STATUSES = {429, 500, 502, 503, 504}
MAX_RETRY_WAIT = 10.0  # seconds; never wait longer than this for Retry-After

_sleep = asyncio.sleep  # replaced in tests


def _wait_time(resp: aiohttp.ClientResponse | None, attempt: int) -> float:
    """Honour Retry-After when the server sends it, else back off 1 s, 2 s, ..."""
    if resp is not None:
        header = resp.headers.get("Retry-After", "")
        if header.replace(".", "", 1).isdigit():
            return min(float(header), MAX_RETRY_WAIT)
    return float(2 ** attempt)


async def post_json(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout: aiohttp.ClientTimeout,
    retries: int = 2,
) -> tuple[int, dict[str, Any] | None]:
    """POST JSON. Returns (status, body). Retries 429/5xx and dropped connections.

    The body is None for non-200 responses, so callers never echo error pages
    (which could contain request details) back to users or logs.
    """
    attempt = 0
    while True:
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(url, json=payload, headers=headers) as resp:
                    if resp.status in RETRY_STATUSES and attempt < retries:
                        await _sleep(_wait_time(resp, attempt))
                        attempt += 1
                        continue
                    if resp.status != 200:
                        return resp.status, None
                    return 200, await resp.json()
        except aiohttp.ClientConnectionError:
            if attempt >= retries:
                raise
            await _sleep(_wait_time(None, attempt))
            attempt += 1
