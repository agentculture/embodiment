"""The loop's source as one text: ``loop.py`` plus the ``loop_*.py`` modules it re-exports from.

The loop was split into sibling modules to keep each file short. Several tests read the loop's
source (an AST read of ``_work_loop``, an import audit, a call-site count); they read it through
this object so the guard covers every module the loop now lives in, not only the facade.
"""

from __future__ import annotations

from pathlib import Path

_FUTURE = "from __future__ import annotations"


class LoopSources:
    """Stands in for the ``Path`` of ``loop.py``: ``read_text``, ``parent`` and ``os.fspath``."""

    def __init__(self) -> None:
        self.parent = Path(__file__).resolve().parents[1] / "embodiment"

    def __fspath__(self) -> str:
        return str(self.parent / "loop.py")

    def paths(self) -> list[Path]:
        return [self.parent / "loop.py", *sorted(self.parent.glob("loop_*.py"))]

    def read_text(self, encoding: str = "utf-8") -> str:
        parts: list[str] = []
        for index, path in enumerate(self.paths()):
            text = path.read_text(encoding=encoding)
            if index:
                text = text.replace(_FUTURE + "\n", "", 1)
            parts.append(text)
        return "\n".join(parts)
