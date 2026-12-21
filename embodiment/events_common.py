"""The constants, the degradation record and the source default of :mod:`embodiment.events`."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from embodiment.identity import resolve_identity

#: Every dotted event type this module mints starts with this prefix —
#: embodiment names its OWN activity; it never invents a type in someone
#: else's namespace.
EVENT_TYPE_PREFIX = "embodiment."


#: The CloudEvents ``source`` used when no consuming rig's identity resolves
#: and none is passed explicitly. A URI (events-cli's ``_check_source``
#: requires a scheme), and an honest one: it names the PRODUCER when the
#: caller configured no identity of its own, never a guessed one.
DEFAULT_SOURCE = "app://embodiment"


# ── the degradation vocabulary (C3) ─────────────────────────────────────────

#: ``events_cli`` (or its own ``paho-mqtt`` dependency) could not be imported.
DEGRADED_UNAVAILABLE = "events-cli-unavailable"


#: Building or connecting the transport client raised.
DEGRADED_CONNECT = "connect-failed"


#: A publish attempt returned a clean, non-``ok`` result (no exception).
DEGRADED_PUBLISH = "publish-failed"


#: Anything else while building or sending one event — an invalid envelope, a
#: bad topic mapping, or an injected client whose method raised outright.
DEGRADED_EMIT = "emit-failed"


#: How many characters of a ``LoopEvent``'s free-text ``detail`` ride onto the
#: envelope's ``data.detail``. Defensive only — nothing in events-cli bounds a
#: data value's length, but an unbounded model/tool string should not dictate
#: the size of a message a real-time broker has to carry.
_MAX_DETAIL_CHARS = 500


@dataclass(frozen=True)
class EventDegradation:
    """One recorded, host-visible transition (C3) when emission stops working.

    Exactly one of these is ever produced per :class:`EventEmitter` instance —
    see the module docstring's "degrade once" discipline — but
    :attr:`EventEmitter.degradations` is still a list, the same shape
    :class:`~embodiment.loop.LoopOutcome` uses for its own ledger: a caller
    that always iterates has one fewer special case than one that sometimes
    gets ``None`` and sometimes one record.
    """

    code: str
    reason: str

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "reason": self.reason}


def _default_source(repo_path: Optional[str | Path]) -> str:
    """``agent://<resolved identity>``, or :data:`DEFAULT_SOURCE` absent one.

    Reuses :func:`embodiment.identity.resolve_identity` — the SAME value a
    consuming rig's own identity resolves to — rather than inventing a
    parallel identity notion, per issue #4's own instruction.
    """
    if repo_path is None:
        return DEFAULT_SOURCE
    identity = resolve_identity(repo_path)
    return f"agent://{identity}" if identity else DEFAULT_SOURCE
