"""The review of pull request 133 (2026-12-15), in the daemon.

- S7: the run-claim check's write reads ``_stopping`` again once it holds the conversation's
  lock, so no correction is written while the daemon is closing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tests import test_daemon_app as base
from tests.test_daemon_run_claims import CLAIM, TYPED, _built, _correction, _says

harness = base.harness


class TestAClosingDaemonWritesNoCorrection:
    def _assistant_rows(self, h: Any, conversation: str) -> int:
        found = h.app._history().conversation(conversation)
        return sum(1 for t in found["turns"] if t["role"] == "assistant")

    def test_a_free_lock_taken_while_stopping_writes_nothing(
        self, harness: Any, tmp_path: Path
    ) -> None:
        h = _built(harness, tmp_path, _says(CLAIM))
        h.app.controls().chat(TYPED)
        conversation = str(h.app._session.session_id)
        before = self._assistant_rows(h, conversation)
        h.app._stopping = True
        try:
            written = h.app._run_claim_write(_correction(conversation))
        finally:
            h.app._stopping = False
        assert written is None
        assert self._assistant_rows(h, conversation) == before
