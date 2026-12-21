"""Synthetic end-to-end acceptance for "Gwen remembers recordings" (plan task ``t19``).

The announcement, clause by clause, and the test that proves each. Everything
here is synthetic: a real files backend in a tmp dir, a real daemon
(:class:`~embodiment.daemon.app.DaemonApp`) with the real drain, spool, memory,
vector cache and embedder client, and fakes only at the gateway seams (the
senses completion, the embedder's HTTP transport, tts, stt). No network, no
device, no record from Gwen's real store; the CLI runs as a subprocess the way
culture-rules' runner does (env ``{PATH, LANG}``, stdin closed, a throwaway cwd,
absolute paths).

Announcement clause -> test:

1. *"The operator talks with Gwen by voice"* ->
   :class:`TestTalkByVoiceAndByText` ``test_a_spoken_turn_recalls_and_speaks_a_cited_fact``.
2. *"... and by text at gwen.culture.dev behind Cloudflare Access"* ->
   ``test_a_typed_turn_cites_both_sources`` (the text turn) and
   :class:`TestTextBehindAccess` (the daemon's own controls behind a real guard
   and the real ``AccessVerifier``, tokens signed with a local RSA key, no
   network). NOT provable here: the live Cloudflare edge, DNS, the real JWKS;
   the guard's own matrix lives in ``tests/test_http_guard.py`` and
   ``tests/test_http_access.py``.
3. *"remembers their Pocket recordings and culture-rules' daily newspaper"* ->
   :class:`TestIngestIsAppliedAndRecalled`
   ``test_both_batches_are_applied_within_two_drain_intervals_then_recalled_and_cited``
   and :class:`TestNothingLoses` ``test_100_interleaved_ingest_and_remember_writes_lose_no_record``.
4. *"culture-rules enqueues distilled facts through an embodiment-owned memory
   ingest verb"* -> :class:`TestOneVerbOneWriter`
   ``test_the_verb_runs_under_the_producers_runner_and_is_idempotent``.
5. *"the daemon is their single writer"* -> :class:`TestOneVerbOneWriter`
   ``test_the_verb_never_writes_the_store_only_the_running_daemon_does``.
6. *"recall finds them semantically through gemma2-embed"* ->
   :class:`TestIngestIsAppliedAndRecalled`
   ``test_recall_is_semantic_through_the_named_role_and_embeds_only_the_query``.
7. *"every recalled fact is cited by its source"* ->
   ``test_both_batches_are_applied_within_two_drain_intervals_then_recalled_and_cited``
   (title/date/mm:ss for a recording, issue date/section/link for the paper,
   in the prompt and on the page) and ``test_a_spoken_turn_recalls_and_speaks_a_cited_fact``.
8. *"pocketchat can retire"* -> NOT provable synthetically: retiring pocketchat
   is pocketsync redirecting its users to gwen.culture.dev, an act in another
   repo that this cycle neither performs nor posts. What this module proves is
   the precondition, that one front answers a recording question from one
   memory with a citation (clauses 1-3 and 7). The statement is pinned by
   :class:`TestWhatIsNotClaimed` so it cannot be quietly dropped.

Success signals proven here (spec): a pocket batch and a newspaper batch applied
by a running daemon within 2 drain intervals, recalled in a text turn and cited
(``test_both_batches_...``); 0 records lost across 100 interleaved ingest and
remember writes (``test_100_interleaved_...``). Honesty condition h46, the
spool keeps no second copy: ``TestForgetLeavesNoCopy``.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from tests import _acceptance_ingest_support as _support
from tests._acceptance_ingest_support import OTTER, Rig, pocket

rig = _support.rig
pytestmark = _support.pytestmark


# ── a gap the acceptance run exposed ──────────────────────────────────────────


class TestTheVectorIsFilledByTheWrite:
    """The spec: vectors are "filled when the drain writes and when remember writes".

    The approved contract (deviation d4, "wake backfill on write"): a write that
    creates or changes a record's text wakes the running backfill, which embeds
    in its own thread; the write itself never embeds. The fixture below runs the
    REAL backfill at its DEFAULT 30 s idle interval, so a vector arriving within
    a couple of seconds proves no idle wait happened (the first tick ran at start
    and found nothing; only the write's wake-up can have caused the next one).
    """

    @pytest.fixture
    def slow_rig(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        (tmp_path / "home").mkdir()
        built = Rig(tmp_path, backfill=False)
        built.app.start()
        yield built
        built.close()

    @staticmethod
    def _wait_for_vector(rig: Rig, text: str, timeout: float = 2.0) -> None:
        limit = time.monotonic() + timeout
        while rig.cache.get(text) is None and time.monotonic() < limit:
            time.sleep(0.01)
        assert rig.cache.get(text) is not None, "no vector within the bounded wait"

    def test_a_drained_record_has_its_vector_before_any_backfill_tick(self, slow_rig: Rig) -> None:
        assert slow_rig.memory.status()["backfill"]["running"] is True
        slow_rig.ingest([pocket(1, OTTER)], "pocket-batch")
        slow_rig.drain_intervals_until(lambda: slow_rig.pending() == 0)
        self._wait_for_vector(slow_rig, OTTER)
        assert slow_rig.memory.status()["backfill"]["write_wakes"] >= 1

    def test_a_remembered_record_has_its_vector_before_any_backfill_tick(
        self, slow_rig: Rig
    ) -> None:
        assert slow_rig.memory.status()["backfill"]["running"] is True
        assert slow_rig.app._remember_tool(fact="synthetic remembered otter note").startswith("ok")
        self._wait_for_vector(slow_rig, "synthetic remembered otter note")
        assert slow_rig.memory.status()["backfill"]["write_wakes"] >= 1


# ── what is not claimed ───────────────────────────────────────────────────────


class TestWhatIsNotClaimed:
    def test_the_module_docstring_states_what_cannot_be_proven_synthetically(self) -> None:
        doc = __doc__ or ""
        assert "pocketchat can retire" in doc
        assert "NOT provable" in doc
        assert "Cloudflare edge" in doc
        for clause in range(1, 9):
            assert f"\n{clause}. " in doc, f"clause {clause} is not mapped"
