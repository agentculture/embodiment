"""The context strip's switch (D5 t23): off by default, like every D5 lane.

Off, the points route answers a declared ``off`` state and nothing is chunked or embedded;
``status()["context_strip"]["enabled"]`` is the switch, and ``embedder`` says whether an
embedding role is bound. On, the route works as t20 built it.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from embodiment.arrivals import inlet as inlet_module
from embodiment.daemon import app as app_module
from embodiment.daemon import context_strip as cs
from embodiment.http import server as s
from tests._http_server_support import build as build_server
from tests.test_context_strip import GOLF, FakeEmbedder
from tests.test_daemon_app import harness as _harness

harness = _harness

K_STRIP = "context_strip"
ENABLED, STATE, VALID, ON_WITH = "enabled", "state", "switch_valid", "turn_on_with"


class Source:
    """A context source that counts how often it was read."""

    def __init__(self) -> None:
        self.reads = 0

    def __call__(self) -> list[str]:
        self.reads += 1
        return [GOLF]


def _strip(source: Source, embedder: FakeEmbedder, **kw: Any) -> cs.ContextStrip:
    return cs.ContextStrip(
        source=source,
        embed=cs.embed_with(embedder, "doc"),
        record=lambda code, reason: None,
        spawn=lambda job: job(),
        min_interval_s=0.0,
        **kw,
    )


class TestTheWords:
    def test_unset_is_off(self) -> None:
        assert cs.strip_switch(None) is False
        assert cs.strip_switch("") is False

    @pytest.mark.parametrize("word", sorted(inlet_module.ON_WORDS) + ["ON", " yes "])
    def test_an_on_word_is_on(self, word: str) -> None:
        assert cs.strip_switch(word) is True
        assert cs.strip_switch_valid(word) is True

    @pytest.mark.parametrize("word", sorted(inlet_module.OFF_WORDS))
    def test_an_off_word_is_valid_and_off(self, word: str) -> None:
        assert cs.strip_switch(word) is False
        assert cs.strip_switch_valid(word) is True

    def test_an_unknown_word_is_off_and_invalid(self) -> None:
        assert cs.strip_switch("maybe") is False
        assert cs.strip_switch_valid("maybe") is False

    def test_the_words_are_the_other_switches_words(self) -> None:
        assert cs.ON_WORDS == inlet_module.ON_WORDS
        assert cs.OFF_WORDS == inlet_module.OFF_WORDS


class TestOff:
    def test_off_is_the_default(self) -> None:
        source, embedder = Source(), FakeEmbedder()
        payload = _strip(source, embedder).read()
        assert payload[STATE] == cs.STATE_OFF
        assert payload["points"] == []

    def test_off_reads_no_context_and_embeds_nothing(self) -> None:
        source, embedder = Source(), FakeEmbedder()
        strip = _strip(source, embedder)
        strip.read()
        strip.read()
        assert source.reads == 0
        assert embedder.calls == 0
        assert strip.status()["refreshes"] == 0

    def test_off_names_the_setting(self) -> None:
        payload = _strip(Source(), FakeEmbedder()).read()
        assert payload[ON_WITH] == f"{cs.ENV_CONTEXT_STRIP}=on"
        assert payload["failure"] is None

    def test_status_off(self) -> None:
        status = _strip(Source(), FakeEmbedder(), switch_valid=False).status()
        assert status[ENABLED] is False
        assert status["switch"] == cs.ENV_CONTEXT_STRIP
        assert status[VALID] is False
        assert status[ON_WITH] == f"{cs.ENV_CONTEXT_STRIP}=on"
        assert status["embedder"] is True

    def test_status_says_when_no_embedder_is_bound(self) -> None:
        strip = cs.ContextStrip(source=Source(), embed=None, record=lambda c, r: None)
        assert strip.status()["embedder"] is False


class TestOn:
    def test_on_chunks_as_built(self) -> None:
        source, embedder = Source(), FakeEmbedder()
        strip = _strip(source, embedder, enabled=True)
        strip.read()  # the first read starts the refresh (synchronous here)
        payload = strip.read()
        assert payload[STATE] == cs.STATE_READY
        assert len(payload["points"]) == 1
        assert embedder.calls >= 1

    def test_status_on(self) -> None:
        status = _strip(Source(), FakeEmbedder(), enabled=True).status()
        assert status[ENABLED] is True
        assert status[VALID] is True

    def test_on_the_payload_has_no_switch_hint(self) -> None:
        payload = _strip(Source(), FakeEmbedder(), enabled=True).read()
        assert ON_WITH not in payload


class TestTheDaemon:
    def _daemon(self, harness: Any, embedder: FakeEmbedder, **config: Any) -> Any:
        return harness(
            lanes=app_module.AppLanes(recall_spawn=lambda job: job(), embedder=embedder),
            config=app_module.AppConfig(poll_interval_s=0.01, **config),
        )

    def test_the_config_default_is_off(self) -> None:
        assert app_module.AppConfig().context_strip is False
        assert app_module.AppConfig().context_strip_valid is True

    def test_off_the_route_answers_off_and_nothing_is_embedded(self, harness: Any) -> None:
        embedder = FakeEmbedder()
        h = self._daemon(harness, embedder)
        controls = h.app.controls()
        controls.chat("golf?")
        calls_after_turn = embedder.calls
        page = build_server(controls=s.Controls(context_points=controls.context_points))
        try:
            status, raw = page.request("GET", s.CONTEXT_POINTS_ROUTE, hdrs=page.headers())
        finally:
            page.server.shutdown(2.0)
        assert status == 200
        assert json.loads(raw)[STATE] == cs.STATE_OFF
        assert embedder.calls == calls_after_turn
        assert h.app.status()[K_STRIP][ENABLED] is False
        assert h.app.status()[K_STRIP]["refreshes"] == 0

    def test_on_the_daemon_serves_points(self, harness: Any) -> None:
        h = self._daemon(harness, FakeEmbedder(), context_strip=True)
        h.app.controls().chat("golf?")
        assert h.app.status()[K_STRIP][ENABLED] is True
        assert h.app.controls().context_points()[STATE] != cs.STATE_OFF

    def test_an_invalid_word_reaches_status(self, harness: Any) -> None:
        h = self._daemon(harness, FakeEmbedder(), context_strip_valid=False)
        assert h.app.status()[K_STRIP][VALID] is False

    def test_the_environment_sets_it(self, monkeypatch: pytest.MonkeyPatch) -> None:
        realtime = app_module.RealtimeConfig()
        monkeypatch.setenv(cs.ENV_CONTEXT_STRIP, "on")
        assert app_module._config_from_env(realtime, None, None).context_strip is True
        monkeypatch.setenv(cs.ENV_CONTEXT_STRIP, "sometimes")
        config = app_module._config_from_env(realtime, None, None)
        assert config.context_strip is False
        assert config.context_strip_valid is False
        monkeypatch.delenv(cs.ENV_CONTEXT_STRIP)
        assert app_module._config_from_env(realtime, None, None).context_strip is False
