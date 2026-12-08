import asyncio

import pytest
from aiohttp import web

from agent.llm import ChatClient, LLMError
from tests.conftest import fake_server


def test_complete_sends_model_tools_and_key():
    async def chat(_):
        return web.json_response({"choices": [{"message": {"role": "assistant", "content": "hi"}}]})

    async def main():
        async with fake_server({"/chat/completions": chat}) as srv:
            client = ChatClient(srv.url + "/", "sk-test", "deepseek-flash")
            msg = await client.complete([{"role": "user", "content": "q"}], [{"type": "function"}])
            return msg, srv.requests

    msg, requests = asyncio.run(main())
    assert msg["content"] == "hi"
    _, headers, body = requests[0]
    assert headers["Authorization"] == "Bearer sk-test"
    assert body["model"] == "deepseek-flash"
    assert body["tools"] == [{"type": "function"}]


def test_http_error_does_not_leak_the_key():
    async def chat(_):
        return web.Response(status=401)

    async def main():
        async with fake_server({"/chat/completions": chat}) as srv:
            await ChatClient(srv.url, "sk-very-secret", "m").complete([], [])

    with pytest.raises(LLMError) as e:
        asyncio.run(main())
    assert "sk-very-secret" not in str(e.value)
