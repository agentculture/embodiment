"""embodiment.daemon.app_status, split out of :mod:`embodiment.daemon.app`.

The parts of :meth:`~embodiment.daemon.app.DaemonApp.status` computed outside the app:
access, memory and recall, the endpoint, the session and the HTTP lane.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

from embodiment import memory as memory_module
from embodiment.daemon import drain as drain_module
from embodiment.daemon.app_codes import _safe_name
from embodiment.daemon.app_config import AppConfig
from embodiment.daemon.app_names import (
    ACCESS_MODE_INCOMPLETE,
    ACCESS_MODE_OFF,
    ACCESS_MODE_ON,
    RECALL_MODE_SEMANTIC,
    RECALL_MODES,
)
from embodiment.http import access as access_module
from embodiment.http import server as server_module


def _access_status(
    config: AppConfig, http: Optional[dict[str, Any]]
) -> tuple[dict[str, Any], Optional[dict[str, Any]]]:
    """ONE access block: the daemon's mode plus the guard's counters (t5), lifted out
    of the server's status so ``/api/status`` never carries two that disagree."""
    access: dict[str, Any] = {"mode": config.access_mode}
    if not http or not isinstance(http.get("access"), dict):
        return access, http
    http = dict(http)
    counters = http.pop("access")
    for key in ("admitted", "refused_by_code"):
        if key in counters:
            access[key] = counters[key]
    return access, http


def drain_budget_for(poll_interval_s: object) -> float:
    """One drain pass's budget: :func:`drain.budget_for` of the heartbeat, floored.

    The floor is two of the drain's own minimum record budgets. Without it a
    fast heartbeat (a 0.01 s poll gives 0.005 s) is a budget in which no record
    can ever START — a drain that runs every tick and applies nothing, with
    every counter looking healthy (CLAUDE.md lesson 3). The floor costs the
    heartbeat nothing: the pass runs on the drain worker, not in ``pump``.
    """
    try:
        interval = float(poll_interval_s)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        interval = AppConfig.poll_interval_s
    return max(drain_module.budget_for(interval), 2 * drain_module.MIN_RECORD_BUDGET_S)


def access_mode_of(verifier: object) -> str:
    """``off`` / ``on`` / ``incomplete`` for what :func:`verifier_from_env` returned."""
    if verifier is None:
        return ACCESS_MODE_OFF
    if isinstance(verifier, access_module.AccessVerifier):
        return ACCESS_MODE_ON
    return ACCESS_MODE_INCOMPLETE


def recall_mode_from_env(value: Optional[str]) -> tuple[str, bool]:
    """``(mode, known)``: the configured recall mode, semantic unless told keyword."""
    raw = (value or "").strip().lower()
    if not raw:
        return RECALL_MODE_SEMANTIC, True
    if raw in RECALL_MODES:
        return raw, True
    return RECALL_MODE_SEMANTIC, False


def _semantic_view(status: Optional[dict[str, Any]]) -> tuple[bool, Optional[tuple[int, int]]]:
    """From ``RoomMemory.status()``: (semantic configured, (query embeds, candidates)).

    *candidates* is ``cached_hits + uncached_skipped`` — every active record a
    scored recall enumerated. The pair is ``None`` when the counters are absent
    or not counts. Never raises.
    """
    if not isinstance(status, dict):
        return False, None
    embedder = status.get("embedder")
    configured = isinstance(embedder, dict) and embedder.get("configured") is True
    counters = status.get("semantic")
    if not isinstance(counters, dict):
        return configured, None
    values = [counters.get(k) for k in ("query_embeds", "cached_hits", "uncached_skipped")]
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in values):
        return configured, None
    return configured, (values[0], values[1] + values[2])


def _probe(subject: Any) -> Optional[dict[str, Any]]:
    """``subject.status()`` if it has one, else ``None``. Never raises."""
    if subject is None:
        return None
    try:
        probe = getattr(subject, "status", None)
        if not callable(probe):
            return None
        result = probe()
    except Exception:  # noqa: BLE001  # a sub-status that fails is reported as unavailable
        return {"unavailable": True}
    return result if isinstance(result, dict) else {"unavailable": True}


def _memory_status(memory: Any) -> dict[str, Any]:
    """The store counters ``CLAUDE.md`` requires a host to be able to see.

    ``store_root_is_symlink`` is a BOOL and the rest are counts, so the two
    are coerced separately: reporting a planted symlink as the integer ``1``
    (or, worse, as ``None`` because it failed an ``isinstance(int)`` check)
    would be a tampered store reported as an ordinary one.
    """
    counters = (
        "store_permission_failures",
        "store_symlinks_skipped",
        "store_non_files_skipped",
        "pending",
        "abandoned_dropped",
    )
    out: dict[str, Any] = {}
    for name in counters:
        try:
            value = getattr(memory, name, None)
        except Exception:  # noqa: BLE001  # a counter probe is not trusted either
            value = None
        out[name] = value if isinstance(value, int) and not isinstance(value, bool) else None
    try:
        flag = getattr(memory, "store_root_is_symlink", None)
    except Exception:  # noqa: BLE001  # a probe that fails cannot clear the store
        flag = None
    out["store_root_is_symlink"] = flag if isinstance(flag, bool) else None
    try:
        out["scope"] = str(getattr(memory, "scope", ""))
        out["data_dir"] = str(getattr(memory, "data_dir", ""))
    except Exception:  # noqa: BLE001  # a path probe that fails is reported as unknown
        out["scope"] = out.get("scope", "")
        out["data_dir"] = ""
    return out


def _endpoint_rate_or_none(endpoint: Any) -> Optional[int]:
    """What the endpoint says it delivers, for ``status``. Never raises.

    The catch is narrow on purpose: an endpoint with no ``sample_rate``, or
    one whose value is not a number, is honestly *unknown* and reports as
    ``None``. Anything else a property does is a fault rather than an absence,
    and belongs to :meth:`DaemonApp.status`'s own recorded catch — reporting
    it as "unknown" here would be exactly the silent degradation this package
    forbids.
    """
    if endpoint is None:
        return None
    try:
        rate = int(endpoint.sample_rate)
    except (AttributeError, TypeError, ValueError):
        return None
    return rate if rate > 0 else None


def _target_verification(endpoint: Any) -> dict[str, Any]:
    """The endpoint's verdict on whether its streams reached the right node.

    Four fields, two questions, and the difference between them matters:

    * ``capture_target`` / ``playback_target`` — **was this target checked at
      all?** Always a plain bool. This is what ``status()["ear"]["endpoint"]``'s
      ``device`` cannot tell a reader: that field is the ALSA card index, which
      after t7 round 7 is no longer what reaches ``pw-record --target`` on the
      pipewire path. A reader wanting "is this ear pointed at something that
      was verified" reads these, and never has to interpret a device string.
    * ``capture_target_verified`` / ``playback_target_verified`` — **and did
      it land there?** ``True``/``False`` once asked; ``None`` when it was not
      asked at all (a browser ear, a :class:`NullEndpoint`, or a player that
      has not started). ``None`` is "not applicable", which is a different
      claim from ``False`` — "asked, and it is linked somewhere else".
    * ``capture_target_ambiguous_count`` / ``playback_target_ambiguous_count``
      — **how often the question could not be answered** (t7 round 10): a
      name match refused because the pipewire dump had not settled, which is
      what the acoustic self-test produces when the monitor's own stream runs
      beside Gwen's player. ``None`` from an endpoint that does not count
      them. A non-zero count beside a ``True`` verdict is still worth seeing:
      it says the answer took more than one look.

    The node NAME is never copied into any of them: a target is reported as a
    boolean or a count, and the name stays inside the endpoint that resolved
    it. Never raises.
    """
    probed = _probe(endpoint) or {}
    out: dict[str, Any] = {}
    for key in ("playback_target_verified", "capture_target_verified"):
        value = probed.get(key)
        verdict = value if isinstance(value, bool) else None
        out[key] = verdict
        out[key.replace("_verified", "")] = verdict is not None
    for key in ("playback_target_ambiguous_count", "capture_target_ambiguous_count"):
        count = probed.get(key)
        out[key] = count if isinstance(count, int) and not isinstance(count, bool) else None
    return out


def _drop_archived(records: list[Any]) -> tuple[list[Any], int]:
    """``(kept, hidden)``: every record whose ``lifecycle`` is archived, removed.

    Reads eidetic's own field and value (``continuity.LIFECYCLE_ARCHIVED``);
    a record that is not a mapping is kept for :func:`render_recalled` to
    render as explicitly empty, as before.
    """
    kept: list[Any] = []
    hidden = 0
    for record in records:
        if (
            isinstance(record, Mapping)
            and record.get("lifecycle") == memory_module.continuity.LIFECYCLE_ARCHIVED
        ):
            hidden += 1
            continue
        kept.append(record)
    return kept, hidden


def _rendered_ids(records: list[Any]) -> tuple[str, ...]:
    """The ids of the records that went into a prompt. Ids only, never text."""
    out: list[str] = []
    for record in records:
        if not isinstance(record, Mapping):
            continue
        identifier = _safe_record_id(record.get("id"))
        if identifier:
            out.append(identifier)
    return tuple(out)


def _safe_record_id(value: object) -> str:
    """A recalled record's id, restricted to the charset ids are allowed.

    A record id comes out of a store every agent on this host can write to, so
    it is untrusted text until it is restricted — the same rule the rest of
    this module applies to any id it reports.
    """
    return _safe_name(value)


def _playback_conditions(endpoint: Any) -> dict[str, Any]:
    """What the sink's own volume lane says (t7 round 8). Status only.

    Reported, never acted on: this module changes nobody's volume, and a sink
    the operator has turned down is a fact about the room rather than a fault
    in the daemon. ``None`` throughout for an endpoint that does not report
    these — a browser ear, a :class:`NullEndpoint`, or a non-pipewire backend
    — which is "cannot say", not "fine". Never raises.
    """
    probed = _probe(endpoint) or {}
    volume = probed.get("playback_volume")
    muted = probed.get("playback_muted_by_system")
    latency = probed.get("playback_latency_ms")
    return {
        "playback_volume": float(volume) if isinstance(volume, (int, float)) else None,
        "playback_muted_by_system": muted if isinstance(muted, bool) else None,
        "playback_latency_ms": latency if isinstance(latency, (int, float)) else None,
    }


def _http_status(server: Any, config: AppConfig) -> Optional[dict[str, Any]]:
    """The server's own status, passed through whole, plus the bind it was asked for.

    t16's status already carries ``bind``/``public_bind`` and round 4's
    control counters (``controls_inflight``, ``controls_timed_out``,
    ``controls_refused_busy``, ``control_timeout_s``), so nothing is copied
    field by field — a server that gains a counter gains it here for free.
    What only this module knows is how many extra hosts the guard was
    configured with. The host NAMES are not reported and the install secret
    never appears anywhere: a count answers "is the allow-list what I set?"
    without publishing the operator's tailnet address to every dashboard
    viewer.
    """
    probed = _probe(server)
    configured = {
        "configured_bind": config.bind,
        "bind_public": bool(config.bind_public),
        "allowed_hosts": len(config.allowed_hosts),
        # Whether a Host is public at all — the name itself is not published,
        # for the same reason the allow-list is a count.
        "public_hostname_configured": bool(config.public_hostname),
        # True when the browser will withhold what the cookie rule needs —
        # see the module docstring's "Reaching the dashboard from another
        # device". Not a fault, and not something this daemon can fix from
        # its side: it says "put TLS in front of me".
        "secure_context_required": not server_module.is_loopback_address(config.bind),
    }
    if probed is None:
        return {**configured, "running": False}
    return {**probed, **configured}


def _endpoint_degraded(endpoint: Any) -> Optional[bool]:
    """Whether the attached endpoint reports ANY degradation about itself."""
    if endpoint is None:
        return None
    probed = _probe(endpoint) or {}
    return any(
        isinstance(probed.get(key), dict) and probed[key].get("code")
        for key in ("degradation", "degradation_in", "degradation_out")
    )


def _semantic_available(memory: Any) -> bool:
    """Whether the LAST recall actually ran semantic.

    Not a claim about what the rig could do: the embedder is down on this rig,
    eidetic falls back to lexical SILENTLY (``CLAUDE.md``, C3), and this field
    exists so a host reads the mode that was actually in effect rather than
    the one that was asked for.
    """
    try:
        return bool(getattr(memory, "last_recall_mode", None) == "semantic")
    except Exception:  # noqa: BLE001  # a probe that fails means "we cannot claim it"
        return False


def _session_status(session: Any) -> Optional[dict[str, Any]]:
    """The session's own counters, INCLUDING its transcript log's.

    The transcript log is the wave-1 obligation carried into t15: a private,
    size-bounded, per-session file that the host must be able to see the
    state of — its path, whether it is persistent, what it has had to evict.
    Reporting the session without it made "no transcript was ever written" a
    fact nothing could show.
    """
    if session is None:
        return None
    try:
        log = getattr(session, "transcript", None)
        transcript = _probe(log)
        if transcript is not None:
            # t4's own counters say what the log has had to drop; the path
            # and persistence say whether there IS a log, which is the fact
            # the live runs needed and nothing reported.
            path = getattr(log, "path", None)
            transcript = {
                **transcript,
                "path": str(path) if path is not None else None,
                "persistent": bool(getattr(log, "persistent", False)),
                "max_bytes": int(getattr(log, "max_bytes", 0) or 0),
            }
        return {
            "turns_seen": int(session.turns_seen),
            "closed": bool(session.closed),
            "degradation_counts": dict(session.degradation_counts),
            "transcript": transcript,
        }
    except Exception:  # noqa: BLE001  # a session probe that fails is reported as unavailable
        return {"unavailable": True}
