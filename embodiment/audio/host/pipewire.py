"""The host endpoint's pipewire target resolution, volume check and link verification.

Moved out of :mod:`embodiment.audio.host` (which re-exports every name here) to keep that
module under the line cap; the parts of its design record
that describe this code follow.

Round 8 — a stream can be correctly routed and still be too quiet to hear
--------------------------------------------------------------------------
The operator's own ears, with Gwen live on the array: her replies were "very
very silent." The stream WAS correctly routed (round 7's own fix held) — the
pipewire SINK itself was sitting at volume 0.41 while the unrelated HDMI sink
sat at 0.97. Nothing in ``status()`` said so: a presence that speaks at 41%
looks attentive and is not (C3 — degradation must be observable to the host).
Cited, not imported: ``shabbos-goy``'s ``audio/pipewire.py`` already reads
(and, there, also owns) a sink's volume through ``wpctl`` against this same
hardware. This module only ever READS it — changing the system volume is the
operator's mixer, not this endpoint's job; a later, explicit config knob may
act on what is read here.

After the pipewire sink is resolved (:meth:`HostEndpoint._resolve_pipewire_targets`),
:meth:`HostEndpoint._run_wpctl_get_volume` runs ``wpctl get-volume <sink id>``
(a fixed argv, :data:`_WPCTL_TIMEOUT_S` bound, same discipline as
:meth:`HostEndpoint._run_pw_dump`) and parses its one line of output
(``"Volume: 0.41"``, optionally followed by ``"[MUTED]"``) with
:data:`_WPCTL_VOLUME_RE`. Every failure path — the binary missing, a timeout,
a non-zero exit, or output that does not match the expected shape — is
counted (never silently swallowed) and reports ``(None, None)``, never
raises. The result is exposed as ``status()['playback_volume']`` (a float, or
``None`` when it could not be read) and ``status()['playback_muted_by_system']``
(a bool, or ``None``). When the volume is below the named floor
(:data:`PLAYBACK_VOLUME_FLOOR`, 0.7) or the sink reports itself system-muted,
this module records ONE ``degraded`` event under
:data:`DEGRADED_PLAYBACK_QUIET` — today that means once per construction-time
pipewire-target resolution, since :meth:`HostEndpoint.attach` does not
currently retrigger resolution; "once per attach" and "once per resolution"
are the same event today and will only diverge if a future round makes
``attach()`` re-resolve.

The ``alsa`` backend has no equivalent step: ``amixer -c <card> sget``
parsing was explicitly left out of this round's scope, so
``playback_volume``/``playback_muted_by_system`` are always ``None`` on that
backend rather than a half-implemented guess.

"""

from __future__ import annotations

import json
import subprocess
import time

from embodiment.audio.endpoint import EndpointDegradation
from embodiment.audio.host.common import (
    _PW_DUMP_TIMEOUT_S,
    _PW_VERIFY_POLL_S,
    _PW_VERIFY_TOTAL_S,
    _WPCTL_TIMEOUT_S,
    _WPCTL_VOLUME_RE,
    DEGRADED_DEVICE_UNRESOLVED,
    DEGRADED_PIPEWIRE_UNAVAILABLE,
    DEGRADED_PLAYBACK_QUIET,
    PLAYBACK_VOLUME_FLOOR,
)
from embodiment.audio.host.proc import _child_env
from embodiment.audio.host.pw import (
    _PW_SINK_CLASS,
    _PW_SOURCE_CLASS,
    _PW_STREAM_INPUT_CLASS,
    _PW_STREAM_OUTPUT_CLASS,
    _pw_find_device_node,
    _pw_find_stream_node,
    _pw_link_target_id,
)


class _HostPipewire:
    """Pipewire resolution, volume floor and link check (mixin of :class:`HostEndpoint`)."""

    def _run_pw_dump(self, timeout: float = _PW_DUMP_TIMEOUT_S) -> "list[object] | None":
        """One ``pw-dump`` invocation, parsed as JSON. ``None`` on ANY failure.

        Missing binary, a non-zero exit, a timeout, or output that is not a
        JSON array all degrade to ``None`` uniformly — every caller treats
        "cannot verify" the same way regardless of which of those it was.

        Round 9 finding 3: *timeout* defaults to the full
        :data:`_PW_DUMP_TIMEOUT_S` (5 s) for a standalone caller (e.g.
        target resolution, which has no smaller budget of its own), but
        :meth:`_verify_pipewire_link` passes the REMAINING verify budget so a
        wedged ``pw-dump`` cannot stall an attach for up to ~10 s inside a
        300 ms verification window — a clock sized against the wrong
        quantity was exactly the failure mode a wedged read timeout produced
        elsewhere in this project's own history.
        """
        try:
            proc = self._popen(
                ["pw-dump"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=_child_env(),
            )
        except OSError:
            return None
        try:
            out, _err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.communicate(timeout=timeout)
            except Exception:
                # Cleanup-after-kill: SIGKILL cannot be ignored, so this is a
                # wait for the OS to reap an already-doomed process, not a
                # second fault. Still recorded (C3), not a bare `pass`.
                with self._counter_lock:
                    self._callback_errors += 1
            return None
        except Exception:
            with self._counter_lock:
                self._callback_errors += 1
            return None
        if proc.returncode != 0:
            return None
        try:
            data = json.loads(out.decode("utf-8", "replace"))
        except Exception:
            with self._counter_lock:
                self._callback_errors += 1
            return None
        return data if isinstance(data, list) else None

    def _resolve_pipewire_targets(self) -> None:
        """Resolve the Sink/Source node NAMES for the pipewire backend (round 7 BLOCKER).

        Never trusts an ALSA card index as a pipewire ``--target``:
        ``pw-play``/``pw-record`` silently fall back to the system DEFAULT
        sink/source when ``--target`` does not resolve to a real node — this
        is exactly how a reply ended up on the HDMI monitor instead of the
        reSpeaker (a card index means nothing to pipewire). If ``pw-dump``
        itself is unavailable or unparsable, this degrades to the ``alsa``
        backend (``plughw:`` is unambiguous) when alsa tools exist, or a
        construction-time fault when they do not — never a guess at a
        pipewire target this module could not verify.
        """
        dump = self._run_pw_dump()
        if dump is None:
            if self._which("arecord") and self._which("aplay"):
                self._backend = "alsa"
                self._record_event(
                    {"type": "degraded", "code": DEGRADED_PIPEWIRE_UNAVAILABLE, "direction": "both"}
                )
            else:
                self._degradation = EndpointDegradation(
                    DEGRADED_PIPEWIRE_UNAVAILABLE, "pw-dump unavailable and no alsa fallback"
                )
            return

        # An auto-detected ALSA card number is never trusted as a pipewire
        # name/serial needle (see `self._device_explicit`'s docstring at its
        # assignment) — only an EXPLICIT override is; auto-detect always
        # matches the same "XVF3800" default /proc/asound/cards itself used.
        needle = str(self._device) if self._device_explicit else "XVF3800"
        sink = _pw_find_device_node(dump, needle, _PW_SINK_CLASS)
        source = _pw_find_device_node(dump, needle, _PW_SOURCE_CLASS)
        if sink is None or source is None:
            missing = [name for name, node in (("sink", sink), ("source", source)) if node is None]
            self._degradation = EndpointDegradation(
                DEGRADED_DEVICE_UNRESOLVED,
                f"pipewire {'/'.join(missing)} match failed for the configured device",
            )
            return
        if (
            sink.get("device_id") is not None
            and source.get("device_id") is not None
            and sink.get("device_id") != source.get("device_id")
        ):
            self._degradation = EndpointDegradation(
                DEGRADED_DEVICE_UNRESOLVED, "pipewire sink and source resolved to different devices"
            )
            return

        self._pw_sink_node_id = sink.get("id")
        self._pw_sink_node_name = sink.get("name")
        self._pw_source_node_id = source.get("id")
        self._pw_source_node_name = source.get("name")

        # Round 8: the sink can be correctly resolved AND too quiet to hear —
        # a routing fix alone does not prove the reply was audible. Read-only,
        # once per resolution (today the only "attach" this module has).
        self._check_playback_volume()

    def _run_wpctl_get_volume(self, sink_id: object) -> "tuple[float | None, bool | None]":
        """``wpctl get-volume <sink_id>``, parsed. ``(None, None)`` on ANY failure.

        Round 8. Cited, not imported: ``shabbos-goy``'s ``audio/pipewire.py``
        already reads a sink's volume through ``wpctl`` against this same
        hardware. This module never writes it — see the module docstring's
        round 8 section. Missing binary, a timeout, a non-zero exit, or output
        that does not match ``"Volume: <float>"`` all degrade to
        ``(None, None)`` uniformly and are counted
        (``self._playback_volume_unparsable_count``), never raised.
        """
        try:
            proc = self._popen(
                ["wpctl", "get-volume", str(sink_id)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=_child_env(),
            )
        except OSError:
            with self._counter_lock:
                self._playback_volume_unparsable_count += 1
            return None, None
        try:
            out, _err = proc.communicate(timeout=_WPCTL_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.communicate(timeout=_WPCTL_TIMEOUT_S)
            except Exception:
                # Cleanup-after-kill: SIGKILL cannot be ignored, so this is a
                # wait for the OS to reap an already-doomed process, not a
                # second fault of ITS own — round 9 finding 2: it shares the
                # generic callback_errors signal (same precedent as
                # `_run_pw_dump`'s own cleanup-after-kill branch) so the ONE
                # fault here — the wpctl timeout — increments
                # playback_volume_unparsable_count exactly once, below,
                # regardless of whether this cleanup also raised.
                with self._counter_lock:
                    self._callback_errors += 1
            with self._counter_lock:
                self._playback_volume_unparsable_count += 1
            return None, None
        except Exception:
            with self._counter_lock:
                self._playback_volume_unparsable_count += 1
            return None, None
        if proc.returncode != 0:
            with self._counter_lock:
                self._playback_volume_unparsable_count += 1
            return None, None
        text = out.decode("utf-8", "replace")
        match = _WPCTL_VOLUME_RE.search(text)
        if match is None:
            with self._counter_lock:
                self._playback_volume_unparsable_count += 1
            return None, None
        try:
            volume = float(match.group(1))
        except ValueError:
            with self._counter_lock:
                self._playback_volume_unparsable_count += 1
            return None, None
        muted = "[MUTED]" in text
        return volume, muted

    def _check_playback_volume(self) -> None:
        """Read the resolved sink's volume and record if it is too quiet (round 8).

        Read-only: never changes the system volume, that stays the
        operator's mixer. Recorded once per resolution — see the module
        docstring's round 8 section for why that currently means "once per
        attach."
        """
        if self._pw_sink_node_id is None:
            return
        volume, muted = self._run_wpctl_get_volume(self._pw_sink_node_id)
        self._playback_volume = volume
        self._playback_muted_by_system = muted
        quiet = (volume is not None and volume < PLAYBACK_VOLUME_FLOOR) or bool(muted)
        if quiet:
            with self._counter_lock:
                self._playback_quiet_count += 1
            self._record_event(
                {"type": "degraded", "code": DEGRADED_PLAYBACK_QUIET, "direction": "out"}
            )

    def _verify_pipewire_link(
        self, proc: "subprocess.Popen[bytes]", *, playback: bool
    ) -> "bool | None":
        """Confirm *proc*'s pipewire stream is linked to the resolved target (round 7).

        Returns ``True``/``False`` once checked; ``None`` when verification
        does not apply (not the pipewire backend, or target resolution never
        completed — e.g. the alsa fallback). Polls up to
        :data:`_PW_VERIFY_TOTAL_S` since pipewire's own routing takes a
        moment after a stream is created. Never raises.

        Round 9 finding 1: when :func:`_pw_find_stream_node` reports
        ``ambiguous=True`` (more than one un-pid-matched pw-play/pw-record
        candidate — see its own docstring), that is counted
        (``playback_target_ambiguous_count``/``capture_target_ambiguous_count``,
        direction-tagged) and treated exactly like "not yet found": it can
        expire into an honest ``False`` at the deadline, never a ``True``.

        Round 9 finding 3: each ``pw-dump`` call is bounded by whatever is
        LEFT of the verify budget, not the full :data:`_PW_DUMP_TIMEOUT_S`
        (5 s) — a wedged ``pw-dump`` must not stall this well past the
        300 ms budget it is meant to police. The deadline is also checked
        BEFORE spending time on a dump, not only after one returns.
        """
        if self._backend != "pipewire":
            return None
        expected_id, media_class = self._expected_link(playback=playback)
        if expected_id is None:
            return None
        deadline = time.monotonic() + _PW_VERIFY_TOTAL_S
        was_ambiguous = False
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            linked_id, ambiguous = self._poll_stream_link(
                media_class, proc.pid, playback=playback, timeout=remaining
            )
            was_ambiguous = was_ambiguous or ambiguous
            if linked_id is not None:
                return linked_id == expected_id
            if time.monotonic() >= deadline:
                break
            time.sleep(_PW_VERIFY_POLL_S)
        if was_ambiguous:
            self._count_target_ambiguous(playback=playback)
        return False

    def _expected_link(self, *, playback: bool) -> "tuple[object | None, str]":
        """The resolved node id the stream must link to (``None`` when target
        resolution never completed) and the stream media class to look for,
        by direction."""
        if playback:
            return self._pw_sink_node_id, _PW_STREAM_OUTPUT_CLASS
        return self._pw_source_node_id, _PW_STREAM_INPUT_CLASS

    def _poll_stream_link(
        self, media_class: str, pid: int, *, playback: bool, timeout: float
    ) -> "tuple[object | None, bool]":
        """One ``pw-dump`` poll for :meth:`_verify_pipewire_link` —
        ``(linked_target_id, ambiguous)``. The target is ``None`` when the
        dump failed, our stream is not up yet, or it has no link yet; the
        dump call is bounded by *timeout* (what is LEFT of the verify
        budget), never the full :data:`_PW_DUMP_TIMEOUT_S`.
        """
        dump = self._run_pw_dump(timeout=min(timeout, _PW_DUMP_TIMEOUT_S))
        if dump is None:
            return None, False
        stream, ambiguous = _pw_find_stream_node(dump, media_class, pid)
        if stream is None:
            return None, ambiguous
        return _pw_link_target_id(dump, stream["id"], as_output=playback), ambiguous

    def _count_target_ambiguous(self, *, playback: bool) -> None:
        with self._counter_lock:
            if playback:
                self._playback_target_ambiguous_count += 1
            else:
                self._capture_target_ambiguous_count += 1
