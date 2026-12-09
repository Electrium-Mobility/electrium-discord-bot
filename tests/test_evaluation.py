import pytest

from agent.core import AgentResult
from agent.evaluation import score_case, summarize


def result(links=(), outcome="answered", **kw):
    return AgentResult(answer="a", outcome=outcome, links=set(links), **kw)


DOC = "https://docs.x.com/doc/safety-training-AbC123"


def test_answerable_passes_only_when_the_right_doc_is_cited():
    case = {"question": "safety?", "expect_doc": "Safety-Training"}
    assert score_case(case, result([DOC])).passed
    wrong = score_case(case, result(["https://docs.x.com/doc/parking-1"]))
    assert not wrong.passed and "parking" in wrong.detail
    assert not score_case(case, result([], outcome="no_answer")).passed


def test_expect_doc_can_list_alternatives():
    case = {"question": "start?", "expect_doc": ["welcome", "safety"]}
    assert score_case(case, result([DOC])).passed


def test_refuse_case():
    case = {"question": "parking?", "expect": "refuse"}
    assert score_case(case, result([], outcome="no_answer")).passed
    assert not score_case(case, result([DOC])).passed
    assert not score_case(case, result([], outcome="timeout")).passed  # a crash isn't a refusal


def test_bad_case_is_rejected():
    with pytest.raises(ValueError):
        score_case({"question": "?"}, result())


def test_summary():
    cases = [
        ({"question": "a", "expect_doc": "safety"}, result([DOC], latency_ms=1000, prompt_tokens=100, rounds=2)),
        ({"question": "b", "expect_doc": "safety"}, result([], outcome="no_answer", latency_ms=3000, rounds=4)),
        ({"question": "c", "expect": "refuse"}, result([], outcome="no_answer", latency_ms=2000, rounds=3)),
    ]
    scores = [score_case(c, r) for c, r in cases]
    s = summarize(scores, [r for _, r in cases])
    assert s["overall"] == (2, 3) and s["answerable"] == (1, 2) and s["refuse"] == (1, 1)
    assert s["avg_latency_ms"] == 2000 and s["avg_rounds"] == 3
