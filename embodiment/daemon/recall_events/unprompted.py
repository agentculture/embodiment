"""embodiment.daemon.recall_events.unprompted — the unprompted-speech seam.

Moved out of ``embodiment.daemon.recall_events`` unchanged; ``recall_events`` re-exports every name.

The unprompted-speech seam
--------------------------
The follow-up is not a recall special case. :class:`Unprompted` is the one
entry point for *Gwen speaks without being spoken to* (``c63``), which #89
(job results) and #90 (chosen silence) also need: an :class:`UnpromptedEvent`
names its source, a dedup key (at most one utterance per key), an optional
window, an optional staleness check, and either ready text or a ``compose``
callable. It applies the floor, busy and window gates, composes, re-checks the
floor, and speaks sentence by sentence, stopping if the floor is taken.

**The never-silent rule (``turn.py``, b4) does not apply here.** A reply to a
person must never be silence, so :mod:`embodiment.turn` substitutes a fallback
for an unspeakable completion. A follow-up nobody asked for is the opposite
case: an unusable one is *dropped* (:data:`DROP_UNSPEAKABLE`) and nothing is
spoken — no fallback text, no audio. The reply this module drives still keeps
the rule: an unusable *first* completion speaks
:data:`~embodiment.turn.FALLBACK_TEXT`.
"""

from __future__ import annotations

import threading
from collections import deque
from typing import Any, Callable, Optional

from embodiment import safe_reason
from embodiment.daemon.recall_events.types import (
    _MAX_KEYS,
    DROP_ALREADY_SPOKEN,
    DROP_BUSY,
    DROP_COMPOSE_FAILED,
    DROP_FLOOR_HELD,
    DROP_MALFORMED,
    DROP_OUTSIDE_WINDOW,
    DROP_SPEAK_FAILED,
    DROP_SUPERSEDED,
    DROP_UNSPEAKABLE,
    RECALL_EVENTS_COMPLETE_FAILED,
    RECALL_EVENTS_SEAM_FAILED,
    RECALL_EVENTS_SPEAK_FAILED,
    UnpromptedEvent,
    UnpromptedOutcome,
    _finite,
    _no_record,
)
from embodiment.turn import is_speakable
from embodiment.voice import split_sentences


class Unprompted:
    """The ONE entry point for speech nobody asked for. Never raises.

    *speak* takes one sentence. *floor_held* says whether someone holds the
    floor (a ``speech_started`` with no matching stop); *busy* whether Gwen is
    already speaking a reply. Utterances through one instance never overlap:
    a second offer while one is speaking is dropped as :data:`DROP_BUSY`.
    """

    def __init__(
        self,
        *,
        speak: Callable[[str], object],
        floor_held: Callable[[], bool],
        clock: Callable[[], float],
        busy: Optional[Callable[[], bool]] = None,
        record: Optional[Callable[[str, str], None]] = None,
        split: Callable[[str], list[str]] = split_sentences,
    ) -> None:
        self._speak = speak
        self._floor_held = floor_held
        self._clock = clock
        self._busy = busy
        self._record_sink = record or _no_record
        self._split = split
        self._lock = threading.Lock()
        self._speaking = threading.Lock()
        self._keys: deque[str] = deque(maxlen=_MAX_KEYS)
        self._offered = 0
        self._spoken = 0
        self._dropped: dict[str, int] = {}
        self._by_source: dict[str, int] = {}
        self._degradations: dict[str, int] = {}
        self._sink_failures = 0

    # status

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "offered": self._offered,
                "spoken": self._spoken,
                "dropped": dict(self._dropped),
                "by_source": dict(self._by_source),
                "degradations": dict(self._degradations),
                "record_sink_failures": self._sink_failures,
            }

    # the entry point

    def offer(self, event: object) -> UnpromptedOutcome:
        """Speak *event* if every gate allows it. Never raises."""
        try:
            return self._offer(event)
        except Exception as exc:  # noqa: BLE001  # last resort: the seam never raises
            self._record(RECALL_EVENTS_SEAM_FAILED, safe_reason.describe_exception(exc))
            return self._drop(DROP_MALFORMED)

    def _offer(self, event: object) -> UnpromptedOutcome:
        with self._lock:
            self._offered += 1
        if not isinstance(event, UnpromptedEvent) or not isinstance(event.key, str):
            return self._drop(DROP_MALFORMED)
        source = safe_reason.safe_label(event.source)
        with self._lock:
            if len(self._by_source) < 64 or source in self._by_source:
                self._by_source[source] = self._by_source.get(source, 0) + 1
            if event.key in self._keys:
                return self._drop_locked(DROP_ALREADY_SPOKEN)

        gate = self._gate(event)
        if gate:
            return self._drop(gate)
        text = self._compose(event)
        if text is None:
            return self._drop(DROP_COMPOSE_FAILED)
        if not is_speakable(text):
            # The never-silent rule does NOT apply: no fallback, no audio.
            return self._drop(DROP_UNSPEAKABLE)
        if self.floor_held():
            return self._drop(DROP_FLOOR_HELD)

        if not self._speaking.acquire(blocking=False):
            return self._drop(DROP_BUSY)
        try:
            with self._lock:
                if event.key in self._keys:
                    return self._drop_locked(DROP_ALREADY_SPOKEN)
                self._keys.append(event.key)
            return self._say(text)
        finally:
            self._speaking.release()

    def _gate(self, event: UnpromptedEvent) -> str:
        if event.not_after is not None:
            now = self._now()
            limit = _finite(event.not_after)
            if now is None or limit is None or now > limit:
                return DROP_OUTSIDE_WINDOW
        if event.still_relevant is not None:
            try:
                relevant = bool(event.still_relevant())
            except Exception as exc:  # noqa: BLE001  # a broken check means stale
                self._record(RECALL_EVENTS_SEAM_FAILED, safe_reason.describe_exception(exc))
                relevant = False
            if not relevant:
                return DROP_SUPERSEDED
        if self.floor_held():
            return DROP_FLOOR_HELD
        if self._is_busy():
            return DROP_BUSY
        return ""

    def _compose(self, event: UnpromptedEvent) -> Optional[str]:
        if event.compose is None:
            return event.text if isinstance(event.text, str) else ""
        try:
            text = event.compose()
        except Exception as exc:  # noqa: BLE001  # a composer fault is a dropped utterance
            self._record(RECALL_EVENTS_COMPLETE_FAILED, safe_reason.describe_exception(exc))
            return None
        return text if isinstance(text, str) else ""

    def _say(self, text: str) -> UnpromptedOutcome:
        sentences = self._split(text)
        spoken = 0
        for sentence in sentences:
            if self.floor_held():
                break
            try:
                self._speak(sentence)
            except Exception as exc:  # noqa: BLE001  # a broken voice ends the utterance
                self._record(RECALL_EVENTS_SPEAK_FAILED, safe_reason.describe_exception(exc))
                break
            spoken += 1
        if spoken == 0:
            return self._drop(DROP_SPEAK_FAILED if sentences else DROP_UNSPEAKABLE)
        with self._lock:
            self._spoken += 1
        reason = "" if spoken == len(sentences) else DROP_FLOOR_HELD
        return UnpromptedOutcome(spoken=True, reason=reason, sentences_spoken=spoken)

    # gates shared with the reply loop

    def floor_held(self) -> bool:
        """Whether someone holds the floor. A broken seam counts as HELD."""
        try:
            return bool(self._floor_held())
        except Exception as exc:  # noqa: BLE001  # never talk over someone on a broken seam
            self._record(RECALL_EVENTS_SEAM_FAILED, safe_reason.describe_exception(exc))
            return True

    def _is_busy(self) -> bool:
        if self._busy is None:
            return False
        try:
            return bool(self._busy())
        except Exception as exc:  # noqa: BLE001  # unknown means busy
            self._record(RECALL_EVENTS_SEAM_FAILED, safe_reason.describe_exception(exc))
            return True

    def _now(self) -> Optional[float]:
        try:
            return _finite(self._clock())
        except Exception as exc:  # noqa: BLE001  # no clock, no window
            self._record(RECALL_EVENTS_SEAM_FAILED, safe_reason.describe_exception(exc))
            return None

    # counting

    def _drop(self, reason: str) -> UnpromptedOutcome:
        with self._lock:
            return self._drop_locked(reason)

    def _drop_locked(self, reason: str) -> UnpromptedOutcome:
        self._dropped[reason] = self._dropped.get(reason, 0) + 1
        return UnpromptedOutcome(spoken=False, reason=reason)

    def _record(self, code: str, reason: str) -> None:
        with self._lock:
            self._degradations[code] = self._degradations.get(code, 0) + 1
        try:
            self._record_sink(code, reason)
        except Exception:  # noqa: BLE001  # the sink must not break a turn; it is counted
            with self._lock:
                self._sink_failures += 1
