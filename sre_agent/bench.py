"""Benchmark the durable agent: speed and answer quality on known questions.

    uv run bench                                   # current MODEL / REASONING_EFFORT
    MODEL=openai/gpt-4.1-mini uv run bench
    REASONING_EFFORT=medium BENCH_RUNS=3 BENCH_ONLY=oncall,blast uv run bench

Each question lists facts the answer must contain (checked against the graph).
Score = facts found / facts expected. Add your own questions after changing
the graph, the tools or the instructions, to check answers don't get worse.
Runs through Catalyst like a real turn, so it needs the DAPR_* values too.
"""

import asyncio
import os
import re
import time
import uuid

from . import llm
from .durable import DurableAgent
from .logs import setup_logging

QUESTIONS = [
    {
        "id": "stuck",
        "prompt": 'Orders are stuck in "preparing" again. What happened last time, which runbooks apply, '
        "and who is on call for the teams involved?",
        # INC-104; both runbooks; current on-call for Platform, Dough and Wheels.
        "expect": [r"INC-104", r"(?i)kafka.?consumer.?lag", r"(?i)oven.?schedule.?backlog",
                   r"Gus Thorne", r"Dolores Ruiz", r"Emeka Nwosu"],
    },
    {
        "id": "oncall",
        "prompt": "Who is on call for the team that owns checkout-api?",
        "expect": [r"Ada Okafor", r"Crust"],
    },
    {
        "id": "blast",
        "prompt": "If redis-sessions goes down, what breaks, and has that happened before?",
        # Upstream within 3 hops: auth-svc, promo-engine, storefront-web, checkout-api. Past incident: INC-103.
        "expect": [r"auth-svc", r"promo-engine", r"storefront-web", r"checkout-api", r"INC-103"],
    },
    {
        "id": "top-team",
        "prompt": "Which team owns the root cause of the most incidents, and which incidents were they?",
        "expect": [r"Platform", r"INC-101", r"INC-103", r"INC-104"],
    },
    {
        "id": "double-charge",
        "prompt": "What caused customers to be charged twice, and which runbook was used?",
        "expect": [r"INC-105", r"(?i)idempotency", r"(?i)payments.?processor.?degraded"],
    },
]


async def run() -> None:
    runs = int(os.environ.get("BENCH_RUNS", "1"))
    only = os.environ.get("BENCH_ONLY")
    questions = [q for q in QUESTIONS if not only or q["id"] in only.split(",")]
    agent = DurableAgent()
    agent.start()
    effort = os.environ.get("REASONING_EFFORT", "low")
    print(f"\nmodel={llm.describe()} reasoning={effort}\n")
    print(f"{'question':<14} {'seconds':>8} {'score':>6}  missing")
    total, scores = 0.0, []
    try:
        for q in questions:
            for _ in range(runs):
                t0 = time.time()
                try:
                    answer = await agent.ask(q["prompt"], f"bench-{uuid.uuid4().hex[:8]}")
                except Exception as e:
                    answer = f"ERROR {e}"
                secs = time.time() - t0
                missing = [p for p in q["expect"] if not re.search(p, answer)]
                score = 1 - len(missing) / len(q["expect"])
                total += secs
                scores.append(score)
                print(f"{q['id']:<14} {secs:8.1f} {score:6.2f}  {', '.join(missing)}")
    finally:
        agent.shutdown()
    print(f"\n{'total':<14} {total:8.1f} {sum(scores):6.2f}/{len(scores)}")


def main() -> None:
    setup_logging()
    import logging

    logging.getLogger().setLevel(os.environ.get("LOG_LEVEL", "WARNING"))
    asyncio.run(run())


if __name__ == "__main__":
    main()
