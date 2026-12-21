"""Part of the voice tests (split from test_voice.py)."""

from __future__ import annotations

import json
import time
import urllib.request

import pytest

import embodiment.voice as V
from embodiment.voice import (
    MAX_REPLY_CHARS,
    MAX_SENTENCE_CHARS,
    MAX_SENTENCES,
    VOICE_NO_BUS,
    VOICE_PUBLISH_FAILED,
    Voice,
    VoiceConfig,
    http_synthesize,
    mark_language,
    split_sentences,
)
from tests._voice_support import (
    FakeBus,
    FakePlayer,
    _FakeOpener,
    _FakeResponse,
    _silence_pcm,
    _tone_pcm,
)

# ── split_sentences: bounded, never raises ───────────────────────────────────


class TestSplitSentences:
    def test_non_string_returns_empty(self) -> None:
        assert split_sentences(None) == []
        assert split_sentences(12345) == []
        assert split_sentences([]) == []

    def test_empty_and_whitespace_only(self) -> None:
        assert split_sentences("") == []
        assert split_sentences("   \n\t  ") == []

    def test_basic_split(self) -> None:
        out = split_sentences("Hello there. How are you? Fine!")
        assert out == ["Hello there.", "How are you?", "Fine!"]

    def test_no_terminal_punctuation_returns_whole_text(self) -> None:
        out = split_sentences("just one clause with no stop")
        assert out == ["just one clause with no stop"]

    def test_huge_reply_is_bounded_on_both_axes(self) -> None:
        hostile = ("a. " * 100_000) + ("z" * 50_000)
        out = split_sentences(hostile)
        assert len(out) <= MAX_SENTENCES
        assert all(len(s) <= MAX_SENTENCE_CHARS for s in out)

    def test_reply_char_cap_applies_before_splitting(self) -> None:
        hostile = "x" * (MAX_REPLY_CHARS * 3)
        out = split_sentences(hostile)
        assert sum(len(s) for s in out) <= MAX_REPLY_CHARS

    def test_unicode_bidi_and_control_characters_do_not_crash(self) -> None:
        # chr(), not literal: a bidi character in a source file is its own
        # finding (S6389); what is under test is what the splitter does with
        # one, not whether this file contains one.
        hostile = (
            "hello " + chr(0x202E) + "world" + chr(0x202C) + ". \x00\x01 second sentence here."
        )
        out = split_sentences(hostile)
        assert isinstance(out, list)
        assert all(isinstance(s, str) for s in out)

    def test_nul_and_line_separators_survive_as_plain_data(self) -> None:
        # str.splitlines()-honoured separators (U+0085, U+2028) must not
        # silently vanish a sentence or crash the splitter.
        hostile = "first part\u0085second part third part."
        out = split_sentences(hostile)
        assert isinstance(out, list)

    def test_repeated_delimiters_do_not_explode_sentence_count(self) -> None:
        hostile = "." * 5000
        out = split_sentences(hostile)
        assert len(out) <= MAX_SENTENCES


class TestHttpSynthesize:
    def test_rejects_non_http_scheme(self) -> None:
        config = VoiceConfig(gateway_url="file:///etc/passwd")
        with pytest.raises(ValueError):
            http_synthesize("hello", config)

    def test_api_key_never_appears_in_repr(self) -> None:
        config = VoiceConfig(api_key="SUPER-SECRET-KEY-MARKER")
        assert "SUPER-SECRET-KEY-MARKER" not in repr(config)

    def test_api_key_goes_only_into_the_authorization_header(self) -> None:
        opener = _FakeOpener(_FakeResponse(b"\x00\x00" * 800))
        config = VoiceConfig(gateway_url="http://gw.example", api_key="SECRET-MARKER-42")
        http_synthesize("hi there", config, opener=opener)

        assert "SECRET-MARKER-42" not in opener.captured["url"]
        assert opener.captured["headers"].get("Authorization") == "Bearer SECRET-MARKER-42"


class TestHttpSynthesizeVoiceField:
    """Round 2, defect 2: lobes' ``parse_speech_request`` reads a PRESENT
    ``voice`` value as a voice name/clone path and only falls back to
    ``settings.default_voice`` when the key is absent — so a literal
    ``"default"`` used to reach the synthesizer as a voice it does not have.
    """

    def test_voice_key_omitted_when_config_voice_is_empty(self) -> None:
        opener = _FakeOpener(_FakeResponse(b"\x00\x00" * 800))
        config = VoiceConfig(gateway_url="http://gw.example")
        http_synthesize("hello there", config, opener=opener)
        assert "voice" not in opener.captured["body"]
        assert opener.captured["body"]["response_format"] == "pcm"

    def test_voice_key_present_when_config_voice_is_set(self) -> None:
        opener = _FakeOpener(_FakeResponse(b"\x00\x00" * 800))
        config = VoiceConfig(gateway_url="http://gw.example", voice="chatterbox-alex")
        http_synthesize("hello there", config, opener=opener)
        assert opener.captured["body"]["voice"] == "chatterbox-alex"

    def test_never_sends_the_literal_string_default(self) -> None:
        opener = _FakeOpener(_FakeResponse(b"\x00\x00" * 800))
        http_synthesize("hello there", VoiceConfig(gateway_url="http://gw.example"), opener=opener)
        assert opener.captured["body"].get("voice") != "default"


class TestMarkLanguage:
    """d2 (embodiment#107 t9): lobes' BlueTTS runs with ``TTS_LANGUAGE=he`` and hands a span
    with no Hebrew letters to the model as raw letters, so English came out garbled on the
    phone; an ``<en>`` span goes through espeak English. Measured by ear 2026-10-26: the
    tagged and mixed clips are right, the plain one is not."""

    @pytest.mark.parametrize(
        ("sentence", "sent"),
        [
            ("Markets rose on Monday.", "<en>Markets rose on Monday.</en>"),
            ("שלום, אני כאן.", "שלום, אני כאן."),
            ("המועצה התכנסה ביום שני.", "המועצה התכנסה ביום שני."),
            ("שלחתי email אתמול", "שלחתי <en>email</en> אתמול"),
            (
                "המועצה התכנסה. The council met on Monday.",
                "המועצה התכנסה. <en>The council met on Monday.</en>",
            ),
            ("ב-2024 היו 3 ישיבות", "ב-2024 היו 3 ישיבות"),
            ("12:30", "12:30"),
            ("", ""),
        ],
    )
    def test_latin_text_is_tagged_english_and_hebrew_is_left_alone(
        self, sentence: str, sent: str
    ) -> None:
        assert mark_language(sentence) == sent

    def test_tags_already_in_the_text_are_stripped(self) -> None:
        # Library text is untrusted: it must not pick the phonemizer's language itself.
        assert mark_language("<he>Hello there</he>") == "<en>Hello there</en>"
        assert mark_language("שלום <ko>abc</ko>") == "שלום <en>abc</en>"

    def test_the_request_carries_the_marked_text(self) -> None:
        opener = _FakeOpener(_FakeResponse(b"\x00\x00" * 800))
        http_synthesize(
            "Good morning.", VoiceConfig(gateway_url="http://gw.example"), opener=opener
        )
        assert opener.captured["body"]["input"] == "<en>Good morning.</en>"


# ── round 4: bounded read, redirect refusal, stall-tolerance widening ───────


class TestBoundedRead:
    """Round 4, defect 1: a total-deadline, chunked read so a gateway
    dribbling bytes just under the per-socket timeout cannot block
    ``speak()`` (and the barge-in record with it) for as long as it likes."""

    def test_reads_full_body_under_the_deadline(self) -> None:
        payload = _silence_pcm(800)  # small, well under the cap
        opener = _FakeOpener(_FakeResponse(payload))
        config = VoiceConfig(gateway_url="http://gw.example")
        result = http_synthesize("hi", config, opener=opener)
        assert result == payload

    def test_stops_at_max_bytes_plus_one_for_the_oversize_path(self) -> None:
        config = VoiceConfig(
            gateway_url="http://gw.example", max_sentence_audio_bytes=100, max_audio_s_per_char=0.0
        )
        payload = b"\x01" * 10_000  # far larger than the 100-byte cap
        opener = _FakeOpener(_FakeResponse(payload))
        result = http_synthesize("hi", config, opener=opener)
        assert len(result) == 101  # cap + 1, exactly enough to detect oversize

    def test_a_dribbling_response_times_out_and_is_bounded(self) -> None:
        """A fake response whose read(n) sleeps — the regression case the
        review named directly."""

        class _SleepyResponse:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, n: int = -1) -> bytes:
                time.sleep(0.05)
                return b"\x00"  # one byte at a time, forever

        config = VoiceConfig(
            gateway_url="http://gw.example",
            speech_deadline=0.05,
            max_sentence_audio_bytes=100,
            max_audio_s_per_char=0.0,
        )
        opener = _FakeOpener(_SleepyResponse())
        start = time.monotonic()
        with pytest.raises(V.VoiceReadTimeoutError):
            http_synthesize("hi", config, opener=opener)
        elapsed = time.monotonic() - start
        # Bounded: the deadline (speech_deadline + cap/floor-rate) plus, at
        # most, one more speech_deadline for the one read() call already in
        # flight when the deadline is discovered — see _read_deadline's
        # own docstring for why that slack exists.
        deadline = (
            config.speech_deadline + config.max_sentence_audio_bytes / V.MIN_TTS_STREAM_BYTES_PER_S
        )
        assert elapsed < deadline + config.speech_deadline + 1.0

    def test_read_timeout_is_recorded_as_its_own_code_via_voice(self) -> None:
        class _SleepyResponse:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, n: int = -1) -> bytes:
                time.sleep(0.05)
                return b"\x00"

        config = VoiceConfig(
            gateway_url="http://gw.example", speech_deadline=0.05, max_sentence_audio_bytes=100
        )
        opener = _FakeOpener(_SleepyResponse())

        def synth(sentence: str, cfg: VoiceConfig) -> bytes:
            return http_synthesize(sentence, cfg, opener=opener)

        voice = Voice(endpoint=FakePlayer(), bus=FakeBus(), config=config, synthesize=synth)
        result = voice.speak("one sentence")
        assert result.tts_degraded is True
        codes = [d.code for d in voice.degradations]
        assert V.VOICE_TTS_READ_TIMEOUT in codes
        assert V.VOICE_TTS_FAILED not in codes  # the specific code, not the generic one


class TestRedirectRefused:
    """Round 4, defect 2: the bearer key must never follow a redirect to
    another host — stdlib ``urlopen`` resends ``Authorization`` on a 3xx,
    unlike a browser."""

    def test_no_redirect_handler_raises_on_any_redirect(self) -> None:
        handler = V._NoRedirectHandler()
        with pytest.raises(V.VoiceRedirectRefusedError):
            handler.redirect_request(None, None, 302, "Found", {}, "https://evil.example/steal")

    def test_a_302_to_another_host_yields_the_degradation_and_no_second_request(self) -> None:
        import email.message
        import io
        from urllib.response import addinfourl

        class _RedirectingHandler(urllib.request.BaseHandler):
            def __init__(self) -> None:
                self.calls = 0

            def https_open(self, req):  # noqa: ANN001
                self.calls += 1
                headers = email.message.Message()
                headers["Location"] = "https://evil.example/steal"
                resp = addinfourl(io.BytesIO(b""), headers, req.full_url, 302)
                resp.msg = "Found"
                return resp

            http_open = https_open

        fake_handler = _RedirectingHandler()
        opener = urllib.request.OpenerDirector()
        opener.add_handler(fake_handler)
        opener.add_handler(V._NoRedirectHandler())
        opener.add_handler(urllib.request.HTTPErrorProcessor())

        config = VoiceConfig(gateway_url="https://gw.example", api_key="k")
        with pytest.raises(V.VoiceRedirectRefusedError):
            http_synthesize("hi", config, opener=opener)

        assert fake_handler.calls == 1  # no second request to the redirect target

    def test_redirect_refusal_is_recorded_as_its_own_code_via_voice(self) -> None:
        class _RaisingOpener:
            def open(self, request, timeout=None):  # noqa: ANN001
                raise V.VoiceRedirectRefusedError("refused redirect: status=302")

        config = VoiceConfig(gateway_url="http://gw.example")
        opener = _RaisingOpener()

        def synth(sentence: str, cfg: VoiceConfig) -> bytes:
            return http_synthesize(sentence, cfg, opener=opener)

        voice = Voice(endpoint=FakePlayer(), bus=FakeBus(), config=config, synthesize=synth)
        result = voice.speak("one sentence")
        assert result.tts_degraded is True
        codes = [d.code for d in voice.degradations]
        assert V.VOICE_TTS_REDIRECT_REFUSED in codes
        assert V.VOICE_TTS_FAILED not in codes


class TestVoiceStateEvent:
    """Round 4, defect 3: a second, small event once the outcome is known,
    so a viewer can tell a reply that was actually voiced from one that only
    published text."""

    def test_spoken_when_at_least_one_sentence_was_queued(self) -> None:
        bus = FakeBus()
        voice = Voice(endpoint=FakePlayer(), bus=bus, synthesize=lambda s, c: _tone_pcm())
        voice.speak("hello there")
        assert ("state", {"component": "voice", "status": "spoken"}) in bus.published

    def test_unspoken_when_tts_fails_outright(self) -> None:
        bus = FakeBus()

        def failing(sentence: str, config: VoiceConfig) -> bytes:
            raise RuntimeError("down")

        voice = Voice(endpoint=FakePlayer(), bus=bus, synthesize=failing)
        voice.speak("hello there")
        assert ("state", {"component": "voice", "status": "unspoken"}) in bus.published

    def test_state_event_never_carries_reply_text(self) -> None:
        bus = FakeBus()
        marker = "the user's actual words go here"
        voice = Voice(endpoint=FakePlayer(), bus=bus, synthesize=lambda s, c: _tone_pcm())
        voice.speak(marker)
        state_events = [data for kind, data in bus.published if kind == "state"]
        assert state_events
        for data in state_events:
            assert marker not in json.dumps(data)

    def test_no_bus_does_not_double_record_no_bus(self) -> None:
        voice = Voice(endpoint=FakePlayer(), bus=None, synthesize=lambda s, c: _tone_pcm())
        voice.speak("hello")
        no_bus_records = [d for d in voice.degradations if d.code == VOICE_NO_BUS]
        assert len(no_bus_records) == 1  # not one per publish call

    def test_state_publish_failure_is_recorded_independently(self) -> None:
        class _FlakyBus:
            def __init__(self) -> None:
                self.calls = 0

            def publish(self, kind, data):  # noqa: ANN001, ANN201
                self.calls += 1
                if kind == "reply":
                    return True
                raise RuntimeError("state publish exploded")

        voice = Voice(endpoint=FakePlayer(), bus=_FlakyBus(), synthesize=lambda s, c: _tone_pcm())
        result = voice.speak("hello")
        assert result.published is True  # the reply publish itself succeeded
        assert VOICE_PUBLISH_FAILED in [d.code for d in voice.degradations]
