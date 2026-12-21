"""The presence engine's muse handling: pulling, draining and degrading a muse.

A mixin of :class:`embodiment.presence_engine.PresenceEngine`; methods moved unchanged.
"""

from __future__ import annotations

from typing import Any, Optional

from embodiment.contract import SensesRecord
from embodiment.presence_engine.constants import (
    _MAX_DETAIL_LEN,
    _MUSE_DEGRADED_NOTICE,
    SOURCE_MUSE,
    TURN_RELAY,
    TURN_UPDATE,
    _chat_kind,
)
from embodiment.presence_engine.shapes import BoundaryContext, MuseComment, PresenceTurn, _collect


class _PresenceMuse:
    """The muse methods of :class:`~embodiment.presence_engine.PresenceEngine`."""

    def _muse_turns(self, kind: str, *, operator_input: Optional[str] = None) -> list[PresenceTurn]:
        """Ask the muse about a boundary it is the only reason to build."""
        if self._muse is None:
            return []
        return self._muse_turns_for(self._boundary(kind, operator_input=operator_input))

    def _muse_turns_for(
        self, boundary: BoundaryContext, *, consider: bool = True
    ) -> list[PresenceTurn]:
        """Offer the boundary to the seam, collect what is ready, and record it.

        Two non-blocking calls and a health probe — never a wait. A drain that
        comes back empty is the NORMAL case under deviation d1 (the muse is
        still thinking, elsewhere), so it is recorded as a completed, healthy
        invocation, exactly as a silent pull seam was under t7.

        ``consider=False`` collects without offering. It exists for exactly one
        caller — :meth:`on_terminal_boundary` — because a session started on the
        loop's last boundary has no later boundary to be delivered at and
        strands by construction (issue #17). It is therefore also how this
        method knows the drain is the drive's last one, which
        :func:`_collect` passes on to a seam that can record its final
        delivery. The health probe is unchanged: a terminal beat still records
        its invocation and still degrades visibly.
        """
        muse = self._muse
        if muse is None:
            return []
        # ``consider=False`` has exactly one caller, and it is the terminal beat.
        terminal = not consider
        try:
            if consider:
                muse.consider(boundary)
            drained = _collect(muse, step_count=boundary.step_count, terminal=terminal)
            reason = muse.degradation()
        except Exception as exc:  # a failing muse degrades, never aborts
            self._latch_degradation(boundary.kind, exc)
            return []
        comments = list(drained) if isinstance(drained, (list, tuple)) else []
        self._record_drain(boundary.kind, comments)
        if reason:
            # Its last words still land this beat; the notice follows them.
            self._latch_degradation(boundary.kind, reason)
        turns: list[PresenceTurn] = []
        for comment in comments:
            turns.extend(self._comment_turns(boundary, comment))
        return turns

    def _record_drain(self, kind: str, comments: list[MuseComment]) -> None:
        """One record per drained comment; one for a drain that came back empty."""
        point = f"muse:{kind}"
        if not comments:
            self._records.append(SensesRecord(point=point, degraded=False))
            return
        for comment in comments:
            self._records.append(
                SensesRecord(
                    point=point,
                    latency=getattr(comment, "latency", None),
                    tokens=getattr(comment, "tokens", None),
                    degraded=False,
                )
            )

    def _comment_turns(self, boundary: BoundaryContext, comment: MuseComment) -> list[PresenceTurn]:
        """Turn one muse comment into turns — narration, then advisory guidance."""
        turns: list[PresenceTurn] = []
        chat_kind = _chat_kind(boundary.kind)
        text = (getattr(comment, "text", "") or "").strip()
        if text:
            turns.append(
                PresenceTurn(
                    kind=chat_kind,
                    source=SOURCE_MUSE,
                    chat_entry=self._stamp(
                        {"kind": chat_kind, "text": text, "source": SOURCE_MUSE}
                    ),
                )
            )
        guidance = (getattr(comment, "guidance", "") or "").strip()
        if guidance:
            # The advisory channel, and the only one: plain text the cortex reads
            # and weighs. Applied BEFORE it is recorded, so a recorded injection
            # always means an applied one.
            self._executor.guide_cortex(guidance)
            turns.append(
                PresenceTurn(
                    kind=TURN_RELAY,
                    source=SOURCE_MUSE,
                    injection=self._stamp({"text": guidance, "source": SOURCE_MUSE}),
                )
            )
        return turns

    def _latch_degradation(self, kind: str, detail: Any) -> None:
        """Unbind the seam NOW; render the notice after the beat lands.

        Unbinding is immediate so a dead endpoint is never re-dialled — not at
        the next step and not later in this beat. The operator-facing half is
        deferred to :meth:`_flush_muse_degradation` because a muse notice
        *comments on* a beat and must not arrive ahead of it. The first
        degradation wins: a seam only dies once.
        """
        self._muse = None
        if self._pending_degradation is None:
            self._pending_degradation = (kind, str(detail)[:_MAX_DETAIL_LEN])

    def _flush_muse_degradation(self) -> None:
        """Drop to the cortex-only lane, visibly (C3) and exactly once.

        Records the failed invocation, the transition itself and the reason,
        then renders one notice. Presence continues on the structural lane.
        """
        pending = self._pending_degradation
        if pending is None:
            return
        self._pending_degradation = None
        kind, detail = pending
        self._records.append(SensesRecord(point=f"muse:{kind}", degraded=True))
        self._records.append(SensesRecord(point="muse:degraded-off", degraded=True))
        self._muse_degraded = True
        self._chat.append(
            self._stamp({"kind": TURN_UPDATE, "degraded": SOURCE_MUSE, "detail": detail})
        )
        self._io.render(f"{self._speaker}: {_MUSE_DEGRADED_NOTICE}")
