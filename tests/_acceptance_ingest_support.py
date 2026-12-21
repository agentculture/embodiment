"""Shared helpers of the ``test_acceptance_ingest`` parts."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Optional

import pytest

from embodiment import continuity
from embodiment import memory as mem
from embodiment import vectors
from embodiment.audio.features import FeatureExtractor
from embodiment.bus import Bus
from embodiment.contract import ModelResponse
from embodiment.daemon import app as app_module
from embodiment.daemon.app import AppConfig, AppFactories, DaemonApp
from embodiment.daemon.drain import Drain
from embodiment.daemon.state import DaemonState
from embodiment.ingest.spool import Spool
from embodiment.memory import RoomMemory, SemanticRecall
from embodiment.voice import Voice, VoiceConfig
from tests.test_daemon_app import FakeEars, FakeEndpoint, _sync_spawn

pytestmark = pytest.mark.skipif(
    not continuity.eidetic_available(), reason="eidetic is not installed"
)


# Unique, invented sentinels: grepping a state dir for them is meaningful because
# nothing else can produce them.
POCKET_SENTINEL = "zqxotter-survey-moved-to-thursday"


POCKET_TITLE = "synthetic standup"


POCKET_DATE = "2026-09-30"


#: The drain's wall clock, anchored the day after the fixture newspaper's issue date
#: (2026-10-01) and running at real speed from there. The drain archives an issue's items
#: 30 days after the issue date, by the UTC date of this clock (daemon/drain.py), so
#: a drain on the host's real clock expired the fixture on 2026-10-31 and six tests
#: failed. Shifted, not frozen: the same clock drives the drain's backoff and status.
DRAIN_EPOCH = 1_790_942_400.0  # 2026-10-02T12:00:00Z


_DRAIN_SHIFT = time.time() - DRAIN_EPOCH


def drain_clock() -> float:
    """Real time, shifted so the drain's UTC date is the day after the fixture issue."""
    return time.time() - _DRAIN_SHIFT


NEWS_SENTINEL = "zqxharbour-bridge-closes-for-repairs"


NEWS_LINK = "https://example.invalid/bridge"


PUBLIC_HOST = "gwen.example.invalid"


DIM = 128


# ── the fake embedder: deterministic bag-of-words vectors ─────────────────────


def bag_vector(text: str) -> list[float]:
    """Hash each word into one of DIM buckets: shared words mean similar vectors."""
    out = [0.0] * DIM
    for word in re.findall(r"[a-z0-9]+", text.lower()):
        out[int(hashlib.md5(word.encode()).hexdigest(), 16) % DIM] += 1.0  # nosec B324
    return out


class CountingTransport:
    """The embedder's HTTP transport, faked: records every request, never dials."""

    def __init__(self) -> None:
        self.inputs: list[str] = []
        self.models: list[str] = []

    def __call__(self, url: str, headers: dict, body: bytes, timeout: float) -> bytes:
        payload = json.loads(body)
        self.inputs.append(payload["input"])
        self.models.append(payload["model"])
        return json.dumps({"data": [{"embedding": bag_vector(payload["input"])}]}).encode()


def echoing_complete(messages: list[dict[str, Any]], tools: Any = None) -> ModelResponse:
    """A fake senses model that answers by quoting whatever memory the prompt carried."""
    system = messages[0]["content"] if messages and messages[0]["role"] == "system" else ""
    quoted = [
        line[len(mem.QUOTE) :]
        for line in system.splitlines()
        if line.startswith(mem.QUOTE) and "synthetic" in line.lower()
    ]
    echoing_complete.prompts.append(system)  # type: ignore[attr-defined]
    reply = ("From memory: " + " / ".join(quoted)) if quoted else "Nothing in memory."
    return ModelResponse(content=reply, prompt_tokens=3, completion_tokens=4)


echoing_complete.prompts = []  # type: ignore[attr-defined]


# ── the rig: the real daemon over a real store, fakes at the gateway ──────────


class Rig:
    def __init__(self, tmp_path: Path, *, backfill: bool = True) -> None:
        self.tmp = tmp_path
        self.state_dir = tmp_path / "state"
        self.state = DaemonState(self.state_dir)
        self.store_dir = self.state_dir / "memory"
        self.cache_dir = self.state_dir / app_module.VECTOR_DIRNAME
        self.cache_dir.mkdir(mode=0o700, parents=True)
        self.transport = CountingTransport()
        self.embedder = vectors.EmbedderClient(
            "http://gateway.invalid", "", model=vectors.EMBED_ROLE, transport=self.transport
        )
        self.cache = mem.vector_cache_for(self.cache_dir)
        self.memory = RoomMemory(
            self.store_dir,
            scope="gwen",
            added_by="gwen",
            ingest_scope=mem.INGEST_SCOPE,
            semantic=SemanticRecall(
                embedder=self.embedder, vector_cache=self.cache, similarity_threshold=0.3
            ),
        )
        self.drain = Drain(Spool.for_state_dir(self.state_dir), self.memory, clock=drain_clock)
        self.bus = Bus()
        self.endpoint = FakeEndpoint(name="host")
        self.subscription = self.bus.subscribe(include_speech=True)
        self.tts_calls: list[str] = []
        self.app = DaemonApp(
            config=AppConfig(poll_interval_s=0.01, follow_up_threshold=0.3),
            state=self.state,
            bus=self.bus,
            memory=self.memory,
            complete=echoing_complete,
            factories=AppFactories(
                ears=lambda rate: FakeEars(),
                endpoint=lambda: self.endpoint,
                voice=self._voice,
            ),
            lanes=app_module.AppLanes(
                recall_spawn=_sync_spawn,
                drain=self.drain,
                embedder=self.embedder,
                vector_cache=self.cache,
                tts=lambda sentence, config: self.tts_calls.append(sentence) or b"\x01\x00" * 240,
            ),
        )
        self.app.attach_ear("host", self.endpoint)
        # The REAL background backfill (it is what gives a drained record its
        # vector), on a short idle cadence so a test need not wait 30 s. Started
        # here so the app's own start() finds it running.
        if backfill:
            self.memory.start_backfill(idle_interval=0.05, busy_interval=0.02)

    def wait_vectors(self, *texts: str, timeout: float = 20.0) -> None:
        """Wait for the running backfill to give every text a cached vector."""
        deadline = time.monotonic() + timeout
        while any(self.cache.get(t) is None for t in texts):
            assert time.monotonic() < deadline, "the backfill never cached the vectors"
            time.sleep(0.01)

    def _voice(self, endpoint: Any) -> Voice:
        return Voice(
            endpoint=endpoint,
            config=VoiceConfig(gateway_url="http://gateway.invalid"),
            bus=self.bus,
            features=FeatureExtractor(),
            synthesize=lambda sentence, config: b"\x00\x00" * 240,
        )

    # -- the producer's side: the real CLI, as a subprocess --------------------

    def cli(self, *args: str) -> dict[str, Any]:
        """Run ``embodiment <args>`` under culture-rules' runner; return its JSON."""
        env = {"PATH": os.environ.get("PATH", ""), "LANG": "C.UTF-8"}
        cwd = self.tmp / "throwaway-cwd"
        cwd.mkdir(exist_ok=True)
        done = subprocess.run(  # nosec B603 - fixed argv, this repo's own CLI
            [sys.executable, "-m", "embodiment", *args, "--state-dir", str(self.state_dir)]
            + ["--json"],
            env=env,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert done.returncode == 0, (done.returncode, done.stdout[-400:], done.stderr[-400:])
        return json.loads(done.stdout)

    def ingest(self, records: list[dict[str, Any]], name: str) -> dict[str, Any]:
        path = self.tmp / f"{name}.ndjson"
        path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
        return self.cli("memory", "ingest", "--file", str(path), "--apply")

    def forget(self, source: str, source_id: str) -> dict[str, Any]:
        return self.cli("memory", "forget", "--source", source, "--source-id", source_id, "--apply")

    # -- the daemon's clock ----------------------------------------------------

    def pending(self) -> int:
        return self.app.status()["ingest"]["inbox"]["pending"]

    def drain_intervals_until(self, done: Any, *, limit: int = 2) -> int:
        """Pump the daemon's own heartbeat until *done()*; return intervals used.

        One interval is one ``pump()`` (which kicks the drain worker) plus waiting
        for that kick's pass to finish — the wait is only so the test reads the
        result after the worker ran, it is not a wall-clock allowance.
        """
        for interval in range(1, limit + 1):
            passes_before = self.app.status()["ingest"]["worker"]["passes"]
            self.app.pump()
            deadline = time.monotonic() + 20.0
            while self.app.status()["ingest"]["worker"]["passes"] <= passes_before:
                assert time.monotonic() < deadline, "the drain worker never finished a pass"
                time.sleep(0.005)
            if done():
                return interval
        raise AssertionError(f"not applied within {limit} drain intervals")

    def store_records(self, scope: str) -> list[dict[str, Any]]:
        return mem._enumerate_scope(
            data_dir=self.store_dir, scope=scope, visibility="private", backend="files"
        )

    def close(self) -> None:
        for call in (
            lambda: self.app.close(deadline=3.0),
            lambda: self.memory.close(deadline=1.0),
            lambda: self.bus.close(deadline=1.0),
        ):
            try:
                call()
            except Exception:  # noqa: BLE001, S110 - best-effort teardown
                pass

    def events(self, kind: str) -> list[Any]:
        self._seen = getattr(self, "_seen", []) + self.subscription.drain()
        return [e for e in self._seen if e.kind == kind]


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    built = Rig(tmp_path)
    built.app.start()
    yield built
    built.close()


def pocket(i: int, text: Optional[str] = None, timestamp: str = "01:05") -> dict[str, Any]:
    return {
        "id": f"pocket:synrec{i}:fact:{i}",
        "type": "fact",
        "text": text or f"synthetic fact {i} about herons {POCKET_SENTINEL}-{i}",
        "metadata": {
            "source": "pocket",
            "recording_id": f"synrec{i}",
            "title": POCKET_TITLE,
            "date": POCKET_DATE,
            "timestamp": timestamp,
        },
    }


def newspaper(i: int = 0, text: Optional[str] = None) -> dict[str, Any]:
    return {
        "id": f"newspaper:2026-10-01:item:{i}",
        "type": "item",
        "text": text or f"synthetic harbour bridge closes for repairs {NEWS_SENTINEL}",
        "metadata": {
            "source": "newspaper",
            "issue_date": "2026-10-01",
            "section": "city",
            "url": NEWS_LINK,
        },
    }


OTTER = "synthetic otter survey moved to thursday zqxotter survey thursday"


BRIDGE = "synthetic harbour bridge closes for repairs zqxharbour bridge repairs"


QUESTION = "what about the otter survey thursday and the harbour bridge repairs"


def seed_both(rig: Rig) -> int:
    """Enqueue one pocket and one newspaper batch through the CLI; drain; return intervals."""
    rig.ingest([pocket(1, OTTER)], "pocket-batch")
    rig.ingest([newspaper(0, BRIDGE)], "paper-batch")
    assert rig.pending() == 2, "both batches must be waiting before the daemon is pumped"
    intervals = rig.drain_intervals_until(lambda: rig.pending() == 0)
    # Applied is not yet recallable by meaning: the vector arrives with the running
    # backfill (a write also wakes it: TestTheVectorIsFilledByTheWrite).
    rig.wait_vectors(OTTER, BRIDGE)
    return intervals
