"""The loop's source as one text: every ``.py`` file of the ``embodiment/loop/`` package.

Several tests read the loop's source (an AST read of ``_work_loop``, an import audit, a
call-site count); they read it through this object so the guard covers every module the
loop now lives in, not only the facade.
"""

from __future__ import annotations

from tests._package_sources import PackageSources


class LoopSources(PackageSources):
    """The ``embodiment/loop/`` package read as one source text."""

    def __init__(self) -> None:
        super().__init__("loop")
