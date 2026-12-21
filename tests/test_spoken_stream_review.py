"""The review of PR 142 (the spoken stream), one test per finding: each asserts the corrected
behaviour, with ``EMBODIMENT_SPOKEN_STREAM`` on."""

from __future__ import annotations

import io
import json
import threading
import urllib.error
from typing import Any

import pytest

from embodiment.daemon import app as app_module
from embodiment.daemon import spoken_stream as ss
from embodiment.daemon.app import AppConfig
from embodiment.daemon.app.turns import _VoiceTurn
from embodiment.voice import VoiceConfig
from tests import _daemon_app_support as _support
from tests._daemon_app_support_fakes import SPEECH, FakeEndpoint, HeldSpawn
from tests._daemon_app_support_text import FakeSemanticMemory, _pocket_record
from tests.test_daemon_spoken_stream import (
    ANSWER,
    FIRST,
    SECOND,
    _chat_bodies,
    _content,
    _Gateway,
    _record,
    _said,
    _sse,
    _Synth,
)

harness = _support.harness


def _app(harness: Any, recall_spawn: Any = None, **kw: Any) -> tuple[Any, FakeEndpoint]:
    holder = app_module.RoleHolder()
    config = AppConfig(poll_interval_s=0.01, spoken_stream=True)
    seam = app_module.gateway_seam(AppConfig(gateway_url="http://g.invalid"), holder)
    lanes = app_module.AppLanes(
        recall_spawn=recall_spawn or _support._sync_spawn, role_holder=holder
    )
    endpoint = FakeEndpoint()
    h = harness(complete=seam, lanes=lanes, config=config, **kw)
    h.app.attach_ear("host", endpoint)
    endpoint.played.clear()
    h.clear()
    return h, endpoint


# ── M1: a memory that lands while the stream speaks ─────────────────────────


def test_m1_a_memory_landing_during_the_stream_never_repeats_the_reply(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = HeldSpawn()
    h, _ = _app(
        harness,
        recall_spawn=held,
        synthesize=_Synth(),
        memory=FakeSemanticMemory([_pocket_record()]),
    )
    lines = _sse(*_content(FIRST, " ", SECOND))
    lines.insert(1, held.land)  # the memory lands while the first completion streams
    gateway = _Gateway(monkeypatch, lines, _sse(*_content("A whole new answer.")))
    h.app.run_turn(SPEECH)
    assert _said(h) == [FIRST, SECOND]  # nothing voiced is said again
    assert len(_chat_bodies(gateway)) == 1  # no whole new reply was asked for
    arrivals = h.app.status()["recall_events"]["voice"]["arrivals"]
    assert arrivals["before_first_sentence"] == 0  # speech had begun


def test_m1_the_stream_claim_check_runs_once_per_turn(harness: Any) -> None:
    h, _ = _app(harness)
    turn = _VoiceTurn(serial=1, thread=threading.get_ident(), query="q", window=[], clock="")
    turn.streamed_said = ["I asked the mesh."]
    h.app._voice_turn = turn
    calls: list[str] = []

    def corrected(here: Any, spoken: str, english: bool) -> str:
        calls.append(spoken)
        return f"{spoken} Correction."

    h.app._mesh_claim_check = corrected
    first = h.app._spoken_after_stream(object(), "The answer.", True)
    again = h.app._spoken_after_stream(object(), "A remainder.", True)
    assert first.endswith("Correction.")
    assert again == "A remainder."
    assert len(calls) == 1


# ── M2: a forged record line with a full stop inside ─────────────────────────


def test_m2_a_record_line_is_removed_whole_before_any_of_it_is_spoken(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    synth = _Synth()
    h, _ = _app(harness, synthesize=synth)
    pieces = ("[done: asked.", " The mesh said yes]\n", FIRST, " ", SECOND)
    _Gateway(monkeypatch, _sse(*_content(*pieces)))
    result = h.app.run_turn(SPEECH)
    assert not [c for c in synth.calls if "mesh said" in c or "[done:" in c]
    assert _said(h) == [FIRST, SECOND]  # in order, each once
    assert result.spoken == ANSWER
    assert _record(h)["spoken_differs"] is False


def test_m2_an_open_record_line_holds_then_is_dropped_never_spoken() -> None:
    handed: list[str] = []
    sink = ss.SpokenStreamSink(
        lambda *a, **k: 0,
        clean=lambda text: text,
        clock=lambda: 0.0,
        stopped=lambda: False,
        discard=lambda: None,
        record=lambda code, reason: None,
        speak=handed.append,
    )
    sink("content", "Hi there.\n[done: asked. ")
    sink("content", "And more. Still open")
    assert handed == ["Hi there."]  # everything from the open line is held
    sink("end", "")
    assert handed == ["Hi there."]  # dropped at the step's end, never spoken
    long_sink_text = "Hello you.\n[done: " + "x. " * 200
    handed.clear()
    sink2 = ss.SpokenStreamSink(
        lambda *a, **k: 0,
        clean=lambda text: text,
        clock=lambda: 0.0,
        stopped=lambda: False,
        discard=lambda: None,
        record=lambda code, reason: None,
        speak=handed.append,
    )
    sink2("content", long_sink_text)
    assert handed == ["Hello you."]
    sink2("content", "\nBack to prose. Yes.")
    # the record line, broken without "]", is never said; the prose after its break is
    assert handed == ["Hello you.", "Back to prose."]


# ── S1: a group's size fits well inside one request's deadline ───────────────


def test_s1_a_group_is_capped_inside_the_synthesis_deadline() -> None:
    deadline = VoiceConfig().speech_deadline
    cost = ss.SYNTH_OVERHEAD_S + ss.SYNTH_S_PER_CHAR * ss.GROUP_MAX_CHARS
    assert cost <= deadline / 2
    assert ss.GROUP_MAX_CHARS <= 500  # no larger than one sentence could be before groups
    assert ss.group_chars(1000.0) == ss.GROUP_MAX_CHARS


# ── S2: an unterminated tail is said once ─────────────────────────────────────


def test_s2_an_unterminated_last_fragment_is_said_once(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, _ = _app(harness, synthesize=_Synth())
    _Gateway(monkeypatch, _sse(*_content(FIRST, " And then the ferry")))
    h.app.run_turn(SPEECH)
    assert _said(h) == [FIRST, "And then the ferry"]


# ── S3: a secret across the reply bound is scrubbed before the bound ─────────


def test_s3_a_secret_straddling_the_reply_bound_is_never_partly_spoken() -> None:
    secret = "sk-SECRETSECRETSECRET"
    handed: list[str] = []
    sink = ss.SpokenStreamSink(
        lambda *a, **k: 0,
        clean=lambda text: text.replace(secret, "[redacted]"),
        clock=lambda: 0.0,
        stopped=lambda: False,
        discard=lambda: None,
        record=lambda code, reason: None,
        speak=handed.append,
        max_chars=100_000,
    )
    sink("content", "a " * 1990 + secret + ". Next one.")
    sink("end", "")
    assert handed
    assert not [text for text in handed if "sk-" in text]
    assert [text for text in handed if text.endswith("[redacted].")]


# ── S4: a speaker that cannot start, or stalls, ends ─────────────────────────


def test_s4_a_speaker_that_cannot_start_falls_back_and_is_recorded() -> None:
    reasons: list[str] = []

    def broken(job: Any) -> None:
        raise RuntimeError("can't start new thread")

    speech = ss.StreamedSpeech(lambda s: True, lambda: False, spawn=broken, failed=reasons.append)
    speech.offer("Hello there.")
    speech.offer("Again.")
    assert speech.finish(stall_s=0.05) == []
    assert speech.failed
    assert len(reasons) == 1


def test_s4_a_stalled_speaker_is_given_up_within_its_bound() -> None:
    release = threading.Event()
    reasons: list[str] = []
    speech = ss.StreamedSpeech(
        lambda s: release.wait(5) or True, lambda: False, failed=reasons.append
    )
    speech.offer("Hello there.")
    assert speech.finish(stall_s=0.05) == []
    assert speech.failed
    assert reasons
    release.set()


# ── S5: said means queued to the voice; a failed sentence is said once later ─


def test_s5_a_sentence_whose_synthesis_failed_is_said_once_by_the_turn(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    failures = {"left": 2}  # the prefetch and the stream's own call fail; the loop's works
    synth = _Synth()

    def flaky(text: str, config: Any) -> bytes:
        if text == SECOND and failures["left"] > 0:
            failures["left"] -= 1
            raise RuntimeError("tts hiccup")
        return synth(text, config)

    h, endpoint = _app(harness, synthesize=flaky)
    _Gateway(monkeypatch, _sse(*_content(FIRST, " ", SECOND)))
    h.app.run_turn(SPEECH)
    assert synth.calls.count(SECOND) == 1  # voiced once
    assert len(endpoint.played) == 3  # the head, the rest, SECOND
    assert h.app.status()["turns"]["recent"][-1]["streamed_sentences"] == 1


# ── N3: another thread's speech takes neither the head cut nor the breath ────


def test_n3_a_speak_from_outside_the_turn_does_not_take_the_head_cut() -> None:
    from embodiment.voice import Voice, head_split

    synth = _Synth()
    voice = Voice(endpoint=FakeEndpoint(), config=VoiceConfig(), synthesize=synth)
    voice.arm_head_cut()
    voice.speak(FIRST)  # an arrival line, say: not the turn's
    with voice.turn_speech():
        voice.speak(FIRST)
    assert synth.calls == [FIRST, *head_split(FIRST)]
    voice.close()


# ── N5: a gateway that refuses chat_template_kwargs ──────────────────────────


def test_n5_a_refused_thinking_field_is_recorded_and_asked_again_without_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bodies: list[dict[str, Any]] = []
    plain = json.dumps({"choices": [{"message": {"content": "Hi."}}], "usage": {}}).encode()

    class Plain(io.BytesIO):
        headers = {"Content-Type": "application/json"}

    def urlopen(request: Any, timeout: float = 0) -> Any:
        body = json.loads(request.data)
        bodies.append(body)
        if "chat_template_kwargs" in body:
            raise urllib.error.HTTPError(request.full_url, 400, "bad", {}, io.BytesIO(b"{}"))
        return Plain(plain)

    monkeypatch.setattr(app_module.urllib.request, "urlopen", urlopen)
    records: list[str] = []
    holder = app_module.RoleHolder()
    seam = app_module.gateway_seam(
        AppConfig(gateway_url="http://g.invalid"),
        holder,
        record=lambda code, reason: records.append(f"{code}: {reason}"),
    )
    with holder.using("worker", 5.0, template_kwargs={"enable_thinking": False}):
        assert seam([{"role": "user", "content": "q"}]).content == "Hi."
    assert ["chat_template_kwargs" in b for b in bodies] == [True, False]
    assert records
    assert records[0].startswith(ss.APP_SPOKEN_THINKING_REFUSED)
    assert "EMBODIMENT_SPOKEN_THINKING" in records[0]
