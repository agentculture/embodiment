"""The loop's hook firing and message shaping (moved unchanged from `loop`)."""

from __future__ import annotations

import json
from typing import Any, Optional

from embodiment.contract import ModelResponse, Task
from embodiment.loop.constants import (
    _FINISH_MARKER,
    _SUMMARY_CLOSE,
    _SUMMARY_OPEN,
    DECISION_DENY,
    DEGRADED_ATTACHMENT,
    DEGRADED_HOOK_ERROR,
    DEGRADED_TOOL_ARGUMENTS,
    EVENT_PRE_TOOL,
)
from embodiment.loop.seams import HookDecision, HookEvent, HookFiring
from embodiment.loop.work import _degrade, _observe, _Work
from embodiment.media import build_part

# ── hook firing ───────────────────────────────────────────────────────────────


def _normalize_decisions(reply: Any) -> list[HookDecision]:
    """Accept ``None``, one decision, or a sequence of them; drop anything else."""
    if reply is None:
        return []
    if isinstance(reply, HookDecision):
        return [reply]
    if isinstance(reply, (str, bytes, dict)):
        return []
    try:
        items = list(reply)
    except TypeError:
        return []
    return [item for item in items if isinstance(item, HookDecision)]


def _fire_hooks(
    ctx: _Work,
    *,
    event: str,
    tool: Optional[str] = None,
    arguments: Optional[dict[str, Any]] = None,
) -> Optional[HookDecision]:
    """Run the injected hook runner for *event*; record a firing per decision.

    Returns the first control-bearing decision seen, or ``None``. Only the
    ``pre_tool`` caller acts on that return — for ``task_start`` / ``post_tool``
    / ``finish`` the caller discards it, which is what makes those three
    observe-only. ``allow`` / ``observe`` are recorded but never decisive, so
    the scan continues past them and the full sequence reaches the ledger.

    A hook runner that raises fails CLOSED: the failure is recorded as a deny
    firing plus a degradation, never propagated — a crashing hook cannot abort
    the work item, and on an observe-only event the deny is inert.
    """
    if ctx.hooks is None:
        return None
    payload = HookEvent(
        event=event,
        task=ctx.task,
        tool=tool,
        arguments=arguments,
        step_index=len(ctx.result.steps),
    )
    try:
        decisions = _normalize_decisions(ctx.hooks(payload))
    except Exception as exc:  # fail closed, never propagate
        reason = f"hook error: {type(exc).__name__}: {exc}"
        _degrade(ctx, DEGRADED_HOOK_ERROR, f"{event}: {reason}")
        decisions = [HookDecision(decision=DECISION_DENY, reason=reason)]

    decisive: Optional[HookDecision] = None
    for decision in decisions:
        ctx.firings.append(
            HookFiring(
                event=event,
                tool=tool,
                source=decision.source,
                decision=decision.decision,
                exit_code=decision.exit_code,
                reason=decision.reason,
            )
        )
        _observe(ctx, "hook", decision.decision, event=event, tool=tool, source=decision.source)
        if decisive is None and decision.control_bearing:
            decisive = decision
            # A decisive pre_tool verdict short-circuits the rest of the chain.
            if event == EVENT_PRE_TOOL:
                break
    return decisive


# ── message shaping ───────────────────────────────────────────────────────────


def _arguments_json(ctx: _Work, tool_name: str, arguments: Any) -> str:
    """OpenAI wire format wants ``function.arguments`` as a JSON *string*.

    The loop carries arguments as dicts for execution; serialize only on the way
    back into the message list so strict servers accept replayed turns.
    ``ToolCall.arguments`` is typed ``dict[str, Any]`` and nothing upstream
    constrains its VALUES to JSON-serializable primitives — a seam-supplied
    ``Path``, ``set``, or other custom object reaching here must not abort the
    drive (constraint C3: a presence layer that fails loudly into an app's main
    path is worse than none).

    Never raises. ``default=str`` renders every leaf into valid JSON without
    dropping it, and the substitution is recorded as a degradation (see
    :data:`DEGRADED_TOOL_ARGUMENTS`) so the operator can see the seam handed
    back something odd. If even ``default=str`` cannot finish — a pathological
    ``__str__`` that itself raises — the last resort names only the tool and
    the argument value's type, a call that cannot itself fail.
    """
    if isinstance(arguments, str):
        return arguments
    try:
        return json.dumps(arguments, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        _degrade(
            ctx,
            DEGRADED_TOOL_ARGUMENTS,
            f"tool '{tool_name}' arguments not JSON-serializable, coerced: "
            f"{type(exc).__name__}: {exc}",
        )
    try:
        return json.dumps(arguments, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001  # default=str runs arbitrary __str__; must not abort
        return json.dumps(
            {"_unserializable_arguments": f"{tool_name}: {type(arguments).__name__} instance"},
            ensure_ascii=False,
        )


def _assistant_message(ctx: _Work, resp: ModelResponse) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": resp.content,
        "tool_calls": [
            {
                "id": tc.id,
                "type": "function",
                "function": {
                    "name": tc.name,
                    "arguments": _arguments_json(ctx, tc.name, tc.arguments),
                },
            }
            for tc in resp.tool_calls
        ],
    }


def _tool_message(call_id: str, content: str) -> dict[str, Any]:
    return {"role": "tool", "tool_call_id": call_id, "content": content}


def _build_user_message(task: Task) -> str:
    """Compose the first user turn from instruction + context/constraints/goal."""
    user = task.instruction
    if task.context:
        user += f"\n\nContext:\n{task.context}"
    if task.constraints:
        user += "\n\nConstraints:\n" + "\n".join(f"- {c}" for c in task.constraints)
    if task.goal:
        user += f"\n\nGoal:\n{task.goal}"
    if task.acceptance:
        user += (
            "\n\nAcceptance criteria (the work is done when each of these holds):\n"
            + "\n".join(f"- {c}" for c in task.acceptance)
        )
    return user


def _build_initial_content(ctx: _Work) -> str | list[dict[str, Any]]:
    """The first user turn: a plain string, or content parts when media is attached.

    With no attachments this returns the string UNCHANGED — downstream
    string-assuming code (windowing, markup re-parse) must never meet a surprise
    list on an attachment-less run. An attachment that became unreadable between
    the host's validation and here degrades to a text placeholder naming the
    path and records a degradation: a broken attachment must never abort a run,
    and must never vanish quietly either.
    """
    text = _build_user_message(ctx.task)
    if not ctx.task.attachments:
        return text
    parts: list[dict[str, Any]] = [{"type": "text", "text": text}]
    for attachment in ctx.task.attachments:
        try:
            parts.append(build_part(attachment))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            path = attachment.get("path", "?") if isinstance(attachment, dict) else "?"
            parts.append({"type": "text", "text": f"[attachment {path} unreadable: {exc}]"})
            _degrade(ctx, DEGRADED_ATTACHMENT, f"{path}: {type(exc).__name__}: {exc}")
    return parts


def _parse_literal_finish(content: str) -> Optional[str]:
    """Recover a finish summary from literal tool-call markup in message content.

    Returns the summary text, or ``None`` when the content is ordinary prose
    (the cheap substring guards keep the scan off the hot path).
    """
    marker = content.find(_FINISH_MARKER)
    if marker == -1:
        return None
    start = content.find(_SUMMARY_OPEN, marker)
    if start == -1:
        return None
    start += len(_SUMMARY_OPEN)
    end = content.find(_SUMMARY_CLOSE, start)
    if end == -1:
        return None
    return content[start:end].strip() or None
