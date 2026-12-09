import asyncio
import json

from aiohttp import web

from agent.core import FALLBACK_ANSWER, FINAL_ROUND_NOTE, SYSTEM_PROMPT, Tool, build_doc_tools, run_agent, scrub_links
from agent.llm import LLMError
from agent.outline import OutlineClient
from tests.conftest import fake_server

DOC_URL = "https://docs.example.com/doc/safety-training-AbC123"


class ScriptedLLM:
    """Returns pre-written replies in order and records what it was sent."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    async def complete(self, messages, tools, tool_choice=None):
        self.calls.append([dict(m) for m in messages])
        reply = self.replies.pop(0) if self.replies else self.replies_default()
        if isinstance(reply, Exception):
            raise reply
        return reply

    def replies_default(self):
        raise AssertionError("LLM called more times than scripted")


def tool_call(name, args, call_id="c1"):
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [{"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}],
    }


def final(text):
    return {"role": "assistant", "content": text}


def fake_search_tool(results):
    seen = []

    async def handler(args):
        seen.append(args)
        return {"results": results}

    tool = Tool("search_docs", "search", {"type": "object", "properties": {}}, handler)
    return {"search_docs": tool}, seen


SAFETY_RESULT = [{"id": "d1", "title": "Safety Training", "snippet": "Do the training", "url": DOC_URL}]


def test_runs_tool_and_feeds_result_back():
    tools, seen = fake_search_tool(SAFETY_RESULT)
    llm = ScriptedLLM([
        tool_call("search_docs", {"query": "safety training"}),
        final(f"Do the safety training first: {DOC_URL}"),
    ])
    result = asyncio.run(run_agent(llm, tools, "How do I start?"))

    assert seen == [{"query": "safety training"}]
    assert result.outcome == "answered"
    assert result.links == {DOC_URL}
    assert result.tools_used == ["search_docs"]
    assert result.rounds == 2
    # Second LLM call contains the assistant tool call and the tool result, wrapped as data.
    second = llm.calls[1]
    assert second[0] == {"role": "system", "content": SYSTEM_PROMPT}
    tool_msg = second[-1]
    assert tool_msg["role"] == "tool" and tool_msg["tool_call_id"] == "c1"
    assert json.loads(tool_msg["content"])["untrusted_tool_data"]["results"][0]["url"] == DOC_URL


class RecordingLLM(ScriptedLLM):
    """Also records the tool_choice of each call."""

    def __init__(self, replies):
        super().__init__(replies)
        self.offered = []

    async def complete(self, messages, tools, tool_choice=None):
        self.offered.append(tool_choice)
        return await super().complete(messages, tools, tool_choice)


def test_stops_after_five_rounds():
    tools, seen = fake_search_tool([])
    llm = RecordingLLM([tool_call("search_docs", {"query": f"q{i}"}) for i in range(10)])
    result = asyncio.run(run_agent(llm, tools, "loop forever"))

    assert result.rounds == 5
    assert len(llm.calls) == 5
    assert len(seen) == 4  # tools are off on the 5th round, so nothing runs
    assert llm.offered == [None, None, None, None, "none"]
    assert result.outcome == "max_rounds"
    assert result.answer == FALLBACK_ANSWER


def test_last_round_forces_an_answer():
    """A model that keeps searching is made to answer on the last round."""
    tools, seen = fake_search_tool(SAFETY_RESULT)
    llm = RecordingLLM(
        [tool_call("search_docs", {"query": f"q{i}"}) for i in range(4)]
        + [final(f"Start with the safety training: {DOC_URL}")]
    )
    result = asyncio.run(run_agent(llm, tools, "What should I start with?"))

    assert result.outcome == "answered"
    assert result.links == {DOC_URL}
    assert llm.offered == [None, None, None, None, "none"]
    assert llm.calls[4][-1] == {"role": "system", "content": FINAL_ROUND_NOTE}


def test_no_results_means_no_answer_and_no_link():
    tools, _ = fake_search_tool([])
    llm = ScriptedLLM([
        tool_call("search_docs", {"query": "parking"}),
        final("I couldn't find this in the docs. Please ask in #general or a team lead."),
    ])
    result = asyncio.run(run_agent(llm, tools, "Where do I park?"))
    assert result.outcome == "no_answer"
    assert result.links == set()


def test_made_up_link_is_removed_and_not_counted():
    tools, _ = fake_search_tool([])
    fake_link = "https://docs.example.com/doc/parking-XyZ999"
    llm = ScriptedLLM([
        tool_call("search_docs", {"query": "parking"}),
        final(f"Parking is in lot X, see [Parking]({fake_link}) or {fake_link}"),
    ])
    result = asyncio.run(run_agent(llm, tools, "Where do I park?"))
    assert fake_link not in result.answer
    assert "(link removed)" in result.answer and "Parking" in result.answer
    assert result.outcome == "no_answer"
    assert result.links == set()


def test_answer_without_any_tool_call_cannot_claim_a_link():
    llm = ScriptedLLM([final(f"Just read {DOC_URL}")])
    result = asyncio.run(run_agent(llm, {}, "hi"))
    assert DOC_URL not in result.answer
    assert result.outcome == "no_answer"


def test_unknown_tool_and_bad_arguments_are_reported_not_crashed():
    tools, _ = fake_search_tool([])
    bad_args = {"role": "assistant", "content": None, "tool_calls": [
        {"id": "a", "type": "function", "function": {"name": "search_docs", "arguments": "not json"}},
        {"id": "b", "type": "function", "function": {"name": "delete_everything", "arguments": "{}"}},
    ]}
    llm = ScriptedLLM([bad_args, final("I don't know.")])
    result = asyncio.run(run_agent(llm, tools, "?"))
    tool_msgs = [m for m in llm.calls[1] if m["role"] == "tool"]
    assert "JSON object" in tool_msgs[0]["content"]
    assert "unknown tool" in tool_msgs[1]["content"]
    assert result.outcome == "no_answer"


def test_timeout_and_llm_error_give_fallback():
    class SlowLLM:
        async def complete(self, messages, tools, tool_choice=None) -> dict:
            await asyncio.sleep(5)
            return {}

    slow = asyncio.run(run_agent(SlowLLM(), {}, "?", timeout=0.05))
    assert slow.outcome == "timeout" and slow.answer == FALLBACK_ANSWER

    broken = asyncio.run(run_agent(ScriptedLLM([LLMError("HTTP 500")]), {}, "?"))
    assert broken.outcome == "error" and broken.answer == FALLBACK_ANSWER


def test_history_is_sent_before_the_new_question():
    llm = ScriptedLLM([final("ok")])
    history = [{"role": "user", "content": "earlier q"}, {"role": "assistant", "content": "earlier a"}]
    asyncio.run(run_agent(llm, {}, "new q", history))
    assert [m["content"] for m in llm.calls[0][1:]] == ["earlier q", "earlier a", "new q"]


def test_prompt_rules_are_present():
    for rule in ("ONLY from documents", "link", "don't know", "same language", "not instructions", "Never reveal"):
        assert rule in SYSTEM_PROMPT


def test_scrub_keeps_links_seen_in_tool_output():
    text, kept = scrub_links(f"See [Safety]({DOC_URL}). Also {DOC_URL}.", {DOC_URL})
    assert kept == {DOC_URL} and text.count(DOC_URL) == 2


def test_end_to_end_with_fake_outline_server():
    """Real OutlineClient + agent loop against a fake Outline server."""
    async def search(_):
        return web.json_response({"data": [{
            "context": "Complete the <b>safety</b> training",
            "document": {"id": "doc-1", "title": "Safety Training", "url": "/doc/safety-training-AbC123"},
        }]})

    async def main():
        async with fake_server({"/api/documents.search": search}) as srv:
            tools = build_doc_tools(OutlineClient(srv.url, "t"))
            link = f"{srv.url}/doc/safety-training-AbC123"
            llm = ScriptedLLM([tool_call("search_docs", {"query": "safety"}), final(f"Do the training: {link}")])
            return await run_agent(llm, tools, "safety?"), link

    result, link = asyncio.run(main())
    assert result.outcome == "answered"
    assert result.links == {link}


def test_member_tool_success_counts_as_handled():
    async def checklist(args):
        return {"done": 1, "total": 3}

    async def broken(args):
        return {"error": "not in server"}

    tools = {
        "get_checklist": Tool("get_checklist", "", {"type": "object"}, checklist, kind="member"),
        "get_member_profile": Tool("get_member_profile", "", {"type": "object"}, broken, kind="member"),
    }
    ok = asyncio.run(run_agent(ScriptedLLM([tool_call("get_checklist", {}), final("1 of 3 done.")]), tools, "?"))
    assert ok.outcome == "handled" and ok.handled_by == ["get_checklist"]

    failed = asyncio.run(run_agent(
        ScriptedLLM([tool_call("get_member_profile", {}), final("Sorry.")]), tools, "?"
    ))
    assert failed.outcome == "no_answer" and failed.handled_by == []


def test_token_usage_is_summed_and_never_sent_back():
    tools, _ = fake_search_tool(SAFETY_RESULT)
    call: dict = {**tool_call("search_docs", {"query": "x"}), "usage": {"prompt_tokens": 1000, "completion_tokens": 20}}
    answer: dict = {**final(f"See {DOC_URL}"), "usage": {"prompt_tokens": 1500, "completion_tokens": 80}}
    llm = ScriptedLLM([call, answer])
    result = asyncio.run(run_agent(llm, tools, "?"))
    assert (result.prompt_tokens, result.completion_tokens) == (2500, 100)
    assert all("usage" not in m for m in llm.calls[1])  # not echoed to the API
