"""``measure``: keyword versus semantic recall (``scripts/measure-recall.py``)."""

from __future__ import annotations

import argparse
import json
import random
import shutil
import time
from pathlib import Path
from typing import Any

from _measure_recall.arms import hit_table, keyword_arm, pick_threshold, semantic_arm, sweep
from _measure_recall.common import (
    SCOPE,
    backfill_all,
    latency_summary,
    load_labels,
    make_room,
    read_store,
    write_store,
)

from embodiment import memory as memory_module
from embodiment.memory import RoomMemory


def cmd_measure(args: argparse.Namespace) -> int:
    out = Path(args.out)
    labelled, unrelated_q = load_labels(out)
    work = out / "measure-store"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    write_store(work, read_store(Path(args.store)))
    shutil.copy2(work / f"{SCOPE}__private.jsonl", out / "pristine-copy.jsonl")

    results: dict[str, Any] = {"n_labelled": len(labelled), "n_unrelated": len(unrelated_q)}

    # ---- keyword + d5 ("before"), each query repeated for a latency sample
    kw_dir = out / "measure-keyword"
    if kw_dir.exists():
        shutil.rmtree(kw_dir)
    write_store(kw_dir, read_store(Path(args.store)))
    kw_room = RoomMemory(kw_dir, scope=SCOPE, added_by=SCOPE)
    keyword_arm(kw_room, "warm", args.budget)
    kw_rows, kw_unrel = [], []
    for _ in range(args.reps):
        for q in labelled:
            kw_rows.append({**q, **keyword_arm(kw_room, q["query"], args.budget)})
        for text in unrelated_q:
            kw_unrel.append(keyword_arm(kw_room, text, args.budget))
    first = kw_rows[: len(labelled)]
    results["keyword_d5"] = {
        "hits": hit_table(first),
        "paths": {
            p: sum(r["path"] == p for r in first) for p in sorted({r["path"] for r in first})
        },
        "unrelated_returning_any": sum(bool(u["got"]) for u in kw_unrel[: len(unrelated_q)]),
        "n_unrelated": len(unrelated_q),
        "latency": latency_summary([r["ms"] for r in kw_rows]),
        "budget_exceeded": sum("recall-deadline-exceeded" in r["codes"] for r in kw_rows),
        "reps": args.reps,
    }
    kw_room.close(2.0)

    # ---- semantic: threshold ~0 so per-record cosines are visible; sweep offline
    room, embedder = make_room(work, args.embed_role, args.gateway, threshold=-1.0)
    results["backfill"] = backfill_all(room)
    semantic_arm(room, "warm", 30.0)
    rows, unrel = [], []
    for q in labelled:
        rows.append({**q, **semantic_arm(room, q["query"], 30.0)})
    for text in unrelated_q:
        unrel.append(semantic_arm(room, text, 30.0))
    ts = [round(0.50 + 0.02 * i, 2) for i in range(0, 26)]
    results["ranking_at_no_threshold"] = hit_table(rows)
    results["sweep"] = sweep(rows, unrel, ts)
    chosen = pick_threshold(rows, unrel, args.max_fp_rate)
    results["calibration"] = {
        "max_fp_rate": args.max_fp_rate,
        "chosen_threshold": chosen,
        "at_chosen": sweep(rows, unrel, [chosen])[0],
        "at_default": sweep(rows, unrel, [memory_module.DEFAULT_SIMILARITY_THRESHOLD])[0],
        "default_threshold": memory_module.DEFAULT_SIMILARITY_THRESHOLD,
    }
    # two-fold cross-check by target record: calibrate on one half, score the other
    targets = sorted({q["target"] for q in labelled})
    random.Random(7).shuffle(targets)  # nosec B311 - a fixed fold split, not security
    folds = [set(targets[::2]), set(targets[1::2])]
    unrel_folds = [unrel[::2], unrel[1::2]]
    cv = []
    for i in (0, 1):
        train_rows = [r for r in rows if r["target"] in folds[i]]
        test_rows = [r for r in rows if r["target"] in folds[1 - i]]
        t = pick_threshold(train_rows, unrel_folds[i], args.max_fp_rate)
        cv.append(
            {"fold": i, "threshold": t, "held_out": sweep(test_rows, unrel_folds[1 - i], [t])[0]}
        )
    results["cross_check"] = cv

    # ---- semantic at the chosen and default thresholds, repeated: latency + arrival
    final: dict[str, Any] = {}
    for name, threshold in (
        ("default", memory_module.DEFAULT_SIMILARITY_THRESHOLD),
        ("chosen", chosen),
    ):
        room._threshold = float(threshold)  # noqa: SLF001 - a measurement harness
        t_rows, t_unrel = [], []
        for _ in range(args.reps):
            for q in labelled:
                t_rows.append({**q, **semantic_arm(room, q["query"], 30.0)})
            for text in unrelated_q:
                t_unrel.append(semantic_arm(room, text, 30.0))
        once = t_rows[: len(labelled)]
        lat = [r["ms"] for r in t_rows + t_unrel]
        final[name] = {
            "threshold": threshold,
            "hits": hit_table(once),
            "unrelated_returning_any": sum(bool(u["got"]) for u in t_unrel[: len(unrelated_q)]),
            "n_unrelated": len(unrelated_q),
            "latency": latency_summary(lat),
            "over_0_25s": sum(m > 250 for m in lat),
            "n_calls": len(lat),
            "demotions": sum("embedder-offline" in r["codes"] for r in t_rows + t_unrel),
        }
    results["semantic"] = final
    # the arrival distribution: how long the recall call takes to land, per call
    results["arrival"] = {
        "semantic_default_store": final["chosen"]["latency"],
        "keyword_d5_default_store": results["keyword_d5"]["latency"],
        "note": "recall-call latency only; the turn-start offset (STT, floor) is not in it",
    }
    # query-embed cost on its own, to split latency into embed and scoring
    embed_ms = []
    for text in unrelated_q[: min(len(unrelated_q), 30)]:
        t0 = time.monotonic()
        embedder.embed(text, prompt=memory_module.QUERY_PROMPT)
        embed_ms.append((time.monotonic() - t0) * 1000)
    results["query_embed_alone"] = latency_summary(embed_ms)
    room.close(2.0)
    (out / "results-measure.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
    print(json.dumps(results, indent=1))
    return 0


# --------------------------------------------------------------------------- volume
