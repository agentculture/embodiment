"""embodiment.daemon.history.funcs — reading a turn into the history pane's shape.

Moved out of ``embodiment.daemon.history`` unchanged; ``history`` re-exports every name.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from embodiment.daemon.history.constants import (
    _CLIP_ORIGINS,
    _ID_CHARS,
    _MAX_ARRIVAL_IDS,
    _MAX_ID_CHARS,
    _MAX_REF_CHARS,
    _REF_CHARS,
    _SHA256_CHARS,
    _STAMP_BY,
    _USER_VIAS,
    ARRIVAL_IDS_FIELD,
    CORRECTION_FIELD,
    CORRECTION_RUN_CLAIM,
    CORRECTS_FIELD,
    ROLES,
    STAMP_TYPES,
    STARTED_BY_ARRIVAL,
    STARTED_BY_FIELD,
    TITLE_CHARS,
    TURN_REF_FIELD,
    VIA_CLIP,
    VIA_GENERATED,
    VIA_UNKNOWN,
)


def rfc3339(at: float) -> str:
    """Epoch seconds as an RFC 3339 UTC instant, to the millisecond."""
    instant = datetime.fromtimestamp(float(at), tz=timezone.utc)
    return instant.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def stamp(kind: str, at: Any, by: Optional[str] = None) -> Optional[dict[str, str]]:
    """One typed timestamp, or None when *at* is not a usable time."""
    if kind not in STAMP_TYPES or isinstance(at, bool) or not isinstance(at, (int, float)):
        return None
    if not math.isfinite(at) or at <= 0:
        return None
    out = {"type": kind, "at": rfc3339(at)}
    if by in _STAMP_BY:
        out["by"] = by
    return out


def stamps(*pairs: Optional[dict[str, str]]) -> list[dict[str, str]]:
    """The usable stamps, in order."""
    return [p for p in pairs if p]


def _stamps(value: Any) -> list[dict[str, str]]:
    """A logged turn's timestamps, keeping only well-formed ones."""
    if not isinstance(value, list):
        return []
    out = []
    for item in value:
        if (
            isinstance(item, dict)
            and item.get("type") in STAMP_TYPES
            and isinstance(item.get("at"), str)
            and len(item["at"]) <= 40
        ):
            kept = {"type": item["type"], "at": item["at"]}
            if item.get("by") in _STAMP_BY:
                kept["by"] = item["by"]
            out.append(kept)
    return out


def clip_via(origin: Any) -> str:
    """The ``via`` tag for a clip the page names *origin*; anything else is ``clip``."""
    return origin if isinstance(origin, str) and origin in _CLIP_ORIGINS else VIA_CLIP


def _via(row: dict[str, Any]) -> str:
    if row["role"] == "assistant":
        return VIA_GENERATED
    via = row.get("via")
    return via if via in _USER_VIAS else VIA_UNKNOWN


def _recording(value: Any) -> Optional[dict[str, Any]]:
    """A turn's kept clip (d10): its sha256, size and type, or None."""
    if not isinstance(value, dict):
        return None
    digest = value.get("sha256")
    if not (isinstance(digest, str) and len(digest) == 64 and set(digest) <= _SHA256_CHARS):
        return None
    size = value.get("bytes")
    ctype = value.get("content_type")
    return {
        "sha256": digest,
        "bytes": size if isinstance(size, int) and not isinstance(size, bool) else None,
        "content_type": ctype if isinstance(ctype, str) else None,
    }


def _valid_id(conversation_id: Any) -> bool:
    return (
        isinstance(conversation_id, str)
        and 0 < len(conversation_id) <= _MAX_ID_CHARS
        and not conversation_id.startswith(".")
        and set(conversation_id) <= _ID_CHARS
    )


def valid_ref(value: Any) -> bool:
    """A turn reference as the daemon mints it: short, of letters, digits, ``-`` and ``_``."""
    return isinstance(value, str) and 0 < len(value) <= _MAX_REF_CHARS and set(value) <= _REF_CHARS


def _correction(row: dict[str, Any]) -> Optional[str]:
    """``run-claim`` for Gwen's correction row, else None."""
    value = row.get(CORRECTION_FIELD)
    return value if _via(row) == VIA_GENERATED and value == CORRECTION_RUN_CLAIM else None


def _turn_ref(row: dict[str, Any]) -> Optional[str]:
    """The reference on Gwen's reply row (never on a correction), else None."""
    value = row.get(TURN_REF_FIELD)
    if _via(row) != VIA_GENERATED or _correction(row) is not None:
        return None
    return value if valid_ref(value) else None


def _corrects(row: dict[str, Any]) -> Optional[str]:
    """The reference a correction row names, else None."""
    value = row.get(CORRECTS_FIELD)
    return value if _correction(row) is not None and valid_ref(value) else None


def _started_by(row: dict[str, Any]) -> Optional[str]:
    """``arrival`` for Gwen's reply in a daemon-started turn, else None."""
    started = row.get(STARTED_BY_FIELD)
    return started if _via(row) == VIA_GENERATED and started == STARTED_BY_ARRIVAL else None


def _arrival_ids(row: dict[str, Any]) -> list[str]:
    ids = row.get(ARRIVAL_IDS_FIELD)
    if _started_by(row) is None or not isinstance(ids, list):
        return []
    return [i for i in ids if isinstance(i, str) and len(i) <= _MAX_ID_CHARS][:_MAX_ARRIVAL_IDS]


def _mesh_agent(row: dict[str, Any]) -> Optional[str]:
    """The nick of the agent a mesh turn came from, or None."""
    nick = row.get("mesh_agent")
    return nick.strip() if isinstance(nick, str) and nick.strip() else None


def _turns(path: Path) -> list[dict[str, Any]]:
    """The user/assistant turns of one log, in order; [] if it cannot be read."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    turns: list[dict[str, Any]] = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("role") not in ROLES:
            continue
        text = row.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        ts = row.get("ts")
        turns.append(
            {
                "role": row["role"],
                "text": text,
                "ts": float(ts) if isinstance(ts, (int, float)) else None,
                "via": _via(row),
                "recording": _recording(row.get("recording")),
                "timestamps": _stamps(row.get("timestamps")),
                "mesh_agent": _mesh_agent(row),
                # Gwen's reply in a turn the daemon started for an arrival (D5 t17)
                STARTED_BY_FIELD: _started_by(row),
                ARRIVAL_IDS_FIELD: _arrival_ids(row),
                # Gwen's correction after a reply that claimed a run action (D5)
                CORRECTION_FIELD: _correction(row),
                TURN_REF_FIELD: _turn_ref(row),
                CORRECTS_FIELD: _corrects(row),
                # what the turn DID (tool outcomes), restored into the window with it
                "actions": (
                    [a for a in row.get("actions") or [] if isinstance(a, str)][:8]
                    if isinstance(row.get("actions"), list)
                    else []
                ),
            }
        )
    return turns


def _summary(conversation_id: str, turns: list[dict[str, Any]], current: bool) -> dict:
    first = next((t["text"] for t in turns if t["role"] == "user"), "")
    title = " ".join(first.split())
    if len(title) > TITLE_CHARS:
        title = title[: TITLE_CHARS - 1].rstrip() + "…"
    stamps = [t["ts"] for t in turns if t["ts"] is not None]
    return {
        "id": conversation_id,
        "title": title,
        "started": min(stamps) if stamps else None,
        "last": max(stamps) if stamps else None,
        "turns": sum(1 for t in turns if t["role"] == "user"),
        "current": current,
        "agent": next((t["mesh_agent"] for t in turns if t.get("mesh_agent")), None),
    }
