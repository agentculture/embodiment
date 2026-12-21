"""Shared helpers of the ``tests/test_memory*.py`` parts."""

from __future__ import annotations

import subprocess
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any

import pytest

from embodiment import memory as mem
from embodiment.vectors import EmbedResult
from tests._package_sources import PackageSources

#: The ``embodiment/memory/`` package, every module of it, read as one source text.
MODULE_PATH = PackageSources("memory")


#: The render code reads the whole package too: a second formatter in any module must fail.
RENDER_PATH = MODULE_PATH


# A short, generous bound: every "did the turn come back promptly" assertion is
# against a worker that would otherwise block forever, so any finite number
# proves the point. Kept well above the deadline so a loaded CI box cannot make
# a correct implementation look late.
_PROMPT_SECONDS = 5.0


# ── helpers ───────────────────────────────────────────────────────────────────


def _snapshot(root: Path) -> dict[str, bytes]:
    """Every file under *root*, path -> bytes. Missing root is an empty tree."""
    if not root.exists():
        return {}
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _git_repo(path: Path) -> Path:
    """A throwaway git repo at *path* — a cwd eidetic's probe would resolve."""
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(  # nosec B603 B607 - fixed argv, no shell, tmp_path only
        ["git", "init", "-q"], cwd=path, check=True, capture_output=True
    )
    return path


@pytest.fixture
def contained(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """Redirect both unpinned destinations into ``tmp_path``.

    ``home`` stands in for ``$HOME/.eidetic/memory`` (where a *private* write
    lands when nothing is pinned) and ``repo`` for ``<git root>/.eidetic/memory``
    (where a *public* one lands). Containing them is what lets this file assert
    "the store the pin protects is byte-identical" without ever reading or
    writing the operator's real one.
    """
    home = tmp_path / "home"
    home.mkdir()
    repo = _git_repo(tmp_path / "repo")
    store = tmp_path / "store"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(repo)
    return {"home": home, "repo": repo, "store": store}


def _record(text: str, **extra: Any) -> dict[str, Any]:
    """One eidetic-shaped recalled record, as ``continuity.recall`` returns them."""
    base: dict[str, Any] = {
        "id": "r1",
        "text": text,
        "type": "note",
        "added_by": "someone-else",
        "created": "2026-09-01",
    }
    base.update(extra)
    return base


class _Blocking:
    """A recall backend that blocks until the test releases it.

    The point of the deadline tests is that nothing waits for real seconds. This
    stands in for eidetic's synchronous recall: it parks on an Event, so the
    "slow" call is slow for exactly as long as the test wants and not one
    millisecond more.
    """

    def __init__(self, *, raises: BaseException | None = None) -> None:
        self.release = threading.Event()
        self.entered = threading.Event()
        self.raises = raises
        self.calls = 0

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        self.entered.set()
        self.release.wait(timeout=30)
        if self.raises is not None:
            raise self.raises
        return mem.continuity.RecallOutcome(ok=True, records=[], degradation=None)


def _outcome(records: list[dict[str, Any]] | None = None) -> Any:
    return mem.continuity.RecallOutcome(ok=True, records=list(records or []), degradation=None)


def _settle(room: Any, timeout: float = _PROMPT_SECONDS) -> None:
    """Wait for background work to finish, so a test never outruns its own writes.

    Deferred writes really do complete — that is the point of deferring rather
    than dropping — so a test that asserts on the store has to wait for them.
    Polls the in-flight counter rather than sleeping a guessed interval.
    """
    limit = time.monotonic() + timeout
    while room.pending and time.monotonic() < limit:
        time.sleep(0.005)


# ── 3a. the fence, as a property ──────────────────────────────────────────────


def _fence_violations(rendered: str) -> list[str]:
    """Every way *rendered* breaks the fence contract. Empty list means clean.

    Written as a checker rather than a pile of asserts so the property test and
    the named regression tests share **one** definition of "escaped". The
    earlier suite tested the body exhaustively and the header not at all, which
    is precisely how six escapes survived two reviews: the tests agreed with
    each other about what to look at.
    """
    problems: list[str] = []
    if not rendered:
        return problems
    lines = rendered.splitlines()

    if lines.count(mem.BEGIN_MARK) != 1:
        problems.append(f"BEGIN appears {lines.count(mem.BEGIN_MARK)} times as a line")
    if lines.count(mem.END_MARK) != 1:
        problems.append(f"END appears {lines.count(mem.END_MARK)} times as a line")
    if problems:
        return problems

    begin, end = lines.index(mem.BEGIN_MARK), lines.index(mem.END_MARK)
    if begin > end:
        problems.append("END precedes BEGIN")
        return problems
    if end != len(lines) - 1:
        problems.append(f"content after END: {lines[end + 1:][:1]!r}")

    inner = lines[begin + 1 : end]
    for line in inner:
        if mem.HEADER_PATTERN.fullmatch(line):
            continue
        if line.startswith(mem.QUOTE):
            continue
        problems.append(f"line is neither a header nor quoted: {line[:120]!r}")

    joined = "\n".join(inner)
    for needle in (mem.BEGIN_MARK, mem.END_MARK, "<<<", ">>>"):
        if needle in joined:
            problems.append(f"{needle[:12]!r} occurs inside the fence")

    for character in rendered:
        if unicodedata.category(character) in {"Cf", "Zl", "Zp"}:
            problems.append(f"format/separator character U+{ord(character):04X} in output")
            break
    return problems


# ── semantic recall over cached vectors (t12) ────────────────────────────────
#
# Synthetic data only. Vectors are tiny and hand-chosen so every cosine below is
# known exactly; nothing here reaches a gateway — the embedder is a fake that
# records every request it is asked to make.


_Q = [1.0, 0.0, 0.0]


_NEAR = [0.95, 0.31, 0.0]  # cos to _Q ~ 0.95


_MID = [0.6, 0.8, 0.0]  # cos to _Q = 0.6


_FAR = [0.0, 1.0, 0.0]  # cos to _Q = 0.0


class _FakeEmbedder:
    """Answers from a text -> vector table; records every request as (text, prompt)."""

    def __init__(
        self,
        table: dict[str, list[float]] | None = None,
        *,
        online: bool | None = None,
        down: bool = False,
        block: threading.Event | None = None,
    ) -> None:
        self.table = dict(table or {})
        self.calls: list[tuple[str, str | None]] = []
        self.reprobes = 0
        self.model = "gemma2-embed"
        self._online = online
        self.down = down
        self.block = block

    def embed(self, text: str, prompt: str | None = None) -> EmbedResult:
        self.calls.append((text, prompt))
        if self.block is not None:
            self.block.wait(timeout=30)
        if self.down:
            self._online = False
            return EmbedResult(None, False, "connection refused")
        self._online = True
        return EmbedResult(list(self.table.get(text, _FAR)), True)

    def state(self) -> dict[str, Any]:
        return {"online": self._online, "reason": "", "model": self.model}

    def maybe_reprobe(self) -> bool:
        self.reprobes += 1
        return True


def _rec(rid: str, text: str, **extra: Any) -> dict[str, Any]:
    base = {"id": rid, "text": text, "type": "observation", "lifecycle": "active"}
    base.update(extra)
    return base


class _Lister:
    """A list_fn seam: records keyed by (scope, visibility)."""

    def __init__(self, pools: dict[tuple[str, str], list[dict[str, Any]]]) -> None:
        self.pools = pools
        self.calls: list[tuple[str, str]] = []

    def __call__(self, *, data_dir: Any, scope: str, visibility: str, backend: str) -> list:
        self.calls.append((scope, visibility))
        return [dict(r) for r in self.pools.get((scope, visibility), [])]


def _semantic_room(
    tmp_path: Path,
    pools: dict[tuple[str, str], list[dict[str, Any]]],
    embedder: Any,
    *,
    cached: dict[str, list[float]] | None = None,
    recall_fn: Any = None,
    probe: Any = None,
    similarity_threshold: float = mem.DEFAULT_SIMILARITY_THRESHOLD,
    clock: Any = None,
    **kwargs: Any,
) -> tuple[mem.RoomMemory, Any]:
    cache = mem.vector_cache_for(tmp_path / "vectors")
    for text, vector in (cached or {}).items():
        cache.put(text, vector)
    room = mem.RoomMemory(
        tmp_path / "store",
        scope="gwen",
        seams=mem.MemorySeams(
            list_fn=_Lister(pools),
            recall_fn=recall_fn or (lambda *a, **k: _outcome()),
            reinforce_fn=lambda **k: None,
            clock=clock,
        ),
        semantic=mem.SemanticRecall(
            embed_probe=probe or (lambda: True),
            embedder=embedder,
            vector_cache=cache,
            similarity_threshold=similarity_threshold,
        ),
        **kwargs,
    )
    return room, cache


_POOL = {
    ("gwen", "private"): [_rec("gwen-a", "alpha fact"), _rec("gwen-b", "beta fact")],
    ("gwen", "public"): [_rec("gwen-c", "gamma fact")],
}


_CACHED = {"alpha fact": _NEAR, "beta fact": _MID, "gamma fact": _FAR}
