"""Part 2 of the ``tests/test_context.py`` tests (split to stay under 400 lines)."""

from __future__ import annotations

from embodiment.context import count_tokens_chars, media_aware_count, window_messages
from embodiment.media import IMAGE_TOKEN_ESTIMATE

# ===========================================================================
# Tests for is_context_overflow
# ===========================================================================


class TestIsContextOverflow:
    def test_maximum_context_length(self):
        from embodiment.context import is_context_overflow

        assert is_context_overflow("This model's maximum context length is 4096 tokens")

    def test_context_window(self):
        from embodiment.context import is_context_overflow

        assert is_context_overflow("The context window has been exceeded")

    def test_too_many_tokens(self):
        from embodiment.context import is_context_overflow

        assert is_context_overflow("Error: too many tokens in the prompt")

    def test_reduce_the_length(self):
        from embodiment.context import is_context_overflow

        assert is_context_overflow("Please reduce the length of the messages")

    def test_context_length_exceeded(self):
        from embodiment.context import is_context_overflow

        assert is_context_overflow("context_length_exceeded error code returned")

    def test_longer_than_the_maximum(self):
        from embodiment.context import is_context_overflow

        assert is_context_overflow("Your input is longer than the maximum allowed")

    def test_case_insensitive(self):
        from embodiment.context import is_context_overflow

        assert is_context_overflow("MAXIMUM CONTEXT LENGTH exceeded")
        assert is_context_overflow("Context Window Full")

    def test_unrelated_text_returns_false(self):
        from embodiment.context import is_context_overflow

        assert not is_context_overflow("File not found")
        assert not is_context_overflow("rate limit exceeded")
        assert not is_context_overflow("")

    def test_none_like_empty_returns_false(self):
        from embodiment.context import is_context_overflow

        assert not is_context_overflow("")

    def test_stdlib_only(self):
        """The module must import only stdlib — no third-party deps."""
        import sys

        # Snapshot + remove the cached module so the re-import is fresh, then
        # RESTORE the original module objects afterward: leaving a re-imported
        # embodiment.context in sys.modules poisons identity assertions in
        # tests that later run on the same xdist worker.
        saved = {key: sys.modules[key] for key in list(sys.modules) if "embodiment.context" in key}
        for key in saved:
            del sys.modules[key]

        try:
            import embodiment.context  # noqa: F401

            # Verify the module only imports stdlib modules (no third-party)
            # We check by ensuring tiktoken / transformers / etc. are NOT imported
            third_party = {"tiktoken", "transformers", "openai", "anthropic"}
            loaded = set(sys.modules.keys())
            bad = third_party & loaded
            # Allow any that were already loaded before this test
            assert not bad, f"Third-party modules loaded: {bad}"
        finally:
            for key, mod in saved.items():
                sys.modules[key] = mod


# ===========================================================================
# Tests for is_request_timeout
# ===========================================================================


class TestIsRequestTimeout:
    def test_timed_out(self):
        from embodiment.context import is_request_timeout

        assert is_request_timeout("timed out")

    def test_full_timeout_message(self):
        from embodiment.context import is_request_timeout

        assert is_request_timeout(
            "request to http://localhost:8001/v1/chat/completions timed out after 120s"
        )

    def test_case_insensitive(self):
        from embodiment.context import is_request_timeout

        assert is_request_timeout("Read Timed Out")

    def test_unrelated_text_returns_false(self):
        from embodiment.context import is_request_timeout

        assert not is_request_timeout("vLLM endpoint unreachable: Connection refused")

    def test_empty_returns_false(self):
        from embodiment.context import is_request_timeout

        assert not is_request_timeout("")

    def test_disjoint_from_overflow(self):
        from embodiment.context import is_request_timeout

        assert not is_request_timeout("maximum context length exceeded")


# ===========================================================================
# Tests for classify_degradable
# ===========================================================================


class TestClassifyDegradable:
    def test_overflow(self):
        from embodiment.context import classify_degradable

        assert classify_degradable("maximum context length exceeded") == "overflow"

    def test_timeout(self):
        from embodiment.context import classify_degradable

        assert classify_degradable("timed out") == "timeout"

    def test_neither(self):
        from embodiment.context import classify_degradable

        assert classify_degradable("Connection refused") is None

    def test_empty(self):
        from embodiment.context import classify_degradable

        assert classify_degradable("") is None


# ===========================================================================
# Media-rejection classifier (extracted from colleague's
# tests/test_media_delivery.py — the rest of that file exercises
# colleague.loop, out of scope here)
# ===========================================================================

# Verbatim from the live probe 2026-07-02 against the served text-only 27B.
_LIVE_400 = (
    'HTTP Error 400: Bad Request: {"error":{"message":"At most 0 image(s) '
    'may be provided in one prompt. (parameter=image)"}}'
)


class TestMediaRejectionClassifier:
    def test_media_rejection_classifier(self):
        from embodiment.context import is_media_rejection

        assert is_media_rejection(_LIVE_400)
        assert is_media_rejection("the model does not support image input")
        assert not is_media_rejection("maximum context length exceeded")
        assert not is_media_rejection("request timed out")


# ===========================================================================
# Part-aware budget accounting + part-safe windowing (t6, spec c13/h11),
# ported from colleague's tests/test_context_media.py
# ===========================================================================

_IMG_PART = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}


def _parts_message(text: str = "look at this") -> dict:
    return {"role": "user", "content": [{"type": "text", "text": text}, dict(_IMG_PART)]}


def _history(n_turns: int = 6, with_mid_parts: bool = True) -> list[dict]:
    msgs = [
        {"role": "system", "content": "sys"},
        _parts_message("the task text"),
    ]
    for i in range(n_turns):
        msgs.append({"role": "assistant", "content": f"thinking {i} " + "x" * 400})
        if with_mid_parts and i == 1:
            msgs.append(_parts_message("[view_media] loaded image img.png"))
    msgs.append({"role": "assistant", "content": "latest turn"})
    return msgs


# ---------------------------------------------------------------------------
# Counting
# ---------------------------------------------------------------------------


def test_char_fallback_charges_the_media_estimate() -> None:
    text = "a" * 400
    plain = [{"role": "user", "content": text}]
    with_media = [{"role": "user", "content": [{"type": "text", "text": text}, dict(_IMG_PART)]}]
    base = count_tokens_chars(plain)
    counted = count_tokens_chars(with_media)
    # The image part contributes ~IMAGE_TOKEN_ESTIMATE tokens, never zero and
    # never len(list)-style nonsense.
    assert counted - base >= IMAGE_TOKEN_ESTIMATE - 1
    assert counted - base <= IMAGE_TOKEN_ESTIMATE + 1


def test_char_fallback_string_only_unchanged() -> None:
    msgs = [{"role": "user", "content": "abcd" * 25}]
    assert count_tokens_chars(msgs) == 25


def test_media_aware_count_flattens_for_the_exact_counter() -> None:
    seen: list[list[dict]] = []

    def exact(msgs: list[dict]) -> int:
        seen.append(msgs)
        assert all(isinstance(m.get("content"), str) for m in msgs)
        return 100

    msgs = [_parts_message()]
    total = media_aware_count(msgs, exact)
    assert seen, "the exact counter must be consulted"
    assert total == 100 + IMAGE_TOKEN_ESTIMATE


def test_media_aware_count_passthrough_without_media() -> None:
    calls: list[list[dict]] = []

    def exact(msgs: list[dict]) -> int:
        calls.append(msgs)
        return 42

    msgs = [{"role": "user", "content": "plain"}]
    assert media_aware_count(msgs, exact) == 42
    # No flattening copy for a string-only history: the exact counter sees the
    # original list object (zero-overhead passthrough).
    assert calls[0] is msgs


def test_media_aware_count_none_counter_falls_back_to_chars() -> None:
    msgs = [_parts_message("t" * 40)]
    assert media_aware_count(msgs, None) == count_tokens_chars(msgs)


# ---------------------------------------------------------------------------
# Windowing: parts survive whole or drop whole — never sliced
# ---------------------------------------------------------------------------


def _assert_no_partial_parts(msgs: list[dict], original_parts: list[list[dict]]) -> None:
    for m in msgs:
        content = m.get("content")
        if isinstance(content, list):
            assert content in original_parts, "a parts list must survive intact"


def test_windowing_keeps_head_parts_message_intact() -> None:
    msgs = _history()
    original = [m["content"] for m in msgs if isinstance(m.get("content"), list)]
    out = window_messages(msgs, budget_tokens=350)
    assert out[1]["content"] == msgs[1]["content"], "head (first user) always survives"
    _assert_no_partial_parts(out, original)
    assert any("elided" in str(m.get("content")) for m in out), "placeholder present"


def test_windowing_drops_mid_history_parts_message_whole() -> None:
    msgs = _history()
    out = window_messages(msgs, budget_tokens=300)
    mid_parts = [
        m
        for m in out[2:]
        if isinstance(m.get("content"), list)
        and any(p.get("type") == "image_url" for p in m["content"])
    ]
    # tight budget: the mid-history view_media fold drops whole (the head
    # attachment message is exempt — always preserved)
    assert not mid_parts
    for m in out:
        content = m.get("content")
        if isinstance(content, list):
            types = [p.get("type") for p in content]
            assert types == ["text", "image_url"], "never a truncated parts list"


def test_windowing_string_only_history_unchanged_when_under_budget() -> None:
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "task"},
        {"role": "assistant", "content": "done"},
    ]
    assert window_messages(msgs, budget_tokens=10_000) is msgs
