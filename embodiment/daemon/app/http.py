"""embodiment.daemon.app.http, split out of :mod:`embodiment.daemon.app`.

The gateway completion over HTTP (:func:`http_complete`): reading its stream, joining
its tool calls, a chosen role's refusal, and the tool calls the wire carries.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Callable, Optional

from embodiment import safe_reason
from embodiment.contract import ModelResponse
from embodiment.daemon.app.codes import _safe_name
from embodiment.daemon.app.models import MAX_ERROR_BODY_BYTES
from embodiment.daemon.app.names import CHAT_ROUTE


def http_complete(
    messages: list[dict[str, Any]],
    *,
    tools: Optional[list[dict[str, Any]]] = None,
    gateway_url: str = "http://localhost:8001",
    api_key: str = "",
    role: str = "senses",
    max_tokens: int = 16000,
    deadline: float = 60.0,
    stream: bool = False,
    on_delta: Optional[Callable[[str, str], None]] = None,
    template_kwargs: Optional[dict[str, Any]] = None,
) -> ModelResponse:
    """``POST /v1/chat/completions`` on the lobes gateway, resolving by ROLE name.

    With *stream* (deviation d5) the gateway answers server-sent chunks and *deadline*
    is the socket read timeout between them: a bound on SILENCE, never on the answer's
    length (lesson 1; the 2026-10-31 probe measured first token <= 0.25 s and the
    longest gap 0.32 s on senses, cortex and worker). *on_delta* gets each piece of
    ``reasoning`` and ``content`` as it arrives; it may not break the completion.
    *template_kwargs*, when given, goes in the body as ``chat_template_kwargs`` (a spoken
    turn without thinking, ``EMBODIMENT_SPOKEN_THINKING=off``); ``None`` adds nothing.

    The role goes in ``model`` because lobes resolves a role **by name** and
    never by parsing a model name (``CLAUDE.md``, "the realtime interface").
    The key goes only into the ``Authorization`` header, never the URL.

    Raises on any failure — network, non-2xx, malformed body — so
    :func:`embodiment.turn.turn` can fold it through its own single
    exception-to-reason site. **Unverified against a live gateway**: every
    test injects a fake seam, and the live dial is plan task ``t21``.
    """
    origin = gateway_url.rstrip("/")
    url = f"{origin}{CHAT_ROUTE}"
    if not url.startswith(("http://", "https://")):
        raise ValueError("gateway_url must be http(s)")
    body = _chat_body(messages, tools, role, max_tokens, stream, template_kwargs)
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = urllib.request.Request(  # nosec B310 - scheme checked above
        url, data=body, headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(  # nosec B310 - scheme checked above
            request, timeout=deadline
        ) as response:
            # A gateway (or a role) that ignores ``stream`` answers plain JSON: read that.
            streamed = stream and _is_event_stream(response)
            if streamed:
                message, usage = _read_stream(response, on_delta)
            else:
                raw = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        unavailable = _role_unavailable(exc, role)
        if unavailable is not None:
            raise unavailable from None
        raise
    if not streamed:
        message, usage = _message_and_usage(raw)
    return ModelResponse.from_dict(
        {
            "content": message.get("content") or "",
            "reasoning": message.get("reasoning") or message.get("reasoning_content") or "",
            "tool_calls": _wire_tool_calls(message.get("tool_calls")),
            "prompt_tokens": usage.get("prompt_tokens") or 0,
            "completion_tokens": usage.get("completion_tokens") or 0,
        }
    )


def _chat_body(
    messages: list[dict[str, Any]],
    tools: Optional[list[dict[str, Any]]],
    role: str,
    max_tokens: int,
    stream: bool,
    template_kwargs: Optional[dict[str, Any]] = None,
) -> bytes:
    """The ``/v1/chat/completions`` request body: the role by name, tools when any."""
    payload: dict[str, Any] = {"model": role, "messages": messages, "max_tokens": max_tokens}
    if tools:
        payload["tools"] = tools
    if template_kwargs is not None:
        payload["chat_template_kwargs"] = dict(template_kwargs)
    if stream:
        payload["stream"] = True
        payload["stream_options"] = {"include_usage": True}
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _message_and_usage(raw: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """A non-streamed reply's first message and its usage (each ``{}`` when absent)."""
    choices = raw.get("choices") or []
    message = (choices[0].get("message") if choices else None) or {}
    return message, raw.get("usage") or {}


#: The most text one streamed completion may carry (reasoning + answer + tool arguments).
#: ``max_tokens`` bounds a well-behaved model; this bounds a misbehaving stream.
MAX_STREAM_CHARS = 1_000_000


def _is_event_stream(response: Any) -> bool:
    headers = getattr(response, "headers", None)
    ctype = headers.get("Content-Type", "") if hasattr(headers, "get") else ""
    return isinstance(ctype, str) and ctype.lower().startswith("text/event-stream")


def _read_stream(
    response: Any, on_delta: Optional[Callable[[str, str], None]]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Assemble a streamed completion into ``(message, usage)``, the non-streamed shapes.

    Lines that are not ``data:`` JSON are skipped; ``[DONE]`` ends it, and so does the
    end of the body. Tool-call pieces are joined by their ``index``.
    """
    text: dict[str, list[str]] = {"content": [], "reasoning": []}
    calls: dict[int, dict[str, Any]] = {}
    usage: dict[str, Any] = {}
    size = 0
    for raw_line in response:
        chunk = _stream_chunk(raw_line)
        if chunk is _STREAM_DONE:
            break
        if not isinstance(chunk, dict):
            continue
        if isinstance(chunk.get("usage"), dict):
            usage = chunk["usage"]
        size += _take_chunk(chunk, text, calls, on_delta)
        if size > MAX_STREAM_CHARS:
            raise ValueError("the streamed completion exceeded its size bound")
    message = {
        "content": "".join(text["content"]),
        "reasoning": "".join(text["reasoning"]),
        "tool_calls": [calls[i] for i in sorted(calls)],
    }
    return message, usage


#: :func:`_stream_chunk`'s answer for the ``[DONE]`` line.
_STREAM_DONE = object()
#: Where each channel's piece is read from in a streamed delta.
_DELTA_KEYS = (("reasoning", ("reasoning", "reasoning_content")), ("content", ("content",)))


def _stream_chunk(raw_line: bytes) -> Any:
    """One SSE line as its JSON chunk, :data:`_STREAM_DONE`, or ``None`` (skip it)."""
    line = raw_line.decode("utf-8", "replace").strip()
    if not line.startswith("data:"):
        return None
    data = line[5:].strip()
    if data == "[DONE]":
        return _STREAM_DONE
    try:
        return json.loads(data)
    except (ValueError, RecursionError):
        return None


def _take_chunk(
    chunk: dict[str, Any],
    text: dict[str, list[str]],
    calls: dict[int, dict[str, Any]],
    on_delta: Optional[Callable[[str, str], None]],
) -> int:
    """Fold every choice's delta of one chunk in; the characters added."""
    size = 0
    for choice in chunk.get("choices") or []:
        delta = choice.get("delta") if isinstance(choice, dict) else None
        if isinstance(delta, dict):
            size += _take_delta(delta, text, calls, on_delta)
    return size


def _take_delta(
    delta: dict[str, Any],
    text: dict[str, list[str]],
    calls: dict[int, dict[str, Any]],
    on_delta: Optional[Callable[[str, str], None]],
) -> int:
    """Fold one delta's reasoning, content and tool-call pieces in; the characters added."""
    size = 0
    for channel, keys in _DELTA_KEYS:
        piece = next((delta[k] for k in keys if isinstance(delta.get(k), str)), "")
        if piece:
            text[channel].append(piece)
            size += len(piece)
            _feed(on_delta, channel, piece)
    return size + _join_tool_calls(calls, delta.get("tool_calls"))


#: The live view of a typed turn (d5) failed and stopped for that turn; the answer still lands.
APP_STREAM_FAILED = "app-stream-failed"
#: The pseudo-channel a seam sends before each model call (d5): a new step begins.
STREAM_STEP = "step"
#: The pseudo-channel a seam sends after each streamed model call returns: its piece is
#: ``"tools"`` when the step called a tool, else ``""`` (the spoken stream reads it).
STREAM_END = "end"
#: Live text is published at most this often per channel (seconds); a judgement call
#: for a page to read, not a measured value. The last text of a step is always sent.
STREAM_PUBLISH_INTERVAL_S = 0.25
#: The most of one channel's text one ``stream`` event carries: the newest characters.
MAX_STREAM_EVENT_CHARS = 20_000


def _reasoning_only(sink: Callable[[str, str], None]) -> Callable[[str, str], None]:
    """*sink*, passed only step markers and reasoning (a translated turn's chosen role)."""

    def feed(channel: str, piece: str) -> None:
        if channel in (STREAM_STEP, "reasoning"):
            sink(channel, piece)

    return feed


def _join_tool_calls(calls: dict[int, dict[str, Any]], pieces: Any) -> int:
    """Fold streamed tool-call pieces into *calls* by index; the characters added."""
    added = 0
    for piece in pieces if isinstance(pieces, list) else []:
        if not isinstance(piece, dict):
            continue
        index = piece.get("index") if isinstance(piece.get("index"), int) else len(calls)
        call = calls.setdefault(
            index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}
        )
        added += _join_tool_call(call, piece)
    return added


def _join_tool_call(call: dict[str, Any], piece: dict[str, Any]) -> int:
    """Fold one tool-call piece into *call*; the characters added."""
    if isinstance(piece.get("id"), str) and piece["id"]:
        call["id"] = piece["id"]
    function = piece.get("function") if isinstance(piece.get("function"), dict) else {}
    added = 0
    for key in ("name", "arguments"):
        if isinstance(function.get(key), str):
            call["function"][key] += function[key]
            added += len(function[key])
    return added


def _feed(on_delta: Optional[Callable[[str, str], None]], channel: str, piece: str) -> None:
    """Hand one piece to the sink. The sink must not raise: :class:`_LiveText` records its
    own failure and goes quiet rather than break the completion."""
    if on_delta is not None:
        on_delta(channel, piece)


class TextModelUnavailable(RuntimeError):
    """The chosen chat role refused the request (t12): 404 ``role_infeasible``,
    503 ``role_unverified`` or 429. *token* is the gateway's error code, sanitised."""

    def __init__(self, role: str, status: int, token: str) -> None:
        super().__init__(f"role {role} unavailable: {status} {token}")
        self.role = role
        self.status = status
        self.token = token


#: Which statuses mean "this role cannot answer now", and the error code each needs
#: (``None``: any body). A 404 or 503 with another code is NOT this: it stays the
#: plain HTTP error the gateway-down path already folds.
_ROLE_REFUSALS: dict[int, Optional[str]] = {
    404: "role_infeasible",
    503: "role_unverified",
    429: None,
}


def _role_unavailable(exc: urllib.error.HTTPError, role: str) -> Optional[TextModelUnavailable]:
    """Classify a gateway refusal of *role*; ``None`` when it is not one. Never raises."""
    status = getattr(exc, "code", None)
    if status not in _ROLE_REFUSALS:
        return None
    token = _error_token(exc)
    wanted = _ROLE_REFUSALS[status]
    if wanted is not None and token != wanted:
        return None
    return TextModelUnavailable(_safe_name(role), int(status), token or str(status))


def _error_token(exc: urllib.error.HTTPError) -> str:
    """The error code in a gateway error body (``error`` as a string, or its ``code``
    or ``type``), sanitised; empty when there is none or it cannot be read."""
    try:
        body = json.loads(exc.read(MAX_ERROR_BODY_BYTES).decode("utf-8", "replace"))
    except (OSError, ValueError, RecursionError, AttributeError, TypeError):
        return ""
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        error = error.get("code") or error.get("type")
    return safe_reason.safe_label(error, fallback="") if isinstance(error, str) else ""


def _wire_tool_calls(raw: Any) -> list[dict[str, Any]]:
    """OpenAI-shaped ``message.tool_calls`` -> the contract's flat shape.

    The gateway sends ``{"id", "type", "function": {"name", "arguments"}}``
    with ``arguments`` as a JSON *string*; :class:`~embodiment.contract.ToolCall`
    reads ``{"id", "name", "arguments": {...}}``. Handed over unconverted, every
    call arrived with an EMPTY name and no arguments — which the registry
    records as ``tool-unknown`` — and nothing noticed while the registry was
    empty. Found by the first clip probe after ``d7`` bound a tool.

    Arguments that are not valid JSON become ``{}``: the tool then refuses on
    its own vocabulary (``remember`` says ``empty``; any other tool raises a
    ``TypeError`` for a missing argument, recorded as a failed step). Nothing
    silent, and the turn survives. A call that is not a mapping is dropped,
    as :meth:`ModelResponse.from_dict` already does.
    """
    calls: list[dict[str, Any]] = []
    for call in raw if isinstance(raw, (list, tuple)) else []:
        converted = _wire_tool_call(call)
        if converted is not None:
            calls.append(converted)
    return calls


def _wire_tool_call(call: Any) -> Optional[dict[str, Any]]:
    """One call of :func:`_wire_tool_calls`; ``None`` for a call that is not a mapping."""
    if not isinstance(call, dict):
        return None
    function = call.get("function")
    source = function if isinstance(function, dict) else call
    return {
        "id": str(call.get("id") or ""),
        "name": str(source.get("name") or ""),
        "arguments": _wire_tool_arguments(source.get("arguments")),
    }


def _wire_tool_arguments(arguments: Any) -> dict[str, Any]:
    """The call's ``arguments`` as a mapping: a JSON string is parsed, anything else is ``{}``."""
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments) if arguments.strip() else {}
        except (ValueError, RecursionError):
            # RecursionError too: a deeply nested ``[[[[…`` (a few tens of KB,
            # well inside one completion) is what the decoder raises for
            # depth, and it is not a ValueError. Left uncaught it escaped
            # http_complete and folded the whole turn as a failure; here the
            # arguments become {} and the tool refuses on its own vocabulary.
            arguments = {}
    if not isinstance(arguments, dict):
        arguments = {}
    return arguments
