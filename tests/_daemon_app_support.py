"""Shared constants, the harness fixture and helpers of the daemon application tests."""

from __future__ import annotations

import dataclasses
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import pytest

from embodiment.audio.features import FeatureExtractor
from embodiment.bus import Bus
from embodiment.contract import ModelResponse
from embodiment.daemon import app as app_module
from embodiment.daemon.app import AppConfig, AppFactories, DaemonApp
from embodiment.daemon.state import DaemonState
from embodiment.memory import MemorySeams, RoomMemory, SemanticRecall
from embodiment.voice import Voice, VoiceConfig
from tests._daemon_app_support_fakes import FROZEN_NOW, REPLY, FakeEars, FakeEndpoint


def silent_pcm(blocks: int = 1) -> bytes:
    return b"\x00\x01" * (800 * blocks)


def make_complete(reply: str = REPLY, *, fail: bool = False) -> Any:
    def complete(messages: list[dict[str, Any]], tools: Any = None) -> ModelResponse:
        if fail:
            raise RuntimeError("gateway is down")
        complete.seen.append(messages)  # type: ignore[attr-defined]
        return ModelResponse(content=reply, prompt_tokens=3, completion_tokens=4)

    complete.seen = []  # type: ignore[attr-defined]
    return complete


class Harness:
    """One fully-wired app over fakes, plus the bus subscription that watches it."""

    def __init__(self, app: DaemonApp, bus: Bus, ears: FakeEars, state: DaemonState) -> None:
        self.app = app
        self.bus = bus
        self.ears = ears
        self.state = state
        self.declared_rates: list[int] = []
        self.subscription = bus.subscribe(include_speech=True)

    def events(self, kind: Optional[str] = None) -> list[Any]:
        self._seen = getattr(self, "_seen", []) + self.subscription.drain()
        if kind is None:
            return list(self._seen)
        return [event for event in self._seen if event.kind == kind]

    def clear(self) -> None:
        """Forget every event so far: the next :meth:`events` starts from now."""
        self.subscription.drain()
        self._seen = []

    def ledger_codes(self) -> list[str]:
        return [record.code for record in self.state.ledger.read_all()]


def _bounded_teardown(call: Any, *, timeout: float = 3.0) -> None:
    thread = threading.Thread(target=lambda: _swallow(call), daemon=True)
    thread.start()
    thread.join(timeout=timeout)


def _swallow(call: Any) -> None:
    try:
        call()
    except Exception:  # noqa: BLE001 - teardown is best-effort in a test harness
        pass


@pytest.fixture
def harness(tmp_path: Path, request: pytest.FixtureRequest) -> Any:
    """A factory: ``harness(**overrides)`` builds one wired :class:`DaemonApp`."""
    built: list[DaemonApp] = []

    def build(**overrides: Any) -> Harness:
        index = len(built)
        state = overrides.pop("state", None) or DaemonState(tmp_path / f"state{index}")
        bus = overrides.pop("bus", None) or Bus()
        ears = overrides.pop("ears", None) or FakeEars()
        rates: list[int] = []
        # Popped BEFORE the factory closes over it: the factory runs after
        # this function returns, when the key is long gone from ``overrides``.
        ears_for_rate: dict[int, Any] = overrides.pop("_ears_for_rate", None) or {}

        def ears_factory(rate: int) -> Any:
            rates.append(rate)
            built = ears_for_rate.get(rate)
            return built if built is not None else ears

        recall_fn = overrides.pop("recall_fn", None) or (
            lambda query, **kwargs: SimpleNamespace(ok=True, records=[], degradation=None)
        )
        memory = overrides.pop("memory", None) or RoomMemory(
            tmp_path / f"memory{index}",
            scope="gwen",
            seams=MemorySeams(
                recall_fn=recall_fn,
                remember_fn=lambda text, **kwargs: SimpleNamespace(
                    ok=True, record_id="r1", degradation=None
                ),
            ),
            semantic=SemanticRecall(embed_probe=lambda: False),
        )
        synthesize = overrides.pop("synthesize", None) or (lambda sentence, config: b"\x00\x00")
        complete = overrides.pop("complete", None) or make_complete()
        endpoints = overrides.pop("endpoints", None)
        # t16: recall runs in the BACKGROUND. The harness lands it synchronously
        # by default — before the first sentence, so a test reads the recall
        # counters as soon as run_turn returns; a test about timing passes its
        # own spawner (see TestTheVoiceTurnDoesNotWaitOnRecall).
        lanes = overrides.pop("lanes", None) or app_module.AppLanes(recall_spawn=_sync_spawn)

        def endpoint_factory() -> Any:
            if endpoints is None:
                return FakeEndpoint(name="host")
            return endpoints()

        def voice_factory(endpoint: Any) -> Voice:
            return Voice(
                endpoint=endpoint,
                config=VoiceConfig(gateway_url="http://gateway.invalid"),
                bus=bus,
                features=FeatureExtractor(),
                synthesize=synthesize,
            )

        # These tests are about the room ear, so the harness opens it on start
        # (the rig's ``--listen``); the shipped default is OFF until the page's
        # Live button opts in (d6) -- TestLiveIsOptIn passes listen_on_start=False.
        config = dataclasses.replace(
            overrides.pop("config", None) or AppConfig(poll_interval_s=0.01),
            listen_on_start=overrides.pop("listen_on_start", True),
        )
        app = DaemonApp(
            config=config,
            state=state,
            bus=bus,
            memory=memory,
            complete=complete,
            factories=AppFactories(
                ears=overrides.pop("ears_factory", ears_factory),
                endpoint=overrides.pop("endpoint_factory", endpoint_factory),
                voice=voice_factory,
                session=overrides.pop("session_factory", None),
            ),
            # Frozen by default so "the prompt is byte-identical between runs"
            # is a statement about the prompt, not about the minute hand (d8).
            now=overrides.pop("now", None) or (lambda: FROZEN_NOW),
            lanes=lanes,
            **overrides,
        )
        built.append(app)
        # Bounded, because a test may deliberately hand the app a seam that
        # hangs; teardown must not inherit that.
        request.addfinalizer(lambda: _bounded_teardown(lambda: app.close(deadline=2.0)))
        request.addfinalizer(lambda: _bounded_teardown(lambda: memory.close(deadline=1.0)))
        request.addfinalizer(lambda: _bounded_teardown(lambda: bus.close(deadline=1.0)))
        harness_obj = Harness(app, bus, ears, state)
        harness_obj.declared_rates = rates
        return harness_obj

    return build


def _settle(app: DaemonApp, *, timeout: float = 15.0) -> None:
    """Wait until the daemon's own status stops moving.

    The voice paces the last reply on its own thread, so ``status()`` keeps
    changing for a fraction of a second after a turn — and not monotonically:
    the pace worker empties the buffer FIRST and feeds the feature extractor
    AFTER, so "pending_pace_bytes == 0" alone is a window, not quiescence
    (measured: that window flaked this test once in three runs under
    ``-n auto``). Settling on two identical consecutive snapshots is what
    makes the comparison below a statement about clients rather than timing.
    """
    deadline = time.monotonic() + timeout
    previous: Optional[str] = None
    while time.monotonic() < deadline:
        app.pump()
        current = _status_without_clients(app)
        if current == previous:
            return
        previous = current
        time.sleep(0.05)
    raise AssertionError("the daemon never settled")


def _status_without_clients(app: DaemonApp) -> str:
    status = app.status()
    status.pop("clients", None)
    return json.dumps(status, sort_keys=True, ensure_ascii=False)


def config_bind(captured: dict[str, Any]) -> str:
    return str(getattr(captured.get("config"), "bind", ""))


# ── loopback Origins (review finding 2) ───────────────────────────────────────


class _RecordingServer:
    """A DashboardServer stand-in that keeps what main() built it with."""

    captured: dict[str, Any] = {}

    def __init__(self, *, config: Any, guard: Any, **kwargs: Any) -> None:
        type(self).captured = {"config": config, "guard": guard, **kwargs}

    def start(self) -> None:
        return None

    def shutdown(self, deadline: float) -> None:
        return None

    def status(self) -> dict[str, Any]:
        return {}


# ── t16 (gwen-remembers-recordings): drain, background recall, text turns, Access ──
#
# Synthetic data only: every record below is invented here. No gateway is dialled
# (every tts/stt/model/embedder seam is a fake) and no real store is read.


def _sync_spawn(job: Any) -> None:
    """Run a recall job on the caller's thread: it lands before the first sentence."""
    job()


def _t16_harness(harness: Any, **overrides: Any) -> Harness:
    """A harness whose recall lands before the first sentence unless told otherwise."""
    overrides.setdefault("lanes", app_module.AppLanes(recall_spawn=_sync_spawn))
    return harness(**overrides)


# ── t23: the recall bound is derived from the store it scores ─────────────────

#: The published measurement (docs/live-test-results/2026-10-23-recall-gemma2.md),
#: copied here as the evidence the derivation is checked against. Volume table:
#: active records -> (p90 ms, max ms), n = 92 or 184 calls per size.
_MEASURED_VOLUME = {
    25: (166.3, 177.3),
    200: (195.2, 229.3),
    400: (221.9, 246.8),
    600: (239.7, 281.8),
    800: (287.6, 950.8),
    1000: (312.5, 420.0),
}


#: The one call the doc itself attributes to the lane, not the scoring.
_MEASURED_OUTLIER = (800, 950.8)


#: The real 24-record store: semantic recall max 241.4 ms (n = 276).
_MEASURED_24_MAX_MS = 241.4


#: senses whole-completion median, max_tokens 200 (n = 30).
_MEASURED_SENSES_MEDIAN_S = 3.983
