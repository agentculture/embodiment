"""embodiment.daemon.app_dx_recall — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The clock line, asks and recall. Split out of :mod:`embodiment.daemon.app` to keep each file
under 400 lines: the methods moved here unchanged and reach the rest of the app through
``self``.
"""

from __future__ import annotations

from typing import Any, Optional

from embodiment import memory as memory_module
from embodiment.daemon.app_codes import (
    APP_CLOCK_FAILED,
    APP_RECALL_FAILED,
    APP_TURN_FAILED,
    _describe,
    _finite_or_none,
)
from embodiment.daemon.app_models import (
    APP_RECALL_LEXICAL_BLIND,
    APP_RECALL_STORE_LARGE,
    MEMORY_DEADLINE_EXCEEDED,
    MEMORY_MODE_EXACT,
    RECALL_COMFORTABLE_RECORDS,
    RECALL_P90_CEILING_RECORDS,
    _store_level,
    derive_recall_deadline,
)
from embodiment.daemon.app_names import RECALL_MODE_SEMANTIC
from embodiment.daemon.app_prompts import _ASK_STEMS, clock_line, since_line
from embodiment.daemon.app_status import _drop_archived, _probe, _rendered_ids, _semantic_view
from embodiment.daemon.app_turns import _fallback_terms, _lexical_can_index, _RecallSeen
from embodiment.daemon.history import STAMP_TRANSCRIBED, STAMP_WITNESSED, VIA_SPOKEN, stamp, stamps
from embodiment.memory import PRIVATE, render_recalled
from embodiment.session import Session


class _RecallMixin:
    """DaemonApp: the clock line, asks and recall."""

    def _clock_line(self) -> str:
        """The prompt's clock line, or ``""`` — recorded — if the clock fails.

        With a previous message in the conversation being answered (the live one, or
        the one this turn continues), a second line says when it was and how long
        ago (operator, 2026-10-24: "Does Gwen know dates and how long was it since
        last message?").
        """
        try:
            now = self._now()
            line = clock_line(now)
        except Exception as exc:  # noqa: BLE001  # a turn never waits on a clock
            self._record(APP_CLOCK_FAILED, _describe(exc), once=True)
            return ""
        session = getattr(self._tls, "conversation_session", None) or self._session
        previous = getattr(session, "previous_turn_at", None)
        since = since_line(previous, now)
        return f"{line}\n{since}" if since else line

    def _spoken_metadata(self) -> dict[str, Any]:
        """A spoken turn's log fields: how it arrived, its recording, its times (d7, d11, d12)."""
        heard = getattr(self._tls, "heard", None)
        meta: dict[str, Any] = {"via": VIA_SPOKEN}
        if heard is None:
            return meta
        if heard.recording:
            meta["recording"] = heard.recording
        meta["timestamps"] = stamps(
            stamp(STAMP_WITNESSED, heard.witnessed), stamp(STAMP_TRANSCRIBED, heard.transcribed)
        )
        return meta

    def _note_ask(self, session: Any, text: str) -> None:
        """Add the user turn and COUNT what the explicit-ask path did with it.

        ``Session.add_user`` already detects a spoken "remember that …" and
        writes it through :class:`~embodiment.memory.RoomMemory` (t11). What
        was missing was any way to see a ZERO: the operator asked Gwen to
        remember something, she said she would, and nothing downstream could
        show whether a record had been written, refused, deferred, or never
        detected at all. These counters are that view.
        """
        try:
            outcome = session.add_user(text, metadata=self._spoken_metadata())
        except Exception as exc:  # noqa: BLE001  # the session is a seam
            self._record(APP_TURN_FAILED, f"add_user: {_describe(exc)}")
            return
        if outcome is None:
            self._note_missed_ask(text)
            return
        with self._lock:
            self._asks_detected += 1
            if getattr(outcome, "remembered", False):
                self._asks_remembered += 1
                status = "remembered"
            elif getattr(outcome, "deferred", False):
                self._asks_deferred += 1
                status = "deferred"
            else:
                self._asks_failed += 1
                status = "refused"
            counts = (self._asks_detected, self._asks_remembered, self._asks_failed)
        self._publish(
            "state",
            {
                "component": "memory",
                "status": f"ask-{status}",
                "asks_detected": counts[0],
                "remembered": counts[1],
                "remember_failed": counts[2],
            },
        )

    def _note_missed_ask(self, text: str) -> None:
        """An utterance that SOUNDS like an ask but matched no pattern.

        A heuristic, and only ever a heuristic: it decides nothing, writes
        nothing and refuses nothing — it exists so that a spoken ask the
        detector did not recognise is visible instead of silent, which is the
        exact failure the operator hit (he asked, she agreed, and nothing
        anywhere showed that no record had been written). Counting EVERY
        non-ask would be noise, so only an utterance carrying one of a few
        remember-stems is reported.
        """
        lowered = text.lower()
        if not any(stem in lowered for stem in _ASK_STEMS):
            return
        with self._lock:
            self._asks_missed += 1
            count = self._asks_missed
        self._publish(
            "state",
            {"component": "memory", "status": "ask-not-detected", "ask_not_detected": count},
        )

    def _recall(self, text: str) -> _RecallSeen:
        """The ONE place recall reaches a prompt, bounded by its own deadline.

        Counted at every step, because the failure this replaces was a silent
        zero: live, Gwen was told where a key was, wrote the record, was asked
        about it after a restart and answered without it — and
        ``status()["recall"]`` said ``mode: lexical, calls: 1`` with no
        degradation, which is indistinguishable from a recall that found
        nothing because there was nothing to find. ``hits`` and ``rendered``
        are what tell those two apart.
        """
        started = self._clock()
        configured, before = _semantic_view(_probe(self._memory))
        deadline = self._recall_deadline_now(configured)
        result = self._recall_once(text, self._config.recall_mode, deadline)
        self._observe_store(before, result)
        records = self._records_of(result)
        semantic = getattr(result, "mode", None) == memory_module.RECALL_MODE_SEMANTIC
        relevance = _finite_or_none(getattr(result, "relevance", None)) if semantic else None

        # d5 under semantic recall (t16's decision). The exact-substring
        # fallback exists because KEYWORD recall cannot tokenise Hebrew — a
        # blind search. Semantic recall is not blind: zero records from it
        # means nothing cleared the similarity threshold, which is c52's
        # "returns nothing when nothing is relevant" working as specified, and
        # an exact-substring rescue would put back exactly the unrelated
        # memories the threshold keeps out. So the fallback runs only when the
        # recall that ACTUALLY ran was lexical — keyword by configuration, or a
        # semantic request the store demoted (embedder down: still blind).
        if not records and not semantic and not _lexical_can_index(text):
            records = self._recall_blind_fallback(text, started, deadline)

        # Belt over braces (d8). ``continuity.recall`` applies eidetic's
        # lifecycle filter, verified by test — but a forgotten fact that comes
        # back in the prompt is the whole feature failing silently, so the
        # daemon drops an archived record itself and COUNTS it: a non-zero
        # count says the seam below stopped filtering.
        records, hidden = _drop_archived(records)

        rendered = self._render(records)
        rendered_ids = _rendered_ids(records) if rendered else ()
        with self._lock:
            self._recall_last_hits = len(records)
            self._recall_hits_total += len(records)
            self._recall_archived_hidden += hidden
            if not records:
                self._recall_empty_total += 1
            rendered_count = len(records) if rendered else 0
            self._recall_rendered_total += rendered_count
            counts = (len(records), rendered_count)
            self._recall_last_ids = rendered_ids
        self._publish(
            "state",
            {
                "component": "recall",
                "status": "searched" if counts[0] else "empty",
                "last_hits": counts[0],
                "rendered": counts[1],
                "archived_hidden": hidden,
            },
        )
        return _RecallSeen(
            rendered=rendered,
            ids=rendered_ids,
            records=tuple(records) if rendered else (),
            relevance=relevance,
        )

    def _recall_deadline_now(self, semantic_configured: bool) -> float:
        """The bound the next recall gets: configured, or derived (t23)."""
        pinned = _finite_or_none(self._config.recall_deadline)
        if pinned is not None:
            return pinned
        semantic = semantic_configured and self._config.recall_mode == RECALL_MODE_SEMANTIC
        with self._lock:
            active = self._active_records
        return derive_recall_deadline(active, semantic=semantic)

    def _observe_store(self, before: Optional[tuple[int, int]], result: Any) -> None:
        """Learn the active store size from the recall that just ran. Never raises.

        No store scan: the size is read from memory's own semantic counters —
        one query embed and one ``cached_hits + uncached_skipped`` bump per
        scored recall, the number of active records it enumerated. A sample is
        taken only when THIS recall scored (mode ``semantic``) and exactly one
        embed happened in its window; a concurrent recall's counts are not read
        as a size. A missed deadline forgets the size, so the next recall gets
        the cap and measures again instead of being censored by a stale count.
        """
        # Nothing here can raise: _probe and _semantic_view never do, and the
        # degradations are the ones _recall_once already iterated.
        if any(
            getattr(d, "code", "") == MEMORY_DEADLINE_EXCEEDED
            for d in getattr(result, "degradations", ()) or ()
        ):
            with self._lock:
                self._active_records = None
            return
        if before is None or getattr(result, "mode", None) != RECALL_MODE_SEMANTIC:
            return
        _, after = _semantic_view(_probe(self._memory))
        if after is None or after[0] - before[0] != 1:
            return
        active = after[1] - before[1]
        if active < 0:
            return
        with self._lock:
            self._active_records = active
            previous, self._store_level = self._store_level, _store_level(active)
            level = self._store_level
        for crossed in range(previous + 1, level + 1):
            ceiling = (RECALL_COMFORTABLE_RECORDS, RECALL_P90_CEILING_RECORDS)[crossed - 1]
            self._record(
                APP_RECALL_STORE_LARGE,
                f"active store {active} records, past the measured {ceiling}",
            )

    def _recall_once(self, query: str, mode: str, deadline: float) -> Any:
        """One bounded call into memory. Counts and folds; never raises."""
        try:
            result = self._memory.recall(
                query,
                deadline=max(0.01, deadline),
                mode=mode,
                top_k=self._config.recall_top_k,
                visibility=PRIVATE,
            )
        except Exception as exc:  # noqa: BLE001  # memory is a seam; a turn never waits on it
            with self._lock:
                self._recall_errors += 1
            self._record(APP_RECALL_FAILED, _describe(exc))
            return None
        with self._lock:
            self._recall_calls += 1
            self._recall_mode = getattr(result, "mode", None)
        for degradation in getattr(result, "degradations", ()) or ():
            if getattr(degradation, "code", "") == MEMORY_DEADLINE_EXCEEDED:
                with self._lock:
                    self._recall_deadline_exceeded += 1
            self._fold("memory", degradation)
        return result

    def _recall_blind_fallback(self, text: str, started: float, deadline: float) -> list[Any]:
        """The lexical index cannot see this utterance. Say so, then try again.

        eidetic's keyword/BM25 tokeniser is ``[a-z0-9]+``
        (``eidetic/memory/scoring.py``), so a Hebrew utterance tokenises to
        the EMPTY list: no query terms, no document terms, no hits, ``ok``
        true and not one degradation anywhere. Gwen speaks Hebrew, so on this
        rig that is every recall she will ever make — the live miss was not a
        ranking problem, it was a search that could not see its own index.

        This is an upstream defect and not ours to patch, so the workaround is
        narrow and LOUD: recorded as :data:`APP_RECALL_LEXICAL_BLIND` the
        first time, then the longest words of the utterance are tried in
        ``exact`` mode, which matches by substring and therefore works in any
        script. Whatever is left of the recall deadline bounds it; nothing
        here is retried forever, and a turn still answers without memory
        rather than waiting for it.
        """
        self._record(
            APP_RECALL_LEXICAL_BLIND,
            "the lexical index cannot tokenise this script; falling back to exact",
            once=True,
        )
        for word in _fallback_terms(text):
            remaining = deadline - (self._clock() - started)
            if remaining <= 0:
                break
            result = self._recall_once(word, MEMORY_MODE_EXACT, remaining)
            records = self._records_of(result)
            if records:
                with self._lock:
                    self._recall_fallback_hits += 1
                return records
        return []

    @staticmethod
    def _records_of(result: Any) -> list[Any]:
        return list(getattr(result, "records", []) or []) if result is not None else []

    def _render(self, records: list[Any]) -> str:
        """The ONE render. A render fault costs the memory, never the turn."""
        if not records:
            return ""
        try:
            return render_recalled(records)
        except Exception as exc:  # noqa: BLE001  # a render fault must not lose the turn
            with self._lock:
                self._recall_errors += 1
            self._record(APP_RECALL_FAILED, f"render: {_describe(exc)}")
            return ""

    def _window(self, session: Any) -> list[dict[str, str]]:
        if session is None:
            return []
        try:
            messages = session.messages()
        except Exception as exc:  # noqa: BLE001  # the session is a seam
            self._record(APP_TURN_FAILED, f"window: {_describe(exc)}")
            return []
        return [m for m in messages if isinstance(m, dict)][:-1]

    def _ensure_session(self) -> Any:
        with self._lock:
            if self._session is not None:
                return self._session
        try:
            factory = self._session_factory or (
                lambda: Session(self._state, self._memory, added_by=self._config.added_by)
            )
            session = factory()
        except Exception as exc:  # noqa: BLE001  # a turn happens with or without a session
            self._record(APP_TURN_FAILED, f"session: {_describe(exc)}")
            return None
        with self._lock:
            self._session = session
        return session

    def _fold_voice(self, voice: Any) -> None:
        """Record every voice degradation this app has not already recorded."""
        records = list(getattr(voice, "degradations", ()) or ())
        with self._lock:
            start, self._voice_folded = self._voice_folded, len(records)
        for degradation in records[start:]:
            self._fold("voice", degradation)

    def _fold_session(self, session: Any) -> None:
        try:
            records = list(session.degradations)
        except Exception as exc:  # noqa: BLE001  # the session is a seam
            self._record(APP_TURN_FAILED, f"session degradations: {_describe(exc)}")
            return
        with self._lock:
            start, self._session_folded = self._session_folded, len(records)
        for degradation in records[start:]:
            self._fold("session", degradation)
