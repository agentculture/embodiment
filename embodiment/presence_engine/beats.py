"""The presence engine's beats: acknowledge, operator message, progress and terminal boundaries.

A mixin of :class:`embodiment.presence_engine.PresenceEngine`; methods moved unchanged.
"""

from __future__ import annotations

from typing import Optional

from embodiment.contract import ContextPacket
from embodiment.presence import should_update
from embodiment.presence_engine.constants import (
    _CAP_NOTICE,
    BOUNDARY_CADENCE_TICK,
    BOUNDARY_INTAKE,
    BOUNDARY_OPERATOR_INPUT,
    BOUNDARY_SYNTHESIS,
    SOURCE_CORTEX,
    SOURCE_OPERATOR,
    SOURCE_PACKET,
    TURN_ACK,
    TURN_RELAY,
    TURN_UPDATE,
)
from embodiment.presence_engine.shapes import BoundaryContext, PresenceTurn, _structural_update


class _PresenceBeats:
    """The beat methods of :class:`~embodiment.presence_engine.PresenceEngine`."""

    # ── the beats ────────────────────────────────────────────────────────────
    def acknowledge(self, packet: Optional[ContextPacket]) -> list[PresenceTurn]:
        """The acknowledgment beat — runs before the loop's first step.

        Hands the operator's **verbatim** original text to the cortex loop (the
        verbatim invariant: never model output, never a normalized reading) and
        renders the packet's own ``ack`` if intake produced one. No model call
        happens here on the museless path.
        """
        self._packet = packet
        if not self.active or packet is None:
            return []
        original = getattr(packet, "original", "") or ""
        if original:
            self._executor.dispatch_to_cortex(original)

        turns: list[PresenceTurn] = []
        ack = (getattr(packet, "ack", None) or "").strip()
        if ack:
            turns.append(
                PresenceTurn(
                    kind=TURN_ACK,
                    source=SOURCE_PACKET,
                    chat_entry=self._stamp(
                        {"kind": TURN_ACK, "text": ack, "source": SOURCE_PACKET}
                    ),
                )
            )
        # Emit BEFORE consulting the muse: the operator hears the acknowledgment
        # first, so a muse remark — or a muse *degradation notice* — can never
        # land ahead of the beat it comments on.
        self._emit(turns)
        muse_turns = self._muse_turns(BOUNDARY_INTAKE)
        self._emit(muse_turns)
        self._flush_muse_degradation()
        return turns + muse_turns

    def on_operator_message(self, text: str) -> list[PresenceTurn]:
        """Relay an operator message into the running loop, verbatim."""
        if not self.active or not (text or "").strip():
            return []
        self._executor.guide_cortex(text)
        turns = [
            PresenceTurn(
                kind=TURN_RELAY,
                source=SOURCE_OPERATOR,
                injection=self._stamp({"text": text, "source": SOURCE_OPERATOR}),
            )
        ]
        self._emit(turns)
        muse_turns = self._muse_turns(BOUNDARY_OPERATOR_INPUT, operator_input=text)
        self._emit(muse_turns)
        self._flush_muse_degradation()
        return turns + muse_turns

    def on_progress_boundary(
        self, *, step_count: int = 0, phase_changed: bool = False
    ) -> list[PresenceTurn]:
        """Process one loop progress boundary: poll input, else cadence-gate.

        Operator input wins (a live message is answered immediately); otherwise a
        proactive update fires only when the step/phase cadence says so, bounded
        by the per-run cap. Reaching the cap is recorded ONCE and never silently.
        """
        if not self.active:
            return []
        pending = self._io.poll_operator_input()
        if pending is not None and pending.strip():
            return self.on_operator_message(pending)

        fire, reason = should_update(
            self._cadence,
            step_count=step_count,
            last_update_step=self._last_update_step,
            phase_changed=phase_changed,
            updates_sent=self._updates_sent,
        )
        if reason == "cap":
            self._record_cap()
            return []
        if not fire:
            return []
        # A fired attempt consumes budget whether or not it produces text —
        # honest cadence accounting beats a silent retry loop.
        self._updates_sent += 1
        self._last_update_step = step_count
        return self._update_turns(step_count, phase_changed, reason)

    def on_terminal_boundary(self, *, step_count: int = 0) -> list[PresenceTurn]:
        """The LAST beat: drain the muse, and start no session (issue #17).

        A driving loop fires this **once at drive end, on every exit reason**,
        before its completion boundary and before any forced final synthesis
        turn — the last moment counsel can still change the output. (It rode the
        synthesis phase notice at first, which only a summary-less exit ever
        announces, so a clean ``finish`` fired none at all — issue #23.)
        Two things make it unlike every other beat, and both are the point:

        * **It drains without considering.** Offering this boundary would start
          the one session that structurally cannot be delivered: the actor never
          reaches another boundary, so the insight is still compiling when the
          runner closes and is dropped ``muse-insight-late``. That was measured
          at exactly one such drop per run in 4 of 4 runs — 25% of all counsel
          produced (``docs/live-test-results/muse-cycle-baseline.md``). Draining
          harder cannot reach zero while that session still starts.
        * **It is neither cadence-gated nor capped, and it narrates nothing.**
          Its job is delivery, not presence: it never speaks for the cortex (no
          structural update), never spends an update from the per-run cap, and
          never polls for operator input — the drive is over, there is no next
          step to relay into.

        Deviation ``d1`` still holds without exception: this collects what is
        ready *now* and never waits on the muse. An empty drain is the normal
        case, and a museless engine makes this a strict no-op — not one host
        callback is touched.
        """
        if not self.active or self._muse is None:
            return []
        boundary = self._boundary(BOUNDARY_SYNTHESIS, step_count=step_count, phase_changed=True)
        turns = self._muse_turns_for(boundary, consider=False)
        self._emit(turns)
        self._flush_muse_degradation()
        return turns

    # ── internals ────────────────────────────────────────────────────────────
    def _update_turns(
        self, step_count: int, phase_changed: bool, reason: str
    ) -> list[PresenceTurn]:
        """Produce the fired update's turns: the muse's line, else a structural one."""
        boundary = self._boundary(
            BOUNDARY_CADENCE_TICK,
            step_count=step_count,
            phase_changed=phase_changed,
            reason=reason,
        )
        turns = self._muse_turns_for(boundary)
        if not any(turn.chat_entry is not None for turn in turns):
            text = _structural_update(boundary)
            if text:
                turns.insert(
                    0,
                    PresenceTurn(
                        kind=TURN_UPDATE,
                        source=SOURCE_CORTEX,
                        chat_entry=self._stamp(
                            {"kind": TURN_UPDATE, "text": text, "source": SOURCE_CORTEX}
                        ),
                    ),
                )
        self._emit(turns)
        self._flush_muse_degradation()
        return turns

    def _record_cap(self) -> None:
        """Record the update cap exactly once — reached is never silent."""
        if self._capped_recorded:
            return
        self._capped_recorded = True
        self._chat.append(self._stamp({"kind": TURN_UPDATE, "capped": True}))
        self._io.render(f"{self._speaker}: {_CAP_NOTICE}")

    def _boundary(
        self,
        kind: str,
        *,
        operator_input: Optional[str] = None,
        step_count: int = 0,
        phase_changed: bool = False,
        reason: str = "",
    ) -> BoundaryContext:
        """Build the boundary. Only ever called when a turn is about to be driven."""
        return BoundaryContext(
            kind=kind,
            operator_input=operator_input,
            packet=self._packet,
            feed_tail=self._io.feed_tail(),
            task_state=self._io.task_state(),
            flight=self._executor.read_flight(),
            step_count=step_count,
            phase_changed=phase_changed,
            reason=reason,
            history=self._history() if self._muse is not None else None,
        )
