"""Spoken stream and spoken thinking: two switches for how fast Gwen starts to speak.

Both are off unless set (the owner's rule: an upgrade never changes how Gwen behaves; every
new lane is off until the operator turns it on). Unset, every request body and every spoken
sentence is what it was; only their two status entries are new.

``EMBODIMENT_SPOKEN_STREAM=on``
    A spoken turn's first completion streams (``"stream": true``), and Gwen speaks each
    sentence as soon as it is complete, while the rest is still being written (the owner,
    2026-12-21, three times: speech must stream). Each sentence is cleaned first (secrets and
    forged ``[done: ...]`` lines out; a sentence still holding the record mark is never
    spoken). The first sentence is cut at its first semicolon or colon so the first synthesis
    call is short; the first two go alone; from the third on, sentences already waiting go
    as ONE synthesis request (:class:`StreamedSpeech`, sized with the library read-aloud's
    chunker so its audio is back before the queued audio runs out); a breath separates
    calls (:data:`embodiment.voice.prefetch.STREAM_BREATH_S`).

    **What moved from before speech to after it.** The whole-reply checks (the scrub of the
    whole text, the forged-line strip of the whole text, the unbacked-claim correction, the
    tool step's fixed answer, the truncation) still run when the completion ends, on the full
    text, and the transcript row records that checked text. A sentence was already spoken by
    then. What the checked reply has that was not said (a correction) is said after, by the
    turn's own sentence loop, exactly where the non-streamed reply would have said it; what
    was said that the checked reply lacks (a preamble before a tool round) is run through the
    claim check, whose correction is said too. The turn records ``spoken_differs`` and the
    status counts ``differed``. A sentence's own secret scrub and forged-line strip still run
    BEFORE it is spoken. Text a step writes before a tool call is spoken (accepted by the
    owner); tool-call arguments and tool results never reach the sink. A translated turn does
    not stream.

    Bound: a streamed completion's deadline bounds the SILENCE between chunks (lesson 1, as
    for typed turns), not the whole completion; the value is the one the turn already had,
    and ``max_tokens`` bounds the length.

``EMBODIMENT_SPOKEN_THINKING=off``
    Spoken-turn completions (and a spoken turn's translator call) carry
    ``"chat_template_kwargs": {"enable_thinking": false}``: the model answers without its
    reasoning step. Typed turns, summaries and judges are untouched. Faster first words, at
    a possible cost in answer quality: the owner's trade to make.
"""

from __future__ import annotations

import threading
from collections import deque
from typing import Any, Callable, Optional

from embodiment import safe_reason
from embodiment.daemon.app.http import STREAM_END, STREAM_STEP  # noqa: F401
from embodiment.daemon.app.roles import APP_SPOKEN_THINKING_REFUSED  # noqa: F401  # re-exported
from embodiment.daemon.reading.types import MAX_PART_CHARS, split_parts
from embodiment.daemon.spoken_sink import (  # noqa: F401  # re-exported: the public names
    APP_SPOKEN_STREAM_FAILED,
    GROUP_FROM,
    RECORD_MARK,
    SpokenStreamSink,
)
from embodiment.voice import MAX_SENTENCE_CHARS, VoiceConfig

ENV_SPOKEN_STREAM = "EMBODIMENT_SPOKEN_STREAM"
ENV_SPOKEN_THINKING = "EMBODIMENT_SPOKEN_THINKING"
ON_WORDS = frozenset({"1", "true", "yes", "on"})
OFF_WORDS = frozenset({"0", "off", "false", "no"})
STREAM_TURN_ON_WITH = f"{ENV_SPOKEN_STREAM}=on"
THINKING_TURN_ON_WITH = f"{ENV_SPOKEN_THINKING}=off"
#: What a spoken completion's body carries with the thinking switch set to off.
NO_THINKING = {"enable_thinking": False}


def stream_switch(value: Optional[str]) -> bool:
    """:data:`ENV_SPOKEN_STREAM` read as the switch: off unless it says on. Unknown is off."""
    return str(value or "").strip().lower() in ON_WORDS


def thinking_off(value: Optional[str]) -> bool:
    """:data:`ENV_SPOKEN_THINKING` read: True (send ``enable_thinking: false``) only when it
    says off. Unset, on, or unknown sends nothing new."""
    return str(value or "").strip().lower() in OFF_WORDS


def switch_valid(value: Optional[str]) -> bool:
    """Whether a setting is unset or a word it knows; an invalid one reads as unset."""
    word = str(value or "").strip().lower()
    return not word or word in ON_WORDS or word in OFF_WORDS


def stream_status(enabled: bool, valid: bool, prefetch: Optional[dict[str, int]]) -> dict[str, Any]:
    """``status()["spoken_stream"]``, shaped like ``status()["device_voice"]``."""
    return {
        "enabled": enabled,
        "switch": ENV_SPOKEN_STREAM,
        "switch_valid": valid,
        "default": "off",
        "turn_on_with": STREAM_TURN_ON_WITH,
        "prefetch": prefetch,
    }


def thinking_status(enabled: bool, valid: bool) -> dict[str, Any]:
    """``status()["spoken_thinking"]``: *enabled* means spoken turns go without thinking."""
    return {
        "enabled": enabled,
        "switch": ENV_SPOKEN_THINKING,
        "switch_valid": valid,
        "default": "off",
        "turn_on_with": THINKING_TURN_ON_WITH,
        "sends": {"chat_template_kwargs": dict(NO_THINKING)} if enabled else None,
    }


#: The synthesis cost line used to size a group, through the SLOWEST points measured on the
#: gateway on 2026-12-21 after its thread change (29 characters in 0.38 to 0.45 s, 108 in 1.16
#: to 1.40 s; before it, 0.9 s and 2.2 to 2.6 s): 0.10 s plus 0.012 s a character gives 0.45 s
#: and 1.40 s. A group is sent only when this says its audio is back before the audio queued
#: ahead of it runs out, so grouping never adds a gap.
SYNTH_OVERHEAD_S = 0.10
SYNTH_S_PER_CHAR = 0.012
#: The most characters one group may carry (review of PR 142, S1): its synthesis must end well
#: inside one request's deadline (``VoiceConfig.speech_deadline``, 10 s; the gateway answers
#: only when synthesis is complete), so the cost line is held to HALF of it: 408 characters,
#: and never more than one sentence could carry before groups (``MAX_SENTENCE_CHARS``, 500).
GROUP_MAX_CHARS = min(
    MAX_SENTENCE_CHARS,
    MAX_PART_CHARS,
    int((VoiceConfig().speech_deadline / 2 - SYNTH_OVERHEAD_S) / SYNTH_S_PER_CHAR),
)


def group_chars(queued_s: float) -> int:
    """The most characters one synthesis request may carry while *queued_s* of audio plays."""
    fits = int((queued_s - SYNTH_OVERHEAD_S) / SYNTH_S_PER_CHAR)
    return min(GROUP_MAX_CHARS, max(0, fits))


def group_size(sentences: list[str], limit: int) -> int:
    """How many leading *sentences* go in one request of at most *limit* characters (at least
    one). The cut is the library read-aloud's own chunker (:func:`split_parts`): whole
    sentences up to the limit; a first part that is not whole sentences sends one alone."""
    if limit <= 0 or len(sentences) < 2:
        return 1
    first = split_parts(" ".join(sentences), limit)[0].strip()
    for count in range(len(sentences), 1, -1):
        if " ".join(sentences[:count]) == first:
            return count
    return 1


class StreamedSpeech:
    """Speaks a turn's streamed sentences in order on one thread, while the model writes.

    *say* speaks one sentence (the daemon's voice path, timed and barge-in checked); *stopped*
    is the barge-in: once it reads true, nothing queued is said. From the third sentence on,
    sentences already waiting are sent as one request through *say_whole* when *queued_s* (the
    audio still queued) says it is back in time (:func:`group_chars`). :meth:`finish` waits
    until everything offered was said or dropped and returns what was said. Never raises.
    """

    def __init__(
        self,
        say: Callable[[str], Any],
        stopped: Callable[[], bool],
        *,
        say_whole: Optional[Callable[[str], Any]] = None,
        queued_s: Optional[Callable[[], float]] = None,
        spawn: Optional[Callable[[Callable[[], None]], Any]] = None,
        failed: Optional[Callable[[str], Any]] = None,
    ) -> None:
        self._say = say
        self._failed = failed
        self._say_whole = say_whole
        self._queued_s = queued_s
        self._stopped = stopped
        self._spawn = spawn or _start_thread
        self._lock = threading.Lock()
        self._queue: deque[str] = deque()
        self._idle = threading.Event()
        self._idle.set()
        self.said: list[str] = []
        self.dropped = 0
        self.groups = 0
        #: Set when the speaker could not start or stalled: nothing more is said by it, and
        #: what it did not say is said by the turn's own loop (the non-streamed path).
        self.failed = False
        self._attempts = 0

    def offer(self, sentence: str) -> None:
        with self._lock:
            if self.failed:
                return
            self._queue.append(sentence)
            start = self._idle.is_set()
            self._idle.clear()
        if start:
            try:
                self._spawn(self._drain)
            except Exception as exc:  # noqa: BLE001  # no thread: the turn's loop speaks
                self._give_up(f"the speaker did not start: {safe_reason.describe_exception(exc)}")

    def wait_idle(self, timeout: float) -> bool:
        """Wait up to *timeout* for everything offered so far to be said or dropped."""
        return self._idle.wait(max(0.0, float(timeout)))

    def finish(self, stall_s: Optional[float] = None) -> list[str]:
        """Wait for the queue to empty; what was said, in order. With *stall_s*, give up when
        no sentence was attempted for that long (a stalled voice): nothing more is said by
        this speaker, and the turn's loop says the rest."""
        if stall_s is None:
            self._idle.wait()
            return list(self.said)
        seen = -1
        while not self._idle.wait(max(0.0, float(stall_s))):
            with self._lock:
                attempts = self._attempts
            if attempts == seen:
                self._give_up(f"the speaker made no progress for {stall_s:.1f} s")
                break
            seen = attempts
        with self._lock:
            return list(self.said)

    def _give_up(self, reason: str) -> None:
        with self._lock:
            self.failed = True
            self._queue.clear()
            self._idle.set()
        if self._failed is not None:
            self._failed(reason)

    def _drain(self) -> None:
        while True:
            with self._lock:
                if not self._queue or self.failed:
                    self._idle.set()
                    return
                if self._stopped():
                    self.dropped += len(self._queue)
                    self._queue.clear()
                    continue
                group = self._next_group()
            spoken = self._speak(group)
            with self._lock:
                self._attempts += 1
                if spoken:
                    self.said.extend(group)

    def _next_group(self) -> list[str]:
        """The next request's sentences (the lock is held)."""
        waiting = list(self._queue)
        count = 1
        if self._say_whole is not None and self._queued_s is not None:
            if len(self.said) >= GROUP_FROM and len(waiting) > 1:
                count = group_size(waiting, group_chars(self._queued_s()))
        return [self._queue.popleft() for _ in range(count)]

    def _speak(self, group: list[str]) -> bool:
        """Hand *group* to the voice; False when it was not said (a fault, or *say* answered
        False: superseded while the floor was held). A group whose say failed is dropped."""
        try:
            if len(group) == 1:
                done = self._say(group[0])
            else:
                self.groups += 1
                done = self._say_whole(" ".join(group))
        except Exception:  # noqa: BLE001  # the voice path records its own faults
            return False
        return done is not False


def _start_thread(job: Callable[[], None]) -> None:
    threading.Thread(target=job, name="spoken-stream", daemon=True).start()
