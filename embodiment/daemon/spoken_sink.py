"""The spoken stream's sentence sink (``EMBODIMENT_SPOKEN_STREAM``); re-exported by
:mod:`embodiment.daemon.spoken_stream`, which says what the stream does.

The order of operations on each streamed piece (review of PR 142, M2 and S3): the accumulated
text of the model step is cleaned as a WHOLE first (secrets scrubbed, complete ``[done: ...]``
record lines removed), a record line that has begun but not ended holds everything from its
start, and only then is the text bounded and split into sentences. So a record line is
recognised whatever punctuation it holds, and a secret is scrubbed before any bound cuts it.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Optional

from embodiment import safe_reason
from embodiment.daemon.app.http import STREAM_END, STREAM_STEP
from embodiment.voice import MAX_REPLY_CHARS, MAX_SENTENCES, split_sentences

#: The spoken stream's sink (or its speaker) failed for one completion; the reply is spoken
#: as before, by the turn's own sentence loop.
APP_SPOKEN_STREAM_FAILED = "app-spoken-stream-failed"

#: The daemon's own record format opens with this (``[done: ...]``).
RECORD_MARK = "[done:"
#: Any line begun with the record mark, closed or not, with its line break.
_RECORD_ANY = re.compile(r"^[ \t]*\[done:[^\n]*(?:\n|\Z)", re.MULTILINE)
#: A record line that has begun (at a line start) and not yet ended: the text's last line.
_RECORD_OPEN = re.compile(r"^[ \t]*\[done:[^\]\n]*\Z", re.MULTILINE)
#: Sentences are grouped from the third one spoken on (the owner, 2026-12-21: "after first
#: or second sentence, we can send them as bigger"): the first two go alone, for a fast start.
GROUP_FROM = 2

#: A sentence that ends with a terminator (closing quotes or brackets allowed after it).
_TERMINATED = re.compile(r"[.!?…。！？][\"'”’)\]]*\s*$")


def _without_open_record(text: str) -> tuple[str, bool]:
    """``(text, held)``: *text* without any line begun with the record mark, closed or not
    (a line whose ``]`` is missing is no less a forged record), and whether the last line is
    one still open (``held``: more of it may come).

    The hold is bounded by the line: it ends at the line's break or the step's end, and the
    line is never released either way. The text before a held line ends at a line break, so
    its last sentence is complete."""
    held = _RECORD_OPEN.search(text) is not None
    return _RECORD_ANY.sub("", text), held


class SpokenStreamSink:
    """Takes a spoken completion's streamed pieces; hands each complete sentence on.

    Called on the turn's thread with ``(channel, piece)``. Only ``content`` is read
    (reasoning, tool-call arguments and tool results never reach it). A sentence is complete
    when text follows its terminator, or when its model step ends (an unterminated tail is
    left to the turn's own loop: it may be a truncated reply, whose checked text adds a
    suffix to it). *clean* takes secrets and record lines out of the step's whole text before
    it is split; each sentence is prepared (*prepare*) and, with *speak* (the turn's first
    completion), spoken at once. Without *speak*, a step that ends with a tool call is a
    preamble and what it prepared is dropped; with it, a preamble is spoken (the owner's
    decision, 2026-12-21). *stopped* (a barge-in) ends the handing. At most *max_sentences*
    sentences and *max_chars* characters are handed in the whole completion, the bounds the
    reply's own split keeps. Never raises into the completion: a fault is recorded once and
    the sink goes quiet.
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
        max_sentences: int = MAX_SENTENCES,
        max_chars: int = MAX_REPLY_CHARS,
    ) -> None:
        self._prepare = prepare
        self._head = head
        self._speak = speak
        self._clean = clean
        self._clock = clock
        self._stopped = stopped
        self._discard = discard
        self._record = record
        self._max_sentences = max(1, int(max_sentences))
        self._chars_left = max(0, int(max_chars))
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

    def _ready(self, final: bool) -> list[str]:
        """The step's sentences that may be released: cleaned on the whole text first."""
        text, held = _without_open_record(self._clean("".join(self._text)))
        sentences = split_sentences(text)
        if held or not sentences:
            return sentences  # everything before an open record line is complete
        if final:
            return sentences if _TERMINATED.search(sentences[-1]) else sentences[:-1]
        return sentences[:-1]

    def _hand(self, *, final: bool) -> None:
        if self._quiet or self._stopped():
            if not self._quiet:
                self._quiet = True
                self._discard()
            return
        ready = self._ready(final)
        for index in range(self._handed, len(ready)):
            self._hand_one(ready[index])
        self._handed = max(self._handed, len(ready))

    def _hand_one(self, sentence: str) -> None:
        cleaned = self._clean(sentence)
        if RECORD_MARK in cleaned or not any(ch.isalnum() for ch in cleaned):
            return  # nothing to say, or a record line not at a line start: never spoken
        if self._speak is not None and cleaned in self._earlier:
            self._earlier.remove(cleaned)  # said before the tool round: not said twice
            return
        if self._handed_total >= self._max_sentences or len(cleaned) > self._chars_left:
            return  # past the reply's bounds: the turn's own loop keeps them too
        self._chars_left -= len(cleaned)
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
