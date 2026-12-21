"""How a spoken turn resolves its words: the rung ladder, the final gate and the reasons.

Moved out of :mod:`embodiment.turn` unchanged so that module stays under the file-length cap.
"""

from __future__ import annotations

import unicodedata
from collections import Counter
from typing import Optional

from embodiment.contract import NO_RESULT_PRODUCED
from embodiment.loop import EXIT_BUDGET, LoopAborted, LoopOutcome
from embodiment.safe_reason import describe_exception
from embodiment.turn_types import (
    DEGRADED_BUDGET_EXHAUSTED,
    DEGRADED_EMPTY_COMPLETION,
    DEGRADED_FALLBACK_BLANK,
    DEGRADED_TRUNCATION_SUSPECTED,
    DEGRADED_TRUNCATION_UNDETECTABLE,
    DEGRADED_UNSPEAKABLE_COMPLETION,
    FALLBACK_TEXT,
    TurnConfig,
    TurnDegradation,
    _Recorder,
    _short,
    is_speakable,
)


def _speak(
    outcome: Optional[LoopOutcome],
    recorder: _Recorder,
    cfg: TurnConfig,
    degradations: list[TurnDegradation],
    *,
    aborted: Optional[BaseException],
) -> str:
    """Resolve the words to speak, recording why when they are not the model's.

    Three rungs, in order: the model's prose (plus a truncation suffix when the
    ceiling was hit), the prose alone, or the configured fallback. The last two
    rungs each append a degradation, so a spoken fallback is never silent about
    being one.

    The truncation ladder has three states, not two: *suspected* (the ceiling
    was reached), *checked and clear* (usage was reported and stayed under it),
    and *uncheckable* (the seam reported no usage at all). Only the third is new
    to a reader, and it is the one that used to say nothing.

    Whatever the rungs resolve to passes through :func:`_ensure_spoken`, the ONE
    point at which the words are final.
    """
    return _ensure_spoken(
        _resolve(outcome, recorder, cfg, degradations, aborted=aborted), cfg, degradations
    )


def _resolve(
    outcome: Optional[LoopOutcome],
    recorder: _Recorder,
    cfg: TurnConfig,
    degradations: list[TurnDegradation],
    *,
    aborted: Optional[BaseException],
) -> str:
    """The rung ladder. Its answer is a candidate, not the final word."""
    raw = _raw_prose(outcome, recorder, aborted=aborted)
    prose = raw if is_speakable(raw) else ""
    ceiling = recorder.hit_ceiling(cfg.max_tokens)
    if ceiling is not None:
        degradations.append(
            TurnDegradation(
                DEGRADED_TRUNCATION_SUSPECTED,
                _short(
                    f"completion_tokens={ceiling.completion_tokens} reached "
                    f"max_tokens={cfg.max_tokens}; ModelResponse carries no "
                    "finish_reason (embodiment#37), so this is a proxy"
                ),
            )
        )
    elif cfg.max_tokens > 0 and recorder.usage_unreported():
        # ONE record per turn however many completions it made: the fact being
        # reported is "this turn's truncation could not be checked", which is a
        # property of the turn, not of each call.
        degradations.append(
            TurnDegradation(
                DEGRADED_TRUNCATION_UNDETECTABLE,
                _short(
                    "the seam reported no completion_tokens, so truncation "
                    f"against max_tokens={cfg.max_tokens} could not be checked; "
                    "ModelResponse carries no finish_reason (embodiment#37), so "
                    "there is no other signal available"
                ),
            )
        )
    if ceiling is not None and prose:
        return f"{prose} {cfg.truncation_suffix}".strip()
    if prose:
        return prose
    degradations.append(_no_prose(outcome, raw))
    return cfg.fallback_text


def _ensure_spoken(
    text: str,
    cfg: TurnConfig,
    degradations: list[TurnDegradation],
) -> str:
    """The ONE point where the words are final. Unspeakable in, fallback out.

    Every rung above is a *candidate*. This is the gate, and it is deliberately
    the only one: a check applied at the fallback lookup alone would still let
    silence through from a whitespace-only completion, a truncation whose
    partial prose is whitespace, or a blank
    :attr:`TurnConfig.truncation_suffix`. ``"   "`` is truthy in Python, which
    is precisely how the first version of this bug got in.

    The test is :func:`is_speakable`, not ``.strip()`` — strip removes
    whitespace and nothing else, so an invisible-only or punctuation-only
    string passed it and reached a voice that said nothing. A configured
    fallback of ``"..."`` is exactly as silent as a blank one and is treated
    the same.

    An unspeakable result is always a host misconfiguration by the time it
    reaches here, so it is recorded (constraint C3) rather than quietly
    repaired. Speakable text is returned untouched.
    """
    if is_speakable(text):
        return text
    unspeakable_config = not is_speakable(cfg.fallback_text)
    cause = (
        "the configured fallback_text carries no letter or number"
        if unspeakable_config
        else "the resolved text carried no letter or number"
    )
    degradations.append(
        TurnDegradation(
            DEGRADED_FALLBACK_BLANK,
            _short(f"{cause}, so the built-in fallback was spoken instead of silence"),
        )
    )
    return FALLBACK_TEXT


def _no_prose(outcome: Optional[LoopOutcome], raw: str) -> TurnDegradation:
    """Why this turn had nothing to say. Three causes, three codes.

    A host debugging them looks in three different places, so conflating any
    two sends the reader to the wrong file:

    * the **budget** ran out — the model kept calling tools and never answered;
      about the tool surface and ``max_steps``. It wins over the others, because
      an unvoiceable last turn is a symptom of the loop ending, not its cause.
    * the reply was **unvoiceable** — the model DID answer, with ``"?"`` or
      ``"..."`` or an emoji, and a synthesiser handed that says nothing. About
      the prompt. Calling this "empty" sends a host hunting an empty-output bug
      that does not exist.
    * the completion really was **empty** (or whitespace-only). About the model
      or the seam.
    """
    if outcome is not None and outcome.exit_reason == EXIT_BUDGET:
        return TurnDegradation(
            DEGRADED_BUDGET_EXHAUSTED,
            _short(
                f"the step budget ran out after {outcome.result.stats.model_turns} "
                f"model turn(s) and {len(outcome.result.steps)} tool call(s) with no "
                "prose to speak"
            ),
        )
    if raw:
        return TurnDegradation(
            DEGRADED_UNSPEAKABLE_COMPLETION,
            _short(
                f"the model replied with {len(raw)} character(s), none a letter or "
                f"number, so there was nothing to voice (categories: "
                f"{_category_summary(raw)})"
            ),
        )
    return TurnDegradation(DEGRADED_EMPTY_COMPLETION, "the turn produced no prose to speak")


def _prose(
    outcome: Optional[LoopOutcome],
    recorder: _Recorder,
    *,
    aborted: Optional[BaseException],
) -> str:
    """The model's own words, or ``""`` when the drive produced none to say.

    "None to say" is :func:`is_speakable`, so an invisible-only or
    punctuation-only completion is treated as no prose *here* rather than
    reaching the gate — which is what keeps :data:`DEGRADED_FALLBACK_BLANK` a
    fact about the host's configuration rather than about the model.

    What the model *did* send is not discarded: :func:`_raw_prose` keeps it so
    :func:`_no_prose` can tell an absent reply from an unvoiceable one.
    """
    raw = _raw_prose(outcome, recorder, aborted=aborted)
    return raw if is_speakable(raw) else ""


def _raw_prose(
    outcome: Optional[LoopOutcome],
    recorder: _Recorder,
    *,
    aborted: Optional[BaseException],
) -> str:
    """What the model last said, speakable or not, with surrounding space trimmed.

    On an aborted drive the loop stamps a diagnostic summary ("aborted after N
    step(s): …") onto the partial result. That string is for an operator's
    ledger, not for a speaker, so an abort reads the model's own recorded
    content instead — preferring the last *speakable* one, and falling back to
    the last non-empty one so an unvoiceable reply can still be classified.
    """
    if aborted is not None:
        said = [(r.content or "").strip() for r in recorder.responses]
        speakable = [text for text in said if is_speakable(text)]
        if speakable:
            return speakable[-1]
        return next((text for text in reversed(said) if text), "")
    if outcome is None:
        return ""
    summary = (outcome.result.summary or "").strip()
    return "" if summary == NO_RESULT_PRODUCED else summary


def _category_summary(text: str) -> str:
    """``"Po x3, So x1"`` — WHAT the model sent, never the text itself.

    A degradation ledger is not a transcript. The Unicode general categories
    and their counts are enough for a host to tell punctuation from an emoji
    from a stray format character, which is the whole diagnostic question, and
    they carry none of the model's output into the record.
    """
    counts = Counter(unicodedata.category(char) for char in text)
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return ", ".join(f"{category} x{count}" for category, count in ordered)


def _degradation(code: str, exc: BaseException) -> TurnDegradation:
    """Record a failure without recording what the user said.

    The seam is an HTTP client more often than not, and an HTTP client raising
    ``400 bad request: body=[…]`` puts the entire request — the system prompt
    and the user's turn — into its message. Interpolating that here put speech
    into this degradation's reason, and from there into the operational log
    (which promises transcript text never reaches it) and the dashboard event
    stream. :func:`~embodiment.safe_reason.describe_exception` builds the
    reason from structured facts instead and never reads the message.

    ``LoopAborted`` is unwrapped first: it is this package's own wrapper and
    naming it alone would hide the fault the operator is looking for, so the
    cause is described and the wrapper named around it.
    """
    cause = getattr(exc, "__cause__", None)
    if isinstance(exc, LoopAborted) and isinstance(cause, BaseException):
        return TurnDegradation(
            code=code, reason=_short(f"LoopAborted <- {describe_exception(cause)}")
        )
    return TurnDegradation(code=code, reason=_short(describe_exception(exc)))
