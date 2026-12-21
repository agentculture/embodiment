"""Child-process helpers of the host endpoint: environment, exit text, channel selection, pipes.

Moved out of :mod:`embodiment.audio.host` (which re-exports every name here) to keep that
module under the line cap; the parts of its design record
that describe this code follow.

Exit codes and stderr: counted and classified, never copied into a record
---------------------------------------------------------------------------
A dead subprocess's stderr can carry a device path or name (ALSA/pipewire
error text routinely does). :func:`_describe_process_exit` reads it, but —
the same discipline :mod:`embodiment.safe_reason` applies to an exception
message — never returns the text itself: only its length and an 8-hex
fingerprint (:func:`embodiment.safe_reason.name_fingerprint`), plus the
process's own exit code (an integer, never text).

Never ``shell=True``; argv lists only; the binaries' absence is a
degradation, never an exception (``shutil.which`` at construction, never a
speculative spawn); no audio is ever written to disk.

"""

from __future__ import annotations

import os
import subprocess
from typing import Any

from embodiment.audio.endpoint import SAMPLE_WIDTH_BYTES
from embodiment.safe_reason import name_fingerprint

#: Name suffixes that mark a credential. An audio child (pw-record, pw-play,
#: arecord, aplay, pw-dump, wpctl) needs none of them, so none is passed on.
_SECRET_SUFFIXES = ("_KEY", "_TOKEN", "_SECRET")


def _child_env(source: "dict[str, str] | None" = None) -> "dict[str, str]":
    """The environment for an audio subprocess: the parent's, minus credentials.

    Drops every variable whose name ends in ``_KEY``, ``_TOKEN`` or ``_SECRET``
    (case-insensitive), which covers ``EMBODIMENT_GATEWAY_KEY`` and
    ``EMBODIMENT_LIBRARY_KEY``. Everything else — ``PATH``, ``HOME``,
    ``XDG_RUNTIME_DIR`` and the PipeWire variables — passes through.
    """
    env = os.environ if source is None else source
    return {k: v for k, v in env.items() if not k.upper().endswith(_SECRET_SUFFIXES)}


def _describe_process_exit(proc: "subprocess.Popen[bytes]") -> str:
    """The exit code and stderr's LENGTH+FINGERPRINT — never the stderr text itself.

    ALSA/pipewire error text routinely names a device path; this module
    applies the same discipline :mod:`embodiment.safe_reason` applies to an
    exception message.
    """
    code = proc.poll()
    text = ""
    try:
        if proc.stderr is not None:
            raw = proc.stderr.read()
            if raw:
                text = raw.decode("utf-8", "replace")
    except Exception:  # noqa: BLE001  # reading a dead process's stderr is best-effort
        text = ""
    return f"exit={code} stderr: {len(text)} chars, fp:{name_fingerprint(text)}"


def _select_channel(np: Any, raw: bytes, channels: int, channel_index: int) -> bytes:
    """Pick ONE channel out of interleaved multi-channel pcm16 — never average.

    Cited from ``lobes-cli/scripts/realtime-he-accept.py``'s ``select_channel``
    (same reasoning: the reSpeaker XVF3800's channel 1 carries less echo
    residual and scored the lowest WER; a downmix mixes the worse channel's
    residual back in). Never raises: malformed input degrades to ``b""``.
    """
    if channels <= 1:
        return raw
    frame_bytes = SAMPLE_WIDTH_BYTES * channels
    usable = raw[: len(raw) - (len(raw) % frame_bytes)]
    if not usable:
        return b""
    idx = min(max(channel_index, 0), channels - 1)
    samples = np.frombuffer(usable, dtype="<i2").reshape(-1, channels)
    return np.ascontiguousarray(samples[:, idx]).tobytes()


def _import_numpy() -> Any:
    """Lazy numpy import point — never at module scope. Used only by
    :func:`_select_channel` (round 6 deleted the capture resampler that was
    this function's other caller — see the module docstring, decision 15);
    numpy itself is an existing approved runtime import
    (``embodiment.continuity``, via ``coherence-cli`` — see ``tests/test_zero_deps.py``),
    so this module pays nothing extra by using it, but stays lazy on its own merits: a
    host that never captures audio should not pay to import it either."""
    import numpy

    return numpy


def _close_pipes(proc: "subprocess.Popen[bytes]") -> int:
    """Close a dead child's pipe ends; returns how many refused. Never raises.

    Integration finding (2026-09-22): the capture child is spawned with
    ``stdout=PIPE`` and both children with ``stderr=PIPE``; terminating a
    child closed only the player's ``stdin``, so every restart left two
    ``BufferedReader`` objects open until garbage collection - eight
    ``ResourceWarning`` lines per suite run, and on a daemon that redials
    for hours, a slow file-descriptor leak. Called once the OS has confirmed
    the exit; a child still on :attr:`HostEndpoint._unreaped` keeps its
    pipes until :meth:`HostEndpoint._reap_unreaped` confirms it. A close
    that raises is counted by the caller (C3), never swallowed.
    """
    refused = 0
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        if stream is None:
            continue
        try:
            stream.close()
        except Exception:  # noqa: BLE001  # counted by the caller, not hidden
            refused += 1
    return refused
