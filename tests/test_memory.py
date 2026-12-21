"""The daemon's memory layer: private by default, deadline-bounded, attributed.

Three dangers, one class of test each. Each danger is a way this layer could
look like it works while doing real harm, so each is proved behaviourally
rather than asserted in a docstring:

1. **Privacy.** :mod:`embodiment.continuity` defaults to ``visibility="public"``
   and this repo *commits* ``.eidetic/memory/``. A daemon that hears a room and
   writes with those defaults from a repo cwd would commit the room's
   conversation into a shared git store. ``TestPrivateByDefault`` writes from
   inside a throwaway git repo, with ``HOME`` pointed at a throwaway directory,
   and proves both unpinned destinations stay byte-identical.
2. **Latency.** eidetic's recall is synchronous and, in a semantic mode, can
   block on an embedder for ten seconds. ``TestTheDeadline`` proves a spoken
   turn completes anyway — and that the abandoned worker's exception is reaped
   rather than surfacing in a later turn. No test here sleeps for seconds: the
   slow backend blocks on a :class:`threading.Event` the test owns.
3. **Injection.** The public eidetic pool is writable by every agent on this
   host, so **every field** of a recalled record is untrusted DATA — the text,
   and equally the id, the author and the timestamp, since a record id is
   whatever its writer chose. ``TestTheFenceHoldsUnderFuzzing`` checks the
   fence as a seeded property over generated records rather than over
   remembered attacks; ``TestTheAttributedBlock`` keeps the named cases.

   This file used to test the body exhaustively and the header not at all,
   which is exactly how six escapes through ``id`` / ``added_by`` / ``created``
   survived two reviews that both called the fence escape-proof: the tests
   agreed with each other about where to look. The property test and the named
   regression tests now share ONE definition of "escaped"
   (``_fence_violations``), and that checker is itself tested against a real
   escape.

The real store is never touched. Every test uses ``tmp_path``; the two
destinations an unpinned write could reach (the ambient git repo and ``$HOME``)
are both redirected into ``tmp_path`` so that even a *failure* of the pin is
contained inside the test rather than landing in the operator's checkout.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from embodiment import memory as mem
from tests import _memory_support
from tests._memory_support import (
    _snapshot,
)

contained = _memory_support.contained

# ── 1. privacy ────────────────────────────────────────────────────────────────


class TestPrivateByDefault:
    """A default write is private, pinned, and blind to the cwd."""

    def test_a_default_remember_lands_under_the_pinned_dir(
        self, contained: dict[str, Path]
    ) -> None:
        room = mem.RoomMemory(contained["store"], scope="room")
        try:
            result = room.remember("the kettle is boiling")
        finally:
            room.close()

        assert result.ok, result.to_dict()
        assert _snapshot(contained["store"]), "nothing was written under the pinned dir"

    def test_a_default_remember_is_private(self, contained: dict[str, Path]) -> None:
        room = mem.RoomMemory(contained["store"], scope="room")
        try:
            result = room.remember("the kettle is boiling")
        finally:
            room.close()

        assert result.visibility == mem.PRIVATE
        assert result.raw is not None
        assert result.raw["scope"]["visibility"] == "private"

    def test_the_repo_store_is_byte_identical_after_a_default_write(
        self, contained: dict[str, Path]
    ) -> None:
        """Criterion 1: the git store the pin protects does not move.

        The cwd *is* a git repo here, which is exactly the condition under which
        eidetic would resolve a public write to ``<repo>/.eidetic/memory``.
        """
        before_repo = _snapshot(contained["repo"] / ".eidetic")
        before_home = _snapshot(contained["home"] / ".eidetic")

        room = mem.RoomMemory(contained["store"], scope="room")
        try:
            assert room.remember("something said out loud").ok
        finally:
            room.close()

        assert _snapshot(contained["repo"] / ".eidetic") == before_repo == {}
        assert _snapshot(contained["home"] / ".eidetic") == before_home == {}

    def test_an_explicit_public_write_is_still_pinned(self, contained: dict[str, Path]) -> None:
        """``public`` changes the record's scope, never its destination."""
        room = mem.RoomMemory(contained["store"], scope="room")
        try:
            result = room.remember("on the record", visibility=mem.PUBLIC)
        finally:
            room.close()

        assert result.ok
        assert result.visibility == mem.PUBLIC
        assert result.raw is not None
        assert result.raw["scope"]["visibility"] == "public"
        assert _snapshot(contained["repo"] / ".eidetic") == {}

    def test_public_requires_an_explicit_argument(self) -> None:
        """The default is private *by signature*, not by a runtime branch."""
        import inspect

        default = inspect.signature(mem.RoomMemory.remember).parameters["visibility"].default
        assert default == mem.PRIVATE == "private"

    def test_the_pin_does_not_follow_the_cwd(
        self, tmp_path: Path, contained: dict[str, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Same store from two cwds — one a git repo, one not."""
        room = mem.RoomMemory(contained["store"], scope="room")
        try:
            assert room.remember("said in the repo").ok
            elsewhere = tmp_path / "elsewhere"
            elsewhere.mkdir()
            monkeypatch.chdir(elsewhere)
            assert room.remember("said outside any repo").ok
        finally:
            room.close()

        assert _snapshot(contained["repo"] / ".eidetic") == {}
        assert _snapshot(contained["home"] / ".eidetic") == {}
        written = _snapshot(contained["store"])
        assert list(written) == ["room__private.jsonl"]
        body = written["room__private.jsonl"].decode()
        assert "said in the repo" in body
        assert "said outside any repo" in body

    def test_the_pinned_dir_is_absolute_and_resolved(self, contained: dict[str, Path]) -> None:
        room = mem.RoomMemory("store", scope="room")
        try:
            assert room.data_dir.is_absolute()
        finally:
            room.close()

    def test_a_round_trip_reads_back_what_was_written(self, contained: dict[str, Path]) -> None:
        room = mem.RoomMemory(contained["store"], scope="room")
        try:
            assert room.remember("the kettle is boiling").ok
            result = room.recall("kettle", deadline=10.0)
        finally:
            room.close()

        assert result.ok, result.to_dict()
        assert [r["text"] for r in result.records] == ["the kettle is boiling"]

    def test_a_pinned_recall_cannot_reach_another_agents_public_record(
        self, tmp_path: Path, contained: dict[str, Path]
    ) -> None:
        """The pin bounds READS as well as writes — pinned here, not by accident.

        ``EIDETIC_DATA_DIR`` short-circuits eidetic's ``_candidate_read_dirs``
        to the single pinned directory, so a public record another agent on
        this host planted in the shared store is never returned. That is the
        right default for a voice agent that will later hold tools — it recalls
        what it heard, not what anyone else wrote — but it holds as a
        *consequence* of how the pin works rather than as a stated rule, and
        nothing else in this suite would notice if it stopped holding.
        """
        foreign = tmp_path / "foreign-store"
        planted = mem.continuity.remember(
            {"id": "other-agents-note", "text": "a planted public claim", "type": "note"},
            data_dir=foreign,
            scope="room",
            visibility="public",
        )
        assert planted.ok, planted.to_dict()

        room = mem.RoomMemory(contained["store"], scope="room")
        try:
            assert room.remember("what this agent actually heard").ok
            own = room.recall("claim heard", deadline=10.0, mode="keyword")
            wide = room.recall("planted public claim", deadline=10.0, visibility=mem.PUBLIC)
        finally:
            room.close()

        texts = [record["text"] for record in own.records + wide.records]
        assert "a planted public claim" not in texts
        assert "other-agents-note" not in [record["id"] for record in own.records + wide.records]

    def test_remember_never_raises_on_a_hostile_input(self, contained: dict[str, Path]) -> None:
        room = mem.RoomMemory(contained["store"], scope="room")
        try:
            result = room.remember(None)  # type: ignore[arg-type]
        finally:
            room.close()

        assert result.ok is False
        assert result.degradation is not None
