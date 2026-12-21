"""The keyword and semantic arms and the threshold sweep of ``scripts/measure-recall.py``."""

from __future__ import annotations

import time
from typing import Any

from _measure_recall.common import KINDS, TOP_K, codes_of, ids_of

from embodiment import memory as memory_module
from embodiment.daemon.app import MEMORY_MODE_EXACT, _fallback_terms, _lexical_can_index
from embodiment.memory import PRIVATE, RoomMemory


def keyword_arm(room: RoomMemory, query: str, budget: float) -> dict[str, Any]:
    """The daemon's ``_recall`` as it runs for a lexical store: keyword, then d5."""
    started = time.monotonic()
    result = room.recall(
        query, deadline=budget, mode="keyword", top_k=TOP_K, visibility=PRIVATE, reinforce=False
    )
    got = ids_of(result)
    path = "keyword"
    codes = codes_of(result)
    if not got and not _lexical_can_index(query):
        path = "fallback-empty"
        for word in _fallback_terms(query):
            remaining = budget - (time.monotonic() - started)
            if remaining <= 0:
                path = "fallback-out-of-budget"
                break
            result = room.recall(
                word,
                deadline=max(0.01, remaining),
                mode=MEMORY_MODE_EXACT,
                top_k=TOP_K,
                visibility=PRIVATE,
                reinforce=False,
            )
            codes += codes_of(result)
            if ids_of(result):
                got, path = ids_of(result), "fallback-hit"
                break
    return {"ms": (time.monotonic() - started) * 1000, "got": got, "path": path, "codes": codes}


def semantic_arm(room: RoomMemory, query: str, deadline: float) -> dict[str, Any]:
    started = time.monotonic()
    result = room.recall(
        query,
        deadline=deadline,
        mode=memory_module.SEMANTIC_MODE,
        top_k=TOP_K,
        visibility=PRIVATE,
        reinforce=False,
    )
    ms = (time.monotonic() - started) * 1000
    return {
        "ms": ms,
        "got": ids_of(result),
        "scores": [r.get("score") for r in result.records or []],
        "relevance": result.relevance,
        "mode": result.mode,
        "codes": codes_of(result),
    }


def hit_table(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """hit@1 / hit@5 per query kind (labelled rows only), with n."""
    out: dict[str, Any] = {}
    for kind in KINDS:
        sub = [r for r in rows if r["kind"] == kind]
        out[kind] = {
            "n": len(sub),
            "hit@5": sum(r["target"] in r["got"] for r in sub),
            "hit@1": sum(r["got"][:1] == [r["target"]] for r in sub),
            "empty": sum(not r["got"] for r in sub),
        }
    return out


def sweep(rows: list[dict[str, Any]], unrelated: list[dict[str, Any]], ts: list[float]) -> list:
    """Re-apply a threshold offline to rows recalled at a near-zero threshold."""
    table = []
    for t in ts:
        hits5 = hits1 = 0
        for r in rows:
            kept = [i for i, s in zip(r["got"], r["scores"]) if s is not None and s >= t]
            hits5 += r["target"] in kept
            hits1 += kept[:1] == [r["target"]]
        fp = sum(any(s is not None and s >= t for s in u["scores"]) for u in unrelated)
        table.append(
            {
                "threshold": round(t, 3),
                "hit@5": hits5,
                "hit@1": hits1,
                "n_labelled": len(rows),
                "false_positive": fp,
                "n_unrelated": len(unrelated),
            }
        )
    return table


def pick_threshold(
    rows: list[dict[str, Any]], unrelated: list[dict[str, Any]], max_fp_rate: float
) -> float:
    """The smallest candidate threshold whose FP rate is <= max_fp_rate, maximising hit@5."""
    candidates = sorted({round(s, 4) for u in unrelated for s in u["scores"] if s is not None})
    candidates += [round(s, 4) + 0.0001 for s in list(candidates)]
    candidates += [0.5 + 0.01 * i for i in range(0, 50)]
    best, best_hits = 1.01, -1
    for t in sorted(set(candidates)):
        row = sweep(rows, unrelated, [t])[0]
        if row["false_positive"] / max(1, row["n_unrelated"]) <= max_fp_rate:
            if row["hit@5"] > best_hits or (row["hit@5"] == best_hits and t < best):
                best, best_hits = t, row["hit@5"]
    return best
