"""The context strip's points (D5 t20): vectors only, off the turn thread, honest on failure.

Fakes only. The embedder is a fake keyed on a topic word; the daemon tests run a real
daemon with the real HTTP server and its guard.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Optional

import pytest

from embodiment.daemon import app as app_module
from embodiment.daemon import context_strip as cs
from embodiment.http import server as s
from tests._http_server_support import build as build_server
from tests.test_daemon_app import _sync_spawn
from tests.test_daemon_app import harness as _harness

harness = _harness

MARKER = "ZEBRA-MARKER-7731"
GOLF = "We booked the golf course for Sunday."
COOK = "The soup needs more salt and a bay leaf."
TOPICS = (("golf", [1.0, 0.0, 0.0]), ("soup", [0.0, 1.0, 0.0]))


def _vector(sentence: str) -> list[float]:
    for word, vec in TOPICS:
        if word in sentence:
            return list(vec)
    return [0.0, 0.0, 1.0]


class FakeEmbedder:
    """``EmbedderClient``-shaped: ``embed(text, prompt=...)`` -> an object with ``vector``."""

    def __init__(self, fail: bool = False, hold: Optional[threading.Event] = None) -> None:
        self.fail = fail
        self.hold = hold
        self.calls = 0

    def embed(self, text: str, prompt: Optional[str] = None) -> Any:
        self.calls += 1
        if self.hold is not None:
            self.hold.wait(10.0)
        return SimpleNamespace(vector=None if self.fail else _vector(text))


def _strip(
    context: list[str],
    embedder: Optional[FakeEmbedder] = None,
    *,
    records: Optional[list[tuple[str, str]]] = None,
    spawn: Optional[Callable[[Callable[[], None]], Any]] = None,
    **kw: Any,
) -> cs.ContextStrip:
    embedder = embedder or FakeEmbedder()
    sink = records if records is not None else []
    return cs.ContextStrip(
        source=lambda: list(context),
        embed=cs.embed_with(embedder, "doc"),
        record=lambda code, reason: sink.append((code, reason)),
        spawn=spawn or (lambda job: job()),
        min_interval_s=kw.pop("min_interval_s", 0.0),
        enabled=kw.pop("enabled", True),  # the switch is t23's; tests/test_context_strip_switch.py
        **kw,
    )


def _vectors(payload: dict[str, Any]) -> list[list[float]]:
    return [p["vector"] for p in payload["points"]]


class TestThePointsAreTheChunksOfTheContext:
    def test_one_point_per_topic_in_context_order(self) -> None:
        strip = _strip([GOLF, "The golf bag is in the car.", COOK, "More soup tonight."])
        strip.read()  # starts the refresh (run inline here)
        payload = strip.read()
        assert payload["state"] == cs.STATE_READY
        assert payload["current"] is True
        assert _vectors(payload) == [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]
        assert [p["order"] for p in payload["points"]] == [0, 1]
        assert [p["size"] for p in payload["points"]] == [2, 2]

    def test_a_changed_context_changes_version_and_points(self) -> None:
        context = [GOLF]
        strip = _strip(context)
        strip.read()
        before = strip.read()
        context.append(COOK)
        strip.read()
        after = strip.read()
        assert after["version"] != before["version"]
        assert len(after["points"]) == len(before["points"]) + 1

    def test_an_unchanged_context_keeps_version_and_does_not_embed_again(self) -> None:
        embedder = FakeEmbedder()
        strip = _strip([GOLF, COOK], embedder)
        strip.read()
        first = strip.read()
        calls = embedder.calls
        second = strip.read()
        assert second["version"] == first["version"]
        assert second["points"] == first["points"]
        assert embedder.calls == calls

    def test_an_empty_context_is_declared_empty(self) -> None:
        payload = _strip([]).read()
        assert payload["state"] == cs.STATE_EMPTY
        assert payload["points"] == []

    def test_window_turns_then_extras_in_order(self) -> None:
        window = [
            {"role": "user", "content": GOLF},
            {"role": "assistant", "content": [{"type": "text", "text": COOK}]},
        ]
        assert cs.context_segments(window, "extra") == [GOLF, COOK, "extra"]


class TestNoTextLeaves:
    def test_the_marker_is_nowhere_in_the_payload(self) -> None:
        strip = _strip([f"{GOLF} {MARKER}.", f"{COOK} {MARKER}."])
        strip.read()
        raw = json.dumps(strip.read())
        assert MARKER not in raw
        assert "golf" not in raw
        assert "soup" not in raw

    def test_the_marker_is_nowhere_in_a_failure_record(self) -> None:
        records: list[tuple[str, str]] = []
        strip = _strip([f"{GOLF} {MARKER}."], FakeEmbedder(fail=True), records=records)
        strip.read()
        assert MARKER not in json.dumps([strip.read(), records])


class TestHonestOnFailure:
    def test_a_failed_embedding_is_unavailable_with_no_points(self) -> None:
        records: list[tuple[str, str]] = []
        strip = _strip([GOLF], FakeEmbedder(fail=True), records=records)
        strip.read()
        payload = strip.read()
        assert payload["state"] == cs.STATE_UNAVAILABLE
        assert payload["points"] == []
        assert payload["failure"] == cs.STRIP_EMBED_FAILED
        assert {code for code, _ in records} == {cs.STRIP_EMBED_FAILED}

    def test_a_raising_embedder_never_raises_out(self) -> None:
        class Raises:
            def embed(self, text: str, prompt: Optional[str] = None) -> Any:
                raise OSError("down")

        records: list[tuple[str, str]] = []
        strip = _strip([GOLF], Raises(), records=records)  # type: ignore[arg-type]
        strip.read()
        assert strip.read()["state"] == cs.STATE_UNAVAILABLE
        assert records[0][0] == cs.STRIP_EMBED_FAILED

    def test_no_embedder_is_declared(self) -> None:
        records: list[tuple[str, str]] = []
        strip = cs.ContextStrip(
            source=lambda: [GOLF],
            embed=None,
            record=lambda c, r: records.append((c, r)),
            enabled=True,
        )
        payload = strip.read()
        assert payload["failure"] == cs.STRIP_NO_EMBEDDER
        assert payload["points"] == []

    def test_old_points_are_not_current_while_a_refresh_is_pending(self) -> None:
        context = [GOLF]
        jobs: list[Callable[[], None]] = []
        strip = _strip(context, spawn=jobs.append)
        strip.read()
        jobs.pop()()
        ready = strip.read()
        assert ready["current"] is True
        context.append(COOK)
        during = strip.read()
        assert during["state"] == cs.STATE_UPDATING
        assert during["current"] is False
        assert during["version"] != ready["version"]
        jobs.pop()()
        assert strip.read()["current"] is True

    def test_a_failure_after_ready_serves_no_points(self) -> None:
        context = [GOLF]
        embedder = FakeEmbedder()
        strip = _strip(context, embedder)
        strip.read()
        assert strip.read()["points"]
        embedder.fail = True
        context.append(COOK)
        strip.read()
        payload = strip.read()
        assert payload["state"] == cs.STATE_UNAVAILABLE
        assert payload["points"] == []


class TestBounds:
    def test_the_points_are_capped_keeping_the_newest(self) -> None:
        context = [f"Topic {n} golf." if n % 2 else f"Topic {n} soup." for n in range(10)]
        strip = _strip(context, max_points=3, chunker=None)
        strip.read()
        payload = strip.read()
        assert len(payload["points"]) <= 3
        assert payload["truncated"] is True
        assert payload["max_points"] == 3

    def test_the_context_is_not_rechunked_inside_the_interval(self) -> None:
        now = [100.0]
        context = [GOLF]
        starts: list[int] = []
        strip = _strip(
            context,
            spawn=lambda job: (starts.append(1), job()),
            min_interval_s=cs.MIN_REFRESH_INTERVAL_S,
            clock=lambda: now[0],
        )
        strip.read()
        context.append(COOK)
        strip.read()
        assert len(starts) == 1
        now[0] += cs.MIN_REFRESH_INTERVAL_S
        strip.read()
        assert len(starts) == 2

    def test_a_rate_held_context_is_partial_and_not_current(self) -> None:
        from embodiment.context_chunks import ContextChunker

        chunker = ContextChunker(_vector, max_embeds_per_minute=1)
        strip = _strip([GOLF, COOK, "Another golf line."], chunker=chunker)
        strip.read()
        payload = strip.read()
        assert payload["state"] == cs.STATE_PARTIAL
        assert payload["current"] is False
        assert payload["pending"] == 2

    def test_the_named_bounds_are_positive(self) -> None:
        assert cs.MAX_POINTS > 0
        assert cs.MIN_REFRESH_INTERVAL_S > 0


class TestOffTheTurnThread:
    """A real daemon: a slow embedder holds the refresh, and neither a turn nor the route waits."""

    def _daemon(self, harness: Any, embedder: FakeEmbedder) -> Any:
        return harness(
            lanes=app_module.AppLanes(recall_spawn=_sync_spawn, embedder=embedder),
            config=app_module.AppConfig(poll_interval_s=0.01, context_strip=True),
        )

    def test_a_slow_embedder_does_not_delay_a_turn_or_the_route(
        self, harness: Any, tmp_path: Path
    ) -> None:
        gate = threading.Event()
        embedder = FakeEmbedder(hold=gate)
        h = self._daemon(harness, embedder)
        controls = h.app.controls()
        controls.chat("golf?")
        page = build_server(controls=s.Controls(context_points=controls.context_points))
        try:
            started = time.monotonic()
            status, raw = page.request("GET", s.CONTEXT_POINTS_ROUTE, hdrs=page.headers())
            route_took = time.monotonic() - started
            body = json.loads(raw)
            assert status == 200
            assert body["state"] == cs.STATE_UPDATING
            assert body["points"] == []
            assert route_took < 2.0
            started = time.monotonic()
            controls.chat("soup?")
            assert time.monotonic() - started < 2.0
            assert embedder.calls >= 1  # the refresh really is waiting on the embedder
        finally:
            gate.set()
            page.server.shutdown(2.0)

    def test_the_route_serves_points_after_the_refresh_and_no_text(
        self, harness: Any, tmp_path: Path
    ) -> None:
        h = self._daemon(harness, FakeEmbedder())
        controls = h.app.controls()
        controls.chat(f"golf {MARKER}?")
        page = build_server(controls=s.Controls(context_points=controls.context_points))
        try:
            body: dict[str, Any] = {}
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                _, raw = page.request("GET", s.CONTEXT_POINTS_ROUTE, hdrs=page.headers())
                body = json.loads(raw)
                if body["state"] == cs.STATE_READY:
                    break
                time.sleep(0.02)
            assert body["state"] == cs.STATE_READY
            assert body["points"]
            assert MARKER not in json.dumps(body)
        finally:
            page.server.shutdown(2.0)

    def test_the_route_is_guarded_and_get_only(self) -> None:
        page = build_server(controls=s.Controls(context_points=lambda: {"points": []}))
        try:
            status, _ = page.request("GET", s.CONTEXT_POINTS_ROUTE, hdrs={})
            assert status in (401, 403)
            status, _ = page.request(
                "POST", s.CONTEXT_POINTS_ROUTE, body=b"{}", hdrs=page.headers()
            )
            assert status == 405
        finally:
            page.server.shutdown(2.0)

    def test_unbound_answers_a_declared_code(self) -> None:
        page = build_server(controls=s.Controls())
        try:
            status, raw = page.request("GET", s.CONTEXT_POINTS_ROUTE, hdrs=page.headers())
            assert status == 503
            assert json.loads(raw)["code"]
        finally:
            page.server.shutdown(2.0)


@pytest.mark.parametrize("bad", [None, 3, [1]])
def test_a_bad_source_is_an_empty_context(bad: Any) -> None:
    strip = cs.ContextStrip(
        source=lambda: bad,
        embed=None,
        record=lambda c, r: None,
        enabled=True,
    )
    assert strip.read()["state"] == cs.STATE_EMPTY
