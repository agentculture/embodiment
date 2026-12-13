"""The run book: the runs Gwen submitted to the culture-agents core, kept across restarts.

Pure state plus one 0600 JSON file, in the shape of :mod:`embodiment.mesh_asks`
(``mesh-asks.json``): no network, no daemon, inputs are plain values. Never raises:
failures come back as values (:class:`Result`) and are counted.

Per run the book keeps the idempotency key, the run id (unknown until the core answers),
the run token, the event cursor, the conversation the run belongs to and its state. While
a run is ``planned`` it also keeps the submit's own request (the task, the repository, the
harness, the turn), because a resend after a crash must carry the same body as the first
send; the request is dropped as soon as the core answered or the plan was abandoned.

The order that makes a submit happen once (obligation o3):

1. :meth:`RunBook.plan` writes the idempotency key to disk (state ``planned``). Only when
   it returns ``ok`` may the caller send the submit; a refused plan means no submit.
2. After the core answers, :meth:`RunBook.record_submitted` stores the run id and the
   token (state ``active``).
3. After a crash between 1 and 2 the book holds a ``planned`` run: the caller reads it
   from :meth:`RunBook.pending_submits` and sends the same key again, which the core
   answers with the same run. Nothing is submitted twice.
4. After a restart :meth:`RunBook.unfinished` names each run to attach to again, with
   its stored cursor.

The token is the secret the core hands out once. It is stored in the file (0600), handed
back only by :meth:`RunBook.token`, and kept out of ``repr``, of every view and of every
refusal: views carry ``has_token`` instead.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

RUNS_NAME = "runs.json"
#: Format version of the file. A file with another version is moved aside, never read or
#: overwritten in place, so a newer Gwen's book survives an older one starting.
FORMAT_VERSION = 1

PLANNED, ACTIVE = "planned", "active"
SUCCEEDED, FAILED, CANCELLED = "succeeded", "failed", "cancelled"
#: The core no longer has the run (it removes a run's directory after 30 days): shown as
#: gone, never as failed, and never followed again.
GONE = "gone"
TERMINAL_STATES = (SUCCEEDED, FAILED, CANCELLED, GONE)
STATES = (PLANNED, ACTIVE) + TERMINAL_STATES

#: Cap on finished runs kept on disk (unfinished runs are never dropped).
MAX_KEPT_RUNS = 200
#: Caps on stored text, so the file stays bounded.
MAX_FIELD_CHARS = 512
#: Cap on one value of a planned submit's request (the task is the long one).
MAX_REQUEST_CHARS = 8000
#: Cap on the number of values in a planned submit's request.
MAX_REQUEST_FIELDS = 8
#: The record's field that holds a planned submit's request.
_REQUEST = "request"

REFUSE_SAVE = "run-refused-save-failed"
REFUSE_UNKNOWN = "run-refused-unknown"
REFUSE_STATE = "run-refused-bad-state"
REFUSE_VALUE = "run-refused-bad-value"
REFUSE_DUPLICATE = "run-refused-duplicate-key"


def _sync_dir(directory: Path) -> None:
    """Make the rename itself durable: fsync the directory. A platform that refuses to
    open or sync a directory is ignored (the file was still synced before the rename)."""
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass  # the platform refuses fsync on a directory; the rename stands without it
    finally:
        os.close(fd)


@dataclass(frozen=True)
class Run:
    """One run as the book holds it. The token is not in ``repr`` (and not in the view)."""

    key: str
    conversation_id: str
    state: str
    created_at: float
    updated_at: float
    run_id: Optional[str] = None
    cursor: Optional[str] = None
    token: Optional[str] = field(default=None, repr=False, compare=False)
    #: The planned submit's request (the operator's task among it): never in a view.
    request: Optional[dict[str, str]] = field(default=None, repr=False, compare=False)

    def view(self) -> dict[str, Any]:
        """A plain dict without the token or the request, safe to log, show or return
        over HTTP."""
        data = {k: v for k, v in self.__dict__.items() if k not in ("token", _REQUEST)}
        data["has_token"] = self.token is not None
        return data


@dataclass(frozen=True)
class Result:
    ok: bool
    run: Optional[Run] = None
    refusal: Optional[str] = None


def _text(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value) <= MAX_FIELD_CHARS


def _request(value: Any) -> bool:
    """A planned submit's request: a small dict of short names to bounded texts."""
    if value is None:
        return True
    if not isinstance(value, dict) or len(value) > MAX_REQUEST_FIELDS:
        return False
    return all(
        _text(k) and isinstance(v, str) and len(v) <= MAX_REQUEST_CHARS for k, v in value.items()
    )


class RunBook:
    """Runs and their cursors, kept across restarts. Never raises."""

    def __init__(self, path: Any, clock: Callable[[], float] = time.time) -> None:
        self._path = Path(path)
        self._clock = clock
        self._lock = threading.Lock()
        self._runs: Optional[dict[str, dict[str, Any]]] = None
        self.refusals: list[dict[str, Any]] = []
        self.save_failures = 0
        self.unreadable = 0

    # -- persistence -------------------------------------------------------------------
    @staticmethod
    def _valid(key: Any, rec: Any) -> bool:
        if not (_text(key) and isinstance(rec, dict) and rec.get("state") in STATES):
            return False
        if not _text(rec.get("conversation_id")):
            return False
        for name in ("run_id", "cursor", "token"):
            if rec.get(name) is not None and not isinstance(rec[name], str):
                return False
        if rec["state"] != PLANNED and not rec.get("run_id"):
            return False
        if not _request(rec.get(_REQUEST)):
            return False
        return all(isinstance(rec.get(k), (int, float)) for k in ("created_at", "updated_at"))

    def _set_aside(self) -> None:
        self.unreadable += 1
        try:
            os.replace(self._path, self._path.with_name(f"{self._path.name}.unreadable"))
        except OSError:
            self.save_failures += 1

    def _load(self) -> dict[str, dict[str, Any]]:
        if self._runs is not None:
            return self._runs
        data: Any = {}
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (FileNotFoundError, NotADirectoryError):
            data = {}
        except (OSError, ValueError):
            self._set_aside()
            data = {}
        runs = data.get("runs") if isinstance(data, dict) else None
        if data and (not isinstance(runs, dict) or data.get("version") != FORMAT_VERSION):
            self._set_aside()
            runs = {}
        self._runs = {k: {**v, "key": k} for k, v in (runs or {}).items() if self._valid(k, v)}
        return self._runs

    def _save(self, runs: dict[str, dict[str, Any]]) -> bool:
        body = {"version": FORMAT_VERSION, "runs": runs}
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self._path.parent, prefix=".runs-")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(body, fh)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.chmod(tmp, 0o600)
                os.replace(tmp, self._path)
                _sync_dir(self._path.parent)
            except OSError:
                Path(tmp).unlink(missing_ok=True)
                raise
        except OSError:
            self.save_failures += 1
            return False
        return True

    def _refuse(self, code: str, **fields: Any) -> Result:
        # Fields are ids only; a token is never passed here.
        self.refusals.append({"code": code, "at": self._clock(), **fields})
        del self.refusals[:-100]
        return Result(False, refusal=code)

    @staticmethod
    def _run(rec: dict[str, Any]) -> Run:
        return Run(
            key=rec["key"],
            conversation_id=rec["conversation_id"],
            state=rec["state"],
            created_at=rec["created_at"],
            updated_at=rec["updated_at"],
            run_id=rec.get("run_id"),
            cursor=rec.get("cursor"),
            token=rec.get("token"),
            request=dict(rec[_REQUEST]) if rec.get(_REQUEST) else None,
        )

    def _commit(self, runs: dict[str, dict[str, Any]], key: str, before: dict[str, Any]) -> Result:
        """Save; on failure put the record back as it was and refuse."""
        if self._save(runs):
            return Result(True, run=self._run(runs[key]))
        runs[key].clear()
        runs[key].update(before)
        return self._refuse(REFUSE_SAVE, key=key)

    def _find(self, runs: dict[str, dict[str, Any]], run_id: str) -> Optional[dict[str, Any]]:
        return next((r for r in runs.values() if r.get("run_id") == run_id), None)

    # -- the lifecycle -----------------------------------------------------------------
    def plan(
        self,
        conversation_id: str,
        key: Optional[str] = None,
        request: Optional[dict[str, str]] = None,
    ) -> Result:
        """Write the idempotency key to disk. The submit may be sent only when ``ok``.

        *key* is made when not given. A key already in the book is refused (a duplicate
        plan is a bug in the caller; resending a key is :meth:`pending_submits`).
        *request* is what the submit sends beside the key, kept so a resend after a
        crash sends the same body; it is dropped once the run leaves ``planned``."""
        if not _text(conversation_id) or not (key is None or _text(key)):
            return self._refuse(REFUSE_VALUE)
        if not _request(request):
            return self._refuse(REFUSE_VALUE)
        with self._lock:
            runs = self._load()
            key = key or uuid.uuid4().hex
            if key in runs:
                return self._refuse(REFUSE_DUPLICATE, key=key)
            now = self._clock()
            runs[key] = {
                "key": key,
                "conversation_id": conversation_id,
                "state": PLANNED,
                "created_at": now,
                "updated_at": now,
            }
            if request:
                runs[key][_REQUEST] = dict(request)
            if self._save(runs):
                return Result(True, run=self._run(runs[key]))
            runs.pop(key, None)
            return self._refuse(REFUSE_SAVE, key=key)

    def record_submitted(self, key: str, run_id: str, token: Optional[str] = None) -> Result:
        """The core answered the submit: keep the run id and, when it came, the token.

        The core returns the token once and never on a replay, so a ``None`` token keeps
        the one already stored. Repeating the call is harmless."""
        if not (_text(run_id) and (token is None or _text(token))):
            return self._refuse(REFUSE_VALUE, key=key)
        with self._lock:
            rec = self._load().get(key)
            if rec is None:
                return self._refuse(REFUSE_UNKNOWN, key=key)
            if rec["state"] in TERMINAL_STATES or rec.get("run_id") not in (None, run_id):
                return self._refuse(REFUSE_STATE, key=key)
            before = dict(rec)
            rec.update(
                run_id=run_id,
                token=token if token is not None else rec.get("token"),
                state=ACTIVE,
                updated_at=self._clock(),
            )
            rec.pop(_REQUEST, None)
            return self._commit(self._load(), key, before)

    def record_cursor(self, run_id: str, cursor: str) -> Result:
        """Keep the position in the run's event stream that has been read."""
        if not _text(cursor):
            return self._refuse(REFUSE_VALUE, run_id=run_id)
        with self._lock:
            runs = self._load()
            rec = self._find(runs, run_id)
            if rec is None:
                return self._refuse(REFUSE_UNKNOWN, run_id=run_id)
            before = dict(rec)
            rec.update(cursor=cursor, updated_at=self._clock())
            return self._commit(runs, rec["key"], before)

    def set_state(self, run_id: str, state: str) -> Result:
        """Move a run to ``active`` or a terminal state; a terminal run drops its token.

        A terminal run never changes again."""
        if state not in (ACTIVE,) + TERMINAL_STATES:
            return self._refuse(REFUSE_STATE, run_id=run_id)
        with self._lock:
            runs = self._load()
            rec = self._find(runs, run_id)
            if rec is None:
                return self._refuse(REFUSE_UNKNOWN, run_id=run_id)
            if rec["state"] in TERMINAL_STATES and rec["state"] != state:
                return self._refuse(REFUSE_STATE, run_id=run_id)
            before = dict(rec)
            rec.update(state=state, updated_at=self._clock())
            if state in TERMINAL_STATES:
                rec["token"] = None
            result = self._commit(runs, rec["key"], before)
            if result.ok:
                self._trim(runs)
            return result

    def abandon(self, key: str) -> Result:
        """Close a ``planned`` run whose submit was refused by the core (it never ran)."""
        with self._lock:
            runs = self._load()
            rec = runs.get(key)
            if rec is None:
                return self._refuse(REFUSE_UNKNOWN, key=key)
            if rec["state"] != PLANNED:
                return self._refuse(REFUSE_STATE, key=key)
            before = dict(rec)
            rec.update(state=FAILED, updated_at=self._clock())
            rec.pop(_REQUEST, None)
            return self._commit(runs, key, before)

    def _trim(self, runs: dict[str, dict[str, Any]]) -> None:
        done = sorted(
            (r for r in runs.values() if r["state"] in TERMINAL_STATES),
            key=lambda r: r["updated_at"],
        )
        drop = done[: max(0, len(done) - MAX_KEPT_RUNS)]
        if drop:
            for rec in drop:
                runs.pop(rec["key"], None)
            self._save(runs)

    # -- reading -----------------------------------------------------------------------
    def get(self, run_id: str) -> Optional[Run]:
        with self._lock:
            rec = self._find(self._load(), run_id)
            return self._run(rec) if rec else None

    def is_unfinished(self, run_id: str) -> bool:
        """Whether the run is in the book and has not ended (planned or active). The
        arrivals store never prunes an unfinished run's arrivals; a run the book no
        longer holds is finished."""
        run = self.get(run_id)
        return run is not None and run.state not in TERMINAL_STATES

    def by_key(self, key: str) -> Optional[Run]:
        with self._lock:
            rec = self._load().get(key)
            return self._run(rec) if rec else None

    def token(self, run_id: str) -> Optional[str]:
        """The run's token, for a steer, cancel or answer call. ``None`` when unknown."""
        with self._lock:
            rec = self._find(self._load(), run_id)
            return rec.get("token") if rec else None

    def pending_submits(self) -> list[Run]:
        """Runs whose key is on disk but whose answer never came: send the same key again."""
        return self._where(lambda r: r["state"] == PLANNED)

    def unfinished(self) -> list[Run]:
        """Runs to attach to again, each from its stored cursor (``cursor`` may be None)."""
        return self._where(lambda r: r["state"] == ACTIVE)

    def all(self) -> list[Run]:
        return self._where(lambda r: True)

    def _where(self, test: Callable[[dict[str, Any]], bool]) -> list[Run]:
        with self._lock:
            recs = sorted(self._load().values(), key=lambda r: r["created_at"])
            return [self._run(r) for r in recs if test(r)]
