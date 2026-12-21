"""embodiment.daemon.app.dx.drain — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The drain worker and the memory lanes' own degradations. Split out of
:mod:`embodiment.daemon.app` to keep each file under 400 lines: the methods moved here
unchanged and reach the rest of the app through ``self``.
"""

from __future__ import annotations

import threading

from embodiment import memory as memory_module
from embodiment import silence as silence_module
from embodiment import vectors
from embodiment.daemon import drain as drain_module
from embodiment.daemon.app.codes import (
    APP_BOOTSTRAP_DEGRADED,
    APP_DRAIN_FAILED,
    APP_RECALL_FAILED,
    APP_SHUTDOWN_INCOMPLETE,
    APP_TOOL_REPLY_UNSPOKEN,
    APP_VECTOR_CACHE_DEGRADED,
    _describe,
)
from embodiment.daemon.app.config import TurnTiming
from embodiment.daemon.app.prompts import (
    FALLBACK_TEXT_EN,
    FORGET_TOOL_NAME,
    REMEMBER_TOOL_NAME,
    RUN_SENT_CONFIRMATION,
    TOOL_CONFIRMATION,
    TOOL_CONFIRMATION_EN,
    _says_something,
)
from embodiment.daemon.app.status import drain_budget_for
from embodiment.runs import replies as runs_replies
from embodiment.runs import tool as runs_tool_module
from embodiment.turn import FALLBACK_TEXT, TurnResult


class _DrainMixin:
    """DaemonApp: the drain worker and the memory lanes' own degradations."""

    # ── the drain worker and the memory lanes' own degradations ──────────

    def _start_drain_worker(self) -> None:
        """One worker thread: the inbox drain and the lanes' degradation forwarding."""
        lanes = self._lanes
        if self._drain is None and lanes.embedder is None and lanes.vector_cache is None:
            if not callable(getattr(self._memory, "drain_abandoned", None)):
                return
        thread = threading.Thread(target=self._drain_worker, name="embodiment-drain", daemon=True)
        try:
            thread.start()
        except Exception as exc:  # noqa: BLE001  # no worker: nothing drains, said aloud
            self._record(APP_DRAIN_FAILED, f"worker: {_describe(exc)}")
            return
        self._drain_thread = thread

    def _kick_drain(self) -> None:
        if self._drain_thread is None:
            return
        with self._lock:
            self._drain_kicks += 1
        self._drain_kick.set()

    def _drain_worker(self) -> None:
        """Wake on each heartbeat's kick, run ONE bounded pass, forward degradations."""
        while not self._drain_stop.is_set():
            self._drain_kick.wait()
            self._drain_kick.clear()
            if self._drain_stop.is_set():
                break
            self._drain_pass(drain_budget_for(self._config.poll_interval_s))

    def _drain_pass(self, budget: float) -> None:
        """One drain pass plus the forwarding. Never raises."""
        drain = self._drain
        if drain is not None:
            try:
                report = drain.drain_once(budget)
            except Exception as exc:  # noqa: BLE001  # the drain promises not to; count anyway
                with self._lock:
                    self._drain_failures += 1
                self._record(APP_DRAIN_FAILED, _describe(exc), source="ingest")
            else:
                to_dict = getattr(report, "to_dict", None)
                with self._lock:
                    self._drain_passes += 1
                    self._drain_last_report = to_dict() if callable(to_dict) else None
        self._forward_lane_degradations()

    def _forward_lane_degradations(self) -> None:
        """t4/t12 keep their degradations as lists; this is where they reach the ledger.

        The embedder's TRANSITIONS (online → offline), the vector cache's own
        faults, and memory's abandoned-worker ledger (which is where the
        backfill records an offline embedder). Each list is read from where
        the last pass stopped, so each fact is recorded once.
        """
        transitions = list(getattr(self._lanes.embedder, "transitions", ()) or ())
        with self._lock:
            start, self._embedder_seen = self._embedder_seen, len(transitions)
        for entry in transitions[start:]:
            state, reason = (tuple(entry) + ("", ""))[:2]
            if state == "offline":
                self._record(
                    memory_module.CODE_EMBEDDER_OFFLINE,
                    f"the embedder ({vectors.EMBED_ROLE}) went offline: {reason}",
                    source="embedder",
                )
            else:
                self._publish("state", {"component": "embedder", "status": "online"})
        problems = list(getattr(self._lanes.vector_cache, "degradations", ()) or ())
        with self._lock:
            start, self._cache_seen = self._cache_seen, len(problems)
        for problem in problems[start:]:
            self._record(APP_VECTOR_CACHE_DEGRADED, problem, source="memory")
        drain_abandoned = getattr(self._memory, "drain_abandoned", None)
        if not callable(drain_abandoned):
            return
        try:
            drained = drain_abandoned()
        except Exception as exc:  # noqa: BLE001  # memory is a seam
            self._record(APP_RECALL_FAILED, f"abandoned: {_describe(exc)}")
            return
        for degradation in getattr(drained, "records", ()) or ():
            self._fold("memory", degradation)
        dropped = getattr(drained, "dropped", 0)
        if isinstance(dropped, int) and dropped > 0:
            self._record("memory-abandoned-dropped", f"{dropped} abandoned record(s) evicted")

    def _stop_drain(self, deadline: float) -> bool:
        """Stop the worker, then ONE last bounded pass while memory still writes."""
        started = self._clock()
        budget = max(0.05, float(deadline))
        self._drain_stop.set()
        self._drain_kick.set()
        thread = self._drain_thread
        if thread is not None:
            thread.join(timeout=budget / 2)
            if thread.is_alive():
                return False
        remaining = budget - (self._clock() - started)
        if self._drain is not None and remaining > 0:
            self._drain_pass(remaining * drain_module.HEARTBEAT_SHARE)
        else:
            self._forward_lane_degradations()
        return True

    def _start_backfill(self) -> None:
        """t12's bounded background backfill: uncached records gain vectors, off the turn."""
        start = getattr(self._memory, "start_backfill", None)
        if not callable(start):
            return
        try:
            start()
        except Exception as exc:  # noqa: BLE001  # memory is a seam
            self._record(APP_BOOTSTRAP_DEGRADED, f"backfill: {_describe(exc)}")

    def _stop_backfill(self, deadline: float) -> bool:
        stop = getattr(self._memory, "stop_backfill", None)
        if not callable(stop):
            return True
        try:
            return bool(stop(max(0.05, deadline)))
        except Exception as exc:  # noqa: BLE001  # memory is a seam
            self._record(APP_SHUTDOWN_INCOMPLETE, f"backfill: {_describe(exc)}")
            return False

    def _tool_counts(self) -> tuple[int, int, int, int, int, int, int, int]:
        """The tool counters, as one snapshot to difference against.

        ``[0]`` is every tool call, the library's included: a completion where only
        ``search_library``/``read_passage`` ran is a tool round too (review of PR
        #98, 2026-10-24: counting memory tools only let a late recall re-run a
        searched turn and left a bare "ok" after a search unanswered). ``[4]`` is
        the library's share, so the answer can name the tool that ran. The run tools'
        calls are in ``[0]`` too, and ``[6]`` and ``[7]`` count the runs they started and
        the stops, steers and answers they sent (``[5]`` is all their calls).
        """
        runs = self._runs.tool_counts() if self._runs is not None else (0, 0, 0)
        with self._lock:
            library = sum(self._library_tool_calls.values())
            return (
                self._remember_tool_calls + self._forget_tool_calls + library + runs[0],
                self._remember_tool_written,
                self._forget_tool_written,
                self._remember_tool_refused + self._forget_tool_refused,
                library,
                *runs,
            )

    def _answer_tool_step(
        self, spoken: str, before: tuple[int, ...], *, language: str = "he", silent: bool = False
    ) -> str:
        """Keep d7's promise that a tool round is never silent.

        The turn just called a tool. If the model's answer to the tool result
        holds nothing this voice can say — no Hebrew at all, which is what an
        "ok" is — the room hears nothing and no counter moves, which is
        exactly the failure mode ``C3`` names: attentive-looking and not
        there. So the daemon says it itself.

        What it says is bounded by what actually happened, because a
        confirmation is a claim: the fixed sentence for the tool that
        **wrote**, and otherwise the generic apology. A refused store must
        never be answered with "I saved it".

        A *silent* turn (the model called ``stay_silent``, issue 90) chose to say
        nothing: a confirmation spoken after it would defeat the choice, so none is.
        """
        after = self._tool_counts()
        honest = None if silent else runs_replies.honest_after(self._runs, before, after, language)
        if honest is not None:  # a refused run tool: never the model's own claim (D5 live test)
            return honest
        if silent or after[0] == before[0] or _says_something(spoken, language):
            return spoken
        confirmations = TOOL_CONFIRMATION_EN if language == "en" else TOOL_CONFIRMATION
        apology = FALLBACK_TEXT_EN if language == "en" else FALLBACK_TEXT
        if after[1] > before[1]:
            tool, replacement = REMEMBER_TOOL_NAME, confirmations[REMEMBER_TOOL_NAME]
        elif after[2] > before[2]:
            tool, replacement = FORGET_TOOL_NAME, confirmations[FORGET_TOOL_NAME]
        elif after[6] > before[6]:
            tool = runs_tool_module.START_RUN_TOOL_NAME
            replacement = confirmations[tool]
        elif after[7] > before[7]:
            tool, replacement = RUN_SENT_CONFIRMATION, confirmations[RUN_SENT_CONFIRMATION]
        elif after[0] - before[0] == after[4] - before[4]:
            tool, replacement = "library", apology  # only library tools ran
        else:
            tool, replacement = "none", apology
        with self._lock:
            self._tool_replies_answered += 1
            answered = self._tool_replies_answered
        # The reason carries the tool and a COUNT. The reply itself is speech
        # and never enters a record.
        self._record(
            APP_TOOL_REPLY_UNSPOKEN,
            f"{tool}: the reply after the tool round said nothing in {language} "
            f"({len(spoken)} chars); spoke the fixed confirmation (#{answered})",
        )
        self._publish(
            "state",
            {"component": "voice", "status": "confirmed", "reason": f"tool-reply-unspoken:{tool}"},
        )
        return replacement

    def _noted_silence(self, result: TurnResult, path: str) -> bool:
        """True when *result* chose silence (``stay_silent``, issue 90), which is then
        counted and published with its reason. Never a degradation: the model asked."""
        if result.silence is None:
            return False
        if self._arrival_turn_here() is None:  # a daemon-started turn's waits (N12)
            self._publish_silence(result.silence, path)
        return True

    def _publish_silence(self, reason: str, path: str) -> None:
        self._silences.note()
        event = silence_module.silence_event(self._scrub_reply(reason), path)
        self._publish(silence_module.SILENCE_EVENT_KIND, event)

    def _note_timing(self, timing: TurnTiming) -> None:
        """Keep one turn's measurement where a reader can find it. Never raises."""
        with self._lock:
            self._recent_turns.append(timing.to_dict())

    def _is_superseded(self, serial: int) -> bool:
        with self._lock:
            return self._superseded_serial == serial

    def _publish_reply(self, text: str, *, superseded: bool) -> None:
        """The app's own reply publish, for replies the voice never sees.

        :class:`~embodiment.voice.Voice` publishes the reply it is about to
        speak; this is the other two cases — no voice at all, and a reply
        dropped because the room moved on — so a dashboard sees every reply
        either way, and can tell which kind it was.
        """
        self._publish("reply", {"text": text, "superseded": superseded})
