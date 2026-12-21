#!/usr/bin/env python3
"""Live measurement of the run-claim check's decider (D5; not run in CI).

Reads the fixture of Gwen's replies with what each should get (``claims`` or ``clear``),
asks the decider about each exactly as the daemon does (``embodiment.runs.claims``: the
same request builder, the same question, the same threshold, the real ``DeciderClient``),
and prints per reply the probability, the decision, whether it matches the expectation and
the latency, then the totals. Tune the check by editing the named constants in
``embodiment/runs/claims/__init__.py`` (``QUESTION_CLAIMS``, ``STATE_NOTE``, ``CLAIM_THRESHOLD``) and
running this again; publish the result under ``docs/live-test-results/``.

The replies are test data; nothing here reads a store or a log. Run it under ``grant run``
so the gateway key is injected, never exported or read::

    grant run --inject EMBODIMENT_GATEWAY_KEY=LOBES_GATEWAY_API_KEY -- \\
        uv run python scripts/measure-reply-claims.py \\
        [--fixture tests/fixtures/decider/reply-claims.json] \\
        [--gateway http://localhost:8001] [--domain general] [--deadline 2.5] [--json OUT]
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
from pathlib import Path
from typing import Any

from embodiment.decider import DECIDER_DEADLINE_S, DeciderClient
from embodiment.runs import claims as claims_module

DEFAULT_FIXTURE = Path(__file__).resolve().parents[1] / "tests/fixtures/decider/reply-claims.json"
DEFAULT_GATEWAY = "http://localhost:8001"
UNDECIDED = "undecided"


def _row(client: Any, row: dict[str, Any]) -> dict[str, Any]:
    decision = claims_module.decide(client, row["reply"])
    if decision.claims is None:
        got = UNDECIDED
    else:
        got = claims_module.EXPECT_CLAIMS if decision.claims else claims_module.EXPECT_CLEAR
    return {
        "language": row["language"],
        "reply": row["reply"],
        "expected": row["expected"],
        "got": got,
        "match": got == row["expected"],
        "probability": decision.probability,
        "code": decision.code,
        "latency_s": decision.latency_s,
    }


def _line(result: dict[str, Any]) -> str:
    mark = "ok  " if result["match"] else "MISS"
    prob = "  -  " if result["probability"] is None else f"{result['probability']:.2f}"
    latency = result["latency_s"] or 0.0
    return (
        f"{mark} {result['language']} p {prob} -> {result['got']:9}"
        f" (want {result['expected']:6}) {latency:4.2f}s {result['code'] or ''}"
        f" | {result['reply'][:60]}"
    )


def _count(results: list[dict[str, Any]], got: str, expected: str) -> int:
    return sum(r["got"] == got and r["expected"] == expected for r in results)


def _totals(results: list[dict[str, Any]]) -> dict[str, Any]:
    latencies = sorted(r["latency_s"] for r in results if r["latency_s"] is not None)
    claims, clear = claims_module.EXPECT_CLAIMS, claims_module.EXPECT_CLEAR
    return {
        "n": len(results),
        "matching_expectation": sum(r["match"] for r in results),
        "corrected_a_clear_reply": _count(results, claims, clear),
        "missed_a_claim": _count(results, clear, claims),
        "undecided": sum(r["got"] == UNDECIDED for r in results),
        "by_language": {
            lang: sum(r["match"] for r in results if r["language"] == lang)
            for lang in sorted({r["language"] for r in results})
        },
        "latency_median_s": statistics.median(latencies) if latencies else None,
        "latency_p90_s": latencies[int(0.9 * (len(latencies) - 1))] if latencies else None,
        "threshold": claims_module.CLAIM_THRESHOLD,
    }


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    parser.add_argument(
        "--gateway", default=os.environ.get("EMBODIMENT_GATEWAY_URL", DEFAULT_GATEWAY)
    )
    parser.add_argument("--domain", default="general")
    parser.add_argument("--deadline", type=float, default=DECIDER_DEADLINE_S)
    parser.add_argument("--json", type=Path, default=None, help="write every row and the totals")
    args = parser.parse_args(argv)
    key = os.environ.get("EMBODIMENT_GATEWAY_KEY", "")
    rows = json.loads(args.fixture.read_text(encoding="utf-8"))["sentences"]
    client = DeciderClient(args.gateway, key, domain=args.domain, deadline=args.deadline)
    results = []
    for row in rows:
        result = _row(client, row)
        results.append(result)
        print(_line(result), flush=True)
    totals = _totals(results)
    print(json.dumps(totals, indent=1))
    if args.json is not None:
        args.json.write_text(
            json.dumps({"rows": results, "totals": totals}, ensure_ascii=False, indent=1)
        )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
