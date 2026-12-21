"""embodiment.daemon.text_turns.clip — handling a spoken clip, for ``TextTurns``.

Moved out of ``embodiment.daemon.text_turns`` unchanged; ``text_turns`` re-exports every name.
"""

from __future__ import annotations

import math
import time
from typing import Any, Optional

from embodiment import safe_reason
from embodiment.daemon import history
from embodiment.daemon.text_turns.audio import _client_stamp, probe_clip
from embodiment.daemon.text_turns.types import (
    CLIP_EMPTY_TRANSCRIPT,
    CLIP_STT_FAILED,
    CLIP_STT_MALFORMED,
    REFUSED_CLIP_TOO_BIG,
    REFUSED_CLIP_TOO_LONG,
    REFUSED_CLIP_UNREADABLE,
    REFUSED_CLIP_UNSUPPORTED,
    REFUSED_EMPTY,
    ClipResult,
)


class _TextClip:
    """Methods of ``TextTurns``, moved here unchanged."""

    def handle_clip(
        self,
        audio: object,
        *,
        declared_duration_s: object = None,
        via: str = "clip",
        client_at: object = None,
    ) -> ClipResult:
        """Transcribe a clip in memory and run the transcript as a typed turn.

        Refusals (413/415/400) happen BEFORE any call to the stt lane. The clip
        is never written anywhere; it is dropped when this call returns.
        """
        try:
            return self._handle_clip(audio, declared_duration_s, via, client_at)
        except Exception as exc:  # noqa: BLE001
            self._record(CLIP_STT_FAILED, safe_reason.describe_exception(exc))
            return ClipResult(False, code=CLIP_STT_FAILED, http_status=502)

    def _keep(
        self, data: bytes, probe: Any, via: str, duration: Any, timestamps: list
    ) -> Optional[dict]:
        store = self._recordings
        if store is None:
            return None
        try:
            return store.save(
                data,
                extension=probe.extension,
                content_type=probe.content_type,
                via=via,
                duration_s=duration,
                timestamps=timestamps,
            )
        except Exception as exc:  # noqa: BLE001  # the store is a seam; the turn still runs
            self._record(CLIP_STT_FAILED, f"recording: {safe_reason.describe_exception(exc)}")
            return None

    def _handle_clip(
        self, audio: object, declared: object, via: str = "clip", client_at: object = None
    ) -> ClipResult:
        received = time.time()
        if not isinstance(audio, (bytes, bytearray)) or not audio:
            return ClipResult(False, code=REFUSED_EMPTY, http_status=400)
        cfg = self._config
        if len(audio) > cfg.max_clip_bytes:
            return ClipResult(False, code=REFUSED_CLIP_TOO_BIG, http_status=413)
        data = bytes(audio)
        probe = probe_clip(data)
        if probe.unreadable:
            return ClipResult(False, code=REFUSED_CLIP_UNREADABLE, http_status=400)
        if probe.kind == "unknown":
            return ClipResult(False, code=REFUSED_CLIP_UNSUPPORTED, http_status=415)
        duration = probe.duration_s
        # A caller-declared duration is untrusted and can only refuse MORE.
        if isinstance(declared, (int, float)) and not isinstance(declared, bool):
            if not math.isnan(declared) and declared > cfg.max_clip_seconds:
                return ClipResult(False, code=REFUSED_CLIP_TOO_LONG, http_status=413)
        if duration is not None and duration > cfg.max_clip_seconds:
            return ClipResult(
                False, duration_s=duration, code=REFUSED_CLIP_TOO_LONG, http_status=413
            )

        # Kept BEFORE transcription (d10): that it was sent is the fact a recording
        # proves, whether or not the words come back.
        # The page's own time is a claim (``by: client``): when a recording was made,
        # or an uploaded file's own date (d12).
        claimed = _client_stamp(via, client_at)
        recording = self._keep(data, probe, via, duration, history.stamps(claimed))
        try:
            transcript = self._stt(data, f"clip.{probe.extension}", probe.content_type)
        except Exception as exc:  # noqa: BLE001
            self._record(CLIP_STT_FAILED, safe_reason.describe_exception(exc))
            return ClipResult(False, duration_s=duration, code=CLIP_STT_FAILED, http_status=502)
        if not isinstance(transcript, str):
            self._record(CLIP_STT_MALFORMED, "stt returned a non-text transcript")
            return ClipResult(False, duration_s=duration, code=CLIP_STT_MALFORMED, http_status=502)
        transcript = transcript.strip()
        if not transcript:
            self._record(CLIP_EMPTY_TRANSCRIPT, "the clip transcribed to nothing")
            return ClipResult(
                False, duration_s=duration, code=CLIP_EMPTY_TRANSCRIPT, http_status=422
            )
        turn = self.handle_text(
            transcript,
            via=via,
            recording=recording,
            timestamps=history.stamps(
                claimed,
                history.stamp(history.STAMP_RECEIVED, received),
                history.stamp(history.STAMP_TRANSCRIBED, time.time()),
            ),
        )
        return ClipResult(
            turn.ok,
            transcript=transcript,
            reply=turn.reply,
            duration_s=duration,
            code=turn.code,
            http_status=turn.http_status,
            turn_serial=turn.turn_serial,
        )
