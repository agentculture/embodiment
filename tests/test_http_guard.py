"""The guard: what may reach the daemon over HTTP, and what may never leave it.

Task ``t16``. Every acceptance criterion about refusal is proved here at the
policy level; ``tests/test_http_server.py`` proves the same three refusals
again end-to-end over a real socket, on both the control API and the stream.

The rule this file exists to pin: **loopback is not authentication.** A
Cloudflare tunnel delivers a remote request from ``cloudflared`` running on
127.0.0.1, so "the peer address is local" says nothing at all about who sent
it. What the guard checks instead is the install secret, the ``Host``, the
``Origin``, and — when the Host is the public hostname — a Cloudflare Access
assertion.
"""

from __future__ import annotations

import pytest

from embodiment.http import guard as g
from tests._http_guard_support import MARKER_TOKEN, headers, make_guard

# ── which requests are guarded at all ────────────────────────────────────────


class TestRequiresGuard:
    """State-changing requests AND the stream. Static assets are not guarded."""

    @pytest.mark.parametrize(
        "method,path",
        [
            ("POST", "/api/voice/start"),
            ("POST", "/api/mic/mute"),
            ("DELETE", "/"),
            ("PUT", "/assets/app.js"),
            ("GET", "/api/events"),
            ("GET", "/api/events?since=4"),
            ("GET", "/api/status"),
        ],
    )
    def test_guarded(self, method: str, path: str) -> None:
        assert g.requires_guard(method, path) is True

    @pytest.mark.parametrize("path", ["/", "/index.html", "/assets/app.js", "/favicon.ico"])
    def test_static_get_is_not_guarded(self, path: str) -> None:
        assert g.requires_guard("GET", path) is False

    def test_the_routes_agreed_with_the_dashboard_are_all_guarded(self) -> None:
        """t17 connects to ``/api/events``; the whole ``/api/`` tree is guarded."""
        assert g.requires_guard("GET", "/api/events") is True
        assert g.requires_guard("GET", "/api/events?since=4") is True

    def test_the_original_bare_events_path_is_still_guarded(self) -> None:
        """The route moved under ``/api/`` mid-task. A stale client asking for
        the old path must be refused by the guard, never fall through to the
        static handler."""
        assert g.requires_guard("GET", "/events") is True

    def test_head_of_a_static_asset_is_not_guarded(self) -> None:
        assert g.requires_guard("HEAD", "/index.html") is False

    def test_a_lowercase_method_is_still_state_changing(self) -> None:
        assert g.requires_guard("post", "/") is True

    def test_an_unguarded_request_is_allowed_without_a_secret(self) -> None:
        decision = make_guard().check("GET", "/index.html", {"Host": "127.0.0.1:8823"})
        assert decision.allowed is True
        assert decision.guarded is False


# ── the three refusals the acceptance criterion names ────────────────────────


class TestForeignOriginIsRefused:
    def test_a_foreign_origin_is_refused(self) -> None:
        decision = make_guard().check(
            "POST", "/api/voice/start", headers(Origin="https://evil.example")
        )
        assert decision.allowed is False
        assert decision.code == g.REFUSED_ORIGIN_CODE
        assert decision.status == 403

    def test_the_same_foreign_origin_is_refused_on_the_stream(self) -> None:
        decision = make_guard().check("GET", "/api/events", headers(Origin="https://evil.example"))
        assert decision.allowed is False
        assert decision.code == g.REFUSED_ORIGIN_CODE

    def test_an_opaque_null_origin_is_refused(self) -> None:
        decision = make_guard().check("POST", "/api/mic/mute", headers(Origin="null"))
        assert decision.allowed is False
        assert decision.code == g.REFUSED_ORIGIN_CODE

    def test_a_prefix_of_an_allowed_origin_is_not_an_allowed_origin(self) -> None:
        decision = make_guard().check(
            "POST", "/api/mic/mute", headers(Origin="http://127.0.0.1:8823.evil.example")
        )
        assert decision.allowed is False
        assert decision.code == g.REFUSED_ORIGIN_CODE

    def test_the_allowed_origin_passes(self) -> None:
        assert make_guard().check("POST", "/api/voice/stop", headers()).allowed is True


class TestRebindingHostIsRefused:
    def test_a_rebinding_host_is_refused(self) -> None:
        decision = make_guard().check(
            "POST", "/api/voice/start", headers(Host="attacker.example", Origin=None)
        )
        assert decision.allowed is False
        assert decision.code == g.REFUSED_HOST_CODE
        assert decision.status == 403

    def test_the_same_rebinding_host_is_refused_on_the_stream(self) -> None:
        decision = make_guard().check("GET", "/api/events", headers(Host="attacker.example"))
        assert decision.allowed is False
        assert decision.code == g.REFUSED_HOST_CODE

    def test_an_absent_host_is_refused(self) -> None:
        decision = make_guard().check("POST", "/api/voice/start", headers(Host=None))
        assert decision.allowed is False
        assert decision.code == g.REFUSED_HOST_CODE

    def test_a_host_is_matched_case_insensitively_and_without_its_port(self) -> None:
        decision = make_guard().check("POST", "/api/voice/start", headers(Host="LOCALHOST:9999"))
        assert decision.allowed is True

    def test_a_bracketed_ipv6_loopback_is_allowed(self) -> None:
        decision = make_guard().check("POST", "/api/voice/start", headers(Host="[::1]:8823"))
        assert decision.allowed is True

    def test_the_configured_public_hostname_is_host_allowed_without_being_listed(self) -> None:
        """A public hostname the operator configured is never a rebinding host."""
        guard = make_guard(public_hostname="gwen.example.org")
        decision = guard.check(
            "POST",
            "/api/voice/start",
            headers(Host="gwen.example.org", **{"Cf-Access-Jwt-Assertion": MARKER_TOKEN}),
            # no verifier configured: refused, but for the ACCESS reason, not the host
        )
        assert decision.code != g.REFUSED_HOST_CODE


class TestPublicHostWithoutAnAssertionIsRefused:
    def test_the_public_host_without_an_assertion_is_refused(self) -> None:
        guard = make_guard(public_hostname="gwen.example.org")
        decision = guard.check("POST", "/api/voice/start", headers(Host="gwen.example.org"))
        assert decision.allowed is False
        assert decision.code == g.REFUSED_ACCESS_MISSING_CODE
        assert decision.status == 401

    def test_the_same_is_refused_on_the_stream(self) -> None:
        guard = make_guard(public_hostname="gwen.example.org")
        decision = guard.check("GET", "/api/events", headers(Host="gwen.example.org"))
        assert decision.allowed is False
        assert decision.code == g.REFUSED_ACCESS_MISSING_CODE

    def test_an_empty_assertion_header_counts_as_absent(self) -> None:
        guard = make_guard(public_hostname="gwen.example.org")
        decision = guard.check(
            "POST",
            "/api/voice/start",
            headers(Host="gwen.example.org", **{"Cf-Access-Jwt-Assertion": "   "}),
        )
        assert decision.code == g.REFUSED_ACCESS_MISSING_CODE

    def test_a_loopback_host_needs_no_assertion(self) -> None:
        guard = make_guard(public_hostname="gwen.example.org")
        assert guard.check("POST", "/api/voice/start", headers()).allowed is True


# ── the Access verifier seam: no dependency, so it fails closed ──────────────


class TestTheAccessVerifierSeam:
    def test_the_default_verifier_refuses_and_records_that_it_is_missing(self) -> None:
        recorded: list[tuple[str, str]] = []
        guard = make_guard(
            public_hostname="gwen.example.org",
            on_degrade=lambda code, reason: recorded.append((code, reason)),
        )
        decision = guard.check(
            "POST",
            "/api/voice/start",
            headers(Host="gwen.example.org", **{"Cf-Access-Jwt-Assertion": MARKER_TOKEN}),
        )
        assert decision.allowed is False
        assert decision.code == g.ACCESS_VERIFIER_MISSING_CODE
        assert [code for code, _ in recorded] == [g.ACCESS_VERIFIER_MISSING_CODE]

    def test_the_default_verifier_never_returns_valid(self) -> None:
        assert g.refusing_assertion_verifier(MARKER_TOKEN).valid is False
        assert g.refusing_assertion_verifier("").valid is False

    def test_an_injected_verifier_that_accepts_lets_the_request_through(self) -> None:
        guard = make_guard(
            public_hostname="gwen.example.org",
            assertion_verifier=lambda token: g.AssertionResult(valid=True),
        )
        decision = guard.check(
            "POST",
            "/api/voice/start",
            headers(Host="gwen.example.org", **{"Cf-Access-Jwt-Assertion": MARKER_TOKEN}),
        )
        assert decision.allowed is True

    def test_an_injected_verifier_that_rejects_is_refused_with_its_own_code(self) -> None:
        guard = make_guard(
            public_hostname="gwen.example.org",
            assertion_verifier=lambda token: g.AssertionResult(
                valid=False, code="http-refused-access-expired"
            ),
        )
        decision = guard.check(
            "GET",
            "/api/events",
            headers(Host="gwen.example.org", **{"Cf-Access-Jwt-Assertion": MARKER_TOKEN}),
        )
        assert decision.allowed is False
        assert decision.code == "http-refused-access-expired"

    def test_a_verifier_that_raises_refuses_and_records_rather_than_propagating(self) -> None:
        recorded: list[tuple[str, str]] = []

        def boom(token: str) -> g.AssertionResult:
            raise RuntimeError(f"jwks fetch failed for {token}")

        guard = make_guard(
            public_hostname="gwen.example.org",
            assertion_verifier=boom,
            on_degrade=lambda code, reason: recorded.append((code, reason)),
        )
        decision = guard.check(
            "POST",
            "/api/voice/start",
            headers(Host="gwen.example.org", **{"Cf-Access-Jwt-Assertion": MARKER_TOKEN}),
        )
        assert decision.allowed is False
        assert decision.code == g.REFUSED_ACCESS_VERIFIER_FAILED_CODE
        assert [code for code, _ in recorded] == [g.REFUSED_ACCESS_VERIFIER_FAILED_CODE]
        assert MARKER_TOKEN not in recorded[0][1]

    def test_a_verifier_returning_rubbish_is_treated_as_a_refusal(self) -> None:
        guard = make_guard(
            public_hostname="gwen.example.org",
            assertion_verifier=lambda token: "yes",  # type: ignore[return-value]
        )
        decision = guard.check(
            "POST",
            "/api/voice/start",
            headers(Host="gwen.example.org", **{"Cf-Access-Jwt-Assertion": MARKER_TOKEN}),
        )
        assert decision.allowed is False
        assert decision.code == g.REFUSED_ACCESS_VERIFIER_FAILED_CODE
