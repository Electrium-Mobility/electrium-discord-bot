"""Run the agent on a question set and score it. Uses the REAL LLM and Outline (costs money).

    cp eval/questions.example.json eval/questions.json   # then edit it
    python scripts/eval_agent.py                         # all questions
    python scripts/eval_agent.py --limit 5               # first 5 only

Each case: {"question": ..., "expect_doc": "slug-part" or [...]} for answerable
questions, or {"question": ..., "expect": "refuse"} when the docs don't cover it.
Results are saved to eval/results/<time>.json.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from agent.core import build_doc_tools, run_agent  # noqa: E402
from agent.evaluation import score_case, summarize  # noqa: E402
from agent.llm import ChatClient  # noqa: E402
from agent.outline import OutlineClient  # noqa: E402


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("questions", nargs="?", default=str(ROOT / "eval" / "questions.json"))
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()

    if not (config.LLM_API_KEY and config.OUTLINE_API_URL and config.OUTLINE_API_TOKEN):
        sys.exit("Set DEEPSEEK_API_KEY, OUTLINE_API_URL and OUTLINE_API_TOKEN in .env first.")
    path = Path(args.questions)
    if not path.exists():
        sys.exit(f"{path} not found. Copy eval/questions.example.json to it and edit it.")
    cases = json.loads(path.read_text(encoding="utf-8"))
    if args.limit:
        cases = cases[: args.limit]

    llm = ChatClient(config.LLM_BASE_URL, config.LLM_API_KEY, config.LLM_MODEL)
    tools = build_doc_tools(OutlineClient(
        config.OUTLINE_API_URL, config.OUTLINE_API_TOKEN, allowed_collections=config.OUTLINE_COLLECTION_IDS,
    ))

    scores, results = [], []
    for i, case in enumerate(cases, 1):
        result = await run_agent(llm, tools, case["question"], timeout=config.AGENT_TIMEOUT_SECONDS)
        score = score_case(case, result)
        scores.append(score)
        results.append(result)
        mark = "PASS" if score.passed else "FAIL"
        print(f"[{i:>2}/{len(cases)}] {mark}  {case['question'][:60]:60}  {score.detail}")

    s = summarize(scores, results)
    print()
    for label, key in (("Overall", "overall"), ("Answerable, cited the right doc", "answerable"),
                       ("Should refuse, did refuse", "refuse")):
        ok, n = s[key]
        print(f"{label:34} {ok}/{n}" + (f"  ({ok / n:.0%})" if n else ""))
    print(f"{'Avg latency':34} {s['avg_latency_ms'] / 1000:.1f} s")
    print(f"{'Avg tokens':34} {s['avg_prompt_tokens']:,.0f} in + {s['avg_completion_tokens']:,.0f} out")
    print(f"{'Avg LLM rounds':34} {s['avg_rounds']:.1f}")

    out_dir = ROOT / "eval" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{datetime.now():%Y%m%d-%H%M%S}.json"
    out.write_text(json.dumps({
        "model": config.LLM_MODEL,
        "summary": s,
        "cases": [
            {**asdict(sc), "outcome": r.outcome, "links": sorted(r.links), "answer": r.answer,
             "tools": r.tools_used, "latency_ms": r.latency_ms}
            for sc, r in zip(scores, results)
        ],
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved {out.relative_to(ROOT)}")


if __name__ == "__main__":
    asyncio.run(main())
