"""embodiment.daemon.text_turns_service — the typed-turn service.

Moved out of ``embodiment.daemon.text_turns`` unchanged; ``text_turns`` re-exports every name.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Optional

from embodiment import safe_reason
from embodiment.daemon import history
from embodiment.daemon.text_turns_audio import _turn_serial
from embodiment.daemon.text_turns_clip import _TextClip
from embodiment.daemon.text_turns_speak import _TextSpeak
from embodiment.daemon.text_turns_types import (
    _MAX_DEGRADATIONS,
    REFUSED_EMPTY,
    REFUSED_NOT_TEXT,
    REFUSED_TEXT_TOO_LONG,
    TEXT_TURN_BUSY,
    TEXT_TURN_FAILED,
    TEXT_TURN_NO_SESSION,
    TEXT_TURN_SESSION_FAILED,
    SttFn,
    TextTurnResult,
    TextTurnsConfig,
    TtsFn,
)
from embodiment.silence import SilentReply
from embodiment.voice import http_synthesize


def _facade() -> Any:
    """The ``text_turns`` module, looked up at call time so a patch of its names lands."""
    from embodiment.daemon import text_turns

    return text_turns


class TextTurns(_TextSpeak, _TextClip):
    """Typed turns, per-message speech and clip transcription. Never raises."""

    def __init__(
        self,
        *,
        run_text_turn: Callable[[str], Any],
        session: Any = None,
        tts: Optional[TtsFn] = None,
        stt: Optional[SttFn] = None,
        config: Optional[TextTurnsConfig] = None,
        record: Optional[Callable[[str, str], None]] = None,
        clock: Callable[[], float] = time.monotonic,
        hold_conversation: Optional[Callable[[], bool]] = None,
        release_conversation: Optional[Callable[[], None]] = None,
        recordings: Any = None,
    ) -> None:
        self._run_text_turn = run_text_turn
        #: Where a clip is kept before it is transcribed (d10); None keeps nothing.
        self._recordings = recordings
        self._hold_conversation = hold_conversation
        self._release_conversation = release_conversation
        self._session = session
        self._config = config or TextTurnsConfig()
        self._tts = tts if tts is not None else http_synthesize
        self._stt = stt if stt is not None else self._default_stt
        self._record_sink = record
        self._clock = clock
        self.degradations: list[tuple[str, str]] = []
        self.sink_failures = 0

    def _default_stt(self, audio: bytes, filename: str, content_type: str) -> str:
        return _facade().http_transcribe(audio, filename, content_type, self._config)

    def _record(self, code: str, reason: str) -> None:
        """Keep the degradation and hand it to the daemon's sink; the sink may fail."""
        if len(self.degradations) < _MAX_DEGRADATIONS:
            self.degradations.append((code, reason))
        if self._record_sink is None:
            return
        try:
            self._record_sink(code, reason)
        except Exception:  # noqa: BLE001  # the sink is a seam; the handler still returns
            self.sink_failures += 1  # counted, and the degradation is still on self.degradations

    def _current_session(self) -> Any:
        session = self._session
        if session is not None and callable(session):
            try:
                session = session()
            except Exception as exc:  # noqa: BLE001
                self._record(TEXT_TURN_SESSION_FAILED, safe_reason.describe_exception(exc))
                return None
        return session

    # -- typed turns ---------------------------------------------------------

    def handle_text(
        self,
        text: object,
        *,
        via: str = "typed",
        recording: Optional[dict] = None,
        timestamps: Optional[list] = None,
    ) -> TextTurnResult:
        """Run one typed message as a turn in the current session; reply as text.

        *via* is written beside the user turn in the session log: how it arrived
        (``typed``, or a clip's ``recorded`` / ``uploaded`` / ``clip``; d7), and
        *recording* the kept clip it was transcribed from (d10). *timestamps* are
        its typed times (d12); a typed message without them is stamped ``received``.
        """
        if timestamps is None:
            timestamps = history.stamps(history.stamp(history.STAMP_RECEIVED, time.time()))
        try:
            return self._handle_text(text, via, recording, timestamps)
        except Exception as exc:  # noqa: BLE001  # degrade, never raise
            self._record(TEXT_TURN_FAILED, safe_reason.describe_exception(exc))
            return TextTurnResult(False, code=TEXT_TURN_FAILED, http_status=500)

    def _handle_text(
        self,
        text: object,
        via: str = "typed",
        recording: Optional[dict] = None,
        timestamps: Optional[list] = None,
    ) -> TextTurnResult:
        if not isinstance(text, str):
            return TextTurnResult(False, code=REFUSED_NOT_TEXT, http_status=400)
        message = text.strip()
        if not message:
            return TextTurnResult(False, code=REFUSED_EMPTY, http_status=400)
        if len(message) > self._config.max_text_chars:
            return TextTurnResult(False, code=REFUSED_TEXT_TOO_LONG, http_status=413)
        hold = self._hold_conversation
        if hold is not None and not hold():
            self._record(TEXT_TURN_BUSY, "the conversation was busy; nothing was written")
            return TextTurnResult(False, code=TEXT_TURN_BUSY, http_status=503)
        try:
            return self._turn_in_conversation(message, via, recording, timestamps or [])
        finally:
            if hold is not None and self._release_conversation is not None:
                self._release_conversation()

    def _turn_in_conversation(
        self,
        message: str,
        via: str = "typed",
        recording: Optional[dict] = None,
        timestamps: Optional[list] = None,
    ) -> TextTurnResult:
        session = self._current_session()
        if session is None:
            self._record(TEXT_TURN_NO_SESSION, "typed turn ran without a session")
        else:
            metadata: dict[str, Any] = {"via": via, "timestamps": list(timestamps or [])}
            if recording:
                metadata["recording"] = recording
            self._session_call(lambda: session.add_user(message, metadata=metadata))

        try:
            result = self._run_text_turn(message)
        except Exception as exc:  # noqa: BLE001
            self._record(TEXT_TURN_FAILED, safe_reason.describe_exception(exc))
            return TextTurnResult(False, code=TEXT_TURN_FAILED, http_status=500)
        reply = result if isinstance(result, str) else getattr(result, "spoken", None)
        if isinstance(reply, SilentReply):
            return TextTurnResult(True, turn_serial=_turn_serial(result), silent=True)
        if not isinstance(reply, str) or not reply.strip():
            self._record(TEXT_TURN_FAILED, "turn produced no reply text")
            return TextTurnResult(False, code=TEXT_TURN_FAILED, http_status=500)

        if session is not None:
            generated = history.stamps(history.stamp(history.STAMP_GENERATED, time.time()))
            metadata: dict[str, Any] = {"timestamps": generated}
            ref = getattr(result, history.TURN_REF_FIELD, None)
            if history.valid_ref(ref):
                metadata[history.TURN_REF_FIELD] = ref  # what a correction names (D5)
            self._session_call(lambda: session.add_assistant(reply, metadata=metadata))
        return TextTurnResult(True, reply=reply, turn_serial=_turn_serial(result))

    def _session_call(self, call: Callable[[], Any]) -> None:
        try:
            call()
        except Exception as exc:  # noqa: BLE001  # the session is a seam
            self._record(TEXT_TURN_SESSION_FAILED, safe_reason.describe_exception(exc))

    # -- the speak button ----------------------------------------------------

    # -- clips ---------------------------------------------------------------
