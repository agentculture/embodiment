"""Part of the perception tests (split from test_perception.py)."""

from __future__ import annotations

import json

import pytest

import embodiment.perception as perception
from embodiment.contract import ModelResponse
from embodiment.perception import (
    DEGRADED_CONTENT_ABSENT,
    DEGRADED_INTERPRETATION_EMPTY,
    DEGRADED_PAYLOAD_UNREADABLE,
    DEGRADED_SEAM_FAULT,
    INTAKE_POINT,
    PerceptionDegradation,
    perceive,
)
from tests._perception_support import (
    LIVE_FENCED_PAYLOAD,
    _clean_response,
    _FakeInterpret,
    _fenced,
    _Sink,
)

# ── 5. a clean intake extracts every field and sums tokens ────────────────────


class TestCleanIntake:
    def test_every_field_is_extracted(self):
        interpret = _FakeInterpret(responses=[_clean_response()])
        packet, record = perceive("fix the null-deref bug in parser.py", interpret=interpret)
        assert packet.original == "fix the null-deref bug in parser.py"
        assert packet.interpretation == "fix the null-deref bug"
        assert packet.confidence == 0.8
        assert packet.task_type == "bugfix"
        assert packet.omissions == ["which file"]
        assert packet.ack == "on it — hunting the null-deref"
        assert record.degraded is False
        assert record.tokens == 160
        assert record.point == INTAKE_POINT

    def test_interpret_receives_the_verbatim_text(self):
        interpret = _FakeInterpret(responses=[_clean_response()])
        perceive("exact text passed through", interpret=interpret)
        assert interpret.calls == ["exact text passed through"]

    def test_a_custom_point_label_is_honoured(self):
        interpret = _FakeInterpret(responses=[_clean_response()])
        _, record = perceive("x", interpret=interpret, point="custom-point")
        assert record.point == "custom-point"

    def test_an_injected_clock_measures_latency(self):
        ticks = iter([100.0, 100.25])
        interpret = _FakeInterpret(responses=[_clean_response()])
        _, record = perceive("x", interpret=interpret, clock=lambda: next(ticks))
        assert record.latency == pytest.approx(0.25)

    def test_no_clock_means_no_latency(self):
        interpret = _FakeInterpret(responses=[_clean_response()])
        _, record = perceive("x", interpret=interpret)
        assert record.latency is None

    def test_malformed_confidence_degrades_to_zero_not_a_fault(self):
        interpret = _FakeInterpret(responses=[_clean_response(confidence="very high")])
        packet, record = perceive("x", interpret=interpret)
        assert packet.confidence == 0.0
        assert record.degraded is False

    def test_malformed_omissions_degrades_to_empty_list(self):
        interpret = _FakeInterpret(responses=[_clean_response(omissions={"not": "a list"})])
        packet, _ = perceive("x", interpret=interpret)
        assert packet.omissions == []

    def test_bare_string_omissions_becomes_single_element_list(self):
        interpret = _FakeInterpret(responses=[_clean_response(omissions="just one thing")])
        packet, _ = perceive("x", interpret=interpret)
        assert packet.omissions == ["just one thing"]

    def test_a_non_string_ack_degrades_to_none(self):
        interpret = _FakeInterpret(responses=[_clean_response(ack=12345)])
        packet, _ = perceive("x", interpret=interpret)
        assert packet.ack is None

    def test_a_whitespace_only_ack_degrades_to_none(self):
        interpret = _FakeInterpret(responses=[_clean_response(ack="   \n\t  ")])
        packet, _ = perceive("x", interpret=interpret)
        assert packet.ack is None

    def test_ack_is_hard_capped(self):
        interpret = _FakeInterpret(responses=[_clean_response(ack="x" * 1000)])
        packet, _ = perceive("x", interpret=interpret)
        assert len(packet.ack) == 500

    def test_a_clock_that_fails_only_on_its_second_read_yields_no_latency(self):
        # start succeeds, the elapsed-time read fails: _since must still
        # degrade to None rather than raising or fabricating a duration.
        calls = {"n": 0}

        def flaky():
            calls["n"] += 1
            if calls["n"] == 1:
                return 100.0
            raise RuntimeError("clock broke mid-call")

        interpret = _FakeInterpret(responses=[_clean_response()])
        _, record = perceive("x", interpret=interpret, clock=flaky)
        assert record.latency is None


# ── 6. embodiment#15, defect 1: a fenced payload is read, not lost ────────────


class TestFencedPayload:
    """Instruct models fence their JSON. That is ordinary, not misbehaviour."""

    def _perceive(self, content: str, original: str = "Is the fig thirsty today?"):
        return perceive(original, interpret=_FakeInterpret(responses=[ModelResponse(content)]))

    def test_the_live_payload_from_issue_15_now_parses(self):
        """The exact shape the 12B returned on first contact. Was all-empty."""
        packet, record = self._perceive(LIVE_FENCED_PAYLOAD)
        assert packet.original == "Is the fig thirsty today?"
        assert packet.interpretation.startswith("The user is asking if a specific entity")
        assert packet.confidence == 0.7
        assert packet.task_type == "query"
        assert packet.omissions == [
            "Context of what 'the fig' refers to",
            "The current moisture reading",
        ]
        assert packet.ack == "I understand you are asking about the status of 'the fig'."
        assert record.degraded is False

    @pytest.mark.parametrize(
        "content",
        [
            _fenced('{"interpretation": "read"}'),
            _fenced('{"interpretation": "read"}', tag=""),
            _fenced('{"interpretation": "read"}', tag="JSON"),
            _fenced('{"interpretation": "read"}', close=False),
            "   \n" + _fenced('{"interpretation": "read"}') + "  \n\n",
            "Here is the JSON:\n" + _fenced('{"interpretation": "read"}'),
            _fenced('{"interpretation": "read"}') + "\nLet me know if that helps!",
        ],
        ids=[
            "json-tag",
            "no-tag",
            "uppercase-tag",
            "unclosed-fence",
            "surrounding-whitespace",
            "prose-before",
            "prose-after",
        ],
    )
    def test_every_ordinary_fenced_shape_is_read(self, content: str):
        packet, record = self._perceive(content)
        assert packet.interpretation == "read"
        assert record.degraded is False

    def test_a_fenced_non_object_still_degrades(self):
        packet, record = self._perceive(_fenced('["not", "an", "object"]'))
        assert packet.original == "Is the fig thirsty today?"
        assert record.degraded is True

    def test_a_fenced_but_lossy_payload_still_degrades(self):
        packet, record = self._perceive(_fenced('{"interpretation": "read"'))
        assert record.degraded is True

    def test_bare_json_is_parsed_before_the_fence_is_ever_considered(self):
        """Fence handling is a FALLBACK: what parses today parses unchanged.

        A payload that is valid JSON *and* happens to contain a fence marker
        inside a string value is the case that proves it — normalising first
        would mangle it.
        """
        content = json.dumps({"interpretation": "wrap the answer in ```json fences```"})
        packet, record = self._perceive(content)
        assert packet.interpretation == "wrap the answer in ```json fences```"
        assert record.degraded is False


# ── 7. embodiment#15, defect 2: nothing reports healthy while empty (C3) ──────


class TestDegradationIsNeverSilent:
    """The serious half of #15: the seam returned nothing and called itself
    healthy. Constraint C3 — an app that *appears* attentive and is not is the
    worst available outcome."""

    @pytest.mark.parametrize(
        "payload",
        [
            '{"ack": "on it"}',
            "{}",
            '{"interpretation": ""}',
            '{"interpretation": "   \\n\\t"}',
            '{"interpretation": null, "ack": "on it"}',
        ],
        ids=[
            "no-interpretation-key",
            "empty-object",
            "empty-string",
            "whitespace-only",
            "explicit-null",
        ],
    )
    def test_an_unreadable_interpretation_degrades_instead_of_returning_empties(self, payload: str):
        sink = _Sink()
        packet, record = perceive(
            "do the thing",
            interpret=_FakeInterpret(responses=[ModelResponse(content=payload)]),
            on_degrade=sink,
        )
        # This is the exact assertion #15 says was false in the live run.
        assert record.degraded is True
        assert record.tokens is None
        assert packet.original == "do the thing"
        assert packet.interpretation == ""
        assert sink.codes == [DEGRADED_INTERPRETATION_EMPTY]

    @pytest.mark.parametrize(
        ("interpret", "code"),
        [
            (_FakeInterpret(raises=ConnectionRefusedError("dead port")), DEGRADED_SEAM_FAULT),
            (_FakeInterpret(raises=TimeoutError("request error")), DEGRADED_SEAM_FAULT),
            (_FakeInterpret(raises=OverflowError("overflow")), DEGRADED_SEAM_FAULT),
            (_FakeInterpret(responses=[ModelResponse(content="")]), DEGRADED_CONTENT_ABSENT),
            (_FakeInterpret(responses=[None]), DEGRADED_CONTENT_ABSENT),
            (
                _FakeInterpret(responses=[ModelResponse(content="not json")]),
                DEGRADED_PAYLOAD_UNREADABLE,
            ),
            (
                _FakeInterpret(responses=[ModelResponse(content='{"a": ')]),
                DEGRADED_PAYLOAD_UNREADABLE,
            ),
            (
                _FakeInterpret(responses=[ModelResponse(content="[1, 2]")]),
                DEGRADED_PAYLOAD_UNREADABLE,
            ),
            (
                _FakeInterpret(responses=[ModelResponse(content="{}")]),
                DEGRADED_INTERPRETATION_EMPTY,
            ),
        ],
        ids=[
            "dead-port",
            "request-error",
            "overflow",
            "empty-content",
            "no-response",
            "non-json",
            "lossy-json",
            "json-list",
            "nothing-usable",
        ],
    )
    def test_each_fault_class_names_itself_to_the_host(self, interpret, code: str):
        sink = _Sink()
        _, record = perceive("do the thing", interpret=interpret, on_degrade=sink)
        assert record.degraded is True
        assert sink.codes == [code]

    def test_an_explicit_null_never_becomes_the_string_None(self):
        """``str(None)`` is ``"None"`` — a five-character answer that is not one.

        A model saying ``"interpretation": null`` is saying it has nothing; the
        packet must not read back as though it said the word.
        """
        content = '{"interpretation": "read", "task_type": null, "ack": null}'
        packet, record = perceive(
            "x", interpret=_FakeInterpret(responses=[ModelResponse(content=content)])
        )
        assert packet.task_type == ""
        assert packet.ack is None
        assert record.degraded is False

    def test_the_reason_is_carried_and_capped(self):
        sink = _Sink()
        perceive(
            "x",
            interpret=_FakeInterpret(raises=RuntimeError("y" * 2000)),
            on_degrade=sink,
        )
        assert sink.seen[0].reason.startswith("RuntimeError: ")
        assert len(sink.seen[0].reason) <= 500

    def test_a_clean_intake_notifies_nothing(self):
        sink = _Sink()
        interpret = _FakeInterpret(responses=[_clean_response()])
        _, record = perceive("x", interpret=interpret, on_degrade=sink)
        assert record.degraded is False
        assert sink.seen == []

    def test_no_interpret_configured_notifies_nothing(self):
        sink = _Sink()
        _, record = perceive("x", on_degrade=sink)
        assert record.degraded is False
        assert sink.seen == []

    def test_the_sink_is_optional(self):
        _, record = perceive("x", interpret=_FakeInterpret(responses=[ModelResponse(content="{}")]))
        assert record.degraded is True

    def test_a_raising_sink_never_raises_into_the_host(self):
        """A broken notifier is not allowed to break the intake it reports on —
        and the degradation still reaches the host on the record itself."""
        sink = _Sink(raises=RuntimeError("the host's own sink is broken"))
        packet, record = perceive(
            "keep working",
            interpret=_FakeInterpret(raises=ConnectionRefusedError("dead port")),
            on_degrade=sink,
        )
        assert packet.original == "keep working"
        assert record.degraded is True
        assert record.point == INTAKE_POINT

    def test_a_hostile_response_object_degrades_rather_than_escaping(self):
        """``_token_total`` reads attributes off a caller-supplied object; a
        landmine there used to escape ``perceive`` entirely."""

        class Landmine:
            content = '{"interpretation": "fine"}'

            @property
            def prompt_tokens(self) -> int:
                raise RuntimeError("tokens are a landmine")

        packet, record = perceive("x", interpret=_FakeInterpret(responses=[Landmine()]))
        assert packet.original == "x"
        assert record.degraded is True

    def test_the_degradation_record_serializes(self):
        record = PerceptionDegradation(code=DEGRADED_SEAM_FAULT, reason="boom")
        assert record.to_dict() == {"code": DEGRADED_SEAM_FAULT, "reason": "boom"}

    def test_the_vocabulary_is_distinct_and_self_naming(self):
        codes = [
            DEGRADED_SEAM_FAULT,
            DEGRADED_CONTENT_ABSENT,
            DEGRADED_PAYLOAD_UNREADABLE,
            DEGRADED_INTERPRETATION_EMPTY,
        ]
        assert len(set(codes)) == len(codes)
        assert all(code.startswith("perception-") for code in codes)
        exported = {name for name in perception.__all__ if name.startswith("DEGRADED_")}
        assert exported == {
            "DEGRADED_SEAM_FAULT",
            "DEGRADED_CONTENT_ABSENT",
            "DEGRADED_PAYLOAD_UNREADABLE",
            "DEGRADED_INTERPRETATION_EMPTY",
        }
