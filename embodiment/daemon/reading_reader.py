"""embodiment.daemon.reading_reader — the reader behind next and heard.

Moved out of ``embodiment.daemon.reading`` unchanged; ``reading`` re-exports every name.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from embodiment.daemon.reading_positions import ReadingPositions, _token, _Walk
from embodiment.daemon.reading_types import (
    _TOKEN,
    CODE_GONE,
    CODE_NOT_FOUND,
    CODE_UNAVAILABLE,
    ItemGone,
    ItemNotFound,
    valid_item_id,
)


class Reader:
    """``next`` and ``heard`` over a provider and a :class:`ReadingPositions`."""

    def __init__(
        self,
        positions: ReadingPositions,
        provider: Callable[[str], Any],
        listed: Optional[Callable[[str], Optional[bool]]] = None,
    ) -> None:
        self._positions = positions
        self._provider = provider
        #: Whether the catalog lists an item (None: unknown, no listing yet). The listing
        #: asks it rather than fetching each item's /text (code review of #110).
        self._listed = listed
        self.reads_started = 0
        self.units_served = 0
        self.units_heard = 0
        self.heard_refused = 0
        self.continues = 0
        self.seeks = 0
        self.last_item: Optional[str] = None
        self.last_position: Optional[str] = None

    def counters(self) -> dict[str, Any]:
        return {
            "reads_started": self.reads_started,
            "units_served": self.units_served,
            "units_heard": self.units_heard,
            "heard_refused": self.heard_refused,
            "continues": self.continues,
            "seeks": self.seeks,
            "last_item": self.last_item,
            "last_position": self.last_position,
        }

    def _doc(self, item_id: str) -> tuple[Any, Optional[str]]:
        if not valid_item_id(item_id):
            return None, CODE_NOT_FOUND
        try:
            doc = self._provider(item_id)
        except ItemNotFound:
            return None, CODE_NOT_FOUND
        except ItemGone:
            return None, CODE_GONE
        except Exception:  # noqa: BLE001  # a provider fault is a degradation, not a raise
            return None, CODE_UNAVAILABLE
        if doc is None:
            return None, CODE_NOT_FOUND
        return doc, None

    @staticmethod
    def _resolve(cursor: Optional[dict], doc: Any, walk: _Walk) -> tuple[int, int, int]:
        """Where the cursor stands in *doc*; a changed sha resumes at its section's start."""
        if cursor is None:
            return 0, 0, 0
        s, p, k = cursor["section"], cursor["paragraph"], cursor["part"]
        if cursor["sha256"] != doc.sha256:
            return (s, 0, 0) if s < len(walk.sections) else (0, 0, 0)
        return s, p, k

    def next(
        self, item_id: str, section: Optional[int] = None, paragraph: Optional[int] = None
    ) -> dict[str, Any]:
        doc, error = self._doc(item_id)
        if error:
            return {"error": error, "item_id": item_id}
        walk = _Walk(doc)
        if section is not None or paragraph is not None:
            unit, refused = self._sought(walk, section, paragraph)
            if refused:
                return {"error": CODE_NOT_FOUND, "item_id": item_id}
            if unit is not None:
                self._seek(item_id, doc, unit)
        else:
            cursor = self._positions.get(item_id)
            unit = walk.first_at_or_after(*self._resolve(cursor, doc, walk))
            if cursor is None:
                self.reads_started += 1
            else:
                self.continues += 1
            self._pin(item_id, doc, walk, unit)
        self.last_item = item_id
        base = {
            "item_id": item_id,
            "sha256": doc.sha256,
            "title": doc.title,
            "section_count": len(walk.sections),
        }
        if unit is None:
            return {**base, "done": True}
        return {**base, **self._served(doc, walk, unit)}

    @staticmethod
    def _sought(
        walk: _Walk, section: Optional[int], paragraph: Optional[int]
    ) -> tuple[Optional[tuple], bool]:
        """The unit an explicit seek asks for, and whether the ask is refused."""
        want = (section or 0, paragraph or 0, 0)
        if min(want) < 0:
            return None, True
        unit = walk.first_at_or_after(*want)
        # An explicit ask for a unit that does not exist is past the end, not a jump.
        if unit is not None and (unit[0], unit[1]) != want[:2] and paragraph is not None:
            unit = None
        return unit, False

    def _served(self, doc: Any, walk: _Walk, unit: tuple) -> dict[str, Any]:
        """The fields of one served unit; counts it."""
        s, p, k = unit
        position = _token(doc.sha256, s, p, k)
        self.units_served += 1
        self.last_position = position
        return {
            "section": s,
            "heading": walk.sections[s].heading,
            "paragraph": p,
            "paragraph_count": len(walk.sections[s].paragraphs),
            "part": k,
            "part_count": len(walk.parts(s, p)),
            "text": walk.parts(s, p)[k],
            "position": position,
        }

    def _pin(self, item_id: str, doc: Any, walk: _Walk, unit: Optional[tuple]) -> None:
        """Store the cursor where ``next`` resumed (new item, or a changed sha256)."""
        target = unit if unit is not None else (len(walk.sections), 0, 0)

        def fn(current: Optional[dict]) -> Optional[dict]:
            if current is not None and current["sha256"] == doc.sha256:
                return None  # already there; only ``heard`` moves a cursor on
            return dict(zip(("section", "paragraph", "part"), target), sha256=doc.sha256)

        self._positions.update(item_id, fn)

    def _seek(self, item_id: str, doc: Any, unit: tuple) -> None:
        """An explicit seek re-pins the cursor to the sought unit (d1, approved 2026-10-26).

        The dock's previous / next paragraph and Choose section are the operator's
        own moves, forward or back; a heard report for any other unit stays refused.
        """
        target = dict(zip(("section", "paragraph", "part"), unit), sha256=doc.sha256)
        _, saved = self._positions.update(item_id, lambda _current: target)
        if saved:
            self.seeks += 1

    def heard(self, item_id: str, position: Any) -> dict[str, Any]:
        doc, error = self._doc(item_id)
        if error:
            return {"error": error, "item_id": item_id}
        match = _TOKEN.match(position) if isinstance(position, str) else None
        walk = _Walk(doc)
        targets: list[dict] = []

        def fn(current: Optional[dict]) -> Optional[dict]:
            target = self._after_heard(current, doc, walk, match)
            if target is not None:
                targets.append(target)
            return target

        cursor, saved = self._positions.update(item_id, fn)
        moved = bool(targets) and saved
        if moved:
            self.units_heard += 1
        else:
            self.heard_refused += 1
        return {"moved": moved, "cursor": cursor}

    @classmethod
    def _after_heard(
        cls, current: Optional[dict], doc: Any, walk: _Walk, match: Any
    ) -> Optional[dict]:
        """The cursor after a heard report, or None unless it names the exact next unit."""
        if match is None or match.group(1) != doc.sha256[:12]:
            return None
        at = tuple(int(match.group(i)) for i in (2, 3, 4))
        here = cls._resolve(current, doc, walk) if current else (0, 0, 0)
        unit = walk.first_at_or_after(*here)
        if unit is None or unit != at:
            return None
        nxt = walk.after(*unit)
        if nxt is None:
            nxt = (len(walk.sections), 0, 0)  # the end: the cursor stays here
        return dict(zip(("section", "paragraph", "part"), nxt), sha256=doc.sha256)

    def clear(self, item_id: str) -> dict[str, Any]:
        return {"cleared": self._positions.clear(item_id)}

    def listing(self) -> list[dict[str, Any]]:
        """Every saved position, with ``gone`` true for an item the catalog dropped."""
        out = []
        for cursor in self._positions.all():
            if self._listed is not None:
                gone = self._listed(str(cursor["item_id"])) is False
            else:
                _, error = self._doc(cursor["item_id"])
                gone = error in (CODE_GONE, CODE_NOT_FOUND)
            out.append({**cursor, "gone": gone})
        return out
