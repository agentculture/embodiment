"""The constants, prompts and helpers the commands of ``scripts/measure-recall.py`` share."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import statistics
import time
from pathlib import Path
from typing import Any

from embodiment.daemon.app import http_complete
from embodiment.memory import RoomMemory, SemanticRecall, vector_cache_for
from embodiment.vectors import EmbedderClient

TOP_K = 5
SCOPE = "gwen"
KINDS = ("close", "reworded")
PCM_RATE = 24000

GEN_PROMPT = (
    "Below is one remembered fact, in Hebrew. Write two short Hebrew questions that someone "
    "would ask to get this fact back.\n"
    '"close": a natural question; it may reuse words from the fact.\n'
    '"reworded": the same question, but do NOT reuse any content word of the fact - use '
    "synonyms, different word forms, or prefixes.\n"
    'Answer with JSON only: {"close": "...", "reworded": "..."}\n\nFact:\n'
)
UNRELATED_PROMPT = (
    "Write {n} short, varied Hebrew questions that a person might ask a voice assistant "
    "about everyday general-knowledge topics (weather, sport, cooking, geography, science, "
    "history, travel, music, health, technology). Topic hint for variety: {hint}. "
    "Each question must be self-contained and impersonal (no names, no 'my'). "
    'Answer with JSON only: {{"questions": ["...", "..."]}}'
)
FILLER_PROMPT = (
    "Write {n} distinct short Hebrew sentences, each a plain fact a person might ask an "
    "assistant to remember (a preference, a place, a date, a small plan). They are made up. "
    "Topic hint for variety: {hint}. "
    'Answer with JSON only: {{"facts": ["...", "..."]}}'
)
HINTS = [
    "kitchen", "garden", "pets", "sports", "travel", "music", "school", "work meetings",
    "shopping", "health", "weather", "movies", "books", "cars", "friends", "holidays",
    "technology", "neighbours", "hobbies", "finances",
]  # fmt: skip


# --------------------------------------------------------------------------- helpers


def percentile(values: list[float], fraction: float) -> float | None:
    """Nearest-rank percentile; ``None`` for an empty list."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, math.ceil(fraction * len(ordered)) - 1))]


def latency_summary(ms: list[float]) -> dict[str, Any]:
    if not ms:
        return {"n": 0}
    return {
        "n": len(ms),
        "median_ms": round(statistics.median(ms), 1),
        "p90_ms": round(percentile(ms, 0.9), 1),
        "max_ms": round(max(ms), 1),
    }


def gateway_key() -> str:
    return os.environ.get("EMBODIMENT_GATEWAY_KEY", "")


def read_store(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def write_store(directory: Path, records: list[dict[str, Any]]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{SCOPE}__private.jsonl"
    with target.open("w", encoding="utf-8") as fh:
        for record in records:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def is_active(record: dict[str, Any]) -> bool:
    return record.get("metadata", {}).get("lifecycle") == "active"


def synthetic_record(text: str, index: int) -> dict[str, Any]:
    """A filler record shaped like a stored one; the id says it is not real."""
    return {
        "id": f"filler-{index:06d}",
        "hash": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "content": text,
        "scope": {"name": SCOPE, "visibility": "private"},
        "metadata": {
            "type": "explicit-ask",
            "record_metadata": {},
            "created": "2026-01-01T00:00:00+00:00",
            "last_recall": None,
            "recall_count": 0,
            "links": [],
            "supersedes": None,
            "lifecycle": "active",
            "added_by": SCOPE,
        },
    }


def chat_json(prompt: str, role: str, deadline: float = 180.0) -> dict[str, Any]:
    reply = http_complete(
        [{"role": "user", "content": prompt}],
        api_key=gateway_key(),
        role=role,
        max_tokens=4000,
        deadline=deadline,
    )
    match = re.search(r"\{.*\}", reply.content, re.S)
    return json.loads(match.group(0)) if match else {}


def make_room(
    directory: Path, embed_model: str, gateway: str, threshold: float
) -> tuple[RoomMemory, EmbedderClient]:
    embedder = EmbedderClient(gateway, gateway_key(), model=embed_model)
    room = RoomMemory(
        directory,
        scope=SCOPE,
        added_by=SCOPE,
        semantic=SemanticRecall(
            embedder=embedder,
            vector_cache=vector_cache_for(directory, embed_model),
            similarity_threshold=threshold,
        ),
    )
    return room, embedder


def backfill_all(room: RoomMemory, budget: float = 600.0) -> dict[str, Any]:
    """Embed every uncached active record. Returns aggregates only."""
    started = time.monotonic()
    embedded = 0
    while time.monotonic() - started < budget:
        report = room.backfill_tick(max_records=64, budget=60.0)
        embedded += report.get("embedded", 0)
        if report.get("offline"):
            return {"embedded": embedded, "complete": False, "reason": "embedder offline"}
        if not report.get("remaining"):
            return {
                "embedded": embedded,
                "complete": True,
                "seconds": round(time.monotonic() - started, 1),
            }
    return {"embedded": embedded, "complete": False, "reason": "budget"}


def ids_of(result: Any) -> list[str]:
    return [r.get("id") for r in (result.records or []) if isinstance(r, dict)]


def codes_of(result: Any) -> list[str]:
    return [d.code for d in (result.degradations or ())]


def load_labels(out: Path) -> tuple[list[dict[str, Any]], list[str]]:
    labelled = [
        json.loads(line)
        for line in (out / "labelled.jsonl").read_text(encoding="utf-8").splitlines()
        if line
    ]
    unrelated = [
        json.loads(line)["query"]
        for line in (out / "unrelated.jsonl").read_text(encoding="utf-8").splitlines()
        if line
    ]
    return labelled, unrelated


# ------------------------------------------------------------------------------- gen
