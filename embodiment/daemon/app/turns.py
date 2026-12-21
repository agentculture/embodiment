"""embodiment.daemon.app.turns, split out of :mod:`embodiment.daemon.app`.

What a turn carries: the forget stems, the prompt sections of a later completion,
the turn records (voice, mesh, typed), and the forget-by-text helpers.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

from embodiment import memory as memory_module
from embodiment.daemon.app.lanes import CHAT_ROUTED_FIELD
from embodiment.daemon.app.models import (
    _FALLBACK_TERMS,
    CHAT_HOST_FIELD,
    CHAT_LATENCY_FIELD,
    CHAT_MODEL_FIELD,
    CHAT_ROLE_FIELD,
    TRANSLATE_LATENCY_FIELD,
    TRANSLATE_VIA_FIELD,
    _new_turn_ref,
)
from embodiment.daemon.history import VIA_RECORDED, VIA_TYPED
from embodiment.personas import BUILTIN_ID, Persona, builtin_persona
from embodiment.translate import OriginalText, TranslationCache
from embodiment.turn import TurnResult

#: The forget stems the write guard looks for in the operator's own turn.
_FORGET_STEMS: tuple[str, ...] = ("שכח", "forget")
#: A NEGATED forget asks to KEEP the fact, so it is removed before the stems are
#: matched. Review of PR #98 (2026-10-24): only "don't forget"/"dont forget" were
#: removed, so "אל תשכחי X" (still carrying the stem שכח), "don’t forget X" (curly
#: apostrophe) and "do not forget X" all counted as asking to forget X. English:
#: don't / dont / don’t / do not + forget*; Hebrew: (ו|ש)אל or (ו|ש)לא + any word
#: carrying the stem (אל תשכח, אל תשכחי, אל תשכחו, שלא תשכחי). Applied to the
#: casefolded, whitespace-collapsed turn. Biased to refusing, like the guard.
#: Two patterns applied in turn (English, then Hebrew), each simple enough to read.
_NEGATED_FORGET: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:don['\u2019]?t|do not)\s+forget\w*"),
    re.compile(r"(?<!\w)[וש]?(?:אל|לא)\s+\w*שכח\w*"),
)

#: The prompt section for a remainder, restart or follow-up completion: what
#: Gwen already said in this reply. Her own earlier words, in the system
#: prompt, never in the user text (the verbatim invariant). Hebrew because she
#: speaks Hebrew; **unmeasured** wording, fixed text identical for every
#: identity, so the absent-identity rule is untouched. Empty for a first reply,
#: which keeps that prompt byte-identical to what it was before t16.
SPOKEN_HEADER = "כבר אמרת בתשובה הזו:"
REMAINDER_INSTRUCTION = (
    "המשיכי את התשובה מהמקום שבו עצרת, בלי לחזור על מה שכבר נאמר, "
    "והשתמשי בזיכרון שלמטה אם הוא רלוונטי."
)
RESTART_INSTRUCTION = "הזיכרון שלמטה סותר את מה שאמרת. תקני את עצמך בקצרה."
FOLLOW_UP_INSTRUCTION = (
    "עלה בזיכרון משהו שקשור לשאלה האחרונה. אמרי אותו בקצרה, כהמשך לתשובה שכבר נתת."
)

#: How many rendered recalls are kept so a completion can name the ids (and,
#: for the chat page, the records) it actually saw. A memory bound for a
#: long-running daemon, not a measurement: a recall is looked up within one
#: turn, and sixteen covers a voice turn, a few concurrent typed turns and
#: their late arrivals.
_RECALL_INDEX_SIZE = 16
#: How many recent typed turns a late follow-up can still find.
_TEXT_TURN_MEMORY = 16
#: How many library-derived replies are remembered for the window check. A
#: **judgement call**: a session window holds tens of turns, not hundreds.
_LIBRARY_REPLY_MEMORY = 128
#: The longest record text one chat source carries to the page.
SOURCE_TEXT_MAX_CHARS = memory_module.DEFAULT_MAX_CHARS


@dataclass(eq=False)
class _VoiceTurn:
    """What the background-recall seams need to know about the voice turn in flight.

    Only the turn thread writes it (the reply, remainder and restart
    completions run there, inside :meth:`BackgroundRecall.run_turn`); a
    follow-up runs on a recall thread and never touches it.
    """

    serial: int
    thread: int
    query: str
    window: list[dict[str, str]]
    clock: str
    result: Optional[TurnResult] = None
    first_text: str = ""
    final_text: str = ""
    tool_round: bool = False
    steps: int = 0
    reply_text_at: Optional[float] = None
    first_play_at: Optional[float] = None
    #: EMBODIMENT_SPOKEN_STREAM only: see :class:`~embodiment.daemon.app.config.TurnTiming`.
    first_sentence_at: Optional[float] = None
    first_synth_at: Optional[float] = None
    synth_pieces: int = 0
    first_piece_chars: Optional[int] = None
    first_piece_synth_s: Optional[float] = None
    first_synth_started_at: Optional[float] = None
    #: The spoken stream's sentences said while the model wrote, those of them the checked
    #: reply has not matched yet, what the turn said after the stream that it had not said,
    #: and everything actually voiced (EMBODIMENT_SPOKEN_STREAM only).
    streamed_said: list[str] = field(default_factory=list)
    streamed_pending: list[str] = field(default_factory=list)
    after_stream: list[str] = field(default_factory=list)
    said: list[str] = field(default_factory=list)
    streamed_dropped: int = 0
    stream_checked: bool = False
    streamed_groups: int = 0
    #: EMBODIMENT_SPOKEN_FILLERS / _THINK_TOOL only: a :class:`TurnFillers`, else None.
    fillers: Optional[Any] = None
    voiced: bool = False
    handed: bool = False
    no_voice_recorded: bool = False
    rendered_ids: tuple[str, ...] = ()
    #: The conversation's persona, snapshotted when the turn began (t11): a change
    #: mid-turn applies to the next turn. ``persona`` is ``None`` when it is missing.
    persona_id: str = BUILTIN_ID
    persona: Optional[Persona] = builtin_persona()
    #: The conversation's model, snapshotted when the turn began (t12).
    target: Optional["_ChatTarget"] = None
    #: True once the chosen role refused this turn (t12): nothing is asked again.
    unavailable: bool = False
    #: The code of the fixed text that stood in for the model's answer, if any.
    fallback: Optional[str] = None
    #: The turn's translation (t13), set by its first translated completion.
    translation: Optional["_Translation"] = None
    #: t15: this turn's id in the ask book, its conversation, and the mesh text in it.
    mesh_turn_id: str = ""
    mesh_conversation: str = ""
    mesh: Optional[Any] = None
    mesh_block: str = ""
    #: The mesh answers this turn took from its conversation's queue, and whether a
    #: completion actually used them; unused ones go back (review of #117).
    mesh_taken: list[dict[str, Any]] = field(default_factory=list)
    mesh_consumed: bool = False
    #: Channels this turn posted an ask to, and what it did (ACTIONS_FIELD labels).
    mesh_posts: list[str] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    mesh_inbound: Optional["_MeshInbound"] = None
    #: The turn's reference (D5): on its user transcript event and on Gwen's reply row.
    turn_ref: str = field(default_factory=_new_turn_ref)


@dataclass(frozen=True)
class _MeshInbound:
    """The agent message a mesh-started turn answers (t15)."""

    nick: str
    text: str
    turn_id: str
    channel: Optional[str]
    thread: str
    direct: bool


@dataclass(eq=False)
class _TextTurn:
    """One typed turn, from the chat page or a transcribed clip."""

    serial: int
    thread: int
    query: str
    window: list[dict[str, str]]
    clock: str
    replying: bool = True
    result: Optional[TurnResult] = None
    first_text: str = ""
    final_text: str = ""
    tool_round: bool = False
    records: tuple[Any, ...] = ()
    follow_up_records: tuple[Any, ...] = ()
    #: This turn's library citations (t13), or ``None`` with no library. Built
    #: per turn, so the tools it backs number ``[n]`` from 1 for this reply only.
    collector: Optional[Any] = None
    #: The sources the page showed with the previous typed answer, in page order.
    previous_sources: tuple[Any, ...] = ()
    #: The sources the chat route returned with THIS turn's ok answer — what the
    #: page showed. Empty for a failed turn and for a clip (its route forwards no
    #: sources), which is what the page showed for them.
    shown_sources: tuple[Any, ...] = ()
    #: The conversation this turn belongs to: an earlier one it continues (d5), or
    #: ``None`` for the live session.
    conversation: Optional[str] = None
    #: The persona snapshot taken when the turn began (t11); ``None`` when missing.
    persona_id: str = BUILTIN_ID
    persona: Optional[Persona] = builtin_persona()
    #: The conversation's model, snapshotted when the turn began (t12).
    target: Optional["_ChatTarget"] = None
    unavailable: bool = False
    #: The code of the fixed text that stood in for the model's answer, if any.
    fallback: Optional[str] = None
    translation: Optional["_Translation"] = None
    #: t15, as on :class:`_VoiceTurn`; *prompt_query* is what the model reads as the
    #: user turn when it is not *query* (an agent's message, fenced).
    mesh_turn_id: str = ""
    mesh_conversation: str = ""
    mesh: Optional[Any] = None
    mesh_block: str = ""
    #: The mesh answers this turn took from its conversation's queue, and whether a
    #: completion actually used them; unused ones go back (review of #117).
    mesh_taken: list[dict[str, Any]] = field(default_factory=list)
    mesh_consumed: bool = False
    #: Channels this turn posted an ask to, and what it did (ACTIONS_FIELD labels).
    mesh_posts: list[str] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    mesh_inbound: Optional[_MeshInbound] = None
    prompt_query: str = ""
    #: Where the words came from, for run control (D5): ``typed`` (the chat page) or
    #: ``recorded`` (the page's mic); anything else ("" included) is not his own words.
    run_via: str = ""
    #: The turn's reference (D5): on its reply event, its chat result and Gwen's reply row.
    turn_ref: str = field(default_factory=_new_turn_ref)


@dataclass(eq=False)
class _Translation:
    """ONE turn's translation hop (t13): who translates, into what, what it cost.

    *pinned* holds the operator's own words for the turn's tool executors
    (:data:`ORIGINAL_ARGUMENTS`): the turn's query, set by the daemon, never read back
    from a message the loop composed.
    """

    via: str
    language: str
    pinned: OriginalText
    chat_latency: float = 0.0
    translate_latency: float = 0.0
    #: The conversation's translations (review of #117): no text translated twice.
    cache: Optional[TranslationCache] = None

    def trace(self) -> dict[str, Any]:
        return {
            TRANSLATE_VIA_FIELD: self.via,
            CHAT_LATENCY_FIELD: round(self.chat_latency, 3),
            TRANSLATE_LATENCY_FIELD: round(self.translate_latency, 3),
        }


@dataclass(frozen=True)
class _ChatTarget:
    """Which role ONE turn asks, under what bound, and what the snapshot said of it."""

    role: str
    deadline: float
    model: Optional[str] = None
    host: Optional[str] = None
    #: A spoken turn's voice-latency state when it gates the role; ``None`` when not.
    gate: Optional[str] = None
    #: Why the role is not the conversation's own (``"mesh-request"``), or ``None``.
    routed: Optional[str] = None

    def trace(self) -> dict[str, Any]:
        trace = {
            CHAT_ROLE_FIELD: self.role,
            CHAT_MODEL_FIELD: self.model,
            CHAT_HOST_FIELD: self.host,
        }
        if self.routed:
            trace[CHAT_ROUTED_FIELD] = self.routed
        return trace


def _previous_page_sources(
    recent: Iterable[Any], conversation: Optional[str] = None
) -> tuple[Any, ...]:
    """The newest numbered source list the page shows, in page order; () if none.

    That is the list of the newest typed turn whose answer the chat route returned
    ok WITH sources (review of PR #98, 2026-10-24: the newest turn was used whether
    or not it succeeded, while the route shows sources only for an ok turn). A
    failed turn shows nothing and an answer without sources shows no numbers, so
    neither replaces the list the operator can still see and call "item 1". The
    list is the route's own (``_typed_sources``: library citations first, then
    recalled memory), so "item 1" means what the operator saw as 1.
    """
    for turn in reversed(list(recent)):
        if getattr(turn, "conversation", None) != conversation:
            continue  # "item 1" means the list of THIS conversation's last answer
        shown = getattr(turn, "shown_sources", ())
        if shown:
            return tuple(shown)
    return ()


@dataclass(frozen=True)
class _RecallSeen:
    """One background recall's outcome, kept so a completion can name what it saw."""

    rendered: str = ""
    ids: tuple[str, ...] = ()
    records: tuple[Any, ...] = ()
    relevance: Optional[float] = None


def _lexical_can_index(text: str) -> bool:
    """Whether a lexical (BM25) search has anything to work with here.

    eidetic's keyword tokeniser keeps ASCII alphanumeric runs and nothing
    else, so an utterance with none of them produces no terms at all — and a
    search with no terms is not a search that found nothing, it is a search
    that never happened. Asked behaviourally rather than by copying the
    upstream regex, and guarded by a test that stocks a Hebrew store and
    checks a record comes back through the daemon's own path.
    """
    return any(ch.isascii() and ch.isalnum() for ch in text)


@dataclass(frozen=True)
class _ForgetTextRefusal:
    """Why a text-route forget could not name exactly one record (``d10``)."""

    reason: str


def _normalised_fact(text: object) -> str:
    """One spelling for comparing two stored facts: NFC, collapsed whitespace.

    Speech arrives through a transcriber and a model, so the same sentence can
    come back with a different Unicode composition or a doubled space. Neither
    is a different fact — and neither is allowed to become a silent miss when
    the user asks for something to be forgotten.
    """
    if not isinstance(text, str):
        return ""
    return " ".join(unicodedata.normalize("NFC", text).split())


def _fallback_terms(text: str) -> list[str]:
    """The longest words of *text*, longest first, for a substring search."""
    words = [word.strip("?!.,;:\"'()[]{}<>") for word in text.split()]
    ranked = sorted({word for word in words if len(word) > 1}, key=len, reverse=True)
    return ranked[:_FALLBACK_TERMS]


def _operator_turn(turn: Any) -> bool:
    """A voice turn, or a typed turn whose words came from the page's chat or mic."""
    if isinstance(turn, _VoiceTurn):
        return turn.mesh_inbound is None
    return (
        isinstance(turn, _TextTurn)
        and turn.mesh_inbound is None
        and turn.run_via in (VIA_TYPED, VIA_RECORDED)
    )
