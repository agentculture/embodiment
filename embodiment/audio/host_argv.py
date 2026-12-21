"""Backend selection and the capture/playback argv of the host endpoint.

Moved out of :mod:`embodiment.audio.host` (which re-exports every name here) to keep that
module under the line cap.

"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Callable

from embodiment.audio.host_common import PLAYER_LATENCY_MS


def _default_which(name: str) -> str | None:
    """The ONE place ``shutil.which`` is spelled out — tests inject a fake."""
    return shutil.which(name)


def _select_backend(which: Callable[[str], str | None]) -> str | None:
    """``"pipewire"`` / ``"alsa"`` / ``None`` — checked once, at construction.

    Never spawns anything: a PATH lookup only. Preference order matches both
    sibling projects: pipewire first (this rig runs behind it), ALSA as the
    fallback.
    """
    if which("pw-record") and which("pw-play"):
        return "pipewire"
    if which("arecord") and which("aplay"):
        return "alsa"
    return None


def _find_xvf3800_cards(cards_path: Path) -> list[str]:
    """ALSA card numbers whose ``/proc/asound/cards`` line names the reSpeaker.

    Never raises: a missing or unreadable file (a non-Linux host, a
    container without ``/proc/asound``) degrades to an empty list, which
    :meth:`HostEndpoint._resolve_device` reads as "fall back to the
    ALSA/pipewire default", not as a fault.
    """
    try:
        text = cards_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    found: list[str] = []
    for line in text.splitlines():
        if "XVF3800" not in line:
            continue
        head = line.strip().split(None, 1)
        if head and head[0].isdigit():
            found.append(head[0])
    return found


def _build_capture_argv(backend: str, device: object, rate: int, channels: int) -> list[str]:
    """Cited from ``lobes-cli/scripts/realtime-he-accept.py``'s ``build_capture_argv``.

    Round 7: for the ``pipewire`` backend, *device* MUST be a resolved
    pipewire ``node.name`` (:func:`HostEndpoint._resolve_pipewire_targets`)
    — never an ALSA card index. ``pw-play``/``pw-record --target`` accepts a
    node name or id; an unresolvable value silently falls back to the
    DEFAULT sink/source rather than erroring, which is exactly the round 7
    blocker (a card index landed on the wrong device by luck). The ``alsa``
    backend is unaffected: *device* there is still the ALSA card number from
    ``/proc/asound/cards``.
    """
    if backend == "alsa":
        target = f"plughw:{device},0" if device is not None else "default"
        return [
            "arecord",
            "-D",
            target,
            "-f",
            "S16_LE",
            "-r",
            str(rate),
            "-c",
            str(channels),
            "-t",
            "raw",
            "-q",
        ]
    argv = ["pw-record"]
    if device is not None:
        argv += ["--target", str(device)]
    argv += ["--rate", str(rate), "--channels", str(channels), "--format", "s16", "-"]
    return argv


def _build_playback_argv(backend: str, device: object, rate: int, channels: int) -> list[str]:
    """Cited from ``lobes-cli/scripts/realtime-he-accept.py``'s ``build_playback_argv``.

    Round 7: same node-name-not-card-index rule as :func:`_build_capture_argv`.
    Round 8 addendum: requests :data:`PLAYER_LATENCY_MS` explicitly rather
    than leaving pw-play at its own 100 ms default — see that constant's
    docstring. ``aplay``'s closest equivalent is ``--buffer-time``, which
    aplay documents in MICROSECONDS; if a future alsa-utils build ever
    rejects the flag, that is a construction-time surprise this module has
    not yet needed to degrade around, since ``--buffer-time`` has shipped in
    alsa-utils for well over a decade.
    """
    if backend == "alsa":
        target = f"plughw:{device},0" if device is not None else "default"
        return [
            "aplay",
            "-D",
            target,
            "-f",
            "S16_LE",
            "-r",
            str(rate),
            "-c",
            str(channels),
            "-t",
            "raw",
            "-q",
            "--buffer-time",
            str(PLAYER_LATENCY_MS * 1000),
        ]
    argv = ["pw-play"]
    if device is not None:
        argv += ["--target", str(device)]
    argv += [
        "--rate",
        str(rate),
        "--channels",
        str(channels),
        "--format",
        "s16",
        "--latency",
        f"{PLAYER_LATENCY_MS}ms",
        "-",
    ]
    return argv
