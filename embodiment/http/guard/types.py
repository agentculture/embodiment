"""The guard's value types, the route test and the header helpers."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence, Union

from embodiment.http.guard.constants import (
    _FORBIDDEN_CATEGORIES,
    _HEADER_CAPS,
    _MAX_HEADER_CHARS,
    _REASONS,
    ACCESS_VERIFIER_MISSING_CODE,
    ADMITTED_BY_INLET,
    ADMITTED_BY_SECRET,
    DEFAULT_ALLOWED_HOSTS,
    GUARDED_PATH_PREFIXES,
    GUARDED_PATHS,
    STATE_CHANGING_METHODS,
)

HeaderSource = Union[Mapping[str, str], Sequence[tuple[str, str]], Any]


@dataclass(frozen=True)
class AssertionResult:
    """What an injected Access verifier answers. Default: not valid."""

    valid: bool = False
    code: str = ""
    reason: str = ""


#: An operator-supplied Access verifier: token in, verdict out. It must never
#: raise — but if it does, :class:`Guard` refuses and records rather than
#: letting the exception reach the request handler.
AssertionVerifier = Callable[[str], AssertionResult]


def refusing_assertion_verifier(token: str) -> AssertionResult:
    """The default verifier: **always refuses**, and says why.

    See the module docstring. Verifying an RS256 JWT needs an RSA
    implementation the standard library does not provide, and this package
    takes no new dependency for it. A verifier that cannot verify must not
    pass, so this one refuses and names itself as the reason.
    """
    del token  # never read, never logged
    return AssertionResult(
        valid=False,
        code=ACCESS_VERIFIER_MISSING_CODE,
        reason=_REASONS[ACCESS_VERIFIER_MISSING_CODE],
    )


@dataclass(frozen=True)
class GuardConfig:
    """What the guard checks against. All of it is the operator's own config."""

    install_secret: str = ""
    #: The event inlet's own credential. Empty closes the inlet (every request
    #: to it is refused 401). It opens :data:`INLET_ROUTE` and nothing else.
    inlet_credential: str = ""
    allowed_hosts: frozenset[str] = DEFAULT_ALLOWED_HOSTS
    allowed_origins: frozenset[str] = frozenset()
    public_hostname: Optional[str] = None


@dataclass(frozen=True)
class GuardDecision:
    """One verdict. ``code`` is empty only when the request was allowed.

    ``admitted_by`` is :data:`ADMITTED_BY_SECRET` or :data:`ADMITTED_BY_ACCESS`
    on a guarded admission, empty otherwise. ``identity`` (the Access email) and
    ``expires_at`` (the assertion's ``exp``, epoch seconds) are set only on an
    Access admission whose verifier reported them; ``identity`` stays out of
    ``repr`` and :meth:`to_dict`, so a logged decision does not log a person.
    """

    allowed: bool
    guarded: bool
    status: int
    code: str
    reason: str
    admitted_by: str = ""
    identity: str = field(default="", repr=False)
    expires_at: Optional[float] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "guarded": self.guarded,
            "status": self.status,
            "code": self.code,
            "reason": self.reason,
        }


_ALLOWED = GuardDecision(
    allowed=True, guarded=True, status=200, code="", reason="", admitted_by=ADMITTED_BY_SECRET
)


_ALLOWED_INLET = GuardDecision(
    allowed=True, guarded=True, status=200, code="", reason="", admitted_by=ADMITTED_BY_INLET
)


_ALLOWED_UNGUARDED = GuardDecision(allowed=True, guarded=False, status=200, code="", reason="")


def requires_guard(method: str, path: str) -> bool:
    """Whether this request must present credentials. Never raises.

    Every state-changing method, plus ``/events`` and everything under
    ``/api/`` whatever the method — the stream carries the transcript, so a
    ``GET`` of it is as sensitive as any write.
    """
    try:
        if str(method).upper() in STATE_CHANGING_METHODS:
            return True
        route = str(path).split("?", 1)[0].split("#", 1)[0]
        if _has_forbidden_character(route):
            # A path carrying a NUL, a newline or a bidi override is not a
            # route anybody meant to request. Guarded, so it is refused by the
            # credential check rather than falling through to static serving.
            return True
        if route in GUARDED_PATHS:
            return True
        return any(route.startswith(prefix) for prefix in GUARDED_PATH_PREFIXES)
    except Exception as exc:  # noqa: BLE001  # an unreadable request is guarded
        del exc
        return True


def _route_of(path: str) -> str:
    """The path without its query or fragment: what the server routes on too."""
    return str(path).split("?", 1)[0].split("#", 1)[0]


def _header_pairs(headers: HeaderSource) -> list[tuple[str, str]]:
    """``[(lowercased name, value)]`` from a dict, a pair list, or an
    ``email.message.Message`` (which is what ``http.server`` hands over).

    Duplicates are PRESERVED — detecting them is a check, so collapsing them
    here would be the bug this guard is supposed to catch.
    """
    getter = getattr(headers, "items", None)
    try:
        items = getter() if callable(getter) else headers
    except Exception as exc:  # noqa: BLE001  # an unreadable header set has none
        del exc
        return []
    pairs: list[tuple[str, str]] = []
    try:
        for name, value in items:
            pairs.append((str(name).strip().lower(), str(value)))
    except Exception as exc:  # noqa: BLE001  # a partially readable set is still usable
        del exc
        return pairs
    return pairs


def _has_forbidden_character(value: str) -> bool:
    return any(unicodedata.category(character) in _FORBIDDEN_CATEGORIES for character in value)


def _is_clean(name: str, value: str) -> bool:
    """A header value with no control/format character and a sane length."""
    if len(value) > _HEADER_CAPS.get(name, _MAX_HEADER_CHARS):
        return False
    return not _has_forbidden_character(value)


def _hostname_of(host_header: str) -> str:
    """The hostname in a ``Host`` header, lowercased, port removed.

    ``[::1]:8823`` -> ``[::1]``; ``LOCALHOST:9999`` -> ``localhost``. An IPv6
    literal keeps its brackets, which is why both bracketed and bare forms are
    in :data:`DEFAULT_ALLOWED_HOSTS`.
    """
    value = host_header.strip().lower()
    if value.startswith("["):
        closing = value.find("]")
        return value[: closing + 1] if closing != -1 else value
    return value.split(":", 1)[0]


def _cookie_value(cookie_header: str, name: str) -> str:
    """One cookie's value, parsed by hand.

    ``http.cookies.SimpleCookie`` raises ``CookieError`` on input an attacker
    fully controls, and silently drops the rest of the jar on some malformed
    input. Splitting on ``;`` cannot do either.
    """
    for crumb in cookie_header.split(";"):
        key, separator, value = crumb.partition("=")
        if separator and key.strip() == name:
            return value.strip()
    return ""


@dataclass(frozen=True)
class InstallSecret:
    """A usable secret, plus what had to happen to get one.

    ``secret`` is the only field carrying it. :meth:`to_dict` deliberately
    omits it: a status snapshot is exactly the surface that ends up in a log.
    """

    secret: str
    path: Optional[Path]
    created: bool
    persisted: bool
    code: Optional[str]
    detail: str

    def to_dict(self) -> dict[str, Any]:
        """Everything about the secret EXCEPT the secret."""
        return {
            "path": str(self.path) if self.path is not None else None,
            "created": self.created,
            "persisted": self.persisted,
            "code": self.code,
            "detail": self.detail,
        }
