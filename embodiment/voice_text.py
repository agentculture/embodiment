"""embodiment.voice_text — sentence splitting, pauses and language tagging.

Moved out of :mod:`embodiment.voice` (which re-exports every name here) to keep that
module under the line cap; the parts of its design record
that describe this code follow.

Sentence splitting is a bounded, best-effort heuristic
--------------------------------------------------------
:func:`split_sentences` is a plain regex split on ``.``/``!``/``?``/full-width
equivalents followed by whitespace — it does not attempt to special-case
abbreviations ("Dr.", "e.g.") because a wrong split here costs one extra short
utterance, not a correctness bug; a worse outcome would be to over-fit a
heuristic to English and mis-split Hebrew (the shipped voice's language,
CLAUDE.md). It is bounded on both axes so a hostile or pathological reply
cannot make this module do unbounded work: :data:`MAX_REPLY_CHARS` truncates
the whole reply before splitting, and :data:`MAX_SENTENCES` caps how many
utterances one reply produces.

"""

from __future__ import annotations

import array
import re
from typing import Any, Callable

from embodiment.audio.features import SAMPLE_RATE_HZ
from embodiment.voice_vocab import (
    BYTES_PER_SAMPLE,
    MAX_REPLY_CHARS,
    MAX_SENTENCE_CHARS,
    MAX_SENTENCES,
)

#: Splits on a sentence terminator (ASCII or full-width) followed by
#: whitespace. Deliberately simple — see the module docstring.
_SENTENCE_END = re.compile(r"(?<=[.!?。！？])\s+")


#: A colon followed by space ends a piece of speech (d7): "emerges: can we" pauses there. A
#: time (12:30) or a link (https://) has no space after its colon and is never split. Applied
#: at synthesis only (:func:`synthesize_pieces`): a sentence stays the turn's unit.
_COLON_END = re.compile(r"(?<=[:\uff1a])\s+")


def split_sentences(
    text: object,
    *,
    max_reply_chars: int = MAX_REPLY_CHARS,
    max_sentence_chars: int = MAX_SENTENCE_CHARS,
    max_sentences: int = MAX_SENTENCES,
) -> list[str]:
    """Split *text* into bounded, non-empty sentences. Never raises.

    Non-``str`` input, or input that is empty/whitespace-only after
    stripping, returns ``[]`` — an empty reply has nothing to say, which is
    not an error. See the module docstring for why this is a plain regex
    split rather than an abbreviation-aware one.
    """
    if not isinstance(text, str):
        return []
    bounded = text[: max(0, int(max_reply_chars))]
    stripped = bounded.strip()
    if not stripped:
        return []
    parts = _SENTENCE_END.split(stripped)
    sentences = [p.strip() for p in parts if p.strip()]
    if not sentences:
        sentences = [stripped]
    capped_count = max(1, int(max_sentences))
    capped_len = max(1, int(max_sentence_chars))
    pieces = [piece for s in sentences for piece in _split_long(s, capped_len)]
    return pieces[:capped_count]


#: Where a sentence too long for one synthesis call is best broken: after a clause mark, else
#: at a space.
_CLAUSE_BREAK = re.compile(r"[,;:–—]\s")


def _split_long(sentence: str, limit: int) -> list[str]:
    """*sentence* in pieces of at most *limit* characters, every word kept (embodiment#107 t9:
    slicing at the cap dropped a long sentence's tail from a read). Breaks after the last
    clause mark in range, else the last space; a run with no space is cut hard."""
    out: list[str] = []
    rest = sentence
    while len(rest) > limit:
        window = rest[: limit + 1]
        marks = [m.end() for m in _CLAUSE_BREAK.finditer(window) if m.end() <= limit + 1]
        cut = marks[-1] if marks and marks[-1] > limit // 3 else window.rfind(" ")
        if cut <= 0:
            cut = limit
        piece, rest = rest[:cut].strip(), rest[cut:].strip()
        if piece:
            out.append(piece)
    if rest:
        out.append(rest)
    return out


#: d7 (the operator's phone, 2026-10-26: "transitions between sentences aren't great"). Measured
#: on the rig's tts lane: each sentence comes back with 0-10 ms of silence at either end and
#: starts at full amplitude, so sentences joined as they came ran together with a click at each
#: seam. Each sentence's edges fade over FADE_S and a pause follows it: PAUSE_AFTER_SENTENCE_S
#: after . ! ? (and their CJK forms), PAUSE_AFTER_CLAUSE_S after a clause break (a long sentence
#: split by :func:`split_sentences`). Judgement calls, by ear: not measured against listeners.
FADE_S = 0.008


#: 0.28 s at first; the operator, by ear: "less than a second extra between period and next
#: sentence is needed. Maybe 100-200 ms?" So 0.28 + 0.15; then "a period needs a bit more
#: weight. Maybe 100ms": 0.53.
PAUSE_AFTER_SENTENCE_S = 0.53


PAUSE_AFTER_CLAUSE_S = 0.12


#: After a colon that ends a piece (the operator: "Colon (:) still passes fast"): between a
#: clause break and a full stop. :func:`split_sentences` ends a piece at a colon and a space.
#: 0.22 s at first; the operator: "Colon pause was good, maybe extra 50-100ms". So 0.22 + 0.08.
PAUSE_AFTER_COLON_S = 0.30


_SENTENCE_STOP = re.compile(r"[.!?。！？][\"'”’)\]]*\s*$")


def pause_after(sentence: str) -> float:
    """Seconds of silence after *sentence*: a full stop's pause, else a clause break's."""
    if _SENTENCE_STOP.search(sentence):
        return PAUSE_AFTER_SENTENCE_S
    return (
        PAUSE_AFTER_COLON_S if sentence.rstrip().endswith((":", "\uff1a")) else PAUSE_AFTER_CLAUSE_S
    )


def speech_pieces(sentence: str) -> list[str]:
    """*sentence* in the pieces it is synthesised in: split after a colon and a space (d7)."""
    pieces = [p.strip() for p in _COLON_END.split(sentence) if p.strip()]
    return pieces or [sentence]


def synthesize_pieces(synthesize: Callable[[str, Any], Any], sentence: str, config: Any) -> Any:
    """One sentence's pcm from *synthesize*, a piece at a time (:func:`speech_pieces`), with
    the colon's pause between pieces. A sentence of one piece returns exactly what *synthesize*
    returned, so a malformed return still reaches the caller's checks. Raises what it raises."""
    pieces = speech_pieces(sentence)
    if len(pieces) == 1:
        return synthesize(sentence, config)
    out = b""
    for index, piece in enumerate(pieces):
        pcm = synthesize(piece, config)
        if not isinstance(pcm, (bytes, bytearray)):
            return pcm
        last = index == len(pieces) - 1
        out += bytes(pcm) if last else shape_sentence(bytes(pcm), pause_after(piece))
    return out


def shape_sentence(pcm: bytes, pause_s: float) -> bytes:
    """One sentence's pcm16 with its edges faded over :data:`FADE_S` (no click where it meets
    the next) and *pause_s* of silence after it. A trailing odd byte is dropped. Never raises."""
    whole = bytes(pcm[: len(pcm) - len(pcm) % BYTES_PER_SAMPLE])
    samples = array.array("h")
    samples.frombytes(whole)
    n = len(samples)
    fade = min(int(FADE_S * SAMPLE_RATE_HZ), n // 2)
    for i in range(fade):
        gain = i / fade
        samples[i] = int(samples[i] * gain)
        samples[n - 1 - i] = int(samples[n - 1 - i] * gain)
    silence = b"\x00" * (round(max(0.0, pause_s) * SAMPLE_RATE_HZ) * BYTES_PER_SAMPLE)
    return samples.tobytes() + silence


_HEBREW_LETTER = re.compile(r"[א-ת]")


_LATIN_LETTER = re.compile(r"[A-Za-z]")


#: A ``<xx>`` / ``</xx>`` language tag as BlueTTS reads them; stripped from the text first so
#: untrusted text (library, recalled memory) never picks the phonemizer's language itself.
_LANG_TAG = re.compile(r"</?[A-Za-z]{2}>")


#: One run of Latin-script words: a word, then more words joined by spaces or punctuation,
#: and the run's own closing punctuation.
_LATIN_RUN = re.compile(
    r"[A-Za-z][\w'’-]*(?:[ \t,;:()\"“”'’-]+[A-Za-z0-9][\w'’-]*)*[.!?,:;]?", re.ASCII
)


def mark_language(sentence: str) -> str:
    """Tag Latin-script text ``<en>…</en>`` for the tts lane (deviation d2, embodiment#107).

    lobes' BlueTTS runs with ``TTS_LANGUAGE=he`` and passes a span with no Hebrew letters
    to the model as raw letters, so English came out garbled; an ``<en>`` span goes
    through espeak English (``blue_onnx._phonemize_segment``). A sentence with no Hebrew
    is tagged whole; inside a Hebrew sentence each Latin run is tagged; Hebrew, digits and
    punctuation alone are left as they were.
    """
    text = _LANG_TAG.sub("", sentence)
    if not _LATIN_LETTER.search(text):
        return text
    if not _HEBREW_LETTER.search(text):
        return f"<en>{text}</en>"
    return _LATIN_RUN.sub(lambda m: f"<en>{m.group(0)}</en>", text)
