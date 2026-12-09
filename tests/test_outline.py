import asyncio

import pytest
from aiohttp import web

from agent.outline import OutlineClient, OutlineError, clean_snippet
from tests.conftest import fake_server

SEARCH_RESPONSE = {
    "data": [
        {
            "context": "Read the <b>safety</b> training &amp; sign the waiver",
            "document": {"id": "doc-1", "title": "Safety Training", "url": "/doc/safety-training-AbC123"},
        },
        {
            "context": "Co-op <b>onboarding</b>",
            "document": {"id": "doc-2", "title": "Co-ops", "url": "/doc/co-ops-cg69S8p64Y"},
        },
    ]
}


def test_search_builds_full_links_and_cleans_snippets():
    async def search(_):
        return web.json_response(SEARCH_RESPONSE)

    async def main():
        async with fake_server({"/api/documents.search": search}) as srv:
            # A base URL ending in /api is accepted too.
            client = OutlineClient(srv.url + "/api/", "secret-token")
            results = await client.search("safety", limit=5)
            return results, srv.requests, srv.url

    results, requests, base = asyncio.run(main())
    assert results[0] == {
        "id": "doc-1",
        "title": "Safety Training",
        "snippet": "Read the safety training & sign the waiver",
        "url": f"{base}/doc/safety-training-AbC123",
    }
    assert results[1]["url"].endswith("/doc/co-ops-cg69S8p64Y")
    assert "/api/doc" not in results[0]["url"]
    path, headers, body = requests[0]
    assert path == "/api/documents.search"
    assert headers["Authorization"] == "Bearer secret-token"
    assert body == {"query": "safety", "limit": 5}


def test_search_limit_is_clamped():
    async def search(_):
        return web.json_response({"data": []})

    async def main():
        async with fake_server({"/api/documents.search": search}) as srv:
            await OutlineClient(srv.url, "t").search("x", limit=500)
            return srv.requests

    assert asyncio.run(main())[0][2]["limit"] == 10


def test_read_doc_truncates_long_text():
    async def info(_):
        return web.json_response({"data": {"id": "doc-1", "title": "Big", "url": "/doc/big-1", "text": "a" * 9000}})

    async def main():
        async with fake_server({"/api/documents.info": info}) as srv:
            return await OutlineClient(srv.url, "t").read("doc-1", max_chars=6000)

    doc = asyncio.run(main())
    assert len(doc["text"]) == 6000 and doc["truncated"] is True
    assert doc["url"].endswith("/doc/big-1")


def test_errors_do_not_leak_the_token():
    async def broken(_):
        return web.Response(status=500)

    async def main():
        async with fake_server({"/api/documents.search": broken}) as srv:
            await OutlineClient(srv.url, "super-secret").search("x")

    with pytest.raises(OutlineError) as e:
        asyncio.run(main())
    assert "super-secret" not in str(e.value)


def test_clean_snippet_truncates():
    assert clean_snippet("x" * 500, max_chars=10) == "x" * 9 + "…"
