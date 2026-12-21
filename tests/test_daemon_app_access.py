"""Access, main, and the since line."""

from __future__ import annotations

import json
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from embodiment.daemon import app as app_module
from tests._daemon_app_support import _RecordingServer


class TestAccessAndMain:
    """Criterion 3: main() reads the Access env (pair + email allow-list) into the guard."""

    def _main(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **env: str) -> Any:
        from embodiment.http import access

        monkeypatch.setenv("EMBODIMENT_STATE_DIR", str(tmp_path / "state"))
        for name in access.ACCESS_ENV:
            monkeypatch.delenv(name, raising=False)
        for name in (app_module.ENV_RECALL_MODE, app_module.ENV_S2S_ROLE):
            monkeypatch.delenv(name, raising=False)
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        monkeypatch.setattr(app_module.server_module, "DashboardServer", _RecordingServer)
        return app_module.main()

    def test_access_unset_is_off_and_the_guard_is_unchanged(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        application = self._main(tmp_path, monkeypatch)
        try:
            guard = _RecordingServer.captured["guard"]
            assert guard._access_replaces_secret is False
            assert application.status()["access"] == {"mode": "off"}
        finally:
            application.close(deadline=2.0)

    def test_the_full_access_env_injects_the_verifier(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from embodiment.http import access

        application = self._main(
            tmp_path,
            monkeypatch,
            EMBODIMENT_ACCESS_TEAM_DOMAIN="synthetic-team.cloudflareaccess.com",
            EMBODIMENT_ACCESS_AUD="synthetic-aud",
            EMBODIMENT_ACCESS_EMAILS="operator@example.invalid",
        )
        try:
            guard = _RecordingServer.captured["guard"]
            assert isinstance(guard._verifier, access.AccessVerifier)
            assert guard._on_degrade is not None
            status = application.status()
            assert status["access"] == {"mode": "on"}
            blob = json.dumps(status, ensure_ascii=False)
            for secretish in ("synthetic-team", "synthetic-aud", "operator@example.invalid"):
                assert secretish not in blob, secretish
        finally:
            application.close(deadline=2.0)

    def test_a_partial_access_env_is_incomplete_and_recorded(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from embodiment.http import access

        application = self._main(
            tmp_path, monkeypatch, EMBODIMENT_ACCESS_TEAM_DOMAIN="synthetic-team"
        )
        try:
            assert application.status()["access"] == {"mode": "incomplete"}
            codes = [r.code for r in application._state.ledger.read_all()]
            assert access.CONFIG_INCOMPLETE_CODE in codes
        finally:
            application.close(deadline=2.0)

    def test_main_builds_semantic_recall_over_the_ingest_scope(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from embodiment import memory as mem
        from embodiment import vectors

        application = self._main(tmp_path, monkeypatch)
        try:
            assert application._config.recall_mode == "semantic"
            memory = application._memory
            assert memory._ingest_scope == mem.INGEST_SCOPE
            assert isinstance(memory._embedder, vectors.EmbedderClient)
            assert memory._embedder.model == vectors.EMBED_ROLE
            assert memory._vector_cache is not None
            cache_dir = Path(memory._vector_cache.path).parent
            assert stat.S_IMODE(cache_dir.stat().st_mode) == 0o700
            recall = application.status()["recall"]
            assert recall["embedder"]["role"] == vectors.EMBED_ROLE
            assert application.status()["ingest"]["inbox"]["pending"] == 0
        finally:
            application.close(deadline=2.0)

    def test_the_keyword_rollback_is_one_variable(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        application = self._main(tmp_path, monkeypatch, EMBODIMENT_RECALL_MODE="keyword")
        try:
            assert application._config.recall_mode == "keyword"
        finally:
            application.close(deadline=2.0)

    def test_an_unknown_recall_mode_keeps_semantic_and_is_recorded(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        application = self._main(tmp_path, monkeypatch, EMBODIMENT_RECALL_MODE="hybrid")
        try:
            assert application._config.recall_mode == "semantic"
            codes = [r.code for r in application._state.ledger.read_all()]
            assert app_module.APP_RECALL_MODE_UNKNOWN in codes
        finally:
            application.close(deadline=2.0)

    def test_main_reads_the_s2s_role_by_name(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        application = self._main(tmp_path, monkeypatch, EMBODIMENT_S2S_ROLE="speech2speech")
        try:
            assert application.status()["speech_to_speech"]["role"] == "speech2speech"
        finally:
            application.close(deadline=2.0)

    def test_main_binds_every_chat_control(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        application = self._main(tmp_path, monkeypatch)
        try:
            controls = _RecordingServer.captured["controls"]
            assert controls.chat is not None
            assert controls.speak is not None
            assert controls.clip is not None
        finally:
            application.close(deadline=2.0)


@pytest.mark.parametrize(
    ("seconds", "said"),
    [
        (20, "לפני פחות מדקה"),
        (60, "לפני דקה"),
        (600, "לפני 10 דקות"),
        (3600, "לפני שעה"),
        (7200, "לפני 2 שעות"),
        (3 * 86400, "לפני 3 ימים"),
    ],
)
def test_since_line_says_when_and_how_long_ago(seconds: int, said: str) -> None:
    now = datetime(2026, 10, 24, 20, 0, tzinfo=timezone.utc)
    line = app_module.since_line(now.timestamp() - seconds, now)
    assert line.startswith(app_module.SINCE_LINE_PREFIX)
    assert line.endswith(f"({said})")


def test_since_line_is_empty_without_a_previous_message() -> None:
    assert app_module.since_line(None, datetime(2026, 10, 24, tzinfo=timezone.utc)) == ""
