"""Spoken stream and spoken thinking: two switches for how fast Gwen starts to speak.

Both are off unless set (the owner's rule: an upgrade never changes how Gwen behaves; every
new lane is off until the operator turns it on). Unset, every request body and every spoken
sentence is what it was; only their two status entries are new.

``EMBODIMENT_SPOKEN_STREAM=on``
    A spoken turn's first completion streams (``"stream": true``), and Gwen speaks each
    sentence as soon as it is complete, while the rest is still being written (the owner,
    2026-12-21, three times: speech must stream). Each sentence is cleaned first (secrets and
    forged ``[done: ...]`` lines out; a sentence still holding the record mark is never
    spoken). The first sentence is cut at its first clause boundary so the first synthesis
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
from embodiment.daemon.app.http import STREAM_END, STREAM_STEP
from embodiment.daemon.reading.types import MAX_PART_CHARS, split_parts
from embodiment.voice import split_sentences

ENV_SPOKEN_STREAM = "EMBODIMENT_SPOKEN_STREAM"
ENV_SPOKEN_THINKING = "EMBODIMENT_SPOKEN_THINKING"
ON_WORDS = frozenset({"1", "true", "yes", "on"})
OFF_WORDS = frozenset({"0", "off", "false", "no"})
STREAM_TURN_ON_WITH = f"{ENV_SPOKEN_STREAM}=on"
THINKING_TURN_ON_WITH = f"{ENV_SPOKEN_THINKING}=off"
#: What a spoken completion's body carries with the thinking switch set to off.
NO_THINKING = {"enable_thinking": False}

#: The spoken stream's sink failed for one completion; the reply is spoken as before.
APP_SPOKEN_STREAM_FAILED = "app-spoken-stream-failed"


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


class SpokenStreamSink:
    """Takes a spoken completion's streamed pieces; hands each complete sentence on.

    Called on the turn's thread with ``(channel, piece)``. Only ``content`` is read
    (reasoning, tool-call arguments and tool results never reach it). A sentence is complete
    when text follows its terminator, or when its model step ends. Each is cleaned (*clean*:
    secrets and forged action lines out; a sentence still holding the daemon's record mark is
    never handed), prepared (*prepare*) and, with *speak* (the turn's first completion),
    spoken at once. Without *speak*, a step that ends with a tool call is a preamble and what
    it prepared is dropped; with it, a preamble is spoken (the owner's decision, 2026-12-21).
    *stopped* (a barge-in) ends the handing. Never raises into the completion: a fault is
    recorded once and the sink goes quiet.
    """

    def __init__(
        self,
        prepare: Callable[..., Any],
        *,
        clean: Callable[[str], str],
        clock: Callable[[], float],
        stopped: Callable[[], bool],
        discard: Callable[[], Any],
        record: Callable[[str, str], Any],
        head: bool = True,
        speak: Optional[Callable[[str], Any]] = None,
    ) -> None:
        self._prepare = prepare
        self._head = head
        self._speak = speak
        self._clean = clean
        self._clock = clock
        self._stopped = stopped
        self._discard = discard
        self._record = record
        self._broken = False
        self._quiet = False
        self._text: list[str] = []
        self._handed = 0
        self._handed_total = 0
        #: Sentences spoken in this completion's EARLIER steps (a preamble before a tool
        #: round), and in this one: an answer that repeats one does not say it twice.
        self._earlier: list[str] = []
        self._this_step: list[str] = []
        self._step_first_at: Optional[float] = None
        #: When the first complete sentence existed: of any step when sentences are spoken
        #: as they come, else of the step that ended without a tool call (the answer).
        self.first_sentence_at: Optional[float] = None

    def __call__(self, channel: str, piece: str) -> None:
        if self._broken:
            return
        try:
            self._take(channel, piece)
        except Exception as exc:  # noqa: BLE001  # the stream may fail; the turn may not
            self._broken = True
            self._record(APP_SPOKEN_STREAM_FAILED, safe_reason.describe_exception(exc))

    def _take(self, channel: str, piece: str) -> None:
        if channel == STREAM_STEP:
            self._text, self._handed, self._step_first_at = [], 0, None
            self._earlier, self._this_step = self._earlier + self._this_step, []
        elif channel == STREAM_END:
            self._end(tools=bool(piece))
        elif channel == "content" and piece:
            self._text.append(piece)
            self._hand(final=False)

    def _end(self, *, tools: bool) -> None:
        if tools and self._speak is None:
            self._discard()  # a preamble nobody will hear: nothing it prepared is wanted
            return
        self._hand(final=True)
        if self.first_sentence_at is None and not tools:
            self.first_sentence_at = self._step_first_at

    def _hand(self, *, final: bool) -> None:
        if self._quiet or self._stopped():
            if not self._quiet:
                self._quiet = True
                self._discard()
            return
        sentences = split_sentences("".join(self._text))
        ready = sentences if final else sentences[:-1]
        for index in range(self._handed, len(ready)):
            self._hand_one(ready[index])
        self._handed = max(self._handed, len(ready))

    def _hand_one(self, sentence: str) -> None:
        cleaned = self._clean(sentence)
        if RECORD_MARK in cleaned or not any(ch.isalnum() for ch in cleaned):
            return  # nothing to say, or a record line cut across sentences: never spoken
        if self._speak is not None and cleaned in self._earlier:
            self._earlier.remove(cleaned)  # said before the tool round: not said twice
            return
        self._this_step.append(cleaned)
        if self._step_first_at is None:
            self._step_first_at = self._clock()
        if self._speak is not None and self.first_sentence_at is None:
            self.first_sentence_at = self._step_first_at
        if self._speak is None or self._handed_total < GROUP_FROM:
            self._prepare(cleaned, head=self._head)  # later ones may go out as a group
        self._head = False
        self._handed_total += 1
        if self._speak is not None:
            self._speak(cleaned)


#: The daemon's own record format opens with this (``[done: ...]``); a streamed sentence that
#: still holds it after cleaning is part of a record line split across sentences.
RECORD_MARK = "[done:"


#: Sentences are grouped from the third one spoken on (the owner, 2026-12-21: "after first
#: or second sentence, we can send them as bigger"): the first two go alone, for a fast start.
GROUP_FROM = 2
#: The synthesis cost line used to size a group, through the SLOWEST points measured on the
#: gateway on 2026-12-21 (29 characters in 0.38 to 0.45 s, 108 in 1.2 to 1.4 s): 0.10 s plus
#: 0.012 s a character gives 0.45 s and 1.40 s. A group is sent only when this says its audio
#: is back before the audio queued ahead of it runs out, so grouping never adds a gap.
SYNTH_OVERHEAD_S = 0.10
SYNTH_S_PER_CHAR = 0.012


def group_chars(queued_s: float) -> int:
    """The most characters one synthesis request may carry while *queued_s* of audio plays."""
    return min(MAX_PART_CHARS, max(0, int((queued_s - SYNTH_OVERHEAD_S) / SYNTH_S_PER_CHAR)))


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
    ) -> None:
        self._say = say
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

    def offer(self, sentence: str) -> None:
        with self._lock:
            self._queue.append(sentence)
            start = self._idle.is_set()
            self._idle.clear()
        if start:
            self._spawn(self._drain)

    def finish(self) -> list[str]:
        """Wait for the queue to empty (each sentence is bounded by the voice's own synthesis
        bounds); what was said, in order."""
        self._idle.wait()
        return list(self.said)

    def _drain(self) -> None:
        while True:
            with self._lock:
                if not self._queue:
                    self._idle.set()
                    return
                if self._stopped():
                    self.dropped += len(self._queue)
                    self._queue.clear()
                    continue
                group = self._next_group()
            if self._speak(group):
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
