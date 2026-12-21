"""embodiment.daemon.app_facade — the daemon app's facade module, looked up at call time.

:mod:`embodiment.daemon.app` re-exports the names its ``app_*`` modules hold, and tests
replace some of them there (``monkeypatch.setattr(app_module, "http_complete", ...)``).
The code that reads such a name lives in an ``app_*`` module, so it reads the name through
:func:`facade` when it runs, never at import time: the facade imports those modules, so
they must not import it while it loads.
"""

from __future__ import annotations

from types import ModuleType


def facade() -> ModuleType:
    """:mod:`embodiment.daemon.app`, imported when first called (it is loaded by then)."""
    from embodiment.daemon import app

    return app
