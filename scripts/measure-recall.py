#!/usr/bin/env python3
"""Recall measurement for Gwen's memory (plan task t18, embodiment#94).

Measures, on a COPY of a store and never on the live one:

* ``gen``     - builds a labelled query set from the store's active records with a
                chat role (one *close* and one *reworded* question per record) plus a
                set of unrelated questions. The set is written to ``--out`` ONLY;
                nothing it contains is ever printed.
* ``measure`` - keyword (+ the daemon's d5 exact-substring fallback, exactly as the
                daemon runs it) versus semantic recall over cached ``gemma2-embed``
                vectors: hit@1 / hit@5 per query kind, latency, a threshold sweep with
                a two-fold cross-check, and the arrival distribution of the recall call.
* ``volume``  - pads copies of the store with SYNTHETIC filler records to several sizes
                and measures semantic recall latency against store size.
* ``stt``     - (lapse l3) transcription time against clip duration on synthetic audio.
* ``senses``  - (lapse l5) chat-completion latency for short turns.

Privacy: the repo is public and the store is one person's memory. This script holds no
data. Every command takes the store path, the output directory and the roles as
arguments; records, queries, labels and per-query results live in ``--out`` (keep it
outside the repo). What is printed - and what ``results-*.json`` holds - is aggregates
only: counts, rates, latencies, thresholds, n.

All paths use the real code: ``RoomMemory.recall(mode="semantic")``, ``EmbedderClient``,
``backfill_tick`` and the daemon's own ``_lexical_can_index`` / ``_fallback_terms``.
Recall runs with ``reinforce=False`` so the measurement does not edit the copy it reads.

Run every gateway-touching command under ``grant run`` so the key is injected, never
exported or read::

    grant run --inject EMBODIMENT_GATEWAY_KEY=LOBES_GATEWAY_API_KEY -- \\
        uv run python scripts/measure-recall.py gen --store S.jsonl --out DIR
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Callable

# Run by path (``python3 scripts/measure-recall.py``) the script's own directory is already
# on ``sys.path``; this keeps the helper package importable when the file is loaded another way.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _measure_recall.cmd_gen import cmd_gen  # noqa: E402
from _measure_recall.cmd_measure import cmd_measure  # noqa: E402
from _measure_recall.cmd_stt import cmd_senses, cmd_stt  # noqa: E402
from _measure_recall.cmd_volume import cmd_volume  # noqa: E402

from embodiment import memory as memory_module  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp: argparse.ArgumentParser, store: bool = True) -> None:
        if store:
            sp.add_argument("--store", required=True, help="a COPY of <scope>__private.jsonl")
        sp.add_argument("--out", required=True, help="private working dir, OUTSIDE the repo")
        sp.add_argument("--gateway", default="http://localhost:8001")

    g = sub.add_parser("gen")
    common(g)
    g.add_argument("--role", default="senses")
    g.add_argument("--unrelated-calls", type=int, default=6)
    g.set_defaults(fn=cmd_gen)

    m = sub.add_parser("measure")
    common(m)
    m.add_argument("--embed-role", default="gemma2-embed")
    m.add_argument("--budget", type=float, default=0.25)
    m.add_argument("--reps", type=int, default=3)
    m.add_argument("--max-fp-rate", type=float, default=0.05)
    m.set_defaults(fn=cmd_measure)

    v = sub.add_parser("volume")
    common(v)
    v.add_argument("--role", default="senses", help="chat role that writes the filler")
    v.add_argument("--embed-role", default="gemma2-embed")
    v.add_argument("--sizes", default="25,200,1000")
    v.add_argument("--reps", type=int, default=1)
    v.add_argument("--threshold", type=float, default=memory_module.DEFAULT_SIMILARITY_THRESHOLD)
    v.set_defaults(fn=cmd_volume)

    s = sub.add_parser("stt")
    common(s, store=False)
    s.add_argument("--stt-role", default="stt")
    s.add_argument("--sentences", type=int, default=16)
    s.set_defaults(fn=cmd_stt)

    n = sub.add_parser("senses")
    common(n, store=False)
    n.add_argument("--role", default="senses")
    n.add_argument("--n", type=int, default=30)
    n.add_argument("--max-tokens", type=int, default=200)
    n.set_defaults(fn=cmd_senses)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    fn: Callable[[argparse.Namespace], int] = args.fn
    return fn(args)


if __name__ == "__main__":
    sys.exit(main())
