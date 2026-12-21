"""embodiment.daemon.app.sources, split out of :mod:`embodiment.daemon.app`.

A typed reply, the locked session, and the sources a chat answer carries: recalled
records, library passages, their reader anchors and the to-do items.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Mapping, Optional, Sequence

from embodiment import memory as memory_module
from embodiment.daemon.app.library import LIBRARY_UNAVAILABLE_CODE, _catalog_meta
from embodiment.daemon.app.models import CHAT_ROLE_FIELD
from embodiment.daemon.app.prompts import _ASK_STEMS, FORGET_TOOL_NAME, REMEMBER_TOOL_NAME
from embodiment.daemon.app.turns import (
    _FORGET_STEMS,
    _NEGATED_FORGET,
    SOURCE_TEXT_MAX_CHARS,
    _normalised_fact,
)
from embodiment.library import reading as reading_module
from embodiment.library import retrieve as retrieve_module
from embodiment.library import tools as library_tools
from embodiment.library.checklist import parse_checklist
from embodiment.library.client import LibraryError
from embodiment.library.markdown import Limits as MarkdownLimits
from embodiment.library.markdown import clean_text as markdown_clean_text
from embodiment.session import PERSONA_FIELD, default_ask_detector

if TYPE_CHECKING:
    from embodiment.daemon.app.wiring import DaemonApp


@dataclass(frozen=True)
class _TypedReply:
    """What :meth:`DaemonApp._run_text_turn` hands :class:`TextTurns`."""

    spoken: str
    turn_serial: Optional[int] = None
    #: The turn's reference, written on Gwen's reply row by :class:`TextTurns`.
    turn_ref: Optional[str] = None


class _LockedSession:
    """The session as :class:`TextTurns` sees it: every write behind the conversation.

    :class:`TextTurns` already holds the conversation (re-entrant) when it
    writes, so these acquires are immediate; the bound is the backstop that
    keeps a write from ever waiting unbounded if that invariant breaks. A
    write that cannot get the conversation raises, which :class:`TextTurns`
    records as a session failure.
    """

    def __init__(
        self,
        session: Any,
        lock: Any,
        timeout: float,
        persona_id: Optional[Callable[[], Optional[str]]] = None,
        trace: Optional[Callable[[], dict[str, Any]]] = None,
        user_extra: Optional[Callable[[], dict[str, Any]]] = None,
    ) -> None:
        self._session = session
        self._lock = lock
        self._timeout = timeout
        #: Fields beside a user record (t15: the agent's nick on an agent's turn).
        self._user_extra = user_extra
        #: The typed turn's persona snapshot (t11), stamped on its assistant record.
        self._persona_id = persona_id
        #: The typed turn's role/model/host (t12), stamped beside it.
        self._trace = trace

    def _write(self, call: Callable[[], Any]) -> Any:
        if not self._lock.acquire(timeout=self._timeout):
            raise TimeoutError("the conversation was busy")
        try:
            return call()
        finally:
            self._lock.release()

    def add_user(self, text: str, metadata: Any = None) -> Any:
        extra = self._user_extra() if self._user_extra is not None else {}
        if extra:
            metadata = {**dict(metadata or {}), **extra}
        return self._write(lambda: self._session.add_user(text, metadata=metadata))

    def add_assistant(self, text: str, metadata: Any = None) -> Any:
        persona_id = self._persona_id() if self._persona_id is not None else None
        if persona_id is not None and PERSONA_FIELD not in (metadata or {}):
            metadata = {**dict(metadata or {}), PERSONA_FIELD: persona_id}
        trace = self._trace() if self._trace is not None else {}
        if trace and CHAT_ROLE_FIELD not in (metadata or {}):
            metadata = {**dict(metadata or {}), **trace}
        return self._write(lambda: self._session.add_assistant(text, metadata=metadata))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._session, name)


def _timestamp_seconds(value: object) -> Optional[int]:
    """A recording timestamp (``ss``, ``mm:ss`` or ``hh:mm:ss``) as whole seconds.

    The chat page treats a source as a RECORDING when ``start`` is a number,
    so a pocket timestamp is converted here; anything else is ``None`` — an
    absent position, never an invented ``0``.
    """
    if not isinstance(value, str) or not value:
        return None
    parts = value.split(":")
    if len(parts) > 3 or not all(part.isascii() and part.isdigit() for part in parts):
        return None
    seconds = 0
    for part in parts:
        seconds = seconds * 60 + int(part)
    return seconds


def chat_source(record: Any) -> dict[str, Any]:
    """One recalled record as the chat page's source shape. Never raises.

    Provenance goes through :func:`embodiment.memory.recalled_provenance` — the
    same neutralising funnel as the prompt's header, so the page and the model
    read one sanitised value. The text goes through memory's one sanitiser and
    is capped; the page renders all of it with ``textContent`` and marks it
    untrusted. A room record (Gwen's own, no provenance) is ``source: room``.
    """
    try:
        provenance = memory_module.recalled_provenance(record)
        text = record.get("text") if isinstance(record, Mapping) else ""
        # memory's one sanitiser, through its public delegate.
        clean = memory_module.neutralise_source_text(text, SOURCE_TEXT_MAX_CHARS)
    except Exception:  # noqa: BLE001  # a hostile record costs its source, never the turn
        provenance, clean = None, ""
    out: dict[str, Any] = {
        "source": "room",
        "title": "",
        "date": "",
        "start": None,
        "end": None,
        "section": "",
        "link": "",
        "text": clean,
    }
    if provenance is None:
        return out
    out.update(
        source=provenance["source"],
        title=provenance["title"],
        date=provenance["date"],
        section=provenance["section"],
        link=provenance["link"],
    )
    if provenance["source"] == "pocket":
        out["start"] = _timestamp_seconds(provenance["start"])
        out["end"] = _timestamp_seconds(provenance["end"])
    return out


# ── the library lane's pure helpers (t13) ────────────────────────────────────


def user_turn_asks(user_text: object, tool: str, span: object) -> bool:
    """c31: does the operator's OWN current turn ask for this write?

    ``remember``: the session's explicit-ask detector matches the turn
    (:func:`embodiment.session.default_ask_detector`). Either tool: the turn
    carries that tool's stem AND the span the model quoted — the fact, or the
    record id — occurs in it (NFC, whitespace and case folded). The stem is what
    makes it an ask: a turn that merely *mentions* "otters" does not ask to forget
    them, whatever a library page said. Deliberately biased to refusing.
    """
    if not isinstance(user_text, str) or not user_text.strip():
        return False
    if tool == REMEMBER_TOOL_NAME and _detects_ask(user_text):
        return True
    said = _normalised_fact(user_text).casefold()
    if tool == FORGET_TOOL_NAME:
        stems = _FORGET_STEMS
        # "don't forget X" / "אל תשכחי X" asks to KEEP X: never a forget ask.
        said_for_stems = said
        for negated in _NEGATED_FORGET:
            said_for_stems = negated.sub(" ", said_for_stems)
    else:
        stems, said_for_stems = _ASK_STEMS, said
    if not any(stem in said_for_stems for stem in stems):
        return False
    wanted = _normalised_fact(span).casefold()
    return bool(wanted) and wanted in said


def _detects_ask(text: str) -> bool:
    try:
        return default_ask_detector(text) is not None
    except Exception:  # noqa: BLE001  # a detector fault is a "no", never a crash
        return False


def library_chat_source(citation: Mapping[str, Any]) -> dict[str, Any]:
    """One library :class:`~embodiment.library.tools.Citation` as the chat page's source.

    Every field was already neutralised and capped by the tools; ``item_id`` and
    ``anchor`` let the page open the reader at the cited passage (t7). A retrieved
    passage also carries ``chunk_no`` and ``chunk_sha`` (embodiment#107); its anchor is
    resolved against the item's ``/text`` by :meth:`DaemonApp._anchored`.
    """
    # A past conversation's citation (d8) says so, so the page opens the conversation
    # rather than the library reader; anything else is the library.
    source = citation.get("source")
    link = str(citation.get("link") or "")
    chunk_no = citation.get("chunk_no")
    return {
        "source": (
            source
            if source in (library_tools.CONVERSATION_SOURCE, reading_module.WEB_SOURCE)
            else library_tools.LIBRARY_SOURCE
        ),
        "item_id": str(citation.get("item_id") or ""),
        "anchor": str(citation.get("anchor") or ""),
        "title": str(citation.get("title") or ""),
        "date": str(citation.get("date") or ""),
        "kind": str(citation.get("kind") or ""),
        "start": citation.get("start"),
        "end": citation.get("end"),
        "section": "",
        # A fetched source's address, for the page to link out to; http(s) only.
        "link": link if link.lower().startswith(("http://", "https://")) else "",
        "text": str(citation.get("text") or ""),
        "chunk_no": (
            chunk_no if isinstance(chunk_no, int) and not isinstance(chunk_no, bool) else None
        ),
        "chunk_sha": str(citation.get("chunk_sha") or ""),
    }


_ISO_DATE = re.compile(r"(\d{4}-\d{2}-\d{2})")
_NEWSPAPER_WORDS = ("newspaper", "עיתון")


def _library_issue(source: Mapping[str, Any]) -> Optional[str]:
    """The newspaper issue date a library source cites, or None for any other item.

    An **assumption from the catalog as seen on 2026-10-24**, not a contract: xteink
    files culture-rules' issues as ``kind=article`` titled "Daily newspaper ...", so
    an item is an issue when its kind is ``newspaper`` or its title names one; the
    issue date is the title's ISO date, else the item's ``created_at`` date.
    """
    title = str(source.get("title") or "")
    kind = str(source.get("kind") or "").lower()
    if kind != "newspaper" and not any(w in title.lower() for w in _NEWSPAPER_WORDS):
        return None
    for text in (title, str(source.get("date") or "")):
        found = _ISO_DATE.search(text)
        if found:
            return found.group(1)
    return None


def merge_sources(
    library: list[dict[str, Any]], recalled: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The reply's sources: library citations first, in collector order — so the
    ``[n]`` the model was shown is ``sources[n-1]`` — then recall. A recalled
    newspaper item from an issue the library also cited is shown once (c38): the
    library's copy stays, because it carries the reader target."""
    issues = {issue for issue in (_library_issue(s) for s in library) if issue}
    kept = [s for s in recalled if not (s.get("source") == "newspaper" and s.get("date") in issues)]
    return [*library, *kept]


def _typed_sources(turn: Any) -> list[dict[str, Any]]:
    recalled = [chat_source(record) for record in turn.records]
    collector = getattr(turn, "collector", None)
    if collector is None:
        return recalled
    return merge_sources([library_chat_source(c) for c in collector.sources()], recalled)


def _catalog_entry(item: Any) -> dict[str, Any]:
    """One catalog item as the catalog route's entry. ``indexed`` is True for a kind
    retrieve can return (the LIBRARY's own index; Gwen keeps none), so the page's "not
    searchable yet" flag marks the to-do lists and messages retrieve never answers."""
    meta = _catalog_meta(item)
    return {**meta, "indexed": meta["kind"] not in retrieve_module.EXCLUDED_KINDS}


def _library_code(exc: BaseException) -> str:
    """A library failure's declared code (``library_unavailable`` when it has none)."""
    code = getattr(exc, "code", None)
    return code if isinstance(code, str) and code else LIBRARY_UNAVAILABLE_CODE


class _RecordedRetrieve:
    """The lane's retrieve client with its failures recorded once per transition.

    ``retrieve`` re-raises the client's :class:`LibraryError` after recording it, so
    the tool answers its fixed fault text and the search route its 503; the client's
    own counters (calls, calls_ok, failures_by_code) are what status reports.
    """

    def __init__(self, app: "DaemonApp", inner: Any) -> None:
        self._app = app
        self._inner = inner

    def retrieve(
        self,
        query: str,
        k: int,
        kind: Optional[str] = None,
        item_ids: Optional[Sequence[Any]] = None,
    ) -> list[Any]:
        try:
            passages = self._inner.retrieve(query, k, kind, item_ids)
        except LibraryError as exc:
            self._app._library_outcome("retrieve", _library_code(exc))
            raise
        self._app._library_outcome("retrieve", None)
        return passages


def paragraph_anchor(section: int, paragraph: int) -> str:
    """The reader's anchor for one ``/text`` paragraph: ``s<section>.p<paragraph>``,
    both 0-based (the positions the reading cursor uses)."""
    return f"s{int(section)}.p{int(paragraph)}"


def reader_anchor(document: Any, chunk: str) -> str:
    """The anchor of the first paragraph of *document* that matches *chunk* (the
    matching ``read_passage`` uses), or ``""`` when none does. Never raises."""
    try:
        for s, section in enumerate(document.sections):
            for p, paragraph in enumerate(section.paragraphs):
                if library_tools.paragraph_matches(paragraph, chunk):
                    return paragraph_anchor(s, p)
    except Exception:  # noqa: BLE001  # a malformed document has no anchor
        return ""
    return ""


def _parse_todo_item(meta: Any, data: bytes) -> list[Any]:
    """One ``kind=todo`` item's file as its checklist lines (the to-do source's parser).

    UTF-8 or it raises (the source counts ``todo_parse_failed`` and keeps the last
    good version); lines past the Markdown reader's line cap are not read, and each
    line's text goes through the reader's cleaner (tags, entities, the line cap).
    """
    del meta  # the source's parse signature; this parser reads the bytes only
    limits = MarkdownLimits()
    text = bytes(data).decode("utf-8")
    bounded = "\n".join(text.splitlines()[: limits.max_lines])
    return parse_checklist(bounded, markdown_clean_text)
