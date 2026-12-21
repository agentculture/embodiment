"""Spoken fillers and thinking for one task: two switches for what Gwen says while she works.

Both are off unless set (the owner's rule: an upgrade never changes how Gwen behaves; every
new lane is off until the operator turns it on). Unset, every request body, every tool list
and every spoken sentence is what it was; only their two status entries are new.

``EMBODIMENT_SPOKEN_FILLERS=on``
    The owner, 2026-12-21: "When gwen is performing background work, I expect her to tell me
    that and keep going like hmm, and hold on, etc." During a SPOKEN turn only (never a typed
    turn, an arrival or an unprompted line), Gwen says one short FIXED phrase (never model
    output) when:

    * the turn starts a tool round (:data:`KIND_TOOL`), unless the model's own words were
      already spoken in this turn (a streamed preamble such as "let me check");
    * nothing of the answer is ready :data:`SLOW_START_S` after the end of the person's
      speech (:data:`KIND_SLOW`);
    * the work goes on: every further :data:`STILL_EVERY_S` of silence while the turn's
      first completion has not returned, at most :data:`MAX_STILL` times (:data:`KIND_STILL`).

    A filler is played only from audio synthesized ahead and kept (fixed phrases, a bounded
    store in the voice), so it never waits for synthesis; one whose audio is not ready is
    dropped. The answer wins: a filler is dropped when a sentence of the answer is ready, and
    a sentence of the answer waits at most for the filler already sounding (one to three
    words). A filler is not the reply: it is never in the reply text, the transcript row's
    ``text`` or the window a later turn reads; the row lists it under ``fillers``.

``EMBODIMENT_SPOKEN_THINK_TOOL=on``
    The owner, 2026-12-21: "For thinking on, we also need her to be 'hmm' and 'let me think',
    but if it happens all the time, it would be odd - so it needs to be a toggle or command
    gwen enables for specific tasks, and defaults back to no thinking." Only with
    ``EMBODIMENT_SPOKEN_THINKING=off``: spoken turns offer the model :data:`THINK_TOOL`. The
    MODEL decides by calling it (no keyword rule reads the person's words); the rest of that
    completion chain of that turn then runs with thinking on (``enable_thinking: false`` is
    not sent), and nothing persists past it. With fillers on she says a :data:`KIND_THINK`
    filler as it is called.
"""

from __future__ import annotations

import threading
from typing import Any, Mapping, Optional

ENV_SPOKEN_FILLERS = "EMBODIMENT_SPOKEN_FILLERS"
ENV_SPOKEN_THINK_TOOL = "EMBODIMENT_SPOKEN_THINK_TOOL"
ON_WORDS = frozenset({"1", "true", "yes", "on"})
OFF_WORDS = frozenset({"0", "off", "false", "no"})
FILLERS_TURN_ON_WITH = f"{ENV_SPOKEN_FILLERS}=on"
THINK_TOOL_TURN_ON_WITH = f"{ENV_SPOKEN_THINK_TOOL}=on"

KIND_TOOL = "tool"
KIND_SLOW = "slow"
KIND_STILL = "still"
KIND_THINK = "think"
#: The think tool called after her own words were already spoken: she says she is
#: reconsidering, so the thought answer that follows does not sound like a contradiction.
KIND_RETHINK = "rethink"
KINDS = (KIND_TOOL, KIND_SLOW, KIND_STILL, KIND_THINK, KIND_RETHINK)

#: The slow-start bound, from the end of the person's speech. First audio in the last nine
#: real runs (spoken stream on, thinking off) came 1.98 to 3.35 s after end of speech, so at
#: 3.0 s the filler comes only on the slow tail (the owner: "if it happens all the time, it
#: would be odd"; 1.5 s, the first choice, would have fired on most turns).
SLOW_START_S = 3.0
#: A "still on it" filler after this much more silence while the work goes on.
STILL_EVERY_S = 6.0
#: At most this many "still on it" fillers in one turn, and this many fillers of any kind.
MAX_STILL = 2
MAX_PER_TURN = 4
#: How often the turn's watcher looks at the clock.
TICK_S = 0.1
#: A rethink filler waits at most this long for the words already offered to be said.
RETHINK_WAIT_S = 10.0

#: Why a filler was not said (``status()["spoken_fillers"]["dropped_by_reason"]``).
DROP_ANSWER_READY = "answer_ready"
DROP_NOT_READY = "audio_not_ready"
DROP_CAP = "cap"
DROP_SUPERSEDED = "superseded"
#: A tool round's filler within :data:`STILL_EVERY_S` of the last one ("hmm." then "let me
#: check." in one breath sounds wrong); the "still on it" filler covers longer work.
DROP_TOO_SOON = "too_soon"
DROP_REASONS = (DROP_ANSWER_READY, DROP_NOT_READY, DROP_CAP, DROP_SUPERSEDED, DROP_TOO_SOON)

#: The fixed phrases, per language and kind. Short (one to three words), Hebrew in the
#: feminine first person where a verb needs it. Rotated so no phrase is said twice in a row.
PHRASES: dict[str, dict[str, tuple[str, ...]]] = {
    "he": {
        KIND_TOOL: ("רגע, אני בודקת.", "שנייה, אני מחפשת.", "רק רגע.", "אני בודקת."),
        KIND_SLOW: ("הממ.", "רגע.", "שנייה."),
        KIND_STILL: ("עדיין בודקת.", "עוד רגע.", "אני עוד על זה."),
        KIND_THINK: ("הממ, אני חושבת.", "רגע, אני חושבת.", "אני חושבת על זה."),
        KIND_RETHINK: ("רגע, אני חושבת על זה שוב.", "רגע, אבדוק את זה שוב."),
    },
    "en": {
        KIND_TOOL: ("Let me check.", "One moment.", "Hold on.", "Checking."),
        KIND_SLOW: ("Hmm.", "Hold on.", "One sec."),
        KIND_STILL: ("Still on it.", "Almost there.", "Bear with me."),
        KIND_THINK: ("Hmm, let me think.", "Let me think.", "Thinking it over."),
        KIND_RETHINK: ("Wait, let me think about that.", "Hold on, let me rethink that."),
    },
}
#: The order phrases are synthesized ahead: the ones needed soonest first.
WARM_ORDER = (KIND_SLOW, KIND_TOOL, KIND_THINK, KIND_RETHINK, KIND_STILL)

THINK_TOOL = "think_it_through"
#: "Call it first" was added after the measurement of 2026-12-21: with the spoken stream on,
#: a model that wrote a first attempt (or a sentence about the question, in English) before
#: calling the tool had those words spoken aloud.
THINK_TOOL_DESCRIPTION = (
    "Turn on careful reasoning for your next step of this spoken answer. Call it only when "
    "the question needs careful reasoning or several steps (a calculation, a plan, a "
    "comparison, a tricky question), or when the person asks you to think. Do not call it "
    "for ordinary conversation, greetings, small talk or simple facts. When you call it, "
    "call it first, before writing any words: everything you write is spoken aloud at once. "
    "It takes no action and says nothing to the person by itself."
)
THINK_TOOL_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "reason": {"type": "string", "description": "Optional: why this needs thinking."}
    },
    "required": [],
}
#: What the model is given back: fixed text, never the reason it sent.
THINK_TOOL_RESULT = (
    "Thinking is on for your next step. Reason it through, then answer briefly, as speech."
)
#: The longest audit reason kept on the turn's row (it is never spoken or acted on).
MAX_REASON_CHARS = 200


def switch_on(value: Optional[str]) -> bool:
    """A switch read: on only when it says on. Unset or unknown is off."""
    return str(value or "").strip().lower() in ON_WORDS


def switch_valid(value: Optional[str]) -> bool:
    """Whether a setting is unset or a word it knows; an invalid one reads as unset."""
    word = str(value or "").strip().lower()
    return not word or word in ON_WORDS or word in OFF_WORDS


def switches(env: Mapping[str, str]) -> dict[str, bool]:
    """The two switches as :class:`~embodiment.daemon.app.config.AppConfig` fields."""
    fillers = env.get(ENV_SPOKEN_FILLERS)
    think = env.get(ENV_SPOKEN_THINK_TOOL)
    return {
        "spoken_fillers": switch_on(fillers),
        "spoken_fillers_valid": switch_valid(fillers),
        "spoken_think_tool": switch_on(think),
        "spoken_think_tool_valid": switch_valid(think),
    }


def language_of(prompt_language: str) -> str:
    """The phrase set for a persona's prompt language (``"he"`` unless it is ``"en"``)."""
    return "en" if prompt_language == "en" else "he"


class Rotor:
    """Picks the next phrase of a kind, in turn, never the phrase said last (any kind)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._next: dict[tuple[str, str], int] = {}
        self._last = ""

    def pick(self, language: str, kind: str) -> str:
        phrases = PHRASES[language_of(language)][kind]
        with self._lock:
            index = self._next.get((language, kind), 0) % len(phrases)
            if phrases[index] == self._last and len(phrases) > 1:
                index = (index + 1) % len(phrases)
            self._next[(language, kind)] = index + 1
            return phrases[index]

    def said(self, phrase: str) -> None:
        with self._lock:
            self._last = phrase


class FillerCounts:
    """The daemon's filler and think-tool counts (``status()``), and its phrase rotor."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.rotor = Rotor()
        self.said = dict.fromkeys(KINDS, 0)
        self.dropped = 0
        self.dropped_by_reason = dict.fromkeys(DROP_REASONS, 0)
        self.think_calls = 0
        self.thought_turns = 0
        #: Think calls made after the model's own words were already spoken in the turn.
        self.think_after_words = 0
        #: The voice whose kept phrases were warmed, per language (a new ear is a new voice).
        self.warmed: dict[str, int] = {}

    def count_said(self, kind: str) -> None:
        with self.lock:
            self.said[kind] += 1

    def count_dropped(self, reason: str) -> None:
        with self.lock:
            self.dropped += 1
            self.dropped_by_reason[reason] += 1

    def count_think(self, first_in_turn: bool, after_words: bool = False) -> None:
        with self.lock:
            self.think_calls += 1
            self.thought_turns += int(first_in_turn)
            self.think_after_words += int(after_words)

    def claim_warm(self, language: str, voice_id: int) -> bool:
        """True the first time *language*'s phrases are to be synthesized for this voice."""
        with self.lock:
            if self.warmed.get(language) == voice_id:
                return False
            self.warmed[language] = voice_id
            return True

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "said_by_kind": dict(self.said),
                "dropped": self.dropped,
                "dropped_by_reason": dict(self.dropped_by_reason),
                "think_calls": self.think_calls,
                "thought_turns": self.thought_turns,
                "think_after_words": self.think_after_words,
            }


class TurnFillers:
    """One spoken turn's filler state. *gate* is held while a filler or an answer sentence is
    handed to the voice, so the two never interleave."""

    def __init__(self, start_at: float, language: str) -> None:
        self.gate = threading.Lock()
        self.done = threading.Event()
        self.start_at = float(start_at)
        self.language = language_of(language)
        #: When a sentence of the model's own words was last ready to speak (None: never).
        self.real_at: Optional[float] = None
        #: When a sentence was last offered to the spoken stream (ready, not yet spoken).
        self.offered_at: Optional[float] = None
        #: When the think tool was last asked for, and how often after words were spoken.
        self.think_at: Optional[float] = None
        self.words_before_think = 0
        #: Whether a sentence of the model's own words was queued to the voice, and the
        #: turn's spoken-stream speaker (so a rethink filler waits for what it is saying).
        self.voiced = False
        self.speech: Any = None
        self.filler_at: Optional[float] = None
        self.still = 0
        self.said: list[dict[str, Any]] = []
        self.thought = False
        self.think_reasons: list[str] = []

    def due(self, now: float, *, idle: bool, working: bool) -> Optional[str]:
        """The timed filler due at *now*: :data:`KIND_SLOW`, :data:`KIND_STILL` or None.

        *working*: the turn's first completion has not returned. *idle*: nothing is sounding
        or queued. Nothing is due once the cap is reached."""
        if not working or len(self.said) >= MAX_PER_TURN:
            return None
        if self.real_at is None and self.filler_at is None:
            return KIND_SLOW if now - self.start_at >= SLOW_START_S else None
        if self.still >= MAX_STILL or not idle:
            return None
        last = max(t for t in (self.start_at, self.real_at, self.filler_at) if t is not None)
        return KIND_STILL if now - last >= STILL_EVERY_S else None

    def allowed(self, kind: str, now: float) -> Optional[str]:
        """Why *kind* may not be said at *now* (a drop reason), or None. Read under
        :attr:`gate`, so an answer sentence marked ready before it wins."""
        if self.done.is_set():
            return DROP_SUPERSEDED
        if len(self.said) >= MAX_PER_TURN:
            return DROP_CAP
        if kind == KIND_RETHINK:
            answer_coming = (self.offered_at or 0.0) > (self.think_at or 0.0)
            return DROP_ANSWER_READY if answer_coming else None
        if kind != KIND_STILL and self.real_at is not None:
            return DROP_ANSWER_READY
        if kind == KIND_TOOL and self.said and now - self.said[-1]["at"] < STILL_EVERY_S:
            return DROP_TOO_SOON
        return None

    def note_attempt(self, kind: str, at: float) -> None:
        """A timed filler was due at *at*, said or dropped: the next one is due from here."""
        self.filler_at = at
        self.still += int(kind == KIND_STILL)

    def note_said(self, kind: str, text: str, at: float) -> None:
        ms = round((at - self.start_at) * 1e3)
        self.said.append({"kind": kind, "text": text, "at_ms": ms, "at": at})
        self.note_attempt(kind, at)

    def trace(self) -> dict[str, Any]:
        """The transcript row's fields: the fillers said, and whether the turn thought."""
        said = [{k: v for k, v in f.items() if k != "at"} for f in self.said]
        fields: dict[str, Any] = {"fillers": said}
        if self.thought:
            fields["thought"] = True
            fields["think_reasons"] = list(self.think_reasons)
            fields["words_before_think"] = self.words_before_think
        return fields


def fillers_status(enabled: bool, valid: bool, counts: dict[str, Any]) -> dict[str, Any]:
    """``status()["spoken_fillers"]``, shaped like ``status()["spoken_stream"]``."""
    return {
        "enabled": enabled,
        "switch": ENV_SPOKEN_FILLERS,
        "switch_valid": valid,
        "default": "off",
        "turn_on_with": FILLERS_TURN_ON_WITH,
        "said_by_kind": counts["said_by_kind"],
        "dropped": counts["dropped"],
        "dropped_by_reason": counts["dropped_by_reason"],
    }


def think_tool_status(
    enabled: bool, valid: bool, thinking_off: bool, counts: dict[str, Any]
) -> dict[str, Any]:
    """``status()["spoken_think_tool"]``: *effective* only with spoken thinking off."""
    return {
        "enabled": enabled,
        "switch": ENV_SPOKEN_THINK_TOOL,
        "switch_valid": valid,
        "default": "off",
        "turn_on_with": THINK_TOOL_TURN_ON_WITH,
        "effective": enabled and thinking_off,
        "tool": THINK_TOOL,
        "calls": counts["think_calls"],
        "thought_turns": counts["thought_turns"],
        "think_after_words": counts["think_after_words"],
    }
