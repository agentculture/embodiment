"""Part of the `test_http_guard` tests (split by theme; helpers in `_http_guard_support`)."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from embodiment.http import guard as g
from tests._http_guard_support import MARKER_SECRET, headers, make_guard

# ── the secret file on disk ──────────────────────────────────────────────────


class TestInstallSecretFile:
    def test_a_first_start_creates_a_private_secret_and_records_it(self, tmp_path: Path) -> None:
        result = g.load_or_create_install_secret(tmp_path / "state")
        assert result.created is True
        assert result.persisted is True
        assert result.code == g.SECRET_CREATED_CODE
        assert len(result.secret) >= 32
        assert result.path is not None
        assert stat.S_IMODE(result.path.stat().st_mode) == 0o600
        assert stat.S_IMODE(result.path.parent.stat().st_mode) == 0o700

    def test_a_second_start_reuses_the_same_secret_silently(self, tmp_path: Path) -> None:
        first = g.load_or_create_install_secret(tmp_path)
        second = g.load_or_create_install_secret(tmp_path)
        assert second.secret == first.secret
        assert second.created is False
        assert second.code is None

    def test_two_calls_never_produce_the_same_secret_in_two_state_dirs(
        self, tmp_path: Path
    ) -> None:
        a = g.load_or_create_install_secret(tmp_path / "a")
        b = g.load_or_create_install_secret(tmp_path / "b")
        assert a.secret != b.secret

    def test_a_world_readable_secret_file_is_tightened_and_recorded(self, tmp_path: Path) -> None:
        path = tmp_path / g.INSTALL_SECRET_FILENAME
        path.write_text("an-existing-secret\n", encoding="utf-8")
        os.chmod(path, 0o644)
        result = g.load_or_create_install_secret(tmp_path)
        assert result.secret == "an-existing-secret"
        assert result.code == g.SECRET_TIGHTENED_CODE
        assert stat.S_IMODE(path.stat().st_mode) == 0o600

    def test_an_empty_secret_file_is_replaced_rather_than_used(self, tmp_path: Path) -> None:
        path = tmp_path / g.INSTALL_SECRET_FILENAME
        path.write_text("   \n", encoding="utf-8")
        result = g.load_or_create_install_secret(tmp_path)
        assert result.secret.strip() == result.secret
        assert len(result.secret) >= 32
        assert result.code == g.SECRET_CREATED_CODE

    def test_an_oversized_secret_file_is_read_bounded(self, tmp_path: Path) -> None:
        path = tmp_path / g.INSTALL_SECRET_FILENAME
        path.write_text("x" * 100_000, encoding="utf-8")
        result = g.load_or_create_install_secret(tmp_path)
        assert len(result.secret) <= g.MAX_SECRET_BYTES

    def test_an_unwritable_state_dir_degrades_to_an_in_memory_secret(self, tmp_path: Path) -> None:
        blocker = tmp_path / "blocker"
        blocker.write_text("a file where a directory was asked for", encoding="utf-8")
        result = g.load_or_create_install_secret(blocker / "state")
        assert result.persisted is False
        assert result.code == g.SECRET_UNPERSISTED_CODE
        assert len(result.secret) >= 32

    def test_no_state_dir_at_all_still_yields_a_working_secret(self) -> None:
        result = g.load_or_create_install_secret(None)
        assert result.persisted is False
        assert result.code == g.SECRET_UNPERSISTED_CODE
        assert len(result.secret) >= 32

    def test_the_detail_never_contains_the_secret(self, tmp_path: Path) -> None:
        result = g.load_or_create_install_secret(tmp_path)
        assert result.secret not in result.detail
        assert result.secret not in str(result.to_dict())

    def test_the_status_dict_never_contains_the_secret(self, tmp_path: Path) -> None:
        result = g.load_or_create_install_secret(tmp_path)
        rendered = repr(result.to_dict())
        assert result.secret not in rendered
        assert "path" in result.to_dict()

    def test_a_symlinked_secret_file_is_refused_rather_than_followed(self, tmp_path: Path) -> None:
        target = tmp_path / "elsewhere.txt"
        target.write_text("planted-secret", encoding="utf-8")
        state = tmp_path / "state"
        state.mkdir(mode=0o700)
        (state / g.INSTALL_SECRET_FILENAME).symlink_to(target)
        result = g.load_or_create_install_secret(state)
        assert result.secret != "planted-secret"
        assert result.code == g.SECRET_UNREADABLE_CODE


class TestTheCookieWithoutAnOriginRule:
    """Round 2, found end-to-end: Chrome sends no ``Origin`` on a same-origin
    ``EventSource`` GET.

    The first version of this rule assumed a browser always names its origin
    on anything that carries a cookie. It does not: a same-origin ``GET`` —
    which is exactly what the dashboard's ``EventSource`` issues — arrives
    with a cookie, no ``Origin``, and ``Sec-Fetch-Site: same-origin``. The
    original rule refused the real dashboard on every reconnect (403,
    ``http-refused-cookie-without-origin``, climbing with each retry) while
    letting nothing hostile through, so the fix is to read the header the
    browser *does* send rather than to drop the rule.

    What may pass with a cookie and no ``Origin`` is ``Sec-Fetch-Site:
    same-origin`` and nothing else. ``same-site`` is refused deliberately: a
    sibling subdomain is not this origin, and the metadata headers are set by
    the browser, never by page script, which is what makes them usable here.
    """

    def stream_headers(self, **overrides: str | None) -> dict[str, str]:
        """What Chrome actually sends for a same-origin ``EventSource``."""
        base: dict[str, str | None] = {
            "Authorization": None,
            "Origin": None,
            "Cookie": f"{g.SECRET_COOKIE_NAME}={MARKER_SECRET}",
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "cors",
        }
        base.update(overrides)
        return headers(**base)

    def test_a_same_origin_eventsource_with_no_origin_header_is_allowed(self) -> None:
        decision = make_guard().check("GET", "/api/events", self.stream_headers())
        assert decision.allowed is True, decision.code

    @pytest.mark.parametrize("site", ["cross-site", "same-site", "none"])
    def test_every_other_sec_fetch_site_is_refused(self, site: str) -> None:
        decision = make_guard().check(
            "GET", "/api/events", self.stream_headers(**{"Sec-Fetch-Site": site})
        )
        assert decision.allowed is False
        assert decision.code == g.REFUSED_COOKIE_WITHOUT_ORIGIN_CODE

    def test_a_stale_browser_that_sends_neither_is_refused(self) -> None:
        """No ``Origin`` and no ``Sec-Fetch-Site``: nothing vouches for it."""
        decision = make_guard().check(
            "GET", "/api/events", self.stream_headers(**{"Sec-Fetch-Site": None})
        )
        assert decision.allowed is False
        assert decision.code == g.REFUSED_COOKIE_WITHOUT_ORIGIN_CODE

    def test_the_same_rule_applies_to_a_state_changing_post(self) -> None:
        allowed = make_guard().check("POST", "/api/mic/mute", self.stream_headers())
        refused = make_guard().check(
            "POST", "/api/mic/mute", self.stream_headers(**{"Sec-Fetch-Site": "cross-site"})
        )
        assert allowed.allowed is True
        assert refused.code == g.REFUSED_COOKIE_WITHOUT_ORIGIN_CODE

    def test_the_header_name_is_matched_case_insensitively(self) -> None:
        raw = [
            ("host", "127.0.0.1:8823"),
            ("COOKIE", f"{g.SECRET_COOKIE_NAME}={MARKER_SECRET}"),
            ("SEC-FETCH-SITE", "same-origin"),
        ]
        assert make_guard().check("GET", "/api/events", raw).allowed is True

    def test_the_value_is_matched_exactly_not_by_prefix(self) -> None:
        for spoof in (
            "same-origin-ish",
            " same-origin evil",
            "same-originx",
            "SAME_ORIGIN",
            # Found by attacking the round-2 rule: the value is a token the
            # browser generates, so case-folding it only ever widens the rule
            # for a client that is not a browser.
            "SAME-ORIGIN",
            "Same-Origin",
            "same-origin,cross-site",
            "same-origin;",
        ):
            decision = make_guard().check(
                "GET", "/api/events", self.stream_headers(**{"Sec-Fetch-Site": spoof})
            )
            assert decision.allowed is False, spoof

    def test_surrounding_whitespace_is_tolerated(self) -> None:
        decision = make_guard().check(
            "GET", "/api/events", self.stream_headers(**{"Sec-Fetch-Site": "  same-origin  "})
        )
        assert decision.allowed is True

    def test_a_duplicated_sec_fetch_site_is_refused_as_smuggling(self) -> None:
        raw = [
            ("Host", "127.0.0.1:8823"),
            ("Cookie", f"{g.SECRET_COOKIE_NAME}={MARKER_SECRET}"),
            ("Sec-Fetch-Site", "same-origin"),
            ("Sec-Fetch-Site", "cross-site"),
        ]
        decision = make_guard().check("GET", "/api/events", raw)
        assert decision.code == g.REFUSED_DUPLICATE_HEADER_CODE

    def test_a_foreign_origin_still_loses_even_with_same_origin_metadata(self) -> None:
        """``Origin`` is checked first and on its own; metadata cannot rescue it."""
        decision = make_guard().check(
            "POST",
            "/api/mic/mute",
            self.stream_headers(Origin="https://evil.example"),
        )
        assert decision.code == g.REFUSED_ORIGIN_CODE

    def test_sec_fetch_site_alone_is_not_a_credential(self) -> None:
        decision = make_guard().check(
            "GET",
            "/api/events",
            self.stream_headers(Cookie=None),
        )
        assert decision.allowed is False
        assert decision.code == g.REFUSED_SECRET_CODE

    def test_a_bearer_credential_keeps_todays_rule(self) -> None:
        """A non-browser client with no Origin and no metadata is still fine."""
        decision = make_guard().check(
            "POST",
            "/api/voice/start",
            headers(Origin=None, **{"Sec-Fetch-Site": "cross-site"}),
        )
        assert decision.allowed is True

    def test_the_refusal_still_names_nothing_the_client_sent(self) -> None:
        decision = make_guard().check(
            "GET", "/api/events", self.stream_headers(**{"Sec-Fetch-Site": "cross-site"})
        )
        assert MARKER_SECRET not in decision.reason
        assert "cross-site" not in decision.reason


class TestASymlinkedStateDirectory:
    """Round 3 review: the secret FILE was ``O_NOFOLLOW``-protected; the
    directory holding it was not.

    ``mkdir(exist_ok=True)`` on an existing symlink-to-a-directory succeeds
    silently and ``os.chmod`` follows it, so a state dir that is a symlink
    elsewhere was accepted, chmodded through, and the install secret created
    behind it — where something that controls the link target controls the
    credential. Refused the way :mod:`embodiment.memory` refuses a symlinked
    store root: ``lstat`` first, record a reason, never chmod through it.
    """

    def test_a_symlinked_state_dir_is_refused(self, tmp_path: Path) -> None:
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        state = tmp_path / "state"
        state.symlink_to(elsewhere, target_is_directory=True)
        result = g.load_or_create_install_secret(state)
        assert result.persisted is False
        assert result.code == g.SECRET_UNPERSISTED_CODE
        assert "symlink" in result.detail
        assert len(result.secret) >= 32

    def test_nothing_is_written_behind_the_symlink(self, tmp_path: Path) -> None:
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        state = tmp_path / "state"
        state.symlink_to(elsewhere, target_is_directory=True)
        g.load_or_create_install_secret(state)
        assert list(elsewhere.iterdir()) == []

    def test_the_symlink_itself_is_never_chmodded_through(self, tmp_path: Path) -> None:
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir(mode=0o755)
        state = tmp_path / "state"
        state.symlink_to(elsewhere, target_is_directory=True)
        g.load_or_create_install_secret(state)
        assert stat.S_IMODE(elsewhere.stat().st_mode) == 0o755

    def test_a_symlink_to_a_nonexistent_target_is_refused_too(self, tmp_path: Path) -> None:
        state = tmp_path / "state"
        state.symlink_to(tmp_path / "nowhere", target_is_directory=True)
        result = g.load_or_create_install_secret(state)
        assert result.persisted is False
        assert "symlink" in result.detail

    def test_a_symlinked_PARENT_of_the_state_dir_is_still_usable(self, tmp_path: Path) -> None:
        """Only the state directory itself is refused.

        An operator whose whole ``~/.local/state`` is a symlink to another
        volume is doing something ordinary; refusing that would refuse the
        machine rather than an attacker.
        """
        real_parent = tmp_path / "volume"
        real_parent.mkdir()
        linked_parent = tmp_path / "parent"
        linked_parent.symlink_to(real_parent, target_is_directory=True)
        result = g.load_or_create_install_secret(linked_parent / "state")
        assert result.persisted is True
        assert result.code == g.SECRET_CREATED_CODE

    def test_an_ordinary_directory_is_unaffected(self, tmp_path: Path) -> None:
        result = g.load_or_create_install_secret(tmp_path / "state")
        assert result.persisted is True
        assert stat.S_IMODE((tmp_path / "state").stat().st_mode) == 0o700
