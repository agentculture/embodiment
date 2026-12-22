"""embodiment.daemon.app.dx.status — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

Status. Split out of :mod:`embodiment.daemon.app` to keep each file under 400 lines: the
methods moved here unchanged and reach the rest of the app through ``self``.
"""

from __future__ import annotations

from typing import Any

from embodiment.daemon import device_voice as device_voice_module
from embodiment.daemon.app.codes import (
    _STALE_FRAME_TOLERANCE,
    _describe,
    _finite_or_none,
    _safe_name,
)
from embodiment.daemon.app.models import RECALL_DEADLINE_CAP_S, RECALL_STORE_WARNINGS
from embodiment.daemon.app.prompts import CLOCK_ZONE_AVAILABLE, CLOCK_ZONE_NAME
from embodiment.daemon.app.status import (
    _access_status,
    _endpoint_degraded,
    _endpoint_rate_or_none,
    _http_status,
    _memory_status,
    _playback_conditions,
    _probe,
    _semantic_available,
    _semantic_view,
    _session_status,
    _target_verification,
)


class _StatusMixin:
    """DaemonApp: status."""

    # ── status ───────────────────────────────────────────────────────────

    def status(self) -> dict[str, Any]:
        """A JSON-safe snapshot of every part. Never raises; never carries speech."""
        try:
            return self._status()
        except Exception as exc:  # noqa: BLE001  # a status probe must never raise
            self._record("app-status-failed", _describe(exc))
            return {"running": False, "detail": "status probe failed"}

    def _status(self) -> dict[str, Any]:
        with self._lock:
            counts = dict(self._degradation_counts)
            clients = {"count": self._clients, "remote": self._remote_clients}
            transcripts = {
                "received": self._transcripts_received,
                "empty_commits": self._empty_commits,
                "not_text": self._transcripts_not_text,
            }
            turns = {
                "completed": self._turns_completed,
                "in_flight": self._turns_in_flight,
                "superseded": self._turns_superseded,
                "barge_in_stop_timeouts": self._barge_in_stop_timeouts,
                # The last RECENT_TURNS measurements, newest last, so a reader
                # can compute a median and a p90 from status alone.
                "recent": list(self._recent_turns),
                "dropped": self._turns_dropped,
                "failed": self._turns_failed,
                "queued": self._turn_queue.qsize(),
                "chosen_silence": self._silences.count,
            }
            audio = {
                "frames_captured": self._frames_captured,
                "frames_forwarded": self._frames_forwarded,
                "frames_refused": self._frames_refused,
                "frames_from_stale_ear": self._stale_frames,
                "frames_dropped_no_session": self._frames_dropped_no_session,
                "stale_frame_tolerance": _STALE_FRAME_TOLERANCE,
            }
            recall_mode = self._recall_mode
            recall_calls = self._recall_calls
            publish_errors = self._publish_errors
            ledger_errors = self._ledger_errors
            session = self._session
        semantic_status = _probe(self._memory)
        with self._lock:
            active_records, store_level = self._active_records, self._store_level
        access, http = _access_status(self._config, _http_status(self._server, self._config))
        return {
            "running": self._started and not self._closed,
            "closed": self._closed,
            # The browser-ear contract t18 reads: False/None unless device voice
            # is on, always present, so the web app branches on a value.
            # With device voice on (d8) they name the same-origin relay route.
            "realtime_ear_enabled": bool(
                self._config.realtime_ear_enabled or self._config.device_voice
            ),
            "realtime_ws_url": self._config.realtime_ws_url
            or (device_voice_module.EAR_ROUTE if self._config.device_voice else None),
            "ear": {
                # ``active`` is the ear's NAME ("host", "browser", "null") or
                # None when nothing is attached — a string, never a bool. A
                # predicate wanting "is an ear attached" asks
                # ``active is not None``; the name is what distinguishes the
                # host array from a browser ear in the same field.
                "active": self._ear_name,
                "kind": (
                    _safe_name(type(self._ear_endpoint).__name__)
                    if self._ear_endpoint is not None
                    else None
                ),
                "degraded": _endpoint_degraded(self._ear_endpoint),
                "generation": self._generation,
                "handovers": self._handovers,
                "refusals": self._refusals,
                "preempt_policy": self._config.preempt_ear,
                # Mine, not the client's: ``ears`` below is the realtime
                # client's own report and this module never writes into it.
                "sample_rate": _endpoint_rate_or_none(self._ear_endpoint),
                # t7 round 7: the endpoint verifies that its child is really
                # linked to the node it asked for, rather than to whatever
                # the server picked. Surfaced here so a dashboard — and t21's
                # acceptance run — can assert BOTH before the first turn:
                # a playback stream on the wrong sink is Gwen talking to the
                # monitor, and a capture stream on the wrong source is Gwen
                # listening to it.
                **_target_verification(self._ear_endpoint),
                **_playback_conditions(self._ear_endpoint),
                "teardown_timeouts": self._teardown_timeouts,
                "unreaped_endpoints": len(self._unreaped_endpoints),
                "warmups": self._warmups,
                "warmup_failures": self._warmup_failures,
                "declared_sample_rate": self._ears_rate,
                "sessions": self._ears_sessions,
                "redials": self._ears_redials,
                "muted": self._muted(),
                "mute_intent": self._mute_intent,
                "endpoint": _probe(self._ear_endpoint),
            },
            "clients": clients,
            # What the EAR delivered. Separate from ``turns`` because an empty
            # commit is a transcript that never became one, and separate from
            # ``ears`` because that key is the realtime client's own report,
            # which this module never writes into.
            "transcripts": transcripts,
            "turns": turns,
            "audio": audio,
            "recall": {
                "mode": recall_mode,
                "calls": recall_calls,
                "hits_total": self._recall_hits_total,
                "last_hits": self._recall_last_hits,
                "rendered_total": self._recall_rendered_total,
                "empty_total": self._recall_empty_total,
                "deadline_exceeded": self._recall_deadline_exceeded,
                "errors": self._recall_errors,
                "lexical_fallback_hits": self._recall_fallback_hits,
                "archived_hidden_total": self._recall_archived_hidden,
                "last_rendered_ids": list(self._recall_last_ids),
                # The bound the NEXT recall gets (t23): derived from the store
                # the last semantic recall scored, unless configured. The turn's
                # wait for memory is the head start, under recall_events.
                "deadline_s": self._recall_deadline_now(_semantic_view(semantic_status)[0]),
                "deadline_derived": _finite_or_none(self._config.recall_deadline) is None,
                "deadline_cap_s": RECALL_DEADLINE_CAP_S,
                "active_records": active_records,
                "store_warning": RECALL_STORE_WARNINGS.get(store_level),
                "configured_mode": self._config.recall_mode,
                "semantic": _semantic_available(self._memory),
                # The embedder IN EFFECT, by role name (t12): configured,
                # online at its last real call, and why not. None for a
                # memory with no semantic surface at all.
                "embedder": (semantic_status or {}).get("embedder"),
                "semantic_recall": semantic_status,
            },
            "memory": {
                **_memory_status(self._memory),
                "remember_tool_calls": self._remember_tool_calls,
                "remember_tool_written": self._remember_tool_written,
                "remember_tool_refused": self._remember_tool_refused,
                "forget_tool_calls": self._forget_tool_calls,
                "forget_tool_written": self._forget_tool_written,
                "forget_tool_refused": self._forget_tool_refused,
                "tool_replies_answered": self._tool_replies_answered,
                "asks_detected": self._asks_detected,
                "remembered": self._asks_remembered,
                "remember_failed": self._asks_failed,
                "remember_deferred": self._asks_deferred,
                "ask_not_detected": self._asks_missed,
                "summary_attempted": self._summary_attempted,
                "summary_written": self._summary_written,
                "summary_skip_reason": self._summary_skip_reason,
                "library_guarded_writes": self._library_guarded_writes,
            },
            "session": _session_status(session),
            "recall_events": {
                "voice": self._recall_events.status(),
                "text": self._text_recall.status(),
            },
            "text_turns": {
                "run": self._text_turns_run,
                "follow_ups_published": self._text_follow_ups,
                "busy": self._text_busy,
                "degradations": len(self._text_turns.degradations),
            },
            "ingest": self._ingest_status(),
            "library": self._library_status(),
            "reading": self._reading_status(),
            "todos": self._todos_status(),
            "conversations": self._settle_status(),
            "recordings": self._recordings.status(),
            # The mode and the guard's counters, ONCE. The team domain, the audience
            # and the allow-listed emails are configuration a dashboard viewer has no
            # business reading.
            "access": access,
            "speech_to_speech": {"role": self._config.s2s_role or None, "enabled": False},
            "models": self._models_status(),
            "mesh": self._mesh_status(),
            "runs": self._runs_status(),
            "run_claims": self._run_claims.status(),
            "proactive": self._arrival_turns.status(),
            "arrival_audio": self._arrival_voice.status(),
            "inlet": self._inlet.status(),
            "arrivals": self._arrivals_status(),
            "context_strip": self._context_strip.status(),
            "device_voice": self._device_voice_status(),
            "barge_decider": self._barge_decider_status(),
            **self._spoken_status(),
            "push": self._push.status() if self._push else self._push_off,
            "clock": {"zone": CLOCK_ZONE_NAME, "zone_available": CLOCK_ZONE_AVAILABLE},
            "ears": _probe(self._ears),
            "voice": _probe(self._voice),
            "http": http,
            "bus": {
                "degradation_counts": dict(getattr(self._bus, "degradation_counts", {}) or {}),
                "hook_errors": int(getattr(self._bus, "hook_errors", 0) or 0),
            },
            "state": self._state.status(),
            "degradations": counts,
            "replies_scrubbed": self._replies_scrubbed,
            "publish_errors": publish_errors,
            "ledger_errors": ledger_errors,
        }
