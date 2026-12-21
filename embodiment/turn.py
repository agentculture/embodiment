"""One spoken turn — the user's transcribed words in, the words Gwen says out.

This is the turn engine of the background voice daemon: given the text a
listener transcribed, produce the text a voice will speak. It owns no audio, no
socket, no clock and no thread. The model seam arrives *injected* as a
``complete`` callable of exactly the shape :func:`embodiment.loop.run` already
expects, so nothing here dials a gateway and the tests drive it with plain
functions.

Built on the loop from day one, on purpose
-------------------------------------------
A spoken reply could be one completion and a ``return``. It is not. The turn is
driven through :func:`embodiment.loop.run` with a
:class:`~embodiment.tools.ToolRegistry` that happens to be **empty**, because
tool use and agent triggering must later arrive as *additions* rather than a
rewrite. Registering a tool changes what the registry holds; it does not change
one line of this module, and ``tests/test_turn.py`` proves that by registering
a fake tool and watching it execute through this same code path.

With nothing registered the arithmetic is the cheapest available: the model
answers in prose, the loop sees a turn that asked for no tool, and — with
:attr:`~embodiment.loop.LoopControls.max_continue_nudges` at zero and the forced
synthesis turn disarmed — exits at :data:`~embodiment.loop.EXIT_STOPPED` after
exactly **one** call to ``complete``. Both controls are set here rather than
left at their defaults precisely because those defaults are tuned for a coding
drive that is *supposed* to finish through a tool, and a conversation is not.

The verbatim invariant
----------------------
The text the model sees as the user turn is **exactly** the caller's input. It
is carried two ways, both structural: it becomes
:attr:`~embodiment.contract.Task.instruction` with every other prompt-shaping
field on the task left empty (so :func:`embodiment.loop.run`'s own
``_build_user_message`` returns it unchanged), and it goes through
:func:`embodiment.perception.perceive` into a
:class:`~embodiment.contract.ContextPacket` whose ``original`` field is
sacrosanct. No perception seam is dialled here: intake with no ``interpret``
callable is a clean, non-degraded packet and costs zero model calls.

Identity
--------
The system prompt is composed through :func:`embodiment.framing.frame_cortex`,
the **acting loop's** framer. With no identity configured that function returns
the base prompt *by name* — the same object, not a copy — so an unconfigured
daemon's prompt is byte-identical to :data:`SYSTEM_PROMPT`. That is the repo's
standing acceptance criterion and it is tested here as well as in
``tests/test_framing.py``.

What can and cannot be detected about truncation
--------------------------------------------------
:class:`~embodiment.contract.ModelResponse` carries no ``finish_reason``
(embodiment#37): a completion the server cut at the token ceiling and one the
model chose to end arrive at the loop as the same object. There is therefore no
exact test available, only a **proxy**, and it is named as one:

*Detected* — a completion whose reported ``completion_tokens`` reaches or
exceeds :attr:`TurnConfig.max_tokens`, i.e. a turn that ran into the ceiling
this config asked for. That is the truncation this daemon is actually able to
cause, which is why it is the one worth proxying.

*Not detected* — truncation by a server-side ceiling lower than
:attr:`TurnConfig.max_tokens` (the config is advisory: this module never puts
``max_tokens`` on a wire, the host's seam does); a cut by a stop sequence, a
content filter or a dropped connection that still returned prose. And the proxy
over-reports: a completion that *deliberately* ends on the exact token it was
capped at is indistinguishable from one that was cut, and is reported as
suspected truncation. Hence the degradation code
:data:`DEGRADED_TRUNCATION_SUSPECTED` — suspected, not measured.

*Not detectable, and SAID SO* — a seam that reports ``completion_tokens`` as
``0`` (or not at all) makes the proxy inert. A docstring saying "not detected"
is not a record: a host reading a clean :class:`TurnResult` would conclude the
words were complete, and if the rig's seam never reports usage the detector
would be dead with nobody the wiser. So a turn that generated something and
reported no usage records :data:`DEGRADED_TRUNCATION_UNDETECTABLE` — **once**,
whatever the turn's completion count, because the fact reported is a property of
the turn. It changes nothing about what is spoken.

The default :attr:`TurnConfig.max_tokens` is deliberately generous (16000) for
the reason ``0.13.0`` measured: a truncated turn is silence, and silence is the
worst failure mode a presence has. Setting it to ``0`` or less is an explicit
host opt-out that disables the ceiling check *and* its uncheckable record —
there is nothing to be uncheckable against.

Tools the model was never shown
--------------------------------
``complete`` is the one-argument seam the loop expects, so tool schemas can only
reach the wire if the host wrapped its seam with
:func:`embodiment.tools.bind_tools`. Forgetting that is the first mistake a tool
author makes and it produces a presence that *has* tools and silently never uses
them, so a non-empty registry whose seam is not bound to it (or is bound to a
different one) records :data:`DEGRADED_TOOLS_UNBOUND`. It is a record, not a
refusal: the turn still runs, because not speaking is worse than speaking
without tools. An empty registry records nothing either way.

Never silence, never a raise
-----------------------------
:func:`turn` does not raise. A seam that dies, a tool that explodes, an empty
completion and a suspected truncation all resolve the same way — a recorded
:class:`TurnDegradation` on the returned result (constraint C3: nothing degrades
silently) and a non-empty string to speak. :attr:`TurnResult.spoken` is never
empty, which is the one promise a voice presence cannot afford to break — and
it is enforced at ONE final point, :func:`_ensure_spoken`, rather than at each
rung.

The one exception is a silence the model CHOSE, by calling ``stay_silent(reason)``
(:mod:`embodiment.silence`, issue 90): that turn ends with :attr:`TurnResult.spoken`
``""``, :attr:`TurnResult.silence` holding the reason, no fallback and no degradation.
It is told apart from every failure below only by the call; no other ending passes.

"Not empty" is :func:`is_speakable` — at least one character whose Unicode
category starts with ``L`` or ``N``, so Hebrew, Latin and digits all count and
punctuation, whitespace and format characters do not. It is deliberately *not*
``.strip()``: strip removes whitespace and nothing else, so ``"​"``,
``"﻿"`` and ``"..."`` all passed it and reached a TTS engine that said
nothing. A host's :attr:`TurnConfig.fallback_text` of ``"   "`` (truthy in
Python, which is how the first version of this got in) and one of ``"..."`` are
equally silent and are treated the same.

An unspeakable configured fallback records :data:`DEGRADED_FALLBACK_BLANK`.
The predicate never *filters*: speakable text goes out exactly as the model
produced it, zero-width characters and all.

Having nothing to say has THREE distinct causes and they get three distinct
codes, because a host debugging them looks in three different places. All three
speak the fallback:

* :data:`DEGRADED_BUDGET_EXHAUSTED` — the model kept calling tools until
  ``max_steps`` ran out. A tool-surface and budget question, and it wins over
  the other two: an unvoiceable last turn is a symptom of the loop ending, not
  its cause.
* :data:`DEGRADED_UNSPEAKABLE_COMPLETION` — the model **did** answer, with
  ``"?"`` or ``"..."`` or an emoji or a stray ``U+FEFF``. A prompt question.
  The record carries the character count and a Unicode **category summary**
  (``"categories: Po x3"``, ``"So x1"``, ``"Cf x1"``) so a host can tell
  punctuation from an emoji from a format character — and deliberately **not**
  the text, because a degradation ledger is not a transcript. Calling this
  "empty" would send a host hunting an empty-output bug that does not exist.
* :data:`DEGRADED_EMPTY_COMPLETION` — the completion was empty or
  whitespace-only (NBSP included: it strips to nothing). A model or seam
  question.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from embodiment.contract import ContextPacket, ModelResponse, Task
from embodiment.framing import frame_cortex
from embodiment.loop import LoopAborted, LoopControls, LoopOutcome
from embodiment.loop import run as loop_run
from embodiment.perception import perceive
from embodiment.silence import chosen_silence
from embodiment.tools import BOUND_REGISTRY_ATTR, ToolRegistry
from embodiment.turn_speak import _degradation, _speak
from embodiment.turn_types import (
    DEGRADED_BUDGET_EXHAUSTED,
    DEGRADED_EMPTY_COMPLETION,
    DEGRADED_FALLBACK_BLANK,
    DEGRADED_FINAL_WITHOUT_TOOLS,
    DEGRADED_PERCEPTION,
    DEGRADED_SEAM_ABORTED,
    DEGRADED_TOOLS_UNBOUND,
    DEGRADED_TRUNCATION_SUSPECTED,
    DEGRADED_TRUNCATION_UNDETECTABLE,
    DEGRADED_UNSPEAKABLE_COMPLETION,
    FALLBACK_TEXT,
    ROLE_SENSES,
    SYSTEM_PROMPT,
    TRUNCATION_SUFFIX,
    TurnConfig,
    TurnDegradation,
    TurnResult,
    _Recorder,
    _short,
    is_speakable,
)

__all__ = [
    "SYSTEM_PROMPT",
    "FALLBACK_TEXT",
    "TRUNCATION_SUFFIX",
    "ROLE_SENSES",
    "DEGRADED_BUDGET_EXHAUSTED",
    "DEGRADED_EMPTY_COMPLETION",
    "DEGRADED_FALLBACK_BLANK",
    "DEGRADED_TOOLS_UNBOUND",
    "DEGRADED_UNSPEAKABLE_COMPLETION",
    "DEGRADED_TRUNCATION_UNDETECTABLE",
    "DEGRADED_TRUNCATION_SUSPECTED",
    "DEGRADED_SEAM_ABORTED",
    "DEGRADED_PERCEPTION",
    "DEGRADED_FINAL_WITHOUT_TOOLS",
    "is_speakable",
    "TurnConfig",
    "TurnDegradation",
    "TurnResult",
    "turn",
]


# ── the public entry point ────────────────────────────────────────────────────


def turn(
    text: str,
    complete: Callable[[list[dict[str, Any]]], ModelResponse],
    *,
    tools: Optional[ToolRegistry] = None,
    config: Optional[TurnConfig] = None,
) -> TurnResult:
    """Drive ONE spoken turn. Never raises; :attr:`TurnResult.spoken` is never empty,
    unless the model chose silence through ``stay_silent`` (:attr:`TurnResult.silence`).

    Args:
        text: the listener's transcription, used **verbatim**.
        complete: the injected model seam — one call, one model turn — of
            exactly the shape :func:`embodiment.loop.run` expects. Build it from
            a schema-aware seam with :func:`embodiment.tools.bind_tools`.
        tools: the tool surface. ``None`` — the default — is an empty
            :class:`~embodiment.tools.ToolRegistry`: no tool schema reaches the
            wire and the turn ends in one completion. A non-empty registry whose
            tools never reached *complete* is recorded, not refused; see
            :data:`DEGRADED_TOOLS_UNBOUND`.
        config: what the turn runs under; defaults to :class:`TurnConfig`.

    Returns:
        A :class:`TurnResult` carrying the words to speak, every degradation the
        turn recorded, the tools it called and the model turns it spent.
    """
    cfg = config or TurnConfig()
    registry = tools if tools is not None else ToolRegistry()
    degradations: list[TurnDegradation] = []

    _check_binding(complete, registry, degradations)
    packet = _perceive(text, degradations)
    task = Task.new(
        cfg.repo_path,
        text,
        engine=cfg.engine,
        context_packet=packet,
    )
    # The last step goes out without tools when there are tools to withhold and a
    # step before it to use them: the loop's budget is unchanged, but a model that
    # would call tools forever has to answer (t12/c8).
    final_step = cfg.max_steps if not registry.empty and cfg.max_steps >= 2 else 0
    recorder = _Recorder(complete=complete, final_step=final_step)

    outcome, aborted = _drive(recorder, task, registry, cfg)
    if aborted is not None:
        degradations.append(_degradation(DEGRADED_SEAM_ABORTED, aborted))
    if recorder.final_used:
        degradations.append(
            TurnDegradation(
                DEGRADED_FINAL_WITHOUT_TOOLS,
                f"steps 1-{final_step - 1} each asked for a tool; step {final_step} "
                "was sent without tools",
            )
        )

    degradations.extend(
        TurnDegradation(code=entry.code, reason=_short(entry.reason))
        for entry in (outcome.degradations if outcome is not None else [])
    )
    degradations.extend(
        TurnDegradation(code=entry.code, reason=_short(entry.reason))
        for entry in registry.degradations
    )

    # A chosen silence (issue 90) is the one ending the never-silent rule lets through:
    # the model asked for it by name, so no rung below runs and nothing is recorded.
    silence = chosen_silence(outcome) if aborted is None else None
    spoken = (
        "" if silence is not None else _speak(outcome, recorder, cfg, degradations, aborted=aborted)
    )
    return TurnResult(
        spoken=spoken,
        degradations=tuple(degradations),
        tool_calls=_tool_calls(outcome),
        steps=_model_turns(outcome),
        exit_reason=outcome.exit_reason if outcome is not None else "",
        packet=packet,
        silence=silence,
    )


# ── internals ─────────────────────────────────────────────────────────────────


def _check_binding(
    complete: Callable[[list[dict[str, Any]]], ModelResponse],
    registry: ToolRegistry,
    degradations: list[TurnDegradation],
) -> None:
    """Record a registry whose tools the model will never be shown.

    :func:`turn` takes the one-argument seam :func:`embodiment.loop.run`
    expects, so the schemas can only reach the wire if the host wrapped its
    seam with :func:`embodiment.tools.bind_tools`. Forgetting that produces a
    presence that *has* tools and never uses them, with nothing anywhere saying
    why — the exact silent degradation C3 forbids. So the wiring is checked,
    recorded, and otherwise left alone: the turn still runs, because refusing to
    speak is a worse failure than speaking without tools.

    An empty registry records nothing, bound or not: there is nothing the model
    was not shown.
    """
    if registry.empty:
        return
    bound = getattr(complete, BOUND_REGISTRY_ATTR, None)
    if bound is registry:
        return
    where = "bound to another registry" if isinstance(bound, ToolRegistry) else "not bound"
    degradations.append(
        TurnDegradation(
            DEGRADED_TOOLS_UNBOUND,
            _short(
                f"the registry holds {len(registry)} tool(s) the model was never "
                f"shown: the seam is {where}. Wrap it with tools.bind_tools("
                "seam, registry)."
            ),
        )
    )


def _perceive(text: str, degradations: list[TurnDegradation]) -> ContextPacket:
    """Intake the caller's words verbatim. :func:`perceive` never raises."""
    packet, record = perceive(text)
    if record.degraded:
        degradations.append(TurnDegradation(DEGRADED_PERCEPTION, "intake degraded"))
    return packet


def _controls() -> LoopControls:
    """The conversation's loop knobs — a single completion when no tool is used.

    ``max_continue_nudges=0`` because a prose turn IS the answer here, not a
    model trailing off mid-task; ``synthesis=False`` because the prose is
    already the summary and a second turn would only restate it;
    ``incompletion``/``write_intent`` off because a conversation changes no file
    and a "did not deliver" flag would be a false reading of a spoken reply.
    """
    return LoopControls(
        max_continue_nudges=0,
        synthesis=False,
        incompletion=False,
        write_intent=False,
    )


def _drive(
    recorder: _Recorder,
    task: Task,
    registry: ToolRegistry,
    cfg: TurnConfig,
) -> tuple[Optional[LoopOutcome], Optional[BaseException]]:
    """Run the loop; return ``(outcome_or_None, failure_or_None)``. Never raises."""
    system_prompt = frame_cortex(cfg.system_prompt, identity=cfg.identity)
    try:
        return (
            loop_run(
                recorder,
                task,
                executor=registry,
                max_steps=max(1, cfg.max_steps),
                system_prompt=system_prompt,
                controls=_controls(),
                model=cfg.model,
            ),
            None,
        )
    except LoopAborted as exc:
        # The loop finalized the partial work before re-raising, so the outcome
        # is usable: whatever the model managed to say is still speakable.
        return exc.outcome, exc
    except Exception as exc:  # noqa: BLE001  # recorded by the caller; a turn never raises
        # Not reachable through any path the loop documents — it contains its
        # own seam failures as LoopAborted. Recorded rather than swallowed
        # (constraint C3) so an unforeseen harness fault is visible to the host
        # instead of arriving as an unexplained fallback line.
        return None, exc


def _tool_calls(outcome: Optional[LoopOutcome]) -> tuple[str, ...]:
    """The tool names this turn called, in order."""
    if outcome is None:
        return ()
    return tuple(step.tool for step in outcome.result.steps)


def _model_turns(outcome: Optional[LoopOutcome]) -> int:
    """How many completions the turn spent."""
    return 0 if outcome is None else outcome.result.stats.model_turns
