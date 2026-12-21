"""``python -m embodiment.daemon.lifecycle``: the entry of the daemon child process."""

from __future__ import annotations

import sys

from embodiment.daemon.lifecycle import _child_main

if __name__ == "__main__":  # pragma: no cover - exercised by real child processes
    sys.exit(_child_main())
