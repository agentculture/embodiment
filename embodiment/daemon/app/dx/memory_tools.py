"""embodiment.daemon.app.dx.memory_tools — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The remember and forget tools. Split out of :mod:`embodiment.daemon.app` to keep each file
under 400 lines: the methods moved here unchanged and reach the rest of the app through
``self``.
"""

from __future__ import annotations

from typing import Any

from embodiment.daemon.app.codes import (
    APP_FORGET_REFUSED,
    APP_REMEMBER_REFUSED,
    REMEMBER_FACT_MAX_CHARS,
    _describe,
    _safe_name,
)
from embodiment.daemon.app.lanes import ARRIVAL_GUARDED_REASON, MESH_GUARDED_REASON
from embodiment.daemon.app.library import LIBRARY_GUARDED_REASON
from embodiment.daemon.app.models import MEMORY_MODE_EXACT, ORIGINAL_FIELD
from embodiment.daemon.app.prompts import (
    _FORGET_REFUSAL_BY_CODE,
    FORGET_TEXT_TOP_K,
    FORGET_TOOL_NAME,
    REMEMBER_TOOL_NAME,
)
from embodiment.daemon.app.status import _safe_record_id
from embodiment.daemon.app.turn_helpers import _matching_ids
from embodiment.daemon.app.turns import _ForgetTextRefusal, _normalised_fact, _Translation
from embodiment.memory import PRIVATE
from embodiment.session import ASK_RECORD_TYPE


class _MemoryToolsMixin:
    """DaemonApp: the remember and forget tools."""

    def _remember_tool(self, fact: object = "", **_ignored: Any) -> str:
        """The ``remember`` tool: the model's own way to keep a fact. Never raises.

        The operator's decision (``d7``): "we can't have the exact «תזכרי ש»
        as key — it needs to be the model calling that tool." The spoken
        detector stays, counted, as a FALLBACK for the phrasings it does
        match; this is the primary path, and it works on any phrasing the
        model recognises as a request to remember.

        Writes through the same :class:`~embodiment.memory.RoomMemory` the
        detector used — the private store, deadline-bounded — so there is one
        kind of "the user asked me to keep this" in the store rather than two
        that a later reader has to reconcile.

        Returns a short structured line the model can speak from. It carries
        the record id and never the fact: the model already has the fact, and
        a tool result is one more place text could leak from.
        """
        with self._lock:
            self._remember_tool_calls += 1
        text = fact if isinstance(fact, str) else ""
        stripped = text.strip()
        if not isinstance(fact, str):
            return self._refuse_remember("not-text")
        if not stripped:
            return self._refuse_remember("empty")
        if len(stripped) > REMEMBER_FACT_MAX_CHARS:
            return self._refuse_remember("too-long")
        if self._library_guard(REMEMBER_TOOL_NAME, stripped):
            return self._refuse_remember(LIBRARY_GUARDED_REASON, recorded=True)
        if self._mesh_guard(REMEMBER_TOOL_NAME, stripped):
            return self._refuse_remember(MESH_GUARDED_REASON, recorded=True)
        if self._arrival_guard(REMEMBER_TOOL_NAME, stripped):
            return self._refuse_remember(ARRIVAL_GUARDED_REASON, recorded=True)
        original = self._turn_original()
        try:
            result = self._memory.remember(
                stripped,
                visibility=PRIVATE,
                record_type=ASK_RECORD_TYPE,
                metadata={ORIGINAL_FIELD: original} if original else None,
                added_by=self._config.added_by,
            )
        except Exception as exc:  # noqa: BLE001  # memory is a seam; a turn never dies on it
            self._record(APP_REMEMBER_REFUSED, f"store: {_describe(exc)}")
            return self._refuse_remember("store-failed", recorded=True)
        if not getattr(result, "ok", False):
            degradation = getattr(result, "degradation", None)
            if degradation is not None:
                self._fold("memory", degradation)
            return self._refuse_remember("store-refused", recorded=True)
        record_id = _safe_record_id(getattr(result, "record_id", ""))
        with self._lock:
            self._remember_tool_written += 1
            written = self._remember_tool_written
        self._publish(
            "state",
            {
                "component": "memory",
                "status": "remembered",
                "record_id": record_id,
                "remembered": written,
                "source": "tool",
            },
        )
        return f"ok: stored as {record_id}" if record_id else "ok: stored"

    def _turn_original(self) -> str:
        """The operator's own words on a TRANSLATED turn on this thread, else ``""``.

        Set by the daemon from the turn's query (:meth:`_turn_translation`), never from
        a tool argument, so a model cannot supply its own "original"."""
        turn: Any = self._text_turn_here() or self._voice_turn_here()
        translation = getattr(turn, "translation", None)
        if not isinstance(translation, _Translation):
            return ""
        original = translation.pinned.original
        return original if isinstance(original, str) else ""

    def _refuse_remember(self, reason: str, *, recorded: bool = False) -> str:
        """Count a refusal, say so on the bus, and tell the model why. Never text.

        *reason* is a fixed token from this method's own vocabulary, never
        anything the model supplied — the fact itself is exactly what must not
        reach a record, a log or an event.
        """
        with self._lock:
            self._remember_tool_refused += 1
            refused = self._remember_tool_refused
        if not recorded:
            self._record(APP_REMEMBER_REFUSED, reason)
        self._publish(
            "state",
            {
                "component": "memory",
                "status": "refused",
                "reason": _safe_name(reason),
                "refused": refused,
                "source": "tool",
            },
        )
        return f"refused: {reason}"

    def _forget_tool(self, record_id: object = "", fact: object = "", **_ignored: Any) -> str:
        """The ``forget`` tool: the model's own way to drop a fact. Never raises.

        Decision 18 (``d8``). Archives through :meth:`RoomMemory.forget` —
        eidetic's own lifecycle, in Gwen's private store, deadline-bounded —
        and never deletes a byte. The id is what the model said, so it is
        untrusted: restricted to :func:`_safe_record_id`'s charset here and
        again inside memory, and refused with a fixed token otherwise.

        Returns a short structured line: ``ok: forgot <id>`` or ``refused:
        <reason>``. The prompt forbids the model from claiming it forgot
        anything unless it saw the ``ok``.
        """
        with self._lock:
            self._forget_tool_calls += 1
        if not isinstance(record_id, str) or not isinstance(fact, str):
            return self._refuse_forget("not-text")
        # Before the d10 lookup: a guarded forget must not even read the store.
        if self._library_guard(FORGET_TOOL_NAME, fact, record_id):
            return self._refuse_forget(LIBRARY_GUARDED_REASON, recorded=True)
        if self._mesh_guard(FORGET_TOOL_NAME, fact, record_id):
            return self._refuse_forget(MESH_GUARDED_REASON, recorded=True)
        if self._arrival_guard(FORGET_TOOL_NAME, fact, record_id):
            return self._refuse_forget(ARRIVAL_GUARDED_REASON, recorded=True)
        stripped = record_id.strip()
        if not stripped and fact.strip():
            # Decision 20 (d10): no id to pass, because nothing was recalled.
            resolved = self._forget_id_for_text(fact.strip())
            if not isinstance(resolved, str):
                return self._refuse_forget(resolved.reason)
            stripped = resolved
        if not stripped or _safe_record_id(stripped) != stripped:
            return self._refuse_forget("bad-id")
        try:
            result = self._memory.forget(stripped, visibility=PRIVATE)
        except Exception as exc:  # noqa: BLE001  # memory is a seam; a turn never dies on it
            self._record(APP_FORGET_REFUSED, f"store: {_describe(exc)}")
            return self._refuse_forget("store-failed", recorded=True)
        if not getattr(result, "ok", False):
            return self._forget_store_refused(result)
        with self._lock:
            self._forget_tool_written += 1
            written = self._forget_tool_written
        self._publish(
            "state",
            {
                "component": "memory",
                "status": "forgotten",
                "record_id": stripped,
                "forgotten": written,
                "source": "tool",
            },
        )
        return f"ok: forgot {stripped}"

    def _forget_store_refused(self, result: Any) -> str:
        """The refusal line for a forget the store answered without ``ok``."""
        code = getattr(result, "code", None)
        reason = _FORGET_REFUSAL_BY_CODE.get(code)
        if reason is not None:
            # A fact about the store, not a fault in it: one ledger line,
            # the fixed token, and never the id the model supplied.
            return self._refuse_forget(reason)
        degradation = getattr(result, "degradation", None)
        if degradation is not None:
            self._fold("memory", degradation)
        return self._refuse_forget("store-refused", recorded=degradation is not None)

    def _forget_id_for_text(self, text: str) -> "str | _ForgetTextRefusal":
        """The id of the ONE record whose text is exactly *text* (``d10``).

        The match is the daemon's, not the model's: an exact-mode recall in
        Gwen's own private store, then an equality check on the record text
        with the Unicode form and the surrounding whitespace normalised —
        substring hits do not count, because "forget the key" must not archive
        "the key is in the blue drawer AND the spare is with the neighbour".
        Zero matches and several matches are distinct refusals, so the model
        can say which happened instead of guessing.
        """
        wanted = _normalised_fact(text)
        try:
            result = self._memory.recall(
                # The NORMALISED text is what goes to the store too: an exact
                # (substring) search for a sentence the transcriber spaced
                # differently finds nothing at all, and "I could not find it"
                # would then mean "you said it slightly differently".
                wanted,
                mode=MEMORY_MODE_EXACT,
                deadline=self._recall_deadline_now(semantic_configured=False),
                top_k=FORGET_TEXT_TOP_K,
            )
        except Exception as exc:  # noqa: BLE001  # memory is a seam; a turn never dies on it
            self._record(APP_FORGET_REFUSED, f"lookup: {_describe(exc)}")
            return _ForgetTextRefusal("store-failed")
        matches = _matching_ids(self._records_of(result), wanted)
        if not matches:
            # A translated turn stored the model's English with the operator's own
            # sentence beside it (operator, 2026-10-31): forget searches both. No recall
            # mode reads metadata, so the kept originals are enumerated, then compared
            # by the same exact equality.
            try:
                kept = self._memory.list_own(
                    deadline=self._recall_deadline_now(semantic_configured=False),
                    record_type=ASK_RECORD_TYPE,
                )
            except Exception as exc:  # noqa: BLE001  # memory is a seam; a turn never dies on it
                self._record(APP_FORGET_REFUSED, f"lookup: {_describe(exc)}")
                return _ForgetTextRefusal("store-failed")
            matches = _matching_ids(self._records_of(kept), wanted)
        if not matches:
            return _ForgetTextRefusal("not-found")
        if len(set(matches)) > 1:
            return _ForgetTextRefusal("ambiguous")
        return matches[0]

    def _refuse_forget(self, reason: str, *, recorded: bool = False) -> str:
        """Count a forget refusal, say so on the bus, tell the model why. Never the id.

        *reason* is a fixed token from this method's vocabulary — ``not-text``,
        ``bad-id``, ``unknown-id``, ``already-archived``, ``not-found``,
        ``ambiguous``, ``store-failed``, ``store-refused`` — never anything
        the model supplied.
        """
        with self._lock:
            self._forget_tool_refused += 1
            refused = self._forget_tool_refused
        if not recorded:
            self._record(APP_FORGET_REFUSED, reason)
        self._publish(
            "state",
            {
                "component": "memory",
                "status": "refused",
                "reason": _safe_name(reason),
                "refused": refused,
                "source": "tool",
                "tool": FORGET_TOOL_NAME,
            },
        )
        return f"refused: {reason}"
