"""The pure half of ``EMBODIMENT_SPOKEN_FILLERS`` and ``EMBODIMENT_SPOKEN_THINK_TOOL``: the
switch words, the phrases, the rotation, when a timed filler is due, the cap, and the voice's
kept phrases."""

from __future__ import annotations

from typing import Any

from embodiment.daemon import spoken_fillers as sf
from embodiment.voice import Voice, VoiceConfig
from embodiment.voice import prefetch as prefetch_module
from tests._daemon_app_support_fakes import FakeEndpoint

PCM = b"\x10\x00" * 240


def test_both_switches_are_off_unless_set() -> None:
    assert sf.switches({}) == {
        "spoken_fillers": False,
        "spoken_fillers_valid": True,
        "spoken_think_tool": False,
        "spoken_think_tool_valid": True,
    }
    on = sf.switches({sf.ENV_SPOKEN_FILLERS: "on", sf.ENV_SPOKEN_THINK_TOOL: "YES"})
    assert on["spoken_fillers"]
    assert on["spoken_think_tool"]
    odd = sf.switches({sf.ENV_SPOKEN_FILLERS: "loud", sf.ENV_SPOKEN_THINK_TOOL: "off"})
    assert not odd["spoken_fillers"]
    assert not odd["spoken_fillers_valid"]
    assert not odd["spoken_think_tool"]
    assert odd["spoken_think_tool_valid"]


def test_the_phrases_are_short_in_both_languages_and_every_kind() -> None:
    for language in ("he", "en"):
        for kind in sf.KINDS:
            phrases = sf.PHRASES[language][kind]
            assert len(phrases) >= 2
            longest = 6 if kind == sf.KIND_RETHINK else 4  # "Wait, let me think about that."
            assert all(1 <= len(p.split()) <= longest for p in phrases), phrases
    every = [p for lang in sf.PHRASES.values() for kind in lang.values() for p in kind]
    assert len(every) <= prefetch_module.MAX_PHRASES
    assert sf.language_of("en") == "en"
    assert sf.language_of("he") == "he"
    assert sf.language_of("none") == "he"


def test_the_rotor_never_says_the_same_phrase_twice_in_a_row() -> None:
    rotor = sf.Rotor()
    said = []
    for kind in (sf.KIND_TOOL, sf.KIND_TOOL, sf.KIND_SLOW, sf.KIND_TOOL, sf.KIND_TOOL):
        phrase = rotor.pick("en", kind)
        rotor.said(phrase)
        said.append(phrase)
    assert all(a != b for a, b in zip(said, said[1:]))
    assert said[0] == sf.PHRASES["en"][sf.KIND_TOOL][0]
    assert said[1] == sf.PHRASES["en"][sf.KIND_TOOL][1]


def test_the_rotor_skips_a_phrase_another_kind_just_said() -> None:
    rotor = sf.Rotor()
    rotor.said("Hold on.")  # a slow-start filler
    tools = sf.PHRASES["en"][sf.KIND_TOOL]
    rotor._next[("en", sf.KIND_TOOL)] = tools.index("Hold on.")
    assert rotor.pick("en", sf.KIND_TOOL) != "Hold on."


def test_a_slow_filler_is_due_once_after_the_bound() -> None:
    state = sf.TurnFillers(10.0, "he")
    assert state.due(10.0 + sf.SLOW_START_S - 0.01, idle=True, working=True) is None
    assert state.due(10.0 + sf.SLOW_START_S, idle=True, working=True) == sf.KIND_SLOW
    assert state.due(10.0 + sf.SLOW_START_S, idle=True, working=False) is None


def test_no_slow_filler_once_the_answer_is_ready() -> None:
    state = sf.TurnFillers(10.0, "he")
    state.real_at = 10.5
    assert state.due(12.0, idle=True, working=True) is None
    assert state.allowed(sf.KIND_SLOW, 12.0) == sf.DROP_ANSWER_READY
    assert state.allowed(sf.KIND_TOOL, 12.0) == sf.DROP_ANSWER_READY
    assert state.allowed(sf.KIND_THINK, 12.0) == sf.DROP_ANSWER_READY


def test_still_fillers_come_every_bound_while_idle_up_to_the_cap() -> None:
    state = sf.TurnFillers(0.0, "en")
    state.note_said(sf.KIND_SLOW, "Hmm.", sf.SLOW_START_S)
    at = sf.SLOW_START_S + sf.STILL_EVERY_S
    assert state.due(at - 0.01, idle=True, working=True) is None
    assert state.due(at, idle=False, working=True) is None  # something is sounding
    assert state.due(at, idle=True, working=True) == sf.KIND_STILL
    state.note_said(sf.KIND_STILL, "Still on it.", at)
    at += sf.STILL_EVERY_S
    assert state.due(at, idle=True, working=True) == sf.KIND_STILL
    state.note_said(sf.KIND_STILL, "Almost there.", at)
    assert state.due(at + 100, idle=True, working=True) is None  # MAX_STILL
    assert state.trace() == {
        "fillers": [
            {"kind": "slow", "text": "Hmm.", "at_ms": round(sf.SLOW_START_S * 1e3)},
            {
                "kind": "still",
                "text": "Still on it.",
                "at_ms": round((at - sf.STILL_EVERY_S) * 1e3),
            },
            {"kind": "still", "text": "Almost there.", "at_ms": round(at * 1e3)},
        ]
    }


def test_a_still_filler_counts_from_the_last_sentence_of_the_answer() -> None:
    state = sf.TurnFillers(0.0, "en")
    state.real_at = 1.0  # a spoken preamble
    assert state.due(1.0 + sf.STILL_EVERY_S - 0.1, idle=True, working=True) is None
    assert state.due(1.0 + sf.STILL_EVERY_S, idle=True, working=True) == sf.KIND_STILL
    assert state.allowed(sf.KIND_STILL, 8.0) is None


def test_the_cap_holds_every_kind() -> None:
    state = sf.TurnFillers(0.0, "en")
    for index in range(sf.MAX_PER_TURN):
        state.note_said(sf.KIND_THINK, "Hmm.", float(index * 10))
    assert state.allowed(sf.KIND_THINK, 100.0) == sf.DROP_CAP
    assert state.due(1000.0, idle=True, working=True) is None


def test_a_tool_filler_right_after_another_filler_is_too_soon() -> None:
    state = sf.TurnFillers(0.0, "en")
    state.note_said(sf.KIND_SLOW, "Hmm.", 1.5)
    assert state.allowed(sf.KIND_TOOL, 2.0) == sf.DROP_TOO_SOON
    assert state.allowed(sf.KIND_THINK, 2.0) is None
    assert state.allowed(sf.KIND_TOOL, 1.5 + sf.STILL_EVERY_S) is None
    state.done.set()
    assert state.allowed(sf.KIND_TOOL, 100.0) == sf.DROP_SUPERSEDED


def test_the_think_reasons_are_on_the_trace_only_when_it_thought() -> None:
    state = sf.TurnFillers(0.0, "en")
    assert state.trace() == {"fillers": []}
    state.thought = True
    state.think_reasons.append("a plan")
    assert state.trace() == {
        "fillers": [],
        "thought": True,
        "think_reasons": ["a plan"],
        "words_before_think": 0,
    }


def test_the_counts_and_the_status_entries() -> None:
    counts = sf.FillerCounts()
    counts.count_said(sf.KIND_TOOL)
    counts.count_dropped(sf.DROP_NOT_READY)
    counts.count_think(True)
    counts.count_think(False)
    assert counts.claim_warm("he", 1, 0.0)
    assert not counts.claim_warm("he", 1, 0.0)  # being warmed
    counts.warm_done("he", 1, True, 1.0)
    assert not counts.claim_warm("he", 1, 2.0)  # warmed for this voice
    assert counts.claim_warm("he", 2, 2.0)  # a new voice keeps no phrase yet
    snap = counts.snapshot()
    fillers = sf.fillers_status(True, True, snap)
    assert fillers["said_by_kind"][sf.KIND_TOOL] == 1
    assert fillers["dropped_by_reason"][sf.DROP_NOT_READY] == 1
    assert fillers["turn_on_with"] == "EMBODIMENT_SPOKEN_FILLERS=on"
    think = sf.think_tool_status(True, True, False, False, snap)
    assert think["effective"] is False  # thinking is on anyway: nothing to turn on
    assert think["reason"] == sf.THINK_REASON_THINKING_ON
    assert think["calls"] == 2
    assert think["thought_turns"] == 1
    assert sf.think_tool_status(True, True, True, False, snap)["effective"] is True
    assert sf.think_tool_status(True, True, True, False, snap)["reason"] is None
    assert sf.think_tool_status(False, True, True, False, snap)["reason"] == sf.THINK_REASON_OFF
    refused = sf.think_tool_status(True, True, True, True, snap)
    assert refused["effective"] is False
    assert refused["reason"] == sf.THINK_REASON_REFUSED


# ── the voice keeps fixed phrases and plays them at once ─────────────────────


class _Synth:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[str] = []
        self.fail = fail

    def __call__(self, text: str, config: Any) -> Any:
        self.calls.append(text)
        if self.fail:
            raise RuntimeError("down")
        return PCM


def _voice(synth: Any) -> tuple[Voice, FakeEndpoint]:
    endpoint = FakeEndpoint()
    return Voice(endpoint=endpoint, config=VoiceConfig(), synthesize=synth), endpoint


def test_a_kept_phrase_is_synthesized_once_and_played_without_synthesis() -> None:
    synth = _Synth()
    voice, endpoint = _voice(synth)
    assert voice.speak_filler("Hmm.") is False  # not kept: nothing played
    assert voice.keep_phrase("Hmm.")
    assert voice.keep_phrase("Hmm.")
    assert synth.calls == ["Hmm."]
    voice.arm_head_cut(True)
    assert voice.speak_filler("Hmm.")
    assert voice.speak_filler("Hmm.")
    assert synth.calls == ["Hmm."]
    assert endpoint.played == [PCM, PCM]  # no breath before a filler
    assert voice._head_cut is True  # the turn's first sentence is still cut
    assert voice._breath_due is False
    assert voice.speaking is False


def test_keeping_a_phrase_is_bounded_and_never_raises() -> None:
    voice, _ = _voice(_Synth(fail=True))
    assert voice.keep_phrase("Hmm.") is False
    assert voice.keep_phrase("") is False
    assert voice.keep_phrase(None) is False
    assert voice.speak_filler(None) is False
    full, _ = _voice(_Synth())
    for index in range(prefetch_module.MAX_PHRASES):
        assert full.keep_phrase(f"phrase {index}")
    assert full.keep_phrase("one more") is False


def test_a_barge_in_stops_a_filler_like_any_speech() -> None:
    voice, endpoint = _voice(_Synth())
    voice.keep_phrase("Hold on.")
    assert voice.speak_filler("Hold on.")
    voice.on_speech_started()
    assert endpoint.stopped_playback == 1
    assert voice.queued_audio_s() == 0
