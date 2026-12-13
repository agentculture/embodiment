# Cited from the culture-agents reference client (cite, do not import; D5 task t7).
#   source repository: culture-agents (github.com/agentculture/culture-agents)
#   source path:       reference/python-client/control_client.py
#   source commit:     28495b2
# The text between the "cited: begin" and "cited: end" markers is the original's, byte for byte;
# tests/test_runs_client_cited.py fails when it drifts from the pinned hash.
# Cited together with client_events.py; the two do not import each other.
"""A reference client of the culture-agents control API, standard library only.

CONTRACT VERSION 4.2 (``contract/api.json`` -> ``api_version`` in culture-agents).

CITE THIS FILE, DO NOT IMPORT IT. Copy it into the project that calls the core,
record the culture-agents commit it was copied from beside the copy, and keep a
test that fails when the cited part differs from this file's. The cited part is
everything between the ``cited: begin`` and ``cited: end`` marker lines; the
text above and below them (this header) is the original's own and may differ in
a copy. The copy is the caller's to own: change it freely, but a change to the
cited part makes the drift test fail on purpose, so that it is made here too.

What it does: find the core's socket, check the core's API version on connect
(it refuses another MAJOR, and an older MINOR), and submit a run, show it, list
runs, read its result, steer it, answer its question, cancel it and read its events
after a cursor, with a keyed retry (same body, same idempotency key) when the core
did not answer. ``control_events.py`` beside it follows and resumes; the two files
are cited together. What it does not do: the SSE stream, remote runs, validating
answers against the contract's schemas. See ``README.md``.

The run token ``submit`` returns is the caller's to keep: never printed, logged or
put in an exception message or a ``repr`` here.
"""

# --- cited: begin ---
import http.client
import json
import os
import re
import socket
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlencode

CONTRACT_VERSION = "4.2"
VERSION_HEADER = "Agents-Api-Version"
SOCKET_ENV = "CULTURE_AGENTS_SOCKET"
#: Seconds one request may take before the core counts as not answering.
DEFAULT_TIMEOUT = 10.0
#: A keyed request is sent at most this many times in all, always with the same key and body.
KEYED_ATTEMPTS = 3
KEYED_PAUSE = 0.2


class ClientError(Exception):
    """Base of every error this client raises on purpose."""


class CoreUnavailable(ClientError):
    """The core did not answer: no socket, a refused or reset connection, or a timeout.

    Not a refusal: the request may or may not have taken effect. ``idempotency_key`` is the
    key of a keyed request that ended this way (repeat it with that key), else None.
    """

    def __init__(self, path: str, reason: str) -> None:
        super().__init__(f"cannot reach the core at {path}: {reason}")
        self.path = path
        self.reason = reason
        self.idempotency_key: str | None = None


class CoreRefused(ClientError):
    """The core answered with a typed error body. ``code`` and ``detail`` are data.
    ``code`` is the contract's error code (``invalid``, ``denied``, ``not_found``, ``conflict``,
    ``unsupported``, ``unavailable`` ...), ``detail`` the error's other fields (``field`` ...).
    """

    def __init__(self, status: int, error: dict[str, Any]) -> None:
        self.status = status
        self.code = str(error["code"])
        self.message = str(error.get("message", ""))
        self.detail = {k: v for k, v in error.items() if k not in ("code", "message")}
        super().__init__(f"{self.code}: {self.message}")


class IncompatibleVersion(ClientError):
    """The core speaks another MAJOR than this client, or an older MINOR."""

    def __init__(self, client_version: str, server_version: str) -> None:
        super().__init__(f"API version: client {client_version}, core {server_version}")
        self.client_version = client_version
        self.server_version = server_version


class BadAnswer(ClientError):
    """The core answered with something that is not the contract's shape."""


@dataclass(frozen=True)
class Submission:
    """What a submit returns. ``run_token`` is the caller's to keep (None on a replay of a key)."""

    run: dict[str, Any]
    idempotency_key: str
    run_token: str | None = field(default=None, repr=False)

    def __repr__(self) -> str:
        return f"Submission(run_id={self.run.get('id')!r}, state={self.run.get('state')!r})"


def socket_path(env: dict[str, str] | None = None) -> str:
    """The control socket path, per the contract's transport section."""
    env = os.environ if env is None else env
    if env.get(SOCKET_ENV):
        return env[SOCKET_ENV]
    if env.get("XDG_RUNTIME_DIR"):
        return os.path.join(env["XDG_RUNTIME_DIR"], "culture-agents", "core.sock")
    state_home = env.get("XDG_STATE_HOME", "")
    if not state_home.startswith("/"):
        state_home = os.path.join(env.get("HOME") or os.path.expanduser("~"), ".local", "state")
    return os.path.join(state_home, "culture-agents", "core.sock")


def parse_api_version(text: str) -> tuple[int, int]:
    match = re.fullmatch(r"(\d+)\.(\d+)", text)
    if not match:
        raise ValueError("not an API version")
    return int(match[1]), int(match[2])


def versions_compatible(client: str, server: str) -> bool:
    """Same MAJOR, and the core's MINOR is at least the client's."""
    (c_major, c_minor), (s_major, s_minor) = parse_api_version(client), parse_api_version(server)
    return c_major == s_major and s_minor >= c_minor


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float) -> None:
        super().__init__("localhost", timeout=timeout)
        self._unix_path = path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        try:
            sock.connect(self._unix_path)
        except OSError:
            sock.close()
            raise
        self.sock = sock


_REASONS = {
    FileNotFoundError: "no such socket (is the core running?)",
    ConnectionRefusedError: "connection refused (is the core running?)",
    PermissionError: "permission denied (the socket is owner-only)",
    TimeoutError: "timed out",
}


def _describe(exc: BaseException) -> str:
    return next(
        (why for kind, why in _REASONS.items() if isinstance(exc, kind)), type(exc).__name__
    )


def _drop_none(body: dict[str, Any]) -> dict[str, Any]:
    """Optional fields are omitted, never null."""
    return {k: v for k, v in body.items() if v is not None}


def _key(given: str | None) -> str:
    """The caller's idempotency key, or a new one."""
    return f"ref-{uuid.uuid4().hex}" if given is None else given


def _route(run_id: str, suffix: str = "") -> str:
    return f"/v1/runs/{quote(run_id, safe='')}{suffix}"


class ControlClient:
    """One connection policy for every verb; each request opens its own connection.

    ``caller`` is ``{"kind": "operator" | "agent", "id": <mesh id>}``, recorded and not
    authenticated by the core. ``pause`` is the wait between keyed attempts.
    """

    def __init__(
        self,
        caller: dict[str, str],
        path: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        pause: float = KEYED_PAUSE,
    ) -> None:
        self.caller = dict(caller)
        self.path = path or socket_path()
        self.timeout = timeout
        self.pause = pause
        self._version: dict[str, Any] | None = None

    def _exchange(self, method: str, route: str, payload: bytes | None) -> tuple[int, Any]:
        headers = {VERSION_HEADER: CONTRACT_VERSION, "Accept": "application/json"}
        headers.update({"Content-Type": "application/json"} if payload is not None else {})
        conn = _UnixConnection(self.path, self.timeout)
        try:
            conn.request(method, route, body=payload, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            status = resp.status
        except (OSError, http.client.HTTPException) as exc:
            raise CoreUnavailable(self.path, _describe(exc)) from None
        finally:
            conn.close()
        try:
            return status, (json.loads(raw.decode("utf-8")) if raw else None)
        except ValueError:  # not UTF-8, or not JSON
            return status, None

    def _json(self, method: str, route: str, body: dict[str, Any] | None = None) -> Any:
        payload = None if body is None else json.dumps(body).encode("utf-8")
        status, parsed = self._exchange(method, route, payload)
        if not 200 <= status < 300:
            error = parsed.get("error") if isinstance(parsed, dict) else None
            if isinstance(error, dict) and isinstance(error.get("code"), str):
                raise CoreRefused(status, error)
            raise BadAnswer(f"the core answered HTTP {status} with no typed error body")
        if not isinstance(parsed, dict):
            raise BadAnswer(f"the core answered HTTP {status} with a non-object body")
        return parsed

    def connect(self) -> dict[str, Any]:
        """``GET /v1/version``, once per client; refuse an incompatible core."""
        if self._version is None:
            info = self._json("GET", "/v1/version")
            server = info.get("api_version")
            try:
                ok = isinstance(server, str) and versions_compatible(CONTRACT_VERSION, server)
            except ValueError:
                raise BadAnswer("the core reports a malformed api_version") from None
            if not ok:
                raise IncompatibleVersion(CONTRACT_VERSION, str(server))
            self._version = info
        return self._version

    def _get(self, route: str, query: dict[str, Any] | None = None) -> dict[str, Any]:
        self.connect()
        params = _drop_none(query or {})
        return self._json("GET", route + ("?" + urlencode(params) if params else ""))

    def post_keyed(self, route: str, body: dict[str, Any]) -> dict[str, Any]:
        """POST a body that carries an ``idempotency_key``; retry it when the core did not answer.

        A timeout, a refused or reset connection and an ``unavailable`` answer are retried with
        the identical body and key, so the core takes effect once and replays the rest. Any other
        typed refusal is final. After the last attempt the error is raised; a ``CoreUnavailable``
        then names the key. A body without a key is refused (``ValueError``), nothing sent.
        """
        key = body.get("idempotency_key")
        if not isinstance(key, str) or not key:
            raise ValueError("a keyed request needs a non-empty idempotency_key")
        self.connect()
        for attempt in range(1, KEYED_ATTEMPTS + 1):
            try:
                return self._json("POST", route, body)
            except (CoreUnavailable, CoreRefused) as exc:
                wait = self._retry_wait(exc, key, last=attempt == KEYED_ATTEMPTS)
            time.sleep(wait)
        raise AssertionError("unreachable")  # pragma: no cover

    def _retry_wait(self, exc: ClientError, key: str, *, last: bool) -> float:
        """Seconds to wait before the next attempt; raises ``exc`` when it is final."""
        if isinstance(exc, CoreUnavailable):
            exc.idempotency_key = key
        elif getattr(exc, "code", None) != "unavailable":
            raise exc
        if last:
            raise exc
        after = getattr(exc, "detail", {}).get("retry_after_ms")
        return after / 1000 if isinstance(after, (int, float)) else self.pause

    def submit(
        self,
        agent_id: str,
        harness: str,
        repo: str,
        task: str,
        *,
        base_commit: str | None = None,
        deadline: str | None = None,
        idempotency_key: str | None = None,
        caller_ref: dict[str, Any] | None = None,
    ) -> Submission:
        """``POST /v1/runs``: queue a run; the token comes back once, in the Submission.

        ``base_commit`` is the full 40-hex commit to start from (API 4.2), ``deadline`` an RFC 3339
        UTC time, ``caller_ref`` ``{"scheme": ..., "values": {...}}``, stored and never acted on.
        Without a key one is made (in the Submission, or the ``CoreUnavailable``); "" is refused.
        """
        key = _key(idempotency_key)
        body = _drop_none(
            {
                "agent_id": agent_id,
                "harness": harness,
                "repo": repo,
                "task": task,
                "caller": self.caller,
                "idempotency_key": key,
                "base_commit": base_commit,
                "deadline": deadline,
                "caller_ref": caller_ref,
            }
        )
        done = self.post_keyed("/v1/runs", body)
        run = done.get("run")
        if not isinstance(run, dict):
            raise BadAnswer("the core's submit answer has no run")
        token = done.get("run_token")
        return Submission(run, key, token if isinstance(token, str) else None)

    def show(self, run_id: str) -> dict[str, Any]:
        """``GET /v1/runs/{id}``: the run."""
        return self._get(_route(run_id))

    def list_runs(
        self, *, state: str | None = None, agent_id: str | None = None, limit: int | None = None
    ) -> dict[str, Any]:
        """``GET /v1/runs``: ``{"runs": [...]}``, newest first, optionally filtered."""
        return self._get("/v1/runs", {"state": state, "agent_id": agent_id, "limit": limit})

    def read_events(self, run_id: str, after: int = 0, limit: int | None = None) -> dict[str, Any]:
        """``GET /v1/runs/{id}/events``: a page of the events with cursor > ``after``, oldest first.

        ``more`` is true when ``limit`` cut the page; to resume, read with the last cursor got.
        """
        return self._get(_route(run_id, "/events"), {"after": after, "limit": limit})

    def result(self, run_id: str) -> dict[str, Any]:
        """``GET /v1/runs/{id}/result``: the run's result. ``final_message`` is absent when none."""
        return self._get(_route(run_id, "/result"))

    def steer(
        self, run_id: str, message: str, *, run_token: str, idempotency_key: str | None = None
    ) -> dict[str, Any]:
        """``POST /v1/runs/{id}/steer``: a mid-run instruction; it lands in the running turn."""
        body = {"message": message, **self._authorised(run_token, idempotency_key)}
        return self.post_keyed(_route(run_id, "/steer"), body)

    def answer(
        self,
        run_id: str,
        question_id: str,
        *,
        run_token: str,
        answer: str | None = None,
        choice_ids: list[str] | None = None,
        decision: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """``POST /v1/runs/{id}/answer``: answer a question of ``run["pending_questions"]``.

        Give ``answer`` (text), ``choice_ids`` or ``decision`` (``approve`` or ``deny``). The core
        does not look an answer's key up: a repeat of one that did arrive is ``conflict``.
        """
        if answer is None and not choice_ids and decision is None:
            raise ValueError("an answer needs answer, choice_ids or decision")
        body = _drop_none(
            {
                "question_id": question_id,
                "answer": answer,
                "choice_ids": choice_ids,
                "decision": decision,
                **self._authorised(run_token, idempotency_key),
            }
        )
        return self.post_keyed(_route(run_id, "/answer"), body)

    def _authorised(self, run_token: str, idempotency_key: str | None) -> dict[str, Any]:
        """The caller, the run token and the key every steer and answer carries."""
        if not isinstance(run_token, str) or not run_token:
            raise ValueError("a steer or an answer needs the run's run_token")
        key = _key(idempotency_key)
        return {"caller": self.caller, "idempotency_key": key, "run_token": run_token}

    def cancel(
        self,
        run_id: str,
        *,
        run_token: str | None = None,
        without_token: bool = False,
        reason: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """``POST /v1/runs/{id}/cancel`` with the run's token, or ``without_token=True``.

        The tokenless cancel is the socket owner's and the run records it. Give exactly one.
        """
        if without_token == (run_token is not None):
            raise ValueError("give exactly one of run_token and without_token=True")
        authority: dict[str, Any] = {} if without_token else {"run_token": run_token}
        if without_token:
            authority["without_token"] = True
        key = {"idempotency_key": _key(idempotency_key)}
        body = _drop_none({"caller": self.caller, "reason": reason, **key, **authority})
        return self.post_keyed(_route(run_id, "/cancel"), body)


# --- cited: end ---
