"""Cloudflare Access: the claim checks, as a mixin of the verifier."""

from __future__ import annotations

from typing import Any

from embodiment.http.access_types import (
    BAD_AUDIENCE_CODE,
    BAD_ISSUER_CODE,
    EMAIL_NOT_ALLOWED_CODE,
    EXPIRED_CODE,
    MALFORMED_CODE,
    NOT_YET_VALID_CODE,
    SERVICE_TOKEN_CODE,
    VerificationError,
    _num,
)


class _AccessClaims:
    """The checks of a verified token's claims."""

    def _check_claims(self, claims: dict[str, Any]) -> tuple[str, float]:
        if claims.get("iss") != f"https://{self.team_domain}":
            raise VerificationError(BAD_ISSUER_CODE)
        self._check_audience(claims)
        expires_at = self._check_validity(claims)
        return self._check_identity(claims), expires_at

    def _check_audience(self, claims: dict[str, Any]) -> None:
        aud = claims.get("aud")
        audiences = [aud] if isinstance(aud, str) else aud
        if not isinstance(audiences, list) or not audiences:
            raise VerificationError(MALFORMED_CODE)
        if self.audience not in audiences:
            raise VerificationError(BAD_AUDIENCE_CODE)

    def _check_validity(self, claims: dict[str, Any]) -> float:
        exp = _num(claims.get("exp"))
        nbf = _num(claims["nbf"]) if "nbf" in claims else None
        if exp is None or ("nbf" in claims and nbf is None):
            raise VerificationError(MALFORMED_CODE)
        now = self._clock()
        if now >= exp:
            raise VerificationError(EXPIRED_CODE)
        if nbf is not None and now < nbf:
            raise VerificationError(NOT_YET_VALID_CODE)
        return exp

    def _check_identity(self, claims: dict[str, Any]) -> str:
        """The allow-listed email a valid assertion names, or a refusal.

        Stricter than pocketsync's ``_identity_of``: any ``common_name`` marks a
        service token, and a service token is refused even if it also carries an
        allow-listed email. A person needs both ``email`` and ``sub``.
        """
        email = claims.get("email") or ""
        common_name = claims.get("common_name") or ""
        subject = claims.get("sub") or ""
        if not all(isinstance(v, str) for v in (email, common_name, subject)):
            raise VerificationError(MALFORMED_CODE)
        if common_name:
            raise VerificationError(SERVICE_TOKEN_CODE)
        if not (email and subject):
            raise VerificationError(MALFORMED_CODE)
        normalised = email.strip().lower()
        if normalised not in self.emails:
            raise VerificationError(EMAIL_NOT_ALLOWED_CODE)
        return normalised
