"""``gen``: the labelled query set (``scripts/measure-recall.py``)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from _measure_recall.common import (
    GEN_PROMPT,
    HINTS,
    KINDS,
    UNRELATED_PROMPT,
    chat_json,
    is_active,
    read_store,
)


def cmd_gen(args: argparse.Namespace) -> int:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    records = [r for r in read_store(Path(args.store)) if is_active(r)]
    labelled = failed = 0
    with (out / "labelled.jsonl").open("w", encoding="utf-8") as fh:
        for record in records:
            pair: dict[str, Any] = {}
            for attempt in range(3):  # a chat role sometimes answers prose; ask again
                try:
                    pair = chat_json(GEN_PROMPT + record["content"], args.role)
                    if pair.get("close") and pair.get("reworded"):
                        break
                except Exception as exc:  # noqa: BLE001 - degrade, record, continue
                    print(f"generation attempt {attempt + 1} failed:", type(exc).__name__)
            if not (pair.get("close") and pair.get("reworded")):
                failed += 1
                continue
            for kind in KINDS:
                query = str(pair.get(kind) or "").strip()
                if query:
                    row = {
                        "target": record["id"],
                        "rtype": record["metadata"].get("type"),
                        "kind": kind,
                        "query": query,
                    }
                    fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                    labelled += 1
    unrelated: list[str] = []
    for hint in HINTS[: args.unrelated_calls]:
        try:
            got = chat_json(UNRELATED_PROMPT.format(n=10, hint=hint), args.role)
        except Exception as exc:  # noqa: BLE001
            print("unrelated generation failed:", type(exc).__name__)
            continue
        unrelated += [str(q).strip() for q in got.get("questions", []) if str(q).strip()]
    unrelated = list(dict.fromkeys(unrelated))
    with (out / "unrelated.jsonl").open("w", encoding="utf-8") as fh:
        for query in unrelated:
            fh.write(json.dumps({"query": query}, ensure_ascii=False) + "\n")
    print(
        json.dumps(
            {
                "active_records": len(records),
                "labelled_queries": labelled,
                "records_failed": failed,
                "unrelated_queries": len(unrelated),
            }
        )
    )
    return 0


# --------------------------------------------------------------------------- measure
