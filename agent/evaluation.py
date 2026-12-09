"""Score the agent against a set of questions with known answers.

A case is either answerable (it names the doc the answer should cite) or a
should-refuse case (the docs don't cover it, so the agent should say so).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent.core import AgentResult


@dataclass
class CaseScore:
    question: str
    kind: str  # "answerable" | "refuse"
    passed: bool
    detail: str


def score_case(case: dict[str, Any], result: AgentResult) -> CaseScore:
    """answerable: passes if a cited link contains one of expect_doc (case-insensitive).
    refuse: passes if the agent cited no doc (outcome no_answer, no links)."""
    question = case["question"]
    expected = case.get("expect_doc")
    if expected:
        wanted = [expected] if isinstance(expected, str) else list(expected)
        hits = [link for link in result.links if any(w.lower() in link.lower() for w in wanted)]
        if hits:
            return CaseScore(question, "answerable", True, f"cited {hits[0]}")
        cited = ", ".join(sorted(result.links)) or "nothing"
        return CaseScore(question, "answerable", False, f"wanted {wanted}, cited {cited} ({result.outcome})")
    if case.get("expect") == "refuse":
        ok = not result.links and result.outcome == "no_answer"
        return CaseScore(question, "refuse", ok, "refused" if ok else f"cited {sorted(result.links)} ({result.outcome})")
    raise ValueError(f"Case needs expect_doc or expect='refuse': {question!r}")


def summarize(scores: list[CaseScore], results: list[AgentResult]) -> dict[str, Any]:
    def rate(kind: str | None) -> tuple[int, int]:
        group = [s for s in scores if kind is None or s.kind == kind]
        return sum(s.passed for s in group), len(group)

    n = len(results) or 1
    return {
        "overall": rate(None),
        "answerable": rate("answerable"),
        "refuse": rate("refuse"),
        "avg_latency_ms": sum(r.latency_ms for r in results) / n,
        "avg_prompt_tokens": sum(r.prompt_tokens for r in results) / n,
        "avg_completion_tokens": sum(r.completion_tokens for r in results) / n,
        "avg_rounds": sum(r.rounds for r in results) / n,
    }
