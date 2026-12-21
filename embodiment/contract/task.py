"""Work-item shapes: incompletion records, steps and the task (moved from `contract`)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Optional

from embodiment.contract.context import ContextPacket


@dataclass(frozen=True)
class IncompletionRecord:
    """Record of why a work item was incomplete.

    Fields
    ------
    reason:
        Human-readable explanation of why the work item did not complete.
    evidence:
        Supporting detail (e.g. last tool-call output, error text).
    recommendation:
        Suggested next step for the operator or a follow-up work item.
    """

    reason: str
    evidence: str
    recommendation: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "reason": self.reason,
            "evidence": self.evidence,
            "recommendation": self.recommendation,
        }

    @classmethod
    def from_dict(cls, data: Any) -> "IncompletionRecord":
        """Best-effort coercion: each field coerced to str, empty string on failure.

        Robust to a malformed payload (a non-dict, or an explicit ``null``
        field): a non-dict ``data`` yields an all-empty record, and
        ``data.get(...) or ""`` turns a ``None`` value into ``""`` rather than
        the string ``"None"``.
        """
        if not isinstance(data, dict):
            return cls("", "", "")
        return cls(
            reason=str(data.get("reason") or ""),
            evidence=str(data.get("evidence") or ""),
            recommendation=str(data.get("recommendation") or ""),
        )


@dataclass
class Step:
    """One iteration of the agentic tool-loop: a tool call and its result."""

    index: int
    tool: str
    arguments: dict[str, Any] = field(default_factory=dict)
    result: str = ""
    ok: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "tool": self.tool,
            "arguments": self.arguments,
            "result": self.result,
            "ok": self.ok,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Step":
        return cls(
            index=int(data["index"]),
            tool=str(data["tool"]),
            arguments=dict(data.get("arguments", {})),
            result=str(data.get("result", "")),
            ok=bool(data.get("ok", True)),
        )


@dataclass
class Task:
    """A unit of work handed to a model seam.

    ``engine`` names the seam to run it through (e.g. ``mock`` or
    ``vllm-openai``); swapping it is the only change needed to run the identical
    task on a different model.
    """

    id: str
    repo_path: str
    instruction: str
    context: str = ""
    constraints: list[str] = field(default_factory=list)
    engine: str = "mock"
    watch: bool = False
    """When True the work item is a *watchable flight*: the host arms a
    file-based flight-control plane so a pilot can read the live feed and inject
    ``stop``/``guidance`` directives. Default ``False`` is a strict no-op and is
    omitted from ``to_dict`` so an unwatched task serializes byte-identically."""
    goal: Optional[str] = None
    """The pre-execution goal for this work item — a one-line, human-readable
    statement of what "done" looks like, set before the loop runs. ``None`` is
    the default. Omitted from ``to_dict`` when ``None``."""
    acceptance: Optional[list[str]] = None
    """Machine-readable acceptance criteria for this work item — one short
    string per criterion. The loop's bounded pre-finish self-check turn
    evaluates these into ``TaskResult.acceptance_outcomes``; setting a goal
    without acceptance criteria is fine (no self-check runs). ``None`` is the
    default. Omitted from ``to_dict`` when ``None``."""
    attachments: Optional[list[dict[str, Any]]] = None
    """Optional media attachments for this work item — each entry is a
    ``{"path": str, "media_type": str}`` mapping (e.g. an image or audio file to
    route into a multimodal completion). ``None`` is the default. Omitted from
    ``to_dict`` when ``None``."""
    context_packet: Optional["ContextPacket"] = None
    """The perception seam's structured interpretation of this request, or
    ``None`` when no perception front door ran. A :class:`ContextPacket` whose
    ``original`` field preserves the operator's verbatim text. Omitted from
    ``to_dict`` when ``None``."""
    flight_repo_path: Optional[str] = None
    """The OPERATOR-repo path the flight-control plane is armed at, distinct
    from ``repo_path`` (the work CWD). Set on an isolated run so the flight
    feed/control live in the operator repo — reachable by an attached surface
    and surviving worktree cleanup — while the loop still executes in the
    throwaway worktree at ``repo_path``. ``None`` (the default) means "arm at
    ``repo_path``". Omitted from ``to_dict`` when ``None``."""

    @classmethod
    def new(
        cls,
        repo_path: str,
        instruction: str,
        *,
        engine: str = "mock",
        context: str = "",
        constraints: list[str] | None = None,
        watch: bool = False,
        goal: str | None = None,
        acceptance: list[str] | None = None,
        attachments: list[dict[str, Any]] | None = None,
        context_packet: Optional["ContextPacket"] = None,
        flight_repo_path: str | None = None,
    ) -> "Task":
        """Create a task with a fresh short id."""
        return cls(
            id=uuid.uuid4().hex[:12],
            repo_path=repo_path,
            instruction=instruction,
            engine=engine,
            context=context,
            constraints=list(constraints or []),
            watch=watch,
            goal=goal,
            acceptance=list(acceptance) if acceptance is not None else None,
            attachments=(
                [dict(entry) for entry in attachments] if attachments is not None else None
            ),
            context_packet=context_packet,
            flight_repo_path=flight_repo_path,
        )

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "repo_path": self.repo_path,
            "instruction": self.instruction,
            "context": self.context,
            "constraints": list(self.constraints),
            "engine": self.engine,
        }
        # Omit when False so an unwatched task serializes byte-identically.
        if self.watch:
            data["watch"] = True
        # goal/acceptance get the same omit-when-None treatment: a task authored
        # without them serializes byte-identically.
        if self.goal is not None:
            data["goal"] = self.goal
        if self.acceptance is not None:
            data["acceptance"] = list(self.acceptance)
        if self.attachments is not None:
            data["attachments"] = [dict(entry) for entry in self.attachments]
        if self.context_packet is not None:
            data["context_packet"] = self.context_packet.to_dict()
        if self.flight_repo_path is not None:
            data["flight_repo_path"] = self.flight_repo_path
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Task":
        raw_acceptance = data.get("acceptance")
        # Only a list-shaped payload is acceptance criteria: a bare string would
        # explode into per-character "criteria" via list() and corrupt the loop's
        # acceptance self-check. Malformed shapes degrade to None.
        acceptance = (
            [str(criterion) for criterion in raw_acceptance]
            if isinstance(raw_acceptance, list)
            else None
        )
        raw_attachments = data.get("attachments")
        # Only a list of dict-shaped entries is a valid attachments payload: a
        # bare string would explode into per-character entries via list(), and a
        # bare dict has no list shape at all. A non-dict entry anywhere in the
        # list has no "path"/"media_type" to coerce, so the whole payload
        # degrades to None rather than partially dropping entries.
        attachments = (
            [
                {
                    "path": str(entry.get("path", "")),
                    "media_type": str(entry.get("media_type", "")),
                }
                for entry in raw_attachments
            ]
            if isinstance(raw_attachments, list)
            and all(isinstance(entry, dict) for entry in raw_attachments)
            else None
        )
        # Only a mapping is a valid context_packet: a bare string / list has no
        # packet shape to coerce, so it degrades to None rather than raising.
        raw_packet = data.get("context_packet")
        context_packet = (
            ContextPacket.from_dict(raw_packet) if isinstance(raw_packet, dict) else None
        )
        return cls(
            id=str(data["id"]),
            repo_path=str(data["repo_path"]),
            instruction=str(data["instruction"]),
            context=str(data.get("context", "")),
            constraints=list(data.get("constraints", [])),
            engine=str(data.get("engine", "mock")),
            watch=bool(data.get("watch", False)),
            goal=data.get("goal"),
            acceptance=acceptance,
            attachments=attachments,
            context_packet=context_packet,
            flight_repo_path=(
                str(data["flight_repo_path"]) if data.get("flight_repo_path") is not None else None
            ),
        )
