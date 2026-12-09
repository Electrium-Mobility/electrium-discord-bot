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


def test_read_doc_pages_through_long_text():
    text = "a" * 6000 + "b" * 3000

    async def info(_):
        return web.json_response({"data": {"id": "doc-1", "title": "Big", "url": "/doc/big-1", "text": text}})

    async def main():
        async with fake_server({"/api/documents.info": info}) as srv:
            client = OutlineClient(srv.url, "t")
            return await client.read("doc-1"), await client.read("doc-1", start=6000)

    first, second = asyncio.run(main())
    assert first["text"] == "a" * 6000 and first["next_start"] == 6000 and first["total_chars"] == 9000
    assert second["text"] == "b" * 3000 and second["next_start"] is None
    assert first["url"].endswith("/doc/big-1")


ALLOWED = "11111111-1111-1111-1111-111111111111"
PRIVATE = "22222222-2222-2222-2222-222222222222"


def test_allowlist_hides_docs_from_other_collections():
    async def search(_):
        return web.json_response({"data": [
            {"context": "co-op stuff", "document": {"id": "p1", "title": "Co-ops", "url": "/doc/co-ops", "collectionId": PRIVATE}},
            {"context": "welcome", "document": {"id": "w1", "title": "Welcome", "url": "/doc/welcome", "collectionId": ALLOWED}},
            {"context": "no collection", "document": {"id": "x1", "title": "?", "url": "/doc/x"}},
        ]})

    async def info(request):
        doc_id = (await request.json())["id"]
        coll = PRIVATE if doc_id == "p1" else ALLOWED
        return web.json_response({"data": {"id": doc_id, "title": "T", "url": f"/doc/{doc_id}", "text": "secret", "collectionId": coll}})

    async def main():
        async with fake_server({"/api/documents.search": search, "/api/documents.info": info}) as srv:
            client = OutlineClient(srv.url, "t", allowed_collections={ALLOWED})
            return await client.search("x", limit=5), await client.read("p1"), await client.read("w1"), srv.requests

    results, private, public, requests = asyncio.run(main())
    assert [r["id"] for r in results] == ["w1"]          # private and unknown-collection docs dropped
    assert requests[0][2]["limit"] == 25                  # fetched extra to make up for filtering
    assert "error" in private and "secret" not in str(private)
    assert public["text"] == "secret"


def test_no_allowlist_means_no_filtering():
    async def search(_):
        return web.json_response({"data": [
            {"context": "", "document": {"id": "p1", "title": "Co-ops", "url": "/doc/co-ops", "collectionId": PRIVATE}},
        ]})

    async def main():
        async with fake_server({"/api/documents.search": search}) as srv:
            return await OutlineClient(srv.url, "t").search("x")

    assert [r["id"] for r in asyncio.run(main())] == ["p1"]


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
