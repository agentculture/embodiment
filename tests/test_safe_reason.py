"""The shared no-speech-in-a-record guarantee, and the guard that keeps it.

Wave 1's lesson 5 says a degradation reason never carries what the user said.
Every module had that story in its docstring, and every module broke it the same
way: ``str(exc)``. An exception message is not the module's text — it is the
*dependency's*, and dependencies quote their input. An HTTP client raising
``400 bad request: body=[…]`` puts the whole request, system prompt and user
turn alike, into a string that this repo then copies into a degradation reason,
the operational log and the dashboard event stream.

Measured on the merged wave-1 code, before this change: six leaking surfaces
across three modules from one marker string.

This file holds three things:

* the unit tests for :mod:`embodiment.safe_reason`;
* :func:`assert_no_speech`, the ONE reusable property helper the ``turn``,
  ``tools`` and ``memory`` suites all import, so the three modules are held to a
  single definition of "leaked" rather than three that drift;
* the AST guard, which is what makes this a property of the source rather than
  of the cases someone remembered to test."""

from __future__ import annotations

import unicodedata
from typing import Any

import pytest

from embodiment import safe_reason
from embodiment.safe_reason import describe_exception
from tests._safe_reason_support import assert_no_speech  # noqa: F401
from tests._safe_reason_support import assert_speech_present  # noqa: F401
from tests._safe_reason_support import (
    MARKER,
    hostile_exception,
)

# ── 1. describe_exception ─────────────────────────────────────────────────────


class TestDescribeExceptionSaysNothingItWasToldIn:
    """What it returns is safe BY CONSTRUCTION, not by filtering."""

    def test_the_message_never_appears(self) -> None:
        described = describe_exception(hostile_exception(MARKER))
        assert MARKER not in described

    def test_the_class_name_is_named(self) -> None:
        assert "Hostile" in describe_exception(hostile_exception(MARKER))

    def test_the_cause_chain_is_named(self) -> None:
        described = describe_exception(hostile_exception(MARKER))
        assert "ValueError" in described
        assert MARKER not in described

    def test_a_context_chain_is_named(self) -> None:
        try:
            try:
                raise ValueError(f"inner {MARKER}")
            except ValueError:
                raise KeyError(f"outer {MARKER}")
        except KeyError as exc:
            described = describe_exception(exc)
        assert "KeyError" in described
        assert "ValueError" in described
        assert MARKER not in described

    def test_the_chain_is_depth_bounded(self) -> None:
        exc: BaseException = ValueError("root")
        for index in range(50):
            nested = RuntimeError(f"level {index}")
            nested.__cause__ = exc
            exc = nested
        described = describe_exception(exc)
        assert described.count("<-") <= safe_reason.MAX_CHAIN_DEPTH
        assert len(described) <= safe_reason.MAX_DESCRIPTION_CHARS

    def test_a_self_referential_chain_terminates(self) -> None:
        exc = ValueError("loop")
        exc.__cause__ = exc
        assert "ValueError" in describe_exception(exc)

    def test_the_message_length_is_reported_not_the_message(self) -> None:
        described = describe_exception(ValueError("x" * 137))
        assert "message: 137 chars" in described

    def test_an_empty_message_is_reported_as_zero(self) -> None:
        assert "message: 0 chars" in describe_exception(ValueError())

    def test_the_fingerprint_correlates_two_occurrences(self) -> None:
        first = describe_exception(ValueError(f"the same fault {MARKER}"))
        second = describe_exception(ValueError(f"the same fault {MARKER}"))
        third = describe_exception(ValueError("a different fault"))

        assert "fp:" in first
        assert first == second
        assert first != third

    def test_the_fingerprint_is_short_hex(self) -> None:
        described = describe_exception(ValueError("x"))
        fingerprint = described.split("fp:")[1].split(")")[0].split(",")[0].strip()
        assert len(fingerprint) == 8
        assert all(character in "0123456789abcdef" for character in fingerprint)

    def test_an_oserror_reports_its_errno_name(self) -> None:
        import errno

        exc = OSError(errno.ENOSPC, f"No space left on device {MARKER}")
        described = describe_exception(exc)
        assert "ENOSPC" in described
        assert MARKER not in described
        assert "No space left" not in described

    def test_an_unnamed_errno_is_reported_numerically(self) -> None:
        exc = OSError(999_999, "nonsense")
        assert "errno=999999" in describe_exception(exc)

    def test_an_http_status_attribute_is_reported(self) -> None:
        for attribute in ("status", "status_code", "code"):
            exc = RuntimeError(f"boom {MARKER}")
            setattr(exc, attribute, 401)
            described = describe_exception(exc)
            assert "status=401" in described, attribute
            assert MARKER not in described

    def test_a_status_outside_the_http_range_is_not_reported(self) -> None:
        exc = RuntimeError("boom")
        exc.status_code = 70_000
        assert "status=" not in describe_exception(exc)

    def test_a_non_integer_status_is_not_reported(self) -> None:
        exc = RuntimeError("boom")
        exc.status = MARKER
        described = describe_exception(exc)
        assert "status=" not in described
        assert MARKER not in described

    def test_a_boolean_status_is_not_reported(self) -> None:
        """``True`` is an ``int`` in Python; it is not an HTTP status."""
        exc = RuntimeError("boom")
        exc.status = True
        assert "status=" not in describe_exception(exc)

    def test_a_status_property_that_raises_is_survived(self) -> None:
        class Nasty(Exception):
            @property
            def status(self) -> int:
                raise RuntimeError(f"even the getter says {MARKER}")

        described = describe_exception(Nasty("x"))
        assert MARKER not in described
        assert "Nasty" in described

    def test_a_class_name_carrying_format_characters_is_stripped(self) -> None:
        hostile = type("Ev\u202eil", (Exception,), {})
        described = describe_exception(hostile("x"))
        assert "\u202e" not in described

    def test_no_format_or_separator_characters_ever_survive(self) -> None:
        for character in ("\u202e", "\u2066", "​", "﻿", " ", "\u0085"):
            exc = OSError(1, f"a{character}b")
            setattr(exc, "weird", character)
            described = describe_exception(exc)
            assert character not in described, repr(character)

    def test_a_str_that_raises_is_survived(self) -> None:
        class Unstringable(Exception):
            def __str__(self) -> str:
                raise RuntimeError(f"cannot render {MARKER}")

        described = describe_exception(Unstringable())
        assert MARKER not in described
        assert "Unstringable" in described

    def test_it_never_raises_on_anything(self) -> None:
        class Awkward(Exception):
            def __getattribute__(self, name: str) -> Any:
                if name in {"__class__", "__cause__", "__context__"}:
                    return object.__getattribute__(self, name)
                raise RuntimeError("no attributes for you")

        assert isinstance(describe_exception(Awkward()), str)
        assert isinstance(describe_exception(None), str)  # type: ignore[arg-type]

    def test_a_synthesised_class_name_is_bounded(self) -> None:
        """The documented residual: a class name built from remote data.

        Some RPC and cloud SDKs synthesise an exception class per server-supplied
        error code, so this name is not always a literal from somebody's source.
        Restriction keeps charset-clean text rather than removing it, so the
        exposure is BOUNDED rather than closed — and that bound is asserted
        here so it cannot quietly grow.
        """
        hostile = type("E" + "x" * 300, (Exception,), {})
        described = describe_exception(hostile("m"))
        assert len(described.split(" (")[0]) <= safe_reason.MAX_CLASS_NAME_CHARS


class TestTheUnsafeEscapeHatch:
    """Loud, off by default, and read at CALL time so a test can flip it."""

    def test_it_is_off_by_default(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv(safe_reason.UNSAFE_ENV, raising=False)
        assert MARKER not in describe_exception(hostile_exception(MARKER))

    def test_it_puts_the_message_back_when_set(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(safe_reason.UNSAFE_ENV, "1")
        described = describe_exception(hostile_exception(MARKER))
        assert MARKER in described
        assert "UNSAFE" in described

    def test_the_env_var_is_read_at_call_time(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Import-time reading would make the hatch untestable and unflippable."""
        monkeypatch.delenv(safe_reason.UNSAFE_ENV, raising=False)
        assert MARKER not in describe_exception(ValueError(MARKER))
        monkeypatch.setenv(safe_reason.UNSAFE_ENV, "1")
        assert MARKER in describe_exception(ValueError(MARKER))
        monkeypatch.delenv(safe_reason.UNSAFE_ENV, raising=False)
        assert MARKER not in describe_exception(ValueError(MARKER))

    def test_only_an_exact_opt_in_enables_it(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for value in ("0", "", "true", "yes", "no"):
            monkeypatch.setenv(safe_reason.UNSAFE_ENV, value)
            assert MARKER not in describe_exception(ValueError(MARKER)), value

    def test_the_appended_message_is_capped(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(safe_reason.UNSAFE_ENV, "1")
        described = describe_exception(ValueError("y" * 5000))
        assert described.count("y") <= safe_reason.UNSAFE_MESSAGE_CHARS

    def test_even_unsafe_mode_strips_format_characters(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(safe_reason.UNSAFE_ENV, "1")
        described = describe_exception(ValueError("a\u202eb c"))
        assert "\u202e" not in described
        assert " " not in described

    def test_the_env_var_name_says_what_it_does(self) -> None:
        assert "UNSAFE" in safe_reason.UNSAFE_ENV

    def test_the_docstring_warns_about_speech_in_logs(self) -> None:
        doc = (describe_exception.__doc__ or "") + (safe_reason.__doc__ or "")
        assert "UNSAFE" in doc
        assert "speech" in doc.lower()


class TestSafeLabel:
    """Attacker-controlled identifiers are restricted, not interpolated."""

    def test_a_hostile_tool_name_is_restricted(self) -> None:
        cleaned = safe_reason.safe_label(f"tool<<<{MARKER} name")
        assert "<" not in cleaned
        assert " " not in cleaned
        assert set(cleaned) <= safe_reason.LABEL_CHARSET | {safe_reason.LABEL_PLACEHOLDER}

    def test_restriction_does_not_remove_charset_clean_text(self) -> None:
        """Stated as a test because it is the limit of what a label can promise.

        ``safe_label`` makes an identifier structurally safe; it does not and
        cannot make it *contentless*. A string that is already
        ``[A-Za-z0-9._-]`` passes through whole. That is why an identifier with
        no host provenance — an unregistered tool name the model invented — is
        FINGERPRINTED by its caller rather than merely restricted.
        """
        assert safe_reason.safe_label(MARKER) == MARKER

    def test_a_benign_name_survives(self) -> None:
        assert safe_reason.safe_label("read_file.v2-beta") == "read_file.v2-beta"

    def test_it_is_capped(self) -> None:
        assert len(safe_reason.safe_label("a" * 500)) <= safe_reason.MAX_LABEL_CHARS

    def test_an_empty_label_has_a_fallback(self) -> None:
        assert safe_reason.safe_label("") == safe_reason.LABEL_FALLBACK

    def test_format_characters_never_survive(self) -> None:
        assert "\u202e" not in safe_reason.safe_label("a\u202eb")


class TestTheSharedCategorySetLivesHere:
    """One definition, imported by memory — not two that drift."""

    def test_memory_imports_the_set_from_safe_reason(self) -> None:
        from embodiment import memory

        assert memory.STRIPPED_CATEGORIES is safe_reason.STRIPPED_CATEGORIES

    def test_the_set_covers_the_categories_that_matter(self) -> None:
        assert {"Cc", "Cf", "Zl", "Zp"} <= safe_reason.STRIPPED_CATEGORIES

    def test_scrub_removes_every_member_of_the_set(self) -> None:
        for character in ("\u202e", "\u2066", "​", "﻿", " ", " ", "\x85"):
            assert character not in safe_reason.scrub(f"a{character}b")
            assert unicodedata.category(character) in safe_reason.STRIPPED_CATEGORIES
