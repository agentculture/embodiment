#!/usr/bin/env python3
"""Live measurement of the run-control gate's decider (D5; not run in CI).

Reads the fixture of sentences with the decision each should get (act or refuse), sends
each through the gate exactly as the daemon does (``embodiment.runs.gate``: the same
request builder, the same questions, the same thresholds, the real ``DeciderClient``), and
prints per sentence the two probabilities, the decision, whether it matches the
expectation and the latency, then the totals. Tune the gate by editing the named constants
in ``embodiment/runs/gate.py`` (the questions' wording, the thresholds) and running this
again; publish the result under ``docs/live-test-results/``.

The sentences are the operator's words as test data; nothing here reads a store or a log.
Run it under ``grant run`` so the gateway key is injected, never exported or read::

    grant run --inject EMBODIMENT_GATEWAY_KEY=LOBES_GATEWAY_API_KEY -- \\
        uv run python scripts/measure-decider-gate.py \\
        [--fixture tests/fixtures/decider/run-control-sentences.json] \\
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
from embodiment.runs import gate as gate_module

DEFAULT_FIXTURE = (
    Path(__file__).resolve().parents[1] / "tests/fixtures/decider/run-control-sentences.json"
)
DEFAULT_GATEWAY = "http://localhost:8001"


def _row(gate: gate_module.RunGate, row: dict[str, Any]) -> dict[str, Any]:
    decision = gate.decide(gate_module.proposal_of(row))
    got = "act" if decision.allowed else "refuse"
    return {
        "tool": row["tool"],
        "words": row["words"],
        "expected": row["expected"],
        "got": got,
        "match": got == row["expected"],
        "asked": decision.asked,
        "matches": decision.matches,
        "code": decision.code,
        "latency_s": decision.latency_s,
    }


def _line(result: dict[str, Any]) -> str:
    def prob(value: Any) -> str:
        return "  -  " if value is None else f"{value:.2f}"

    mark = "ok  " if result["match"] else "MISS"
    latency = result["latency_s"] or 0.0
    return (
        f"{mark} {result['tool']:10} asked {prob(result['asked'])}"
        f" matches {prob(result['matches'])}"
        f" -> {result['got']:6} (want {result['expected']:6}) {latency:4.2f}s"
        f" {result['code'] or ''} | {result['words'][:60]}"
    )


def _totals(results: list[dict[str, Any]]) -> dict[str, Any]:
    latencies = sorted(r["latency_s"] for r in results if r["latency_s"] is not None)
    return {
        "n": len(results),
        "matching_expectation": sum(r["match"] for r in results),
        "acted_when_it_should_refuse": sum(
            r["got"] == "act" and r["expected"] == "refuse" for r in results
        ),
        "refused_when_it_should_act": sum(
            r["got"] == "refuse" and r["expected"] == "act" for r in results
        ),
        "undecided": sum(
            r["code"].startswith(gate_module.UNDECIDED_PREFIX + "decider-") for r in results
        ),
        "latency_median_s": statistics.median(latencies) if latencies else None,
        "latency_p90_s": latencies[int(0.9 * (len(latencies) - 1))] if latencies else None,
        "asked_threshold": gate_module.ASKED_THRESHOLD,
        "matches_threshold": gate_module.MATCHES_THRESHOLD,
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
    gate = gate_module.RunGate(client)
    results = []
    for row in rows:
        result = _row(gate, row)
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
