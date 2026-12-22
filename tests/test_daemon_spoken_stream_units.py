"""The spoken stream's parts alone: the sentence sink and the speaker's groups."""

from __future__ import annotations

from typing import Any

from embodiment.daemon import app as app_module
from embodiment.daemon import spoken_stream as spoken_stream_module

# ── the sink alone ────────────────────────────────────────────────────────────


def _sink(**kw: Any) -> tuple[Any, list[tuple[str, bool]], list[int]]:
    handed: list[tuple[str, bool]] = []
    discards: list[int] = []
    sink = spoken_stream_module.SpokenStreamSink(
        lambda text, head: handed.append((text, head)),
        clean=lambda text: text,
        clock=lambda: 7.0,
        stopped=lambda: False,
        discard=lambda: discards.append(1),
        record=lambda code, reason: None,
        **kw,
    )
    return sink, handed, discards


def test_the_sink_hands_the_last_sentence_when_its_step_ends() -> None:
    sink, handed, _ = _sink()
    for channel, piece in (
        (app_module.STREAM_STEP, ""),
        ("reasoning", "Think. Hard. "),
        ("content", "One. Two."),
    ):
        sink(channel, piece)
    assert handed == [("One.", True)]
    assert sink.first_sentence_at is None  # not known to be the answer yet
    sink("end", "")
    assert handed == [("One.", True), ("Two.", False)]
    assert sink.first_sentence_at == 7.0


def test_an_unterminated_tail_is_left_to_the_turns_loop() -> None:
    """S2: a step that ends mid-sentence may be a truncated reply whose checked text adds a
    suffix to that sentence; the stream does not say it, so it is never said twice."""
    sink, handed, _ = _sink()
    sink("content", "One. And then the ferry")
    sink("end", "")
    assert handed == [("One.", True)]


def test_the_sink_drops_a_tool_steps_preamble_and_hands_no_head_after_the_first() -> None:
    sink, handed, discards = _sink(head=False)
    sink("content", "Let me check. Now")
    sink("end", "tools")
    assert discards == [1]
    assert sink.first_sentence_at is None
    sink(app_module.STREAM_STEP, "")
    sink("content", "Done. And")
    assert handed[-1] == ("Done.", False)


# ── groups of whole sentences ─────────────────────────────────────────────────


def _speech(queued: float, stop_after: int = 99) -> tuple[Any, list[str], list[Any]]:
    calls: list[str] = []
    jobs: list[Any] = []
    speech = spoken_stream_module.StreamedSpeech(
        lambda text: calls.append(f"one:{text}"),
        lambda: len(calls) >= stop_after,
        say_whole=lambda text: calls.append(f"group:{text}"),
        queued_s=lambda: queued,
        spawn=jobs.append,
    )
    return speech, calls, jobs


def _offer_all(speech: Any, jobs: list[Any], sentences: list[str]) -> list[str]:
    for sentence in sentences:
        speech.offer(sentence)
    jobs[0]()
    return speech.finish()


def test_sizes_grow_two_alone_then_a_group_when_playback_is_ahead() -> None:
    speech, calls, jobs = _speech(queued=10.0)
    said = _offer_all(speech, jobs, ["A one.", "B two.", "C three.", "D four.", "E five."])
    assert calls == ["one:A one.", "one:B two.", "group:C three. D four. E five."]
    assert said == ["A one.", "B two.", "C three.", "D four.", "E five."]  # order kept
    assert speech.groups == 1


def test_a_group_is_never_sent_when_it_could_starve_playback() -> None:
    speech, calls, jobs = _speech(queued=0.2)  # 0.2 s ahead: room for 8 characters
    _offer_all(speech, jobs, ["A one.", "B two.", "C three.", "D four."])
    assert calls == ["one:A one.", "one:B two.", "one:C three.", "one:D four."]


def test_the_group_bound_follows_the_measured_cost() -> None:
    # 29 characters in at most 0.45 s, 108 in at most 1.4 s (the gateway, 2026-12-21)
    assert spoken_stream_module.group_chars(0.45) >= 29
    assert spoken_stream_module.group_chars(1.40) >= 108
    assert spoken_stream_module.group_chars(1.39) < 108
    assert spoken_stream_module.group_chars(0.0) == 0
    long = "x" * 50 + "."
    assert spoken_stream_module.group_size([long, "B two."], 20) == 1  # never cut inside one
    assert spoken_stream_module.group_size(["A one.", "B two.", "C three."], 14) == 2


def test_a_barge_in_drops_the_groups_not_yet_sent() -> None:
    speech, calls, jobs = _speech(queued=10.0, stop_after=2)
    said = _offer_all(speech, jobs, ["A one.", "B two.", "C three.", "D four."])
    assert said == ["A one.", "B two."]
    assert speech.dropped == 2
    assert calls == ["one:A one.", "one:B two."]
