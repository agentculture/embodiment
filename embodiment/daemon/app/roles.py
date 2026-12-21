"""embodiment.daemon.app.roles, split out of :mod:`embodiment.daemon.app`.

The live text of a streamed reply, the role holder, and the gateway seams the app is
handed (:func:`gateway_seam`, :func:`gateway_summariser`).
"""

from __future__ import annotations

import contextlib
import threading
import time
import urllib.error
from typing import Any, Callable, Optional

from embodiment import safe_reason
from embodiment.contract import ModelResponse
from embodiment.daemon.app.config import AppConfig
from embodiment.daemon.app.http import (
    APP_STREAM_FAILED,
    MAX_STREAM_EVENT_CHARS,
    STREAM_END,
    STREAM_PUBLISH_INTERVAL_S,
    STREAM_STEP,
    _feed,
    http_complete,
)
from embodiment.daemon.app.prompts import SUMMARY_MAX_TOKENS, SUMMARY_PROMPT
from embodiment.mesh_client import PresenceGauge


class _LiveText:
    """A typed turn's streamed text, published as cumulative ``stream`` events (d5).

    Called with ``(channel, piece)`` on the turn's own thread; ``step`` starts a new
    model call. Each event carries the channel's text so far in this step, scrubbed,
    so a dropped event is superseded by the next one. Never raises into the turn.
    """

    def __init__(
        self,
        publish: Callable[[str, dict[str, Any]], Any],
        redact: Callable[[str], str],
        request_id: str,
        record: Optional[Callable[[str, str], Any]] = None,
    ) -> None:
        self._publish = publish
        self._redact = redact
        self._request_id = request_id
        self._record = record
        self._broken = False
        self._step = 0
        self._text: dict[str, list[str]] = {"reasoning": [], "content": []}
        self._sent_at: dict[str, float] = {}
        self._dirty: set[str] = set()

    def __call__(self, channel: str, piece: str) -> None:
        if self._broken:
            return
        try:
            self._take(channel, piece)
        except Exception as exc:  # noqa: BLE001  # the live view may fail; the turn may not
            self._broken = True
            if self._record is not None:
                self._record(
                    APP_STREAM_FAILED, f"live text stopped: {safe_reason.describe_exception(exc)}"
                )

    def _take(self, channel: str, piece: str) -> None:
        if channel == STREAM_STEP:
            if any(self._text.values()):
                self.flush()
                self._step += 1
                self._text = {"reasoning": [], "content": []}
            return
        if channel not in self._text or not piece:
            return
        self._text[channel].append(piece)
        self._dirty.add(channel)
        now = time.monotonic()
        if now - self._sent_at.get(channel, float("-inf")) >= STREAM_PUBLISH_INTERVAL_S:
            self._send(channel, now)

    def flush(self) -> None:
        """Send every channel with text not yet published."""
        if self._broken:
            return
        try:
            for channel in sorted(self._dirty):
                self._send(channel, time.monotonic())
        except Exception as exc:  # noqa: BLE001  # as __call__: recorded, never raised
            self._broken = True
            if self._record is not None:
                self._record(
                    APP_STREAM_FAILED, f"live text stopped: {safe_reason.describe_exception(exc)}"
                )

    def _send(self, channel: str, now: float) -> None:
        self._sent_at[channel] = now
        self._dirty.discard(channel)
        text = self._redact("".join(self._text[channel]))
        self._publish(
            "stream",
            {
                "request_id": self._request_id,
                "channel": channel,
                "text": text[-MAX_STREAM_EVENT_CHARS:],
                "cut": len(text) > MAX_STREAM_EVENT_CHARS,
                "step": self._step,
            },
        )


class RoleHolder:
    """The ONE place a completion reads which chat role it asks, and under what bound.

    The gateway seam (:func:`gateway_seam`) and the voice path read it; the daemon
    sets it per turn (:meth:`using`, thread-local, so a typed turn and a spoken turn
    on two threads never see each other's role). Unset, it is the configured
    speaker under the text completion deadline: byte-for-byte what ran before t12.
    """

    def __init__(self, role: str = "senses", deadline: float = 60.0) -> None:
        self._default = (role, float(deadline))
        self._tls = threading.local()

    def sink(self) -> Optional[Callable[[str, str], None]]:
        """Where this thread's streamed pieces go (deviation d5), or ``None``."""
        return getattr(self._tls, "sink", None)

    @contextlib.contextmanager
    def streaming(self, sink: Optional[Callable[[str, str], None]]) -> Any:
        """Feed every streamed piece of the completions inside this block to *sink*
        (``None``: to nothing, inside a block that otherwise would)."""
        previous = getattr(self._tls, "sink", None)
        self._tls.sink = sink
        try:
            yield
        finally:
            self._tls.sink = previous

    def current(self) -> tuple[str, float]:
        """``(role, deadline)`` for a completion on this thread."""
        return getattr(self._tls, "target", None) or self._default

    @contextlib.contextmanager
    def using(
        self,
        role: str,
        deadline: float,
        *,
        stream: bool = False,
        template_kwargs: Optional[dict[str, Any]] = None,
    ) -> Any:
        """Ask *role* under *deadline* for the completions inside this block.

        With *stream* (typed turns, d5; spoken turns with ``EMBODIMENT_SPOKEN_STREAM=on``)
        the completion streams and *deadline* bounds the silence between chunks; without
        it (spoken turns by default) *deadline* stays the bound on the whole completion,
        which the voice gate derived as a total. *template_kwargs* goes in the body as
        ``chat_template_kwargs`` (``EMBODIMENT_SPOKEN_THINKING=off``); ``None`` adds nothing.
        """
        previous = getattr(self._tls, "target", None)
        previous_stream = getattr(self._tls, "stream", False)
        previous_kwargs = getattr(self._tls, "template_kwargs", None)
        self._tls.target = (role, float(deadline))
        self._tls.stream = stream
        self._tls.template_kwargs = template_kwargs
        try:
            yield
        finally:
            self._tls.target = previous
            self._tls.stream = previous_stream
            self._tls.template_kwargs = previous_kwargs

    def template_kwargs(self) -> Optional[dict[str, Any]]:
        """This thread's ``chat_template_kwargs`` (set by :meth:`using`), or ``None``."""
        return getattr(self._tls, "template_kwargs", None)

    def streams(self) -> bool:
        """Whether this thread's completions stream (set by :meth:`using`)."""
        return bool(getattr(self._tls, "stream", False))


def _mesh_presence(client: Any) -> Optional[dict[str, Any]]:
    """``status.mesh.presence`` (#121): what Gwen last published, and how many lines;
    ``None`` from a client without :meth:`MeshClient.presence` (which never raises)."""
    reader = getattr(client, "presence", None)
    return dict(reader()) if callable(reader) else None


def gateway_seam(
    config: "AppConfig",
    holder: RoleHolder,
    presence: Optional[PresenceGauge] = None,
    record: Optional[Callable[[str, str], Any]] = None,
) -> Callable[..., ModelResponse]:
    """The daemon's chat seam: :func:`http_complete` on the role *holder* names.

    With *presence* every completion runs inside :meth:`PresenceGauge.busy`, so the
    mesh row reads ``thinking`` exactly while a model call is in flight (#121). A gateway
    that answers 400 to a body carrying ``chat_template_kwargs`` (spoken thinking off) is
    recorded to *record* as :data:`APP_SPOKEN_THINKING_REFUSED`, naming the switch, and the
    completion is asked once more without the field (review of PR 142, N5)."""

    def seam(messages: list[dict[str, Any]], tools: Any = None) -> ModelResponse:
        role, deadline = holder.current()
        sink = holder.sink()
        stream = holder.streams() or sink is not None
        if stream:
            _feed(sink, STREAM_STEP, "")  # a new model step: the page starts a fresh view

        def ask(template_kwargs: Optional[dict[str, Any]]) -> ModelResponse:
            return http_complete(
                messages,
                tools=tools,
                gateway_url=config.gateway_url,
                api_key=config.api_key,
                role=role,
                deadline=deadline,
                stream=stream,
                on_delta=sink,
                **_kwargs_if_any(template_kwargs),
            )

        with presence.busy() if presence is not None else contextlib.nullcontext():
            reply = _without_refused_kwargs(ask, holder.template_kwargs(), record)
        if stream:
            _feed(sink, STREAM_END, "tools" if reply.tool_calls else "")
        return reply

    return seam


#: The gateway refused a spoken completion's ``chat_template_kwargs`` (HTTP 400): the switch
#: ``EMBODIMENT_SPOKEN_THINKING=off`` is not served by that role; asked again without it.
APP_SPOKEN_THINKING_REFUSED = "app-spoken-thinking-refused"


def _without_refused_kwargs(
    ask: Callable[[Optional[dict[str, Any]]], ModelResponse],
    template_kwargs: Optional[dict[str, Any]],
    record: Optional[Callable[[str, str], Any]],
) -> ModelResponse:
    """``ask(template_kwargs)``, and once more without them when the gateway answered 400."""
    try:
        return ask(template_kwargs)
    except urllib.error.HTTPError as exc:
        if template_kwargs is None or exc.code != 400:
            raise
        if record is not None:
            record(
                APP_SPOKEN_THINKING_REFUSED,
                "the gateway answered 400 to chat_template_kwargs "
                "(EMBODIMENT_SPOKEN_THINKING=off); asked again without it",
            )
        return ask(None)


def _kwargs_if_any(template_kwargs: Optional[dict[str, Any]]) -> dict[str, Any]:
    """``{"template_kwargs": ...}`` when set, else ``{}``: unset, the call is what it was."""
    return {} if template_kwargs is None else {"template_kwargs": template_kwargs}


def gateway_summariser(
    config: "AppConfig", presence: Optional[PresenceGauge] = None
) -> Callable[[list[dict[str, Any]]], str]:
    """The end-of-session summary seam: one call on the CONFIGURED role, its own prompt.

    Wired because it was the missing half of the memory lane — ``Session.close``
    writes a summary record only when it is GIVEN a summariser, and a daemon built
    without one reported ``session-summary-not-provided`` and wrote nothing, which is
    exactly what the live runs showed. Bounded by the close step that calls it. It
    never reads :class:`RoleHolder`: the summary stays on the configured speaker
    (:data:`ENV_SPEAKER_ROLE`) whatever model a conversation chose (t12).
    """

    def summarise(messages: list[dict[str, Any]]) -> str:
        with presence.busy() if presence is not None else contextlib.nullcontext():
            reply = http_complete(
                [{"role": "system", "content": SUMMARY_PROMPT}, *messages],
                gateway_url=config.gateway_url,
                api_key=config.api_key,
                role=config.role,
                max_tokens=SUMMARY_MAX_TOKENS,
                deadline=config.session_summary_deadline,
            )
        return reply.content

    return summarise
