"""embodiment.daemon.app.turn_helpers, split out of :mod:`embodiment.daemon.app`.

Module-level helpers the daemon app's turns call: the prompt it composes, the logged
fields, the action traces, and how a reply is read after a tool round.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from embodiment import mesh_tools
from embodiment import silence as silence_module
from embodiment.daemon.app.http import TextModelUnavailable
from embodiment.daemon.app.lanes import (
    _MESH_DOWN_STATES,
    WINDOW_ACTIONS_PREFIX,
    WINDOW_DERIVED_NOTE,
)
from embodiment.daemon.app.models import ORIGINAL_ARGUMENTS, ORIGINAL_FIELD, VOICE_GATE_FIELD
from embodiment.daemon.app.names import WINDOW_HEADER
from embodiment.daemon.app.prompts import (
    CONVERSATIONS_TOOL_PROMPT,
    FALLBACK_TEXT_EN,
    LIBRARY_TOOL_PROMPT,
    REMEMBER_TOOL_PROMPT,
    TODOS_TOOL_PROMPT,
)
from embodiment.daemon.app.turns import (
    FOLLOW_UP_INSTRUCTION,
    REMAINDER_INSTRUCTION,
    RESTART_INSTRUCTION,
    SPOKEN_HEADER,
    _ChatTarget,
    _normalised_fact,
    _Translation,
)
from embodiment.daemon.recall_events import (
    PURPOSE_FOLLOW_UP,
    PURPOSE_REMAINDER,
    PURPOSE_REPLY,
    PURPOSE_RESTART,
    CompletionRequest,
)
from embodiment.mesh_client import MeshMessage
from embodiment.persona_prompt import english_tool_prompts, tool_prompt_language
from embodiment.personas import Persona
from embodiment.session import ACTIONS_FIELD, PERSONA_FIELD
from embodiment.session import STARTED_BY_FIELD as SESSION_STARTED_BY_FIELD
from embodiment.tools import BOUND_REGISTRY_ATTR, ToolSpec
from embodiment.translate import OriginalText, bind_original
from embodiment.turn import FALLBACK_TEXT, TurnResult
from embodiment.voice import split_sentences


def _as_seam(complete: Callable[..., Any]) -> Callable[..., Any]:
    """Accept both seam shapes: ``seam(messages, tools=...)`` and ``f(messages)``."""

    def seam(messages: list[dict[str, Any]], tools: Any = None) -> Any:
        try:
            return complete(messages, tools=tools)
        except TypeError:
            return complete(messages)

    return seam


def _compose_prompt(
    base: str,
    window: list[dict[str, str]],
    recalled: str,
    tool_prompt: str = "",
    clock: str = "",
    continuation: str = "",
) -> str:
    """The system prompt for ONE turn: base, clock, tools, the window, then recall.

    *continuation* (t16) is set only for a remainder, restart or follow-up
    completion: fixed instruction text plus what Gwen already said. Empty —
    every first reply — leaves the prompt byte-identical to before.

    Recall enters here and nowhere else — :func:`embodiment.memory.render_recalled`
    has already attributed and fenced it as data. It never enters the user text,
    because that text is the caller's own words, verbatim (the verbatim invariant).

    *clock* is :func:`clock_line`'s one line, or empty when the clock failed
    (recorded by the caller). It says what time it is, never who is speaking.
    """
    parts = [base]
    if clock:
        parts.append(clock)
    if tool_prompt:
        # Fixed text, identical for every caller and every identity, so the
        # absent-identity byte-identity rule is untouched: this says what the
        # model may DO, never who it is.
        parts.append(tool_prompt)
    if window:
        lines = [WINDOW_HEADER]
        for message in window:
            role = str(message.get("role", ""))
            content = str(message.get("content", ""))
            lines.append(f"{role}: {content}")
            actions = message.get(ACTIONS_FIELD)
            if actions:  # what that turn DID; absent, the prompt is byte-identical
                lines.append(WINDOW_ACTIONS_PREFIX + "; ".join(map(str, actions)) + "]")
            if message.get(SESSION_STARTED_BY_FIELD):  # Gwen's paraphrase of an arrival
                lines.append(WINDOW_DERIVED_NOTE)
        parts.append("\n".join(lines))
    if continuation:
        parts.append(continuation)
    if recalled:
        parts.append(recalled)
    return "\n\n".join(parts)


def _tool_prompts(persona: Persona) -> dict[str, str]:
    """The four tool prompts in *persona*'s prompt language (t11).

    Hebrew is this module's own constants, so the built-in persona's tool text is
    byte-identical to before; English is :func:`english_tool_prompts`.
    """
    if tool_prompt_language(persona) == "he":
        return {
            "REMEMBER": REMEMBER_TOOL_PROMPT,
            "LIBRARY": LIBRARY_TOOL_PROMPT,
            "CONVERSATIONS": CONVERSATIONS_TOOL_PROMPT,
            "TODOS": TODOS_TOOL_PROMPT,
        }
    return english_tool_prompts(persona)


def _spoken_cut(text: str) -> Optional[tuple[int, int]]:
    """``(characters spoken, characters in the reply)`` when the voice's caps cut
    *text*, else ``None``. The voice turn splits with :func:`split_sentences`'
    defaults; the same split with no caps says what the caps dropped."""
    stripped = text.strip()
    capped = split_sentences(stripped)
    whole = split_sentences(stripped, max_reply_chars=len(stripped), max_sentences=len(stripped))
    said, total = sum(map(len, capped)), sum(map(len, whole))
    return (said, total) if said < total else None


def _logged_persona(path: Any) -> Optional[str]:
    """The persona id of the newest assistant record in a transcript log, or None.

    How a continued conversation gets its persona back (d5, t11). An unreadable
    log, or one written before personas, names none — the caller's default holds.
    """
    return _logged_field(path, PERSONA_FIELD)


def _logged_field(path: Any, name: str) -> Optional[str]:
    """*name* on the newest assistant record that carries it as text, or None.

    The persona (t11) and the chat role (t12) come back on continue through here.
    """
    if not path:
        return None
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("role") == "assistant":
            value = row.get(name)
            if isinstance(value, str) and value:
                return value
    return None


def _mesh_addressed(message: MeshMessage) -> bool:
    """Whether an inbound message is someone talking TO Gwen, so it earns a turn.

    Addressed (a DM, or a line starting with her nick) and not from a ``system-`` nick,
    which agentirc reserves for the server itself. A notice that only names her is not a
    turn (t19 live, 2026-10-31: she answered three join notices on #general).
    """
    return bool(getattr(message, "addressed", False)) and not message.sender.lower().startswith(
        "system-"
    )


def _mesh_health_of(state: str) -> Optional[str]:
    """``"up"`` for a registered client, ``"down"`` for a down state, else ``None``."""
    if state == "registered":
        return "up"
    if state in _MESH_DOWN_STATES:
        return "down"
    return None


def _matching_ids(records: list[Any], wanted: str) -> list[str]:
    """Ids of the records whose text, or kept original (``metadata.original``), is
    exactly *wanted* once normalised (d10; operator, 2026-10-31)."""
    found: list[str] = []
    for record in records:
        if not isinstance(record, dict):
            continue
        identifier = record.get("id")
        if not isinstance(identifier, str) or not identifier:
            continue
        meta = record.get("metadata")
        original = meta.get(ORIGINAL_FIELD) if isinstance(meta, dict) else None
        if wanted in (_normalised_fact(record.get("text")), _normalised_fact(original)):
            found.append(identifier)
    return found


def _with_original(spec: ToolSpec, pinned: OriginalText) -> ToolSpec:
    """*spec* with :func:`bind_original` over its :data:`ORIGINAL_ARGUMENTS` (t13).

    A tool not named there is returned unchanged. The registry calls ``fn(**args)``
    and :func:`bind_original` wraps an ``executor(args)``, so the two are adapted here.
    """
    keys = ORIGINAL_ARGUMENTS.get(spec.name)
    if not keys:
        return spec
    inner = spec.fn
    bound = bind_original(lambda arguments: inner(**arguments), pinned, keys=keys)

    def fn(**arguments: Any) -> Any:
        return bound(arguments)

    return ToolSpec(
        name=spec.name,
        parameters=spec.parameters,
        fn=fn,
        description=spec.description,
        finishes=spec.finishes,
        codes=spec.codes,
    )


def _note_actions(turn: Any, tool_calls: Iterable[str]) -> None:
    """Add this completion's tool calls to *turn*'s action labels. ``ask_culture`` is
    labelled by the poster when it really posted; called without a post, it says so."""
    for name in tool_calls:
        if name == mesh_tools.ASK_TOOL:
            label = "" if turn.mesh_posts else "ask_culture was called; nothing was sent"
        else:
            label = f"used {name}"
        if label and label not in turn.actions:
            turn.actions.append(label)


def _actions_trace(turn: Any) -> dict[str, Any]:
    """An assistant record's ACTIONS_FIELD (what the turn did), or nothing."""
    actions = list(getattr(turn, "actions", None) or [])
    return {ACTIONS_FIELD: actions} if actions else {}


def _target_trace(
    target: Optional[_ChatTarget], translation: Optional[_Translation] = None
) -> dict[str, Any]:
    """An assistant record's role/model/host fields (plus the gate when one held, and
    the translator and both latencies when the turn was translated, t13)."""
    if target is None:
        return {}
    trace = target.trace()
    if target.gate is not None:
        trace[VOICE_GATE_FIELD] = target.gate
    if translation is not None:
        trace.update(translation.trace())
    return trace


def _stop_after_refusal(
    complete: Callable[..., Any],
) -> tuple[Callable[..., Any], list[TextModelUnavailable]]:
    """*complete*, and a box that holds the chosen role's refusal once it comes.

    After a refusal every further call re-raises it WITHOUT reaching the seam, so a
    loop that finalizes or a ladder that retries cannot send a second request.
    """
    refused: list[TextModelUnavailable] = []

    def guarded(messages: Any, *args: Any, **kwargs: Any) -> Any:
        if refused:
            raise refused[0]
        try:
            return complete(messages, *args, **kwargs)
        except TextModelUnavailable as exc:
            refused.append(exc)
            raise

    registry = getattr(complete, BOUND_REGISTRY_ATTR, None)
    if registry is not None:
        setattr(guarded, BOUND_REGISTRY_ATTR, registry)
    return guarded, refused


def _no_playback() -> None:
    """A typed turn's ``stop_playback``: there is no speaker to stop."""


def _nobody_holds_the_page() -> bool:
    """A typed turn's ``floor_held``: nobody can talk over a chat page."""
    return False


def _whole_message(text: str) -> list[str]:
    """A typed turn's ``split``: the whole message is ONE unit, so a late memory
    is one later chat message, never a reply spliced sentence by sentence."""
    return [text] if isinstance(text, str) and text.strip() else []


def _continuation(request: CompletionRequest) -> str:
    """The prompt section a non-first completion carries: what was said, and why."""
    instruction = {
        PURPOSE_REMAINDER: REMAINDER_INSTRUCTION,
        PURPOSE_RESTART: RESTART_INSTRUCTION,
        PURPOSE_FOLLOW_UP: FOLLOW_UP_INSTRUCTION,
    }.get(request.purpose, "")
    if not instruction and not request.spoken:
        return ""
    lines = [SPOKEN_HEADER, *(f"- {sentence}" for sentence in request.spoken)]
    if instruction:
        lines.append(instruction)
    return "\n".join(lines)


def _replay_after_tool_round(first_text: str, request: CompletionRequest) -> str:
    """A turn that already took a tool round is never regenerated.

    The tool's effect is done (a record written or archived) and the reply is
    the confirmation that licenses it; running the turn again would run the
    tool again. So a memory that lands afterwards gets the SAME words: the
    whole reply before anything was spoken, the unspoken rest of it mid-reply,
    and nothing for a restart (the reply stands). BackgroundRecall still counts
    the arrival — and a "regeneration" that changed no word.
    """
    if request.purpose == PURPOSE_REPLY:
        return first_text
    if request.purpose == PURPOSE_REMAINDER:
        return " ".join(split_sentences(first_text)[len(request.spoken) :])
    return ""


def _answered(result: TurnResult, refused: bool) -> bool:
    """A completion answered in its own words: prose, no refusal, no fixed fallback."""
    spoken = (result.spoken or "").strip()
    return bool(spoken) and not refused and spoken not in (FALLBACK_TEXT, FALLBACK_TEXT_EN)


def _voice_final(final_text: str, outcome: Any) -> str:
    """A voice turn's last words: ``""`` for a chosen silence (issue 90), else what was
    said, else the never-silent fallback."""
    if getattr(outcome, "silent", False):
        return ""
    return final_text or " ".join(outcome.spoken) or FALLBACK_TEXT


def _reply_text(result: TurnResult) -> str:
    """*result*'s words for a ``-> str`` seam: a chosen silence as its marker."""
    return silence_module.SilentReply() if result.silence is not None else result.spoken


def _fell_back(result: TurnResult) -> bool:
    """True when the turn path produced nothing of its own (never-silent fallback)."""
    return result.spoken == FALLBACK_TEXT and result.degraded
