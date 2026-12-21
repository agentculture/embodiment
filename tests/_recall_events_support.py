"""Shared helpers for the ``test_recall_events`` parts."""

from __future__ import annotations

import time
from typing import Any, Callable, Optional

from embodiment.daemon.recall_events import (
    LANDED_BEFORE_FIRST_SENTENCE,
    LANDED_DROPPED,
    LANDED_DURING_REPLY,
    LANDED_FOLLOW_UP,
    PURPOSE_FOLLOW_UP,
    PURPOSE_REMAINDER,
    PURPOSE_REPLY,
    PURPOSE_RESTART,
    BackgroundRecall,
    CompletionRequest,
    Recalled,
    RecallEventsConfig,
    Unprompted,
)

MEMORY = "[memory] the synthetic blue key is under the synthetic mat"

FIRST = "First one. First two. First three."

REMAINDER = "Second two. Second three."

WITH_MEMORY = "Remembered one. Remembered two."

FOLLOW_UP = "By the way, I remembered something."

RESTART = "Let me correct that. Here is the right answer."

WINDOW_S = 5.0

THRESHOLD = 0.5

COUNTERS = (
    LANDED_BEFORE_FIRST_SENTENCE,
    LANDED_DURING_REPLY,
    LANDED_FOLLOW_UP,
    LANDED_DROPPED,
)

# ── fakes ────────────────────────────────────────────────────────────────


class FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class ManualSpawn:
    """Holds each job instead of running it; the test decides when it lands."""

    def __init__(self) -> None:
        self.jobs: list[Callable[[], None]] = []

    def __call__(self, job: Callable[[], None]) -> None:
        self.jobs.append(job)

    def land(self) -> None:
        job = self.jobs.pop(0)
        job()


class Harness:
    """One orchestrator with every seam faked and every call logged in order."""

    def __init__(
        self,
        *,
        first: str = FIRST,
        remainder: str = REMAINDER,
        follow_up: str = FOLLOW_UP,
        restart: str = RESTART,
        recalled: Any = None,
        window: Optional[float] = WINDOW_S,
        threshold: Optional[float] = THRESHOLD,
        contradicts: Optional[Callable[[str, tuple[str, ...]], bool]] = None,
        head_start: Optional[float] = 0.0,
        spawn: Optional[Callable[[Callable[[], None]], None]] = None,
    ) -> None:
        self.clock = FakeClock()
        self.spawn = ManualSpawn()
        self.floor = False
        self.log: list[tuple[str, str]] = []
        self.requests: list[CompletionRequest] = []
        self.records: list[tuple[str, str]] = []
        self.texts = {
            PURPOSE_REPLY: first,
            PURPOSE_REMAINDER: remainder,
            PURPOSE_FOLLOW_UP: follow_up,
            PURPOSE_RESTART: restart,
        }
        self.recalled = (
            recalled if recalled is not None else Recalled(rendered=MEMORY, relevance=0.9)
        )
        self.on_complete: dict[int, Callable[[], None]] = {}
        self.on_speak: dict[int, Callable[[], None]] = {}
        self.speak_count = 0
        self.stops = 0
        # head_start=0 by default: the t13 tests below pin t13's behaviour exactly,
        # with no head start. The head-start tests opt in.
        self.config = RecallEventsConfig(
            follow_up_window_s=window, follow_up_threshold=threshold, head_start_s=head_start
        )
        self.app = BackgroundRecall(
            recall=self.recall,
            complete=self.complete,
            speak=self.speak,
            stop_playback=self.stop_playback,
            floor_held=lambda: self.floor,
            clock=self.clock,
            config=self.config,
            contradicts=contradicts,
            record=lambda code, reason: self.records.append((code, reason)),
            spawn=spawn if spawn is not None else self.spawn,
        )

    # seams
    def recall(self, query: str) -> Any:
        self.log.append(("recall", query))
        if isinstance(self.recalled, BaseException):
            raise self.recalled
        return self.recalled

    def complete(self, request: CompletionRequest) -> str:
        self.requests.append(request)
        hook = self.on_complete.pop(len(self.requests), None)
        if hook is not None:
            hook()
        self.log.append(("complete", request.purpose))
        text = self.texts[request.purpose]
        if request.purpose == PURPOSE_REPLY and request.memory:
            text = WITH_MEMORY
        if isinstance(text, BaseException):
            raise text
        return text

    def speak(self, sentence: str) -> None:
        self.speak_count += 1
        self.log.append(("speak", sentence))
        hook = self.on_speak.pop(self.speak_count, None)
        if hook is not None:
            hook()

    def stop_playback(self) -> None:
        self.stops += 1
        self.log.append(("stop", ""))

    # helpers
    @property
    def spoken(self) -> list[str]:
        return [text for kind, text in self.log if kind == "speak"]

    def counters(self) -> dict[str, int]:
        return dict(self.app.status()["arrivals"])

    def dropped_reasons(self) -> dict[str, int]:
        return dict(self.app.status()["dropped_reasons"])


def _assert_exactly_one(h: Harness, landed: str) -> None:
    counts = h.counters()
    assert set(counts) == set(COUNTERS)
    assert sum(counts.values()) == 1, counts
    assert counts[landed] == 1, counts


# ── c62 / h50: every arrival increments exactly one of four counters ─────


def _before(h: Harness) -> None:
    h.on_complete[len(h.requests) + 1] = h.spawn.land
    h.app.run_turn("q")


def _during(h: Harness) -> None:
    h.on_speak[h.speak_count + 2] = h.spawn.land
    h.app.run_turn("q")


def _follow_up(h: Harness) -> None:
    h.app.run_turn("q")
    h.spawn.land()


def _dropped(h: Harness) -> None:
    h.app.run_turn("q")
    h.clock.advance(WINDOW_S * 2)
    h.spawn.land()


# ── c63 / h51: the unprompted-speech seam ────────────────────────────────


def _unprompted(**overrides: Any) -> tuple[Unprompted, list[str], dict[str, Any]]:
    spoken: list[str] = []
    state: dict[str, Any] = {"floor": False, "now": 10.0, "records": []}
    kwargs: dict[str, Any] = dict(
        speak=spoken.append,
        floor_held=lambda: state["floor"],
        clock=lambda: state["now"],
        record=lambda c, r: state["records"].append((c, r)),
    )
    kwargs.update(overrides)
    return Unprompted(**kwargs), spoken, state


# ── the head start: wait up to head_start_s for recall before the reply ─


class ImmediateSpawn:
    """Runs the recall job at spawn time: the recall lands inside the head start."""

    def __init__(self, before: Optional[Callable[[], None]] = None) -> None:
        self.before = before
        self.ran = 0

    def __call__(self, job: Callable[[], None]) -> None:
        if self.before is not None:
            self.before()
        self.ran += 1
        job()


def _timed(fn: Callable[[], Any]) -> tuple[Any, float]:
    started = time.monotonic()
    result = fn()
    return result, time.monotonic() - started
