"""The browser ear's server-event JSON builders.

Moved out of :mod:`embodiment.audio.remote` (which re-exports every name here) to keep that
module under the line cap; the parts of its design record
that describe this code follow.

Why this module cannot literally reuse ``wire.py``'s codec
------------------------------------------------------------
:mod:`embodiment.realtime.wire` is a CLIENT-role module: it *encodes* the two
client→server events (``input_audio_buffer.append``, ``session.update``) and
*decodes* server→client events. This module needs the mirror image — decode
the client events a browser sends, encode the server events a browser
expects back (``session.created``, ``session.updated``,
``response.audio.delta``) — and ``wire.py`` has no decoder or encoder for
either, because nothing on the client side of this package ever needed one.
Rather than invent a second, independent vocabulary, every constant this
module's wire shapes are built from — the event type strings
(:data:`~embodiment.realtime.wire.APPEND_EVENT_TYPE`,
:data:`~embodiment.realtime.wire.SESSION_UPDATE_EVENT_TYPE`), the declared
format (:data:`~embodiment.realtime.wire.AUDIO_FORMAT`,
:data:`~embodiment.realtime.wire.INPUT_SAMPLE_RATE`,
:data:`~embodiment.realtime.wire.CHANNELS`,
:data:`~embodiment.realtime.wire.TURN_DETECTION`,
:data:`~embodiment.realtime.wire.AEC_MODE`,
:data:`~embodiment.realtime.wire.LANGUAGE`) — is imported FROM ``wire.py``,
never restated. Only the JSON envelope plumbing around those constants is new,
and it is new because the shape it needs did not exist anywhere in this
package before this task. (Flagged in this task's delivery report as a
brief/reality gap: "reuse wire.py; do not write a second codec" could not be
followed to the letter, because the codec this task needs is not the codec
``wire.py`` owns.)

"""

from __future__ import annotations

import base64
import json
from typing import Any

from embodiment.audio.endpoint import CHANNELS
from embodiment.audio.remote.common import INTERRUPTED_EVENT_TYPE, _new_id, _timestamp_ms
from embodiment.realtime import wire


class _RemoteCodec:
    """Builders for the server events the browser is sent (mixin of :class:`RemoteEndpoint`)."""

    # -- wire encoding (server role; see module docstring) ------------------

    def _session_created_json(self) -> str:
        return json.dumps(
            {
                "type": "session.created",
                "session_id": self._session_id,
                "event_id": _new_id("event"),
                "timestamp_ms": _timestamp_ms(),
                "config": {
                    "input_audio_format": wire.AUDIO_FORMAT,
                    "input_sample_rate": wire.INPUT_SAMPLE_RATE,
                    "channels": CHANNELS,
                    "turn_detection": wire.TURN_DETECTION,
                    "aec_mode": wire.AEC_MODE,
                    "language": wire.LANGUAGE,
                },
            }
        )

    def _session_updated_json(self, payload: dict[str, Any]) -> str:
        session = payload.get("session")
        applied: dict[str, Any] = {}
        if isinstance(session, dict) and isinstance(session.get("language"), str):
            applied["language"] = session["language"]
        return json.dumps(
            {
                "type": "session.updated",
                "session_id": self._session_id,
                "event_id": _new_id("event"),
                "timestamp_ms": _timestamp_ms(),
                "session": applied,
            }
        )

    def _interrupted_json(self) -> str:
        return json.dumps(
            {
                "type": INTERRUPTED_EVENT_TYPE,
                "session_id": self._session_id,
                "event_id": _new_id("event"),
                "timestamp_ms": _timestamp_ms(),
                "response_id": self._response_id,
            }
        )

    def _audio_delta_json(self, chunk: bytes) -> str:
        return json.dumps(
            {
                "type": "response.audio.delta",
                "session_id": self._session_id,
                "event_id": _new_id("event"),
                "timestamp_ms": _timestamp_ms(),
                "response_id": self._response_id,
                "delta": base64.b64encode(chunk).decode("ascii"),
            }
        )
