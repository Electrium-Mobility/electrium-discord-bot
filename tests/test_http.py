import asyncio

import aiohttp
import pytest
from aiohttp import web

import agent.http as http
from agent.llm import ChatClient, LLMError
from tests.conftest import fake_server


@pytest.fixture(autouse=True)
def no_real_sleep(monkeypatch):
    waits = []

    async def fake_sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(http, "_sleep", fake_sleep)
    return waits


def flaky(statuses, headers=None):
    """A handler that returns the given statuses in order, then 200."""
    queue = list(statuses)

    async def handler(_):
        if queue:
            return web.Response(status=queue.pop(0), headers=headers or {})
        return web.json_response({"choices": [{"message": {"role": "assistant", "content": "ok"}}]})

    return handler


def ask(handler):
    async def main():
        async with fake_server({"/chat/completions": handler}) as srv:
            msg = await ChatClient(srv.url, "k", "m").complete([], [])
            return msg, len(srv.requests)

    return asyncio.run(main())


def test_retries_429_and_5xx_then_succeeds(no_real_sleep):
    msg, calls = ask(flaky([429, 503]))
    assert msg["content"] == "ok" and calls == 3
    assert no_real_sleep == [1.0, 2.0]


def test_honours_retry_after(no_real_sleep):
    ask(flaky([429], headers={"Retry-After": "3"}))
    assert no_real_sleep == [3.0]


def test_retry_after_is_capped(no_real_sleep):
    ask(flaky([429], headers={"Retry-After": "120"}))
    assert no_real_sleep == [http.MAX_RETRY_WAIT]


def test_gives_up_after_retries():
    with pytest.raises(LLMError, match="HTTP 503"):
        ask(flaky([503, 503, 503]))


def test_client_errors_are_not_retried():
    with pytest.raises(LLMError, match="HTTP 401"):
        ask(flaky([401]))


def test_connection_error_becomes_llm_error(no_real_sleep):
    async def main():
        await ChatClient("http://127.0.0.1:9", "k", "m").complete([], [])

    with pytest.raises(LLMError, match="Could not reach"):
        asyncio.run(main())
    assert len(no_real_sleep) == 2  # retried twice first
