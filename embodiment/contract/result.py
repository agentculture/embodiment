"""The task result shape (moved unchanged from :mod:`embodiment.contract`)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from embodiment.contract.base import _coerce_acceptance_outcomes
from embodiment.contract.context import SensesBlock, SubResult
from embodiment.contract.model import Usage, WorkStats
from embodiment.contract.task import IncompletionRecord, Step


@dataclass
class TaskResult:
    """The shape every model seam produces for a driven task.

    ``branch`` / ``pr_url`` are populated by a host's git/PR handoff and stay
    ``None`` for a host that has none. ``error`` is set only when
    ``status == ERROR``.
    """

    task_id: str
    status: str
    summary: str = ""
    changed_files: list[str] = field(default_factory=list)
    steps: list[Step] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    stats: WorkStats = field(default_factory=WorkStats)
    """Always-on per-work-item statistics (timing, tools used, bytes/chars
    produced). Sits beside ``usage`` (exact API token counts); together they make
    a work item's cost readable from the artifact. Unlike the optional keys this
    one is ALWAYS serialized (it is never empty for a real drive)."""
    artifacts_path: Optional[str] = None
    error: Optional[str] = None
    branch: Optional[str] = None
    pr_url: Optional[str] = None
    sub_results: list[SubResult] = field(default_factory=list)
    """Results of any sub-tasks delegated to nested child work items, in order;
    empty when this drive delegated nothing. The serialized key is OMITTED (not
    null) when the list is empty. Cost is nested-only — the parent ``usage`` is
    NOT summed with these children's."""
    command: Optional[str] = None
    """The command-template name that originated this task, or ``None`` for an
    ad-hoc instruction. Populated by the host's driver."""
    destination: Optional[str] = None
    """The goal-frame slug the work item aimed at, or ``None`` when no
    destination was set."""
    announcement: Optional[str] = None
    """The announcement text declared on arrival at the destination, or ``None``
    when no destination was set or no announcement was produced."""
    not_finished: bool = False
    """True iff the work item exhausted the step budget without calling
    ``finish`` AND without raising :class:`WorkAborted` (i.e. the model ran out
    of turns but the seam itself did not error). False on a clean finish, a
    no-tool-call terminating answer, or the aborted path. Set by the loop from
    its own return value; never inferred from ``stats.step_count`` (which counts
    tool calls, not model turns)."""
    stopped_without_finish: bool = False
    """True iff the work item ended on a **no-tool-call turn** and — even after
    the loop's one-shot finish nudge — never called ``finish``. The ``summary``
    then holds the model's trailing prose, so a caller must treat it as a
    *partial*, not an authoritative result. Orthogonal to ``not_finished`` (the
    step-budget case) and to the aborted path; a clean finish leaves both
    False."""
    role: Optional[str] = None
    """The typed-subagent role this work item ran as, or ``None`` for the default
    full-surface behavior. Omitted from ``to_dict`` when ``None``."""
    mode: Optional[str] = None
    """The driving mode this work item ran under, or ``None`` when no mode was
    selected. Set at the host's entry door, NOT by the seam/loop. Omitted from
    ``to_dict`` when ``None``."""
    acceptance_outcomes: Optional[list[dict[str, Any]]] = None
    """Per-``Task.acceptance``-criterion self-check outcomes, or ``None`` when
    the work item carried no acceptance criteria (no self-check ran). Each entry
    is a plain ``{"criterion": str, "met": bool, "evidence": str}`` record
    populated by the loop's bounded pre-finish self-check turn. These are
    ADVISORY only — they never flip ``status``; operator confirmation stays
    authoritative. Omitted from ``to_dict`` when ``None``; ``from_dict``
    tolerates malformed entries by dropping them rather than raising."""
    finish_recovered: Optional[str] = None
    """How the summary was recovered when the model's finish *transport* failed,
    or ``None`` when the finish arrived intact. ``"literal-markup"``: the model
    emitted its finish as literal tool-call text in message content and the loop
    re-parsed it as the finish payload. ``"thin-finish-synthesis"``: the finish
    carried only a headline after a read-heavy zero-write run, so one forced
    synthesis turn produced the real report. An honest degradation marker: a
    recovered report is diagnosable from the artifact, never silent."""
    memory: Optional[dict[str, Any]] = None
    """The memory exchange for this work item, or ``None`` when memory never
    armed (no store, no CLI, or disabled). A plain ``{"query", "recalled",
    "injected_chars", "lesson_recorded"}`` record: what was recalled and injected
    before work (token-capped and diagnosable from the artifact — a misleading
    memory is traceable, never silent) and whether the post-run lesson landed in
    the store. Omitted from ``to_dict`` when ``None``."""
    media: Optional[dict[str, Any]] = None
    """Delivery record for the task's media attachments, or ``None`` for an
    attachment-less run. Shape: ``{"attachments": [{"path", "status"}]}`` where
    ``status`` is ``"delivered"``, ``"dropped"``, ``"unknown"`` (no usage
    reported), or ``"bridged"`` — the token-contribution verdict, which proves
    the media ENTERED a prompt, never that the model *understood* it. Omitted
    from ``to_dict`` when ``None``."""
    senses: Optional[SensesBlock] = None
    """The perception record for this work item, or ``None`` when no perception
    seam ran (a plain cortex-only drive). A :class:`SensesBlock` of shape
    ``{mode, packet, records}`` where ``packet`` is the :class:`ContextPacket`
    the perception seam produced and ``records`` is the list of per-invocation
    :class:`SensesRecord`. Omitted from ``to_dict`` when ``None``. The packet's
    ``original`` text round-trips verbatim."""
    incompletion: Optional[IncompletionRecord] = None
    """Record of why a work item was incomplete, or ``None`` when the work item
    completed normally. An :class:`IncompletionRecord` of shape
    ``{reason, evidence, recommendation}``. Omitted from ``to_dict`` when
    ``None``."""
    continued_from: Optional[str] = None
    """The task id of the prior work item this run CONTINUES, or ``None`` for an
    ordinary run. Set by the host's continue path when the new Task was seeded
    from a persisted artifact's continuation record — one-way lineage (the old
    artifact is never mutated). Omitted from ``to_dict`` when ``None``."""

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "task_id": self.task_id,
            "status": self.status,
            "summary": self.summary,
            "changed_files": list(self.changed_files),
            "steps": [s.to_dict() for s in self.steps],
            "usage": self.usage.to_dict(),
            "stats": self.stats.to_dict(),
            "artifacts_path": self.artifacts_path,
            "error": self.error,
            "branch": self.branch,
            "pr_url": self.pr_url,
            "command": self.command,
            "not_finished": self.not_finished,
            "stopped_without_finish": self.stopped_without_finish,
        }
        # destination and announcement are OMITTED (not emitted as null) when
        # None. This preserves the smaller shape for the no-destination path.
        # It intentionally deviates from the convention used by
        # command/pr_url/etc. which always emit their key even as null.
        if self.destination is not None:
            d["destination"] = self.destination
        if self.announcement is not None:
            d["announcement"] = self.announcement
        # role gets the same omit-when-None treatment: a role-less work item
        # serializes byte-identically to the pre-role artifact (no extra key).
        if self.role is not None:
            d["role"] = self.role
        d.update(self._extra_fields_to_dict())
        # sub_results is OMITTED (not emitted as an empty list) when no sub-task
        # was delegated — mirroring the destination/announcement pattern above.
        if self.sub_results:
            d["sub_results"] = [s.to_dict() for s in self.sub_results]
        return d

    def _extra_fields_to_dict(self) -> dict[str, Any]:
        """The omit-when-None extras added after the destination convention —
        ``mode``, ``acceptance_outcomes``, ``finish_recovered``, ``memory``,
        ``media``, ``senses``, ``incompletion``, ``continued_from``.

        Split out of :meth:`to_dict` purely to hold its cognitive complexity
        under the analysis ceiling — pure extraction, no behavior change; the
        returned partial dict is merged into :meth:`to_dict`'s result in the
        SAME key order these are inserted in here.
        """
        extra: dict[str, Any] = {}
        if self.mode is not None:
            extra["mode"] = self.mode
        if self.acceptance_outcomes is not None:
            extra["acceptance_outcomes"] = [dict(entry) for entry in self.acceptance_outcomes]
        if self.finish_recovered is not None:
            extra["finish_recovered"] = self.finish_recovered
        if self.memory is not None:
            extra["memory"] = dict(self.memory)
        if self.media is not None:
            extra["media"] = {
                "attachments": [dict(entry) for entry in self.media.get("attachments", [])]
            }
        if self.senses is not None:
            extra["senses"] = self.senses.to_dict()
        if self.incompletion is not None:
            extra["incompletion"] = self.incompletion.to_dict()
        if self.continued_from is not None:
            extra["continued_from"] = self.continued_from
        return extra

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TaskResult":
        return cls(
            task_id=str(data["task_id"]),
            status=str(data["status"]),
            summary=str(data.get("summary", "")),
            changed_files=list(data.get("changed_files", [])),
            steps=[Step.from_dict(s) for s in data.get("steps", [])],
            usage=Usage.from_dict(data.get("usage", {})),
            stats=WorkStats.from_dict(data.get("stats", {})),
            artifacts_path=data.get("artifacts_path"),
            error=data.get("error"),
            branch=data.get("branch"),
            pr_url=data.get("pr_url"),
            sub_results=[SubResult.from_dict(s) for s in data.get("sub_results", [])],
            command=data.get("command"),
            destination=data.get("destination"),
            announcement=data.get("announcement"),
            not_finished=bool(data.get("not_finished", False)),
            stopped_without_finish=bool(data.get("stopped_without_finish", False)),
            role=data.get("role"),
            mode=data.get("mode"),
            acceptance_outcomes=_coerce_acceptance_outcomes(data.get("acceptance_outcomes")),
            finish_recovered=data.get("finish_recovered"),
            memory=data.get("memory") if isinstance(data.get("memory"), dict) else None,
            media=data.get("media") if isinstance(data.get("media"), dict) else None,
            senses=(
                SensesBlock.from_dict(data["senses"])
                if isinstance(data.get("senses"), dict)
                else None
            ),
            incompletion=(
                IncompletionRecord.from_dict(data["incompletion"])
                if isinstance(data.get("incompletion"), dict)
                else None
            ),
            continued_from=(
                str(data["continued_from"]) if data.get("continued_from") is not None else None
            ),
        )


class WorkAborted(Exception):
    """A model seam raised mid-loop; carries the partial result.

    The bounded loop catches the seam's exception, finalizes the partial
    :class:`TaskResult` (``status=error`` plus the ``steps`` / ``usage`` /
    ``changed_files`` accumulated so far) and raises this so the host can
    persist that partial artifact + non-empty trace before surfacing the error
    to the operator. The original exception is the ``__cause__``.
    """

    def __init__(self, result: TaskResult) -> None:
        super().__init__(result.error or "drive aborted")
        self.result = result
