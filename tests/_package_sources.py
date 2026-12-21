"""A package's source as one text: every ``.py`` file under ``embodiment/<package>/``.

Modules that grew past the line cap became packages (``X.py`` became ``X/__init__.py`` plus
its parts). A test that once read the single file reads the whole package through this
object, so the guard covers every module the code now lives in, never a hand-picked part.
"""

from __future__ import annotations

from pathlib import Path

EMBODIMENT_ROOT = Path(__file__).resolve().parents[1] / "embodiment"

_FUTURE = "from __future__ import annotations"


def package_files(package: str) -> list[Path]:
    """Every ``.py`` file of ``embodiment/<package>/`` (``/``-separated), sorted by path."""
    return sorted((EMBODIMENT_ROOT / package).rglob("*.py"))


class PackageSources:
    """Stands in for the ``Path`` of a module that is now a package: ``read_text`` and ``paths``."""

    def __init__(self, package: str) -> None:
        self.package = package
        self.directory = EMBODIMENT_ROOT / package

    def paths(self) -> list[Path]:
        return package_files(self.package)

    def read_text(self, encoding: str = "utf-8") -> str:
        parts: list[str] = []
        for index, path in enumerate(self.paths()):
            text = path.read_text(encoding=encoding)
            if index:
                text = text.replace(_FUTURE + "\n", "", 1)
            parts.append(text)
        return "\n".join(parts)
