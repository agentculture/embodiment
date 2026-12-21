"""The spoken turn's vocabulary: constants, degradation codes, config, result and recorder.

Moved out of :mod:`embodiment.turn` unchanged so that module stays under the file-length cap;
:mod:`embodiment.turn` re-exports every name here.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from embodiment.contract import ContextPacket, ModelResponse
from embodiment.tools import tools_withheld

# ── configuration defaults ────────────────────────────────────────────────────

#: The lobes role name whose model answers a spoken turn. Configuration only:
#: this module resolves nothing and dials nothing — the host builds the seam.
ROLE_SENSES = "senses"

#: The base system prompt for a spoken turn, in Hebrew, because the reference
#: rig converses in Hebrew. It is a plain module constant so a host can swap it
#: on :class:`TurnConfig` without this module growing a branch.
SYSTEM_PROMPT = (
    "את גוון, בת שיחה קולית. את מקשיבה למה שנאמר ועונה בקול.\n"
    "עני בעברית, במשפטים קצרים וטבעיים לדיבור.\n"
    "כל מה שתכתבי ייאמר בקול רם: בלי סימוני עיצוב, בלי רשימות ובלי קוד.\n"
    "אם משהו לא ברור, בקשי הבהרה קצרה במקום לנחש."
)

#: Spoken when the turn produced nothing at all. Never an empty string.
FALLBACK_TEXT = "סליחה, לא הצלחתי לנסח תשובה כרגע."

#: Appended to partial prose when truncation is suspected.
TRUNCATION_SUFFIX = "— נקטעתי באמצע."


# ── the degradation vocabulary (C3) ───────────────────────────────────────────

#: The model returned a turn with no prose and no tool call.
DEGRADED_EMPTY_COMPLETION = "turn-empty-completion"
#: A completion reached the configured token ceiling — see the module docstring
#: on exactly what this proxy can and cannot tell.
DEGRADED_TRUNCATION_SUSPECTED = "turn-truncation-suspected"
#: The configured fallback was blank, so the built-in one was spoken.
DEGRADED_FALLBACK_BLANK = "turn-fallback-blank"
#: The model replied, but with nothing a synthesiser can voice.
DEGRADED_UNSPEAKABLE_COMPLETION = "turn-unspeakable-completion"
#: The step budget ran out with no prose to speak.
DEGRADED_BUDGET_EXHAUSTED = "turn-budget-exhausted"
#: The seam reported no token usage, so the ceiling proxy could not run.
DEGRADED_TRUNCATION_UNDETECTABLE = "turn-truncation-undetectable"
#: Tools were registered but the seam was never bound to them.
DEGRADED_TOOLS_UNBOUND = "turn-tools-unbound"
#: The injected seam (or the loop driving it) failed mid-turn.
DEGRADED_SEAM_ABORTED = "turn-seam-aborted"
#: Intake degraded; the operator's verbatim words still survived.
DEGRADED_PERCEPTION = "turn-perception-degraded"
#: Every step but the last asked for a tool, so the last went out with none: the
#: model had to answer from what the tools returned (t12/c8: Nemotron Bolt looped).
DEGRADED_FINAL_WITHOUT_TOOLS = "turn-final-step-without-tools"

#: Nothing is appended to that last call: the conversation's own language holds (an
#: English nudge pushed a Hebrew turn towards English, which the Hebrew-only voice
#: cannot speak; review of the 0.25.0 branch). Withholding the tools is the whole change.

#: Cap on one degradation's reason text, as every sibling lane caps its own.
_MAX_REASON_LEN = 500

#: Unicode general-category initials that carry speech: letters and numbers.
_SPEAKABLE_CATEGORIES = frozenset({"L", "N"})


def is_speakable(text: str) -> bool:
    """True iff *text* holds at least one letter or number — something to say.

    The gate's single definition of "not silence", and the one the never-silent
    sweep test asserts with, so the check and its guard cannot drift apart.

    ``str.strip()`` is not that check, which is how the defect this replaces got
    in: strip removes whitespace and nothing else, so a zero-width space, a
    no-break space, a BOM or a run of dots survived it and reached a TTS engine
    that then said nothing at all. A character counts here when its Unicode
    general category starts with ``L`` (any letter — Hebrew, Latin, anything)
    or ``N`` (any number). Punctuation, symbols, marks, separators and format
    characters do not: none of them is a word.

    It is a *predicate*, never a filter. Speakable text is spoken exactly as the
    model produced it — a zero-width space among real words is the model's
    output, not damage to repair.

    A non-string is unspeakable rather than an error: this runs on the last
    path before a voice, where raising would be the silence it exists to stop.
    """
    if not isinstance(text, str):
        return False
    return any(unicodedata.category(char)[0] in _SPEAKABLE_CATEGORIES for char in text)


@dataclass(frozen=True)
class TurnDegradation:
    """One recorded, host-visible turn degradation.

    Field-for-field a prefix of :class:`embodiment.loop.LoopDegradation`,
    :class:`embodiment.perception.PerceptionDegradation` and
    :class:`embodiment.tools.ToolDegradation`, so a host folds ONE shape.
    """

    code: str
    reason: str

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "reason": self.reason}


@dataclass(frozen=True)
class TurnConfig:
    """What a spoken turn runs under. Every field is a default, not a discovery.

    Args:
        role: the lobes role name whose model answers. Carried so a host and a
            trace agree on which mind spoke; never parsed, never resolved here.
        model: the model id, recorded onto the result's stats.
        engine: the seam label recorded onto the task and its stats.
        system_prompt: the base system prompt, before identity framing.
        max_tokens: the completion ceiling the host's seam is expected to
            request. This module puts nothing on a wire — it uses the number as
            the truncation proxy described in the module docstring. Generous by
            default: a truncated turn is silence. ``0`` or less is an explicit
            opt-out that disables the proxy and its uncheckable record together.
        max_steps: the loop's model-turn budget. Above one so a registered tool
            has room to run and be spoken about, while an empty registry still
            terminates in exactly one completion.
        fallback_text: spoken when the turn produced nothing. A blank or
            whitespace-only value is a misconfiguration: :data:`FALLBACK_TEXT`
            is spoken instead and :data:`DEGRADED_FALLBACK_BLANK` is recorded.
        truncation_suffix: appended to partial prose on a suspected truncation.
        identity: the resolved identity, or ``None``. ``None`` leaves the system
            prompt byte-identical to *system_prompt*.
        repo_path: the working path stamped onto the task.
    """

    role: str = ROLE_SENSES
    model: str = ""
    engine: str = "lobes"
    system_prompt: str = SYSTEM_PROMPT
    max_tokens: int = 16000
    max_steps: int = 8
    fallback_text: str = FALLBACK_TEXT
    truncation_suffix: str = TRUNCATION_SUFFIX
    identity: Optional[str] = None
    repo_path: str = "."


@dataclass(frozen=True)
class TurnResult:
    """What one spoken turn produced.

    :attr:`spoken` is never empty — that is the point of the whole module — with one
    exception the model has to ask for: :attr:`silence` is the reason when the turn
    ended in ``stay_silent`` (:mod:`embodiment.silence`), and then :attr:`spoken` is
    ``""``. It is ``None`` on every other turn.
    """

    spoken: str
    degradations: tuple[TurnDegradation, ...] = ()
    tool_calls: tuple[str, ...] = ()
    steps: int = 0
    exit_reason: str = ""
    packet: Optional[ContextPacket] = None
    silence: Optional[str] = None

    @property
    def degraded(self) -> bool:
        """True iff anything about this turn degraded."""
        return bool(self.degradations)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "spoken": self.spoken,
            "degradations": [d.to_dict() for d in self.degradations],
            "tool_calls": list(self.tool_calls),
            "steps": self.steps,
            "exit_reason": self.exit_reason,
        }
        if self.silence is not None:
            data["silence"] = self.silence  # only a chosen silence carries the key
        return data


@dataclass
class _Recorder:
    """Wraps the injected ``complete`` to keep every :class:`ModelResponse`.

    The loop hands a response to nobody but itself, and the truncation proxy
    needs ``completion_tokens``. Wrapping the seam is the only way to see them
    without touching ``loop.py`` — which stays byte-identical, and is tested to.

    It is a pass-through in every other respect: it calls, it appends, it
    returns. It catches nothing, so a seam failure still reaches the loop's own
    abort path exactly as an unwrapped seam would.
    """

    complete: Callable[[list[dict[str, Any]]], ModelResponse]
    responses: list[ModelResponse] = field(default_factory=list)
    #: The 1-based call sent without tools (the loop's last step), or 0 for none.
    final_step: int = 0
    final_used: bool = False

    def __call__(self, messages: list[dict[str, Any]]) -> ModelResponse:
        if self.final_step and len(self.responses) + 1 == self.final_step:
            self.final_used = True
            with tools_withheld():
                response = self.complete(messages)
        else:
            response = self.complete(messages)
        self.responses.append(response)
        return response

    def hit_ceiling(self, max_tokens: int) -> Optional[ModelResponse]:
        """The first response whose reported spend reached *max_tokens*, if any.

        ``completion_tokens`` of ``0`` means "not reported", never "spent
        nothing measurable" — a seam that reports no usage is unmeasurable here,
        and this returns ``None`` rather than guessing. That unmeasurability is
        itself recorded; see :meth:`usage_unreported`.
        """
        if max_tokens <= 0:
            return None
        for response in self.responses:
            if _spent(response) >= max_tokens:
                return response
        return None

    def usage_unreported(self) -> bool:
        """True iff any response that GENERATED something reported no usage.

        The ceiling proxy is the only truncation signal available, and a seam
        that reports no ``completion_tokens`` makes it inert. An inert detector
        that says nothing is a silent degradation — a host would read a clean
        :class:`TurnResult` and conclude the words were complete — so this is
        what :func:`turn` records instead.

        A completion that generated nothing at all is excluded: there was
        nothing to truncate, and the empty completion is already its own record.
        """
        return any(
            _spent(response) <= 0 and (response.content or response.tool_calls)
            for response in self.responses
        )


def _spent(response: ModelResponse) -> int:
    """Reported completion tokens; ``0`` means UNREPORTED, never measured-zero."""
    try:
        return int(getattr(response, "completion_tokens", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _short(reason: str) -> str:
    return str(reason)[:_MAX_REASON_LEN]
