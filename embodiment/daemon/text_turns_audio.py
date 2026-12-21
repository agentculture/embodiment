"""embodiment.daemon.text_turns_audio — probing a clip, the WAV wrapper and the HTTP transcriber.

Moved out of ``embodiment.daemon.text_turns`` unchanged; ``text_turns`` re-exports every name.
"""

from __future__ import annotations

import io
import json
import struct
import urllib.request
import uuid
import wave
from typing import Any, Optional

from embodiment.audio.features import SAMPLE_RATE_HZ
from embodiment.daemon import history
from embodiment.daemon.text_turns_types import (
    MAX_TRANSCRIPT_BYTES,
    TRANSCRIPTION_ROUTE,
    WAV_MIME,
    ClipProbe,
    TextTurnsConfig,
)
from embodiment.voice import _REDIRECT_REFUSING_OPENER, BYTES_PER_SAMPLE, _read_bounded


def _probe_wav(data: bytes) -> Optional[float]:
    with wave.open(io.BytesIO(data), "rb") as handle:
        rate = handle.getframerate()
        return handle.getnframes() / rate if rate > 0 else None


def _probe_ogg(data: bytes) -> Optional[float]:
    """Duration from the last page's granule position and the stream's rate."""
    head = data[:512]
    if b"OpusHead" in head:
        rate = 48000  # Opus granules are always 48 kHz
    elif b"\x01vorbis" in head:
        at = head.index(b"\x01vorbis")
        if len(head) < at + 16:
            return None
        rate = struct.unpack_from("<I", head, at + 12)[0]
    else:
        return None
    last = data.rfind(b"OggS", max(0, len(data) - 65536))
    if last < 0 or len(data) < last + 14 or rate <= 0:
        return None
    granule = struct.unpack_from("<q", data, last + 6)[0]
    return granule / rate if granule >= 0 else None


def probe_clip(data: bytes) -> ClipProbe:
    """Classify *data* by magic bytes and read its duration if the header has one.

    Never raises. A header that claims a format and fails to parse is
    ``unreadable`` (refused); an unrecognised one is ``unknown`` (refused,
    415) — the gateway is not asked to guess at arbitrary bytes.
    """
    try:
        if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
            try:
                return ClipProbe("wav", WAV_MIME, "wav", _probe_wav(data))
            except (wave.Error, EOFError, ZeroDivisionError, struct.error):
                return ClipProbe("wav", WAV_MIME, "wav", None, unreadable=True)
        if data[:4] == b"OggS":
            return ClipProbe("ogg", "audio/ogg", "ogg", _probe_ogg(data))
        if data[:4] == b"\x1a\x45\xdf\xa3":
            return ClipProbe("webm", "audio/webm", "webm", None)
        if data[4:8] == b"ftyp":
            return ClipProbe("mp4", "audio/mp4", "mp4", None)
        if data[:4] == b"fLaC":
            return ClipProbe("flac", "audio/flac", "flac", None)
        if data[:3] == b"ID3" or data[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
            return ClipProbe("mp3", "audio/mpeg", "mp3", None)
    except Exception:  # noqa: BLE001  # a probe must not be the thing that raises
        return ClipProbe("unknown", "", "", None, unreadable=True)
    return ClipProbe("unknown", "", "", None)


def _turn_serial(result: object) -> Optional[int]:
    """The ``turn_serial`` a turn's result carried, when it is a real int."""
    serial = getattr(result, "turn_serial", None)
    return serial if isinstance(serial, int) and not isinstance(serial, bool) else None


def pcm_to_wav(pcm: bytes, sample_rate: int = SAMPLE_RATE_HZ) -> bytes:
    """Wrap pcm16 mono in a WAV container, in memory, so a browser can play it."""
    out = io.BytesIO()
    with wave.open(out, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(BYTES_PER_SAMPLE)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm)
    return out.getvalue()


def _multipart(fields: dict[str, str], filename: str, content_type: str, audio: bytes):
    boundary = f"embodiment-{uuid.uuid4().hex}"
    parts: list[bytes] = []
    for name, value in fields.items():
        disposition = f'Content-Disposition: form-data; name="{name}"'
        parts.append(f"--{boundary}\r\n{disposition}\r\n\r\n{value}\r\n".encode())
    parts.append(
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
            f'filename="{filename}"\r\nContent-Type: {content_type}\r\n\r\n'
        ).encode()
    )
    parts.extend([audio, f"\r\n--{boundary}--\r\n".encode()])
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def http_transcribe(
    audio: bytes,
    filename: str,
    content_type: str,
    config: TextTurnsConfig,
    *,
    opener: Optional[Any] = None,
) -> str:
    """``POST /v1/audio/transcriptions``: the clip goes in the request body, in memory.

    Raises on any failure. Redirects are refused (the bearer key stays on the
    configured origin) and the response body is read under a hard byte cap and
    a total deadline, the same discipline as :func:`embodiment.voice.http_synthesize`.
    """
    url = f"{config.gateway_url.rstrip('/')}{TRANSCRIPTION_ROUTE}"
    if not url.startswith(("http://", "https://")):
        raise ValueError("gateway_url must be http(s)")
    fields = {"response_format": "json"}
    if config.stt_model:
        fields["model"] = config.stt_model
    if config.language:
        fields["language"] = config.language
    body, ctype = _multipart(fields, filename, content_type, audio)
    headers = {"Content-Type": ctype}
    if config.api_key:
        headers["Authorization"] = f"Bearer {config.api_key}"
    request = urllib.request.Request(  # nosec B310 - scheme checked above
        url, data=body, headers=headers, method="POST"
    )
    active = opener if opener is not None else _REDIRECT_REFUSING_OPENER
    with active.open(  # nosec B310 - scheme checked above, redirects refused
        request, timeout=config.stt_deadline
    ) as response:
        raw = _read_bounded(
            response, max_bytes=MAX_TRANSCRIPT_BYTES, deadline_s=config.stt_deadline
        )
    if len(raw) > MAX_TRANSCRIPT_BYTES:
        raise ValueError("transcription response over cap")
    payload = json.loads(raw.decode("utf-8"))
    text = payload.get("text") if isinstance(payload, dict) else None
    if not isinstance(text, str):
        raise ValueError("transcription response has no text")
    return text


def _client_stamp(via: str, client_at: object) -> Optional[dict]:
    """The page's own time for a clip (d12): an upload's file date is when it was
    ``created``; anything else is when it was ``recorded``. Always ``by: client``."""
    kind = history.STAMP_CREATED if via == history.VIA_UPLOADED else history.STAMP_RECORDED
    return history.stamp(kind, client_at, by="client")
