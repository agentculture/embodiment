"""embodiment.voice.prefetch — synthesis ahead of playback (``EMBODIMENT_SPOKEN_STREAM``).

Off unless the daemon's spoken-stream switch is on: nothing here runs until
:meth:`Voice.prepare` or :meth:`Voice.arm_head_cut` is called, and the daemon calls neither
with the switch off, so :meth:`Voice.speak` then sends exactly the synthesis calls it sent
before.

Two parts, both because the gateway's ``POST /v1/audio/speech`` does not stream: its first
byte arrives when the whole text is synthesized, about 3.5 times faster than real time
(measured 2026-12-21 after the gateway's thread change: 0.38 to 0.45 s for 29 Hebrew
characters, 1.16 to 1.40 s for 108; before it, 0.9 s and 2.2 to 2.6 s). Latency to the
first sound is therefore proportional to the first piece sent.

* **Prefetch.** While the model's answer still streams, each complete sentence is handed to
  :meth:`Voice.prepare`, which offers its synthesis pieces to a :class:`Prefetcher`: one
  worker thread synthesizes them in order. :meth:`Voice.speak` later asks for the SAME piece
  text and takes the prepared audio (waiting for it when it is still in flight). A piece it
  does not find is synthesized as before, so a miss costs nothing but time: what is played is
  always the text :meth:`Voice.speak` was given, never the text that was prefetched.
* **A short first piece.** The first sentence of a spoken turn is cut at its first clause
  boundary when it is longer than :data:`HEAD_MIN_CHARS` (:func:`head_split`), so the first
  synthesis call is short; the rest of the sentence is synthesized while the head plays.
  No pause is added between the two pieces (a colon keeps the colon's pause it had, d7).
"""

from __future__ import annotations

import contextlib
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator, Optional

from embodiment import safe_reason
from embodiment.voice.synth import _read_deadline, sentence_audio_cap
from embodiment.voice.text import (
    PAUSE_AFTER_COLON_S,
    PAUSE_AFTER_SENTENCE_S,
    SAMPLE_RATE_HZ,
    speech_pieces,
    split_sentences,
)
from embodiment.voice.vocab import (
    BYTES_PER_SAMPLE,
    VOICE_PREFETCH_FAILED,
    VoiceConfig,
    _SpeakProgress,
)

#: A first sentence longer than this is cut at its first clause boundary (the owner's
#: coordinator, 2026-12-21: "longer than roughly 40 characters"). A judgement call.
HEAD_MIN_CHARS = 40
#: The breath between two sentences of a streamed spoken turn (the owner, 2026-12-21, on the
#: phone: "we need a little gap between sentences, so there is like a small breath"). He heard
#: none because the turn speaks one sentence per :meth:`Voice.speak` call and a call's last
#: sentence gets no pause (d7 puts the pause only BETWEEN sentences of one call). The value is
#: the full stop's pause the operator already tuned by ear for d7 (0.53 s).
STREAM_BREATH_S = PAUSE_AFTER_SENTENCE_S

#: At most this many prepared pieces are held at once; a reply's pieces past it are
#: synthesized when spoken, as before. Bounded so a long reply cannot grow memory.
MAX_PREFETCH = 16
#: At most this many fixed phrases (spoken fillers) keep their audio: every phrase of both
#: languages (:data:`embodiment.daemon.spoken_fillers.PHRASES`, 30) fits.
MAX_PHRASES = 32

#: A clause boundary: a comma, semicolon or colon (ASCII or full-width) followed by
#: whitespace, or a dash with whitespace after it. "1,000" and "12:30" have no space after
#: the mark and are never cut; a full stop is never a boundary, so an abbreviation is not.
_HEAD_BREAK = re.compile(r"[,;:，；：]\s+|[-–—]\s+")


def head_split(sentence: str) -> tuple[str, str]:
    """``(head, rest)``: *sentence* cut at its first clause boundary, or ``(sentence, "")``.

    Whole when the sentence is :data:`HEAD_MIN_CHARS` or shorter, has no boundary, or a
    boundary would leave a side with fewer than two letters or digits. Never mid-word: a
    boundary is a mark followed by whitespace."""
    if len(sentence) <= HEAD_MIN_CHARS:
        return sentence, ""
    for match in _HEAD_BREAK.finditer(sentence):
        head, rest = sentence[: match.end()].strip(), sentence[match.end() :].strip()
        if _wordy(head) and _wordy(rest) and not _inside_word(sentence, match.start()):
            return head, rest
    return sentence, ""


def _wordy(text: str) -> bool:
    return sum(ch.isalnum() for ch in text) >= 2


def _inside_word(sentence: str, at: int) -> bool:
    """A dash glued to the word before it ("well-known -" is fine, "e-mail" never matches)."""
    return sentence[at] in "-–—" and at > 0 and not sentence[at - 1].isspace()


def head_pause(head: str) -> float:
    """The silence between a cut head and the rest of its sentence: none, except the colon's
    pause d7 already put there (:func:`embodiment.voice.text.synthesize_pieces`)."""
    return PAUSE_AFTER_COLON_S if head.rstrip().endswith((":", "：")) else 0.0


@dataclass
class _Ready:
    """One prefetched piece: its audio or failure, and when its synthesis ran."""

    done: threading.Event = field(default_factory=threading.Event)
    pcm: Any = None
    failed: bool = False
    started: Optional[float] = None
    finished: Optional[float] = None


class Prefetcher:
    """Synthesizes offered pieces in order on one worker thread; hands each out once.

    Never raises into its caller. A failed prefetch is handed out as a miss, so the speak
    path calls the synthesizer itself and records the failure exactly as it always did.
    """

    def __init__(
        self,
        synthesize: Callable[[str, VoiceConfig], Any],
        config: VoiceConfig,
        *,
        spawn: Optional[Callable[[Callable[[], None]], Any]] = None,
        clock: Callable[[], float] = time.monotonic,
        max_entries: int = MAX_PREFETCH,
    ) -> None:
        self._synthesize = synthesize
        self._config = config
        self._spawn = spawn or _thread
        self._clock = clock
        self._max = max(1, int(max_entries))
        #: How long a speak waits for a piece still in flight: the bound one synthesis
        #: call already has (its total read deadline plus one socket timeout), derived.
        self._wait_s = _read_deadline(config) + config.speech_deadline
        self._lock = threading.Lock()
        self._entries: dict[str, _Ready] = {}
        self._order: deque[str] = deque()
        self._running = False
        self._counts = {"offered": 0, "hits": 0, "misses": 0, "failed": 0, "cleared": 0}

    def offer(self, text: str) -> bool:
        """Queue *text* for synthesis; False when it is already held or the store is full."""
        with self._lock:
            if not text or text in self._entries or len(self._entries) >= self._max:
                return False
            self._entries[text] = _Ready()
            self._order.append(text)
            self._counts["offered"] += 1
            start = not self._running
            self._running = True
        if start:
            self._spawn(self._drain)
        return True

    def take(self, text: str) -> Optional[_Ready]:
        """The prepared piece for exactly *text*, once; ``None`` on a miss or a failure."""
        with self._lock:
            entry = self._entries.pop(text, None)
        ready = entry is not None and entry.done.wait(self._wait_s) and not entry.failed
        with self._lock:
            self._counts["hits" if ready else "misses"] += 1
        return entry if ready else None

    def clear(self) -> int:
        """Drop every held piece (a barge-in, a turn's end); the number dropped."""
        with self._lock:
            dropped = len(self._entries)
            self._entries.clear()
            self._order.clear()
            self._counts["cleared"] += dropped
        return dropped

    def status(self) -> dict[str, int]:
        with self._lock:
            return {**self._counts, "held": len(self._entries)}

    def _drain(self) -> None:
        while True:
            with self._lock:
                if not self._order:
                    self._running = False
                    return
                text = self._order.popleft()
                entry = self._entries.get(text)
            if entry is not None:
                self._run(text, entry)

    def _run(self, text: str, entry: _Ready) -> None:
        entry.started = self._clock()
        try:
            entry.pcm = self._synthesize(text, self._config)
        except Exception:  # noqa: BLE001  # a miss; the speak path calls again and records it
            entry.failed = True
            with self._lock:
                self._counts["failed"] += 1
        finally:
            entry.finished = self._clock()
            entry.done.set()


def _thread(job: Callable[[], None]) -> None:
    threading.Thread(target=job, name="voice-prefetch", daemon=True).start()


class _VoicePrefetch:
    """Prefetch and the short first piece (mixin of :class:`Voice`)."""

    def prepare(self, sentence: object, *, head: bool = False) -> int:
        """Start synthesizing *sentence* before it is spoken; the pieces offered.

        *head*: *sentence* is the first of a turn, cut as :meth:`speak` will cut it after
        :meth:`arm_head_cut`. Never raises; a fault is recorded and nothing is prefetched."""
        if not isinstance(sentence, str):
            return 0
        try:
            return self._prepare(sentence, head)
        except Exception as exc:  # noqa: BLE001  # prefetch is an optimisation; never a fault
            self._degrade(VOICE_PREFETCH_FAILED, safe_reason.describe_exception(exc))
            return 0

    def _prepare(self, sentence: str, head: bool) -> int:
        prefetch = self._prefetcher()
        sentences = split_sentences(
            sentence,
            max_reply_chars=self._config.max_reply_chars,
            max_sentence_chars=self._config.max_sentence_chars,
            max_sentences=self._config.max_sentences,
        )
        offered = 0
        for index, text in enumerate(sentences):
            parts = head_split(text) if head and index == 0 else (text, "")
            for piece in (p for part in parts if part for p in speech_pieces(part)):
                offered += int(prefetch.offer(piece))
        return offered

    def arm_head_cut(self, armed: bool = True) -> None:
        """Start (or end) a streamed spoken turn: cut the first sentence the next :meth:`speak`
        says (:func:`head_split`), and put a breath (:data:`STREAM_BREATH_S`) before each
        later call's audio while audio is still queued ahead of it."""
        self._head_cut = bool(armed)
        self._breath_s = STREAM_BREATH_S if armed else 0.0
        self._breath_due = False

    @contextlib.contextmanager
    def turn_speech(self) -> Iterator[None]:
        """Mark this thread's :meth:`speak` calls inside the block as the streamed turn's own:
        only they take the armed head cut and the breath. Another thread speaking meanwhile
        (an arrival line, a read-aloud) takes neither (review of PR 142, N3)."""
        previous = getattr(self._call_scope, "turn", False)
        self._call_scope.turn = True
        try:
            yield
        finally:
            self._call_scope.turn = previous

    def speak_whole(self, text: object) -> Any:
        """:meth:`speak` *text* as ONE synthesis request (a group of whole sentences, so the
        speech model breathes and intones across them itself): no split, no pause inside.
        Scoped to this call and thread (N3)."""
        self._call_scope.whole = True
        try:
            return self.speak(text)
        finally:
            self._call_scope.whole = False

    def _in_turn(self) -> bool:
        return bool(getattr(self._call_scope, "turn", False))

    def synthesis_bound_s(self) -> float:
        """The most one synthesis call may take: its read deadline plus one socket timeout."""
        return _read_deadline(self._config) + self._config.speech_deadline

    def queued_audio_s(self) -> float:
        """Seconds of audio queued for playback and not yet sounded (the pacing buffer)."""
        with self._pace_cv:
            pending = len(self._pace_buffer)
        return pending / float(SAMPLE_RATE_HZ * BYTES_PER_SAMPLE)

    def _whole_or_split(self, text: str) -> list[str]:
        bounded = text[: max(0, int(self._config.max_reply_chars))].strip()
        if getattr(self._call_scope, "whole", False):
            return [bounded] if bounded else []
        return split_sentences(
            text,
            max_reply_chars=self._config.max_reply_chars,
            max_sentence_chars=self._config.max_sentence_chars,
            max_sentences=self._config.max_sentences,
        )

    def _breath(self) -> bytes:
        """The silence before this call's first audio: a breath when the turn is streamed, a
        sentence was already played, and audio is still queued (after a gap, none is added)."""
        if not self._in_turn() or self._breath_s <= 0 or not self._breath_due:
            return b""
        if self.queued_audio_s() <= 0:
            return b""
        return b"\x00" * (round(self._breath_s * SAMPLE_RATE_HZ) * BYTES_PER_SAMPLE)

    def keep_phrase(self, text: object) -> bool:
        """Synthesize a fixed phrase once and keep its audio (``EMBODIMENT_SPOKEN_FILLERS``;
        at most :data:`MAX_PHRASES`). True when it is held. Never raises; a fault is recorded."""
        if not isinstance(text, str) or not text.strip():
            return False
        if text in self._phrases:
            return True
        if len(self._phrases) >= MAX_PHRASES:
            return False
        try:
            pcm = self._synthesize(text, self._config)
        except Exception as exc:  # noqa: BLE001  # a phrase not kept is a filler not said
            self._degrade(VOICE_PREFETCH_FAILED, safe_reason.describe_exception(exc))
            return False
        if not isinstance(pcm, (bytes, bytearray)) or not pcm:
            return False
        self._phrases[text] = bytes(pcm[: sentence_audio_cap(text, self._config)])
        return True

    def speak_filler(self, text: object) -> bool:
        """Play a kept phrase (:meth:`keep_phrase`) at once: no synthesis, no reply event, no
        breath, and the turn's first-sentence cut and breath are left as they were. A barge-in
        stops it like any speech. False (nothing played) when it is not held. Never raises."""
        pcm = self._phrases.get(text) if isinstance(text, str) else None
        if not pcm:
            return False
        self._interrupted.clear()
        self._speaking.set()
        breath_due = self._breath_due
        try:
            progress = _SpeakProgress()
            progress.breathed = True
            return self._play_sentence(self._current_endpoint(), pcm, progress)
        finally:
            self._breath_due = breath_due
            self._speaking.clear()

    def prefetch_clear(self) -> int:
        """Drop every prepared piece; the number dropped. Never raises."""
        prefetch = self._prefetch
        return prefetch.clear() if prefetch is not None else 0

    def prefetch_status(self) -> Optional[dict[str, int]]:
        """The prefetcher's counters, or ``None`` when nothing was ever prepared."""
        prefetch = self._prefetch
        return prefetch.status() if prefetch is not None else None

    def _prefetcher(self) -> Prefetcher:
        if self._prefetch is None:
            self._prefetch = Prefetcher(self._synthesize, self._config)
        return self._prefetch

    def _take_head_cut(self) -> bool:
        if not self._in_turn():
            return False
        armed, self._head_cut = self._head_cut, False
        return armed

    def _timed_synthesize(self, progress: _SpeakProgress) -> Callable[[str, Any], Any]:
        """The synthesizer :meth:`_speak` calls: a prepared piece when one is held, else the
        real call; either way the piece is counted and the first one's timing kept."""

        def synthesize(text: str, config: Any) -> Any:
            prefetch = self._prefetch
            ready = prefetch.take(text) if prefetch is not None else None
            if ready is not None:
                _note_piece(progress, text, ready.started, ready.finished)
                return ready.pcm
            started = time.monotonic()
            pcm = self._synthesize(text, config)
            _note_piece(progress, text, started, time.monotonic())
            return pcm

        return synthesize


def _note_piece(
    progress: _SpeakProgress, text: str, started: Optional[float], finished: Optional[float]
) -> None:
    progress.pieces += 1
    if progress.first_synth_at is None:
        progress.first_synth_started_at = started
        progress.first_synth_at = finished
        progress.first_piece_chars = len(text)
        if started is not None and finished is not None:
            progress.first_piece_synth_s = round(finished - started, 6)
