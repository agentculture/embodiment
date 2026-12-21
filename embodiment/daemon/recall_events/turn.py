"""embodiment.daemon.recall_events.turn — the reply path of ``BackgroundRecall``.

Moved out of ``embodiment.daemon.recall_events`` unchanged; ``recall_events`` re-exports every name.

The head start, and why its default is the old recall deadline
---------------------------------------------------------------
Keyword recall lands in milliseconds and a completion takes 0.25–2.35 s
(measured, n=3), so a turn that asked for its first completion the instant it
spawned the recall threw that completion away on every memory hit and waited
for a second one: first audio behind two completions back to back. The old
synchronous path cost at most one bounded recall plus one completion.

So :meth:`BackgroundRecall.run_turn` waits up to
:attr:`RecallEventsConfig.head_start_s` for the recall to land **before** it
asks for the first completion. The wait is a :class:`threading.Event` the
recall job sets — it returns the moment the recall lands (or fails), never
polls, and never sleeps past its bound. A memory that lands in time goes into
the first and only ``reply`` completion and counts as
:data:`LANDED_BEFORE_FIRST_SENTENCE` (and as a ``head_start_hits``); an empty
or failed recall ends the wait and is dropped as before; one that misses the
head start takes exactly t13's remainder / follow-up / dropped paths. If the
floor is taken while the turn waits, a memory that landed is **not** taken up
front: the turn proceeds as t13's floor-held reply (nothing spoken over the
operator) and the memory goes the late path.

The default is :data:`DEFAULT_HEAD_START_S`, mirrored from
:data:`embodiment.memory.DEFAULT_DEADLINE` (a test pins the equality) — lesson
1 of ``CLAUDE.md``: the head start bounds *how long a spoken turn may wait for
memory*, which is precisely the quantity that deadline bounded on the old
synchronous path, so it is derived from it rather than guessed. ``0`` or
``None`` turns it off and restores t13's behaviour exactly.

Stop-and-restart
----------------
Reserved for a memory the already-spoken text is inconsistent with (``c61``).
Deciding *inconsistent* is a judgement this module does not make: it asks the
injected ``contradicts(memory, spoken)`` predicate, and with none injected
there is never a restart. When it fires — never before anything was spoken,
and never while the floor is held (re-checked after the judgement) — it calls
the same ``stop_playback`` path barge-in uses, records
:data:`RECALL_EVENTS_RESTARTED` with a reason that carries only counts, and
speaks a ``restart`` completion. A failed restart completion is recorded and
says nothing more: the reply was already voiced in part, and the remainder it
would fall back to is the text the memory contradicted.
"""

from __future__ import annotations

from typing import Optional

from embodiment import safe_reason
from embodiment.daemon.recall_events.types import (
    LANDED_DURING_REPLY,
    PURPOSE_REMAINDER,
    PURPOSE_REPLY,
    PURPOSE_RESTART,
    RECALL_EVENTS_CLOSED,
    RECALL_EVENTS_COMPLETE_FAILED,
    RECALL_EVENTS_RESTARTED,
    RECALL_EVENTS_SEAM_FAILED,
    RECALL_EVENTS_SPEAK_FAILED,
    CompletionRequest,
    ReplyOutcome,
    _Arrival,
    _Turn,
)
from embodiment.silence import SilentReply
from embodiment.turn import FALLBACK_TEXT, is_speakable


class _RecallTurn:
    """Methods of ``BackgroundRecall``, moved here unchanged."""

    def run_turn(self, query: object) -> ReplyOutcome:
        """Recall in the background, reply now, use the memory when it lands."""
        try:
            return self._run_turn(query)
        except Exception as exc:  # noqa: BLE001  # last resort: the daemon survives a turn
            self._record(RECALL_EVENTS_SEAM_FAILED, safe_reason.describe_exception(exc))
            return ReplyOutcome(turn_id=0)

    def _run_turn(self, query: object) -> ReplyOutcome:
        with self._lock:
            closed = self._closed
            if not closed:
                self._turn_serial += 1
                self._latest_turn = self._turn_serial
                self._replying += 1
            turn_id = self._turn_serial
        if closed:
            self._record(RECALL_EVENTS_CLOSED, "run_turn after close")
            return ReplyOutcome(turn_id=0)

        text = query if isinstance(query, str) else ""
        turn = _Turn(turn_id=turn_id, query=text, started_at=self._now())
        try:
            head = None
            if text.strip():
                self._start_recall(turn)
                head = self._wait_head_start(turn)
            return self._reply(turn, head)
        finally:
            late = self._finish(turn)
            if late is not None:
                self._late(turn, late)

    def _wait_head_start(self, turn: _Turn) -> Optional[_Arrival]:
        """Wait up to the head start for the recall; claim it if usable. ``None`` otherwise.

        Skipped entirely when the head start is off (t13 exactly) or the recall
        was already classified (a raising spawn). A failed or empty recall sets
        the event too, so it ends the wait; :meth:`_take` then drops it. A floor
        held after the wait leaves the arrival pending: the reply below sees
        the floor and stops before speaking, and :meth:`_finish` hands the
        arrival to the late path, as t13 does for a floor-held reply.
        """
        if self._head_start <= 0:
            return None
        with self._lock:
            if turn.classified:
                return None
            self._head_start_waits += 1
        turn.landed.wait(self._head_start)
        if self._unprompted.floor_held():
            return None
        arrival, _landed = self._take(turn)
        if arrival is not None:
            with self._lock:
                self._head_start_hits += 1
        return arrival

    def _first(self, turn: _Turn, head: Optional[_Arrival]) -> Optional[str]:
        """The reply's first completion: with the head-start memory when it landed."""
        first = None
        if head is not None:
            first = self._complete_text(
                CompletionRequest(PURPOSE_REPLY, turn.query, head.recalled.rendered)
            )
        if first is None:  # no head-start memory, or its completion failed: plain reply
            first = self._complete_text(CompletionRequest(PURPOSE_REPLY, turn.query))
        return first

    def _reply(self, turn: _Turn, head: Optional[_Arrival] = None) -> ReplyOutcome:
        first = self._first(turn, head)
        if isinstance(first, SilentReply):  # chosen, not failed: no fallback is spoken
            turn.silent = True
            return ReplyOutcome(turn_id=turn.turn_id, silent=True)
        if first is None:
            first = FALLBACK_TEXT  # the reply keeps the never-silent rule
        remaining = self._split(first) or [FALLBACK_TEXT]
        while remaining and self.already_said(remaining[0]):
            turn.spoken.append(remaining.pop(0))  # voiced by the stream: speech has begun
        regenerated = restarted = interrupted = False
        dropped = 0
        while remaining:
            if self._unprompted.floor_held():
                interrupted = True
                break
            arrival, landed = self._take(turn)
            if arrival is not None:
                remaining, used, restart, cut = self._use(turn, arrival, landed, remaining)
                regenerated, restarted = regenerated or used, restarted or restart
                dropped += cut
                continue
            sentence = remaining.pop(0)
            if not self._say(sentence):
                break
            turn.spoken.append(sentence)
        return ReplyOutcome(
            turn_id=turn.turn_id,
            spoken=tuple(turn.spoken),
            regenerated=regenerated,
            restarted=restarted,
            interrupted=interrupted,
            sentences_dropped=dropped,
        )

    def _use(
        self, turn: _Turn, arrival: _Arrival, landed: str, remaining: list[str]
    ) -> tuple[list[str], bool, bool, int]:
        """Apply an arrival at a sentence boundary: (remaining, regenerated, restarted, cut)."""
        memory = arrival.recalled.rendered
        spoken = tuple(turn.spoken)
        if landed == LANDED_DURING_REPLY and self._judges_inconsistent(memory, spoken):
            if not self._unprompted.floor_held():
                return self._restart(turn, memory, spoken, remaining)
            return [], False, False, 0  # the floor is held: barge-in, not restart

        purpose = PURPOSE_REPLY if not spoken else PURPOSE_REMAINDER
        text = self._complete_text(CompletionRequest(purpose, turn.query, memory, spoken))
        if text is None:
            return remaining, False, False, 0  # degrade to the first completion
        cut = len(remaining)
        with self._lock:
            self._regenerations += 1
            self._sentences_dropped += cut
        return self._split(text), True, False, cut

    def _restart(
        self, turn: _Turn, memory: str, spoken: tuple[str, ...], remaining: list[str]
    ) -> tuple[list[str], bool, bool, int]:
        try:
            self._stop_playback()
        except Exception as exc:  # noqa: BLE001  # a broken stop still restarts the words
            self._record(RECALL_EVENTS_SEAM_FAILED, safe_reason.describe_exception(exc))
        cut = len(remaining)
        with self._lock:
            self._restarts += 1
            self._sentences_dropped += cut
        self._record(
            RECALL_EVENTS_RESTARTED,
            f"memory inconsistent with {len(spoken)} spoken sentence(s); playback stopped, "
            f"{cut} unspoken sentence(s) dropped, reply regenerated",
        )
        text = self._complete_text(CompletionRequest(PURPOSE_RESTART, turn.query, memory, spoken))
        if text is None:
            return [], False, True, cut
        return self._split(text), False, True, cut

    def _judges_inconsistent(self, memory: str, spoken: tuple[str, ...]) -> bool:
        if self._contradicts is None or not spoken:
            return False
        try:
            return bool(self._contradicts(memory, spoken))
        except Exception as exc:  # noqa: BLE001  # an unsure judge never stops Gwen
            self._record(RECALL_EVENTS_SEAM_FAILED, safe_reason.describe_exception(exc))
            return False

    def _complete_text(self, request: CompletionRequest) -> Optional[str]:
        """One completion, or ``None`` (recorded) when it raised or is unspeakable."""
        try:
            text = self._complete(request)
        except Exception as exc:  # noqa: BLE001  # the model is a seam
            self._record(RECALL_EVENTS_COMPLETE_FAILED, safe_reason.describe_exception(exc))
            return None
        if isinstance(text, SilentReply):
            return text  # a chosen silence is not a failed completion
        if not isinstance(text, str) or not is_speakable(text):
            self._record(
                RECALL_EVENTS_COMPLETE_FAILED,
                f"{request.purpose} completion carried no letter or number",
            )
            return None
        return text

    def _say(self, sentence: str) -> bool:
        try:
            self._speak(sentence)
        except Exception as exc:  # noqa: BLE001  # a broken voice ends this reply
            self._record(RECALL_EVENTS_SPEAK_FAILED, safe_reason.describe_exception(exc))
            return False
        return True
