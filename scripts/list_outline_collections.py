"""Print Outline collection names and ids, to fill in OUTLINE_COLLECTION_IDS.

    python scripts/list_outline_collections.py

Reads OUTLINE_API_URL and OUTLINE_API_TOKEN from .env. Read-only.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402


async def main() -> None:
    if not (config.OUTLINE_API_URL and config.OUTLINE_API_TOKEN):
        sys.exit("Set OUTLINE_API_URL and OUTLINE_API_TOKEN in .env first.")
    base = config.OUTLINE_API_URL.rstrip("/").removesuffix("/api")
    headers = {"Authorization": f"Bearer {config.OUTLINE_API_TOKEN}"}
    async with aiohttp.ClientSession() as session:
        async with session.post(f"{base}/api/collections.list", json={"limit": 100}, headers=headers) as resp:
            if resp.status != 200:
                sys.exit(f"Outline returned HTTP {resp.status}. Does the token have the collections.list scope?")
            data = (await resp.json()).get("data", [])
    print(f"{'id':38}  name")
    for c in sorted(data, key=lambda c: c.get("name", "")):
        print(f"{c.get('id', ''):38}  {c.get('name', '')}")
    print("\nCopy the ids newcomers should see into OUTLINE_COLLECTION_IDS, comma-separated.")


if __name__ == "__main__":
    asyncio.run(main())
