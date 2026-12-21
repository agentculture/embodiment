"""Part of the `test_http_guard` tests (split by theme; helpers in `_http_guard_support`)."""

from __future__ import annotations

import pytest

from embodiment.http import guard as g
from tests._http_guard_support import MARKER_SECRET, headers, make_guard

# ── the install secret ───────────────────────────────────────────────────────


class TestTheInstallSecret:
    def test_no_credential_at_all_is_refused(self) -> None:
        decision = make_guard().check("POST", "/api/voice/start", headers(Authorization=None))
        assert decision.allowed is False
        assert decision.code == g.REFUSED_SECRET_CODE
        assert decision.status == 401

    def test_a_wrong_secret_is_refused(self) -> None:
        decision = make_guard().check(
            "POST", "/api/voice/start", headers(Authorization="Bearer not-the-secret")
        )
        assert decision.code == g.REFUSED_SECRET_CODE

    def test_a_secret_that_is_a_prefix_of_the_real_one_is_refused(self) -> None:
        decision = make_guard().check(
            "POST", "/api/voice/start", headers(Authorization=f"Bearer {MARKER_SECRET[:-1]}")
        )
        assert decision.code == g.REFUSED_SECRET_CODE

    def test_the_bearer_scheme_is_case_insensitive(self) -> None:
        decision = make_guard().check(
            "POST", "/api/voice/start", headers(Authorization=f"bearer {MARKER_SECRET}")
        )
        assert decision.allowed is True

    def test_a_cookie_carries_the_secret_for_eventsource(self) -> None:
        """``EventSource`` cannot set a header, so the stream authenticates by cookie."""
        decision = make_guard().check(
            "GET",
            "/api/events",
            headers(Authorization=None, Cookie=f"{g.SECRET_COOKIE_NAME}={MARKER_SECRET}"),
        )
        assert decision.allowed is True

    def test_a_cookie_among_other_cookies_is_found(self) -> None:
        decision = make_guard().check(
            "GET",
            "/api/events",
            headers(
                Authorization=None,
                Cookie=f"theme=dark; {g.SECRET_COOKIE_NAME}={MARKER_SECRET} ; tz=UTC",
            ),
        )
        assert decision.allowed is True

    def test_a_cookie_without_an_origin_is_refused(self) -> None:
        """The CSRF rule: a cookie is only trusted when a browser also named its origin."""
        decision = make_guard().check(
            "POST",
            "/api/voice/start",
            headers(
                Authorization=None,
                Origin=None,
                Cookie=f"{g.SECRET_COOKIE_NAME}={MARKER_SECRET}",
            ),
        )
        assert decision.allowed is False
        assert decision.code == g.REFUSED_COOKIE_WITHOUT_ORIGIN_CODE

    def test_a_bearer_without_an_origin_is_allowed_for_a_non_browser_client(self) -> None:
        decision = make_guard().check("POST", "/api/voice/start", headers(Origin=None))
        assert decision.allowed is True

    def test_an_unconfigured_secret_refuses_everything_guarded(self) -> None:
        guard = make_guard(install_secret="")
        decision = guard.check("POST", "/api/voice/start", headers(Authorization="Bearer "))
        assert decision.allowed is False
        assert decision.code == g.REFUSED_SECRET_CODE

    def test_an_unconfigured_secret_still_serves_static_assets(self) -> None:
        guard = make_guard(install_secret="")
        assert guard.check("GET", "/index.html", {"Host": "localhost"}).allowed is True


# ── review finding 9: compare_digest on str refuses non-ASCII with a TypeError ─


class TestANonAsciiCredentialIsAnOrdinaryBadSecret:
    """``hmac.compare_digest`` on two ``str`` raises ``TypeError`` when either
    side carries a non-ASCII character. ``check()``'s catch-all then turned a
    plain wrong password into a REFUSED_MALFORMED_HEADER degradation — and a
    non-ASCII secret file broke EVERY request, good credential included. The
    comparison is on UTF-8 bytes now, so a bad credential is a 401 with no
    degradation, and a non-ASCII secret is simply a secret.
    """

    def test_a_non_ascii_bearer_is_a_plain_secret_refusal(self) -> None:
        seen: list[tuple[str, str]] = []
        guard = make_guard(on_degrade=lambda code, reason: seen.append((code, reason)))
        decision = guard.check("POST", "/api/voice/start", headers(Authorization="Bearer é"))
        assert decision.allowed is False
        assert decision.status == 401
        assert decision.code == g.REFUSED_SECRET_CODE
        assert seen == []

    def test_a_non_ascii_cookie_is_a_plain_secret_refusal(self) -> None:
        seen: list[tuple[str, str]] = []
        guard = make_guard(on_degrade=lambda code, reason: seen.append((code, reason)))
        decision = guard.check(
            "GET",
            "/api/events",
            headers(Authorization=None, Cookie=f"{g.SECRET_COOKIE_NAME}=סוד"),
        )
        assert decision.code == g.REFUSED_SECRET_CODE
        assert seen == []

    def test_a_non_ascii_secret_still_admits_its_own_holder(self) -> None:
        seen: list[tuple[str, str]] = []
        guard = make_guard(
            install_secret="סוד-MARKER-é",
            on_degrade=lambda code, reason: seen.append((code, reason)),
        )
        assert (
            guard.check(
                "POST", "/api/voice/start", headers(Authorization="Bearer סוד-MARKER-é")
            ).allowed
            is True
        )
        refused = guard.check(
            "POST", "/api/voice/start", headers(Authorization="Bearer סוד-MARKER-e")
        )
        assert refused.code == g.REFUSED_SECRET_CODE
        assert seen == []


# ── header-level attacks ─────────────────────────────────────────────────────


class TestHeaderAttacks:
    def test_a_duplicated_host_header_is_refused(self) -> None:
        """Request smuggling: two Hosts, one for the guard and one for the router."""
        raw = [
            ("Host", "127.0.0.1:8823"),
            ("Host", "attacker.example"),
            ("Origin", "http://127.0.0.1:8823"),
            ("Authorization", f"Bearer {MARKER_SECRET}"),
        ]
        decision = make_guard().check("POST", "/api/voice/start", raw)
        assert decision.allowed is False
        assert decision.code == g.REFUSED_DUPLICATE_HEADER_CODE

    def test_a_duplicated_origin_header_is_refused(self) -> None:
        raw = [
            ("Host", "127.0.0.1:8823"),
            ("Origin", "http://127.0.0.1:8823"),
            ("Origin", "https://evil.example"),
            ("Authorization", f"Bearer {MARKER_SECRET}"),
        ]
        assert make_guard().check("POST", "/", raw).code == g.REFUSED_DUPLICATE_HEADER_CODE

    def test_an_identical_repeated_header_is_not_treated_as_smuggling(self) -> None:
        raw = [
            ("Host", "127.0.0.1:8823"),
            ("Host", "127.0.0.1:8823"),
            ("Origin", "http://127.0.0.1:8823"),
            ("Authorization", f"Bearer {MARKER_SECRET}"),
        ]
        assert make_guard().check("POST", "/", raw).allowed is True

    def test_a_control_character_in_a_non_host_sensitive_header_is_malformed(self) -> None:
        """Pins the malformed code itself: a bad ``Origin`` cannot fall through
        to the Host check, which the Host variant of this test would let it.
        """
        decision = make_guard().check("POST", "/api/voice/start", headers(Origin="evil\r\nX: 1"))
        assert decision.allowed is False
        assert decision.code == g.REFUSED_MALFORMED_HEADER_CODE
        assert decision.status == 400

    def test_a_duplicated_header_is_reported_before_a_malformed_one(self) -> None:
        """Order pinned: duplicate detection runs first, whatever the values."""
        raw = [
            ("Host", "127.0.0.1:8823"),
            ("Origin", "evil\r\nX: 1"),
            ("Origin", "http://127.0.0.1:8823"),
            ("Authorization", f"Bearer {MARKER_SECRET}"),
        ]
        decision = make_guard().check("POST", "/api/voice/start", raw)
        assert decision.code == g.REFUSED_DUPLICATE_HEADER_CODE

    @pytest.mark.parametrize("payload", ["evil\r\nX: 1", "evil\n", "evil\x00", "evil\x85host"])
    def test_a_control_character_in_a_guarded_header_is_refused(self, payload: str) -> None:
        decision = make_guard().check("POST", "/api/voice/start", headers(Host=payload))
        assert decision.allowed is False
        assert decision.code in {g.REFUSED_MALFORMED_HEADER_CODE, g.REFUSED_HOST_CODE}

    def test_a_bidi_override_in_an_origin_is_refused(self) -> None:
        decision = make_guard().check(
            "POST", "/api/voice/start", headers(Origin="http://127.0.0.1:8823\u202e")
        )
        assert decision.allowed is False

    def test_a_ten_thousand_character_header_is_refused_and_not_echoed(self) -> None:
        huge = "h" * 10_000
        decision = make_guard().check("POST", "/api/voice/start", headers(Host=huge))
        assert decision.allowed is False
        assert huge not in decision.reason
        assert len(decision.reason) < 300

    def test_a_ten_thousand_character_cookie_does_not_match_the_secret(self) -> None:
        decision = make_guard().check(
            "GET", "/api/events", headers(Authorization=None, Cookie="a" * 10_000)
        )
        assert decision.code == g.REFUSED_SECRET_CODE

    def test_a_path_with_a_null_byte_is_still_classified(self) -> None:
        assert g.requires_guard("GET", "/events\x00.js") is True

    def test_checking_never_raises_on_hostile_input(self) -> None:
        for hostile in ("/" * 5000, "\x00", "/events?" + "a" * 20_000, "..%2f..%2fevents"):
            assert make_guard().check("POST", hostile, headers()) is not None


# ── nothing the guard emits carries a credential ─────────────────────────────


class TestTheGuardLeaksNothing:
    @pytest.mark.parametrize(
        "case",
        [
            {"Origin": "https://evil.example"},
            {"Host": "attacker.example"},
            {"Authorization": f"Bearer {MARKER_SECRET}x"},
            {"Authorization": None, "Cookie": f"{g.SECRET_COOKIE_NAME}={MARKER_SECRET}x"},
        ],
    )
    def test_no_decision_carries_the_secret_or_the_offending_value(self, case: dict) -> None:
        recorded: list[tuple[str, str]] = []
        guard = make_guard(on_degrade=lambda code, reason: recorded.append((code, reason)))
        decision = guard.check("POST", "/api/voice/start", headers(**case))
        rendered = f"{decision.code} {decision.reason} {recorded}"
        assert MARKER_SECRET not in rendered
        assert "evil.example" not in rendered
        assert "attacker.example" not in rendered

    def test_an_allowed_decision_carries_no_secret_either(self) -> None:
        decision = make_guard().check("POST", "/api/voice/start", headers())
        assert MARKER_SECRET not in f"{decision.code} {decision.reason}"

    def test_every_refusal_code_is_prefixed_with_the_module_name(self) -> None:
        codes = [value for name, value in vars(g).items() if name.endswith("_CODE")]
        assert codes
        assert all(code.startswith("http-") for code in codes)
