"""The VAPID signing key: one 0600 file, made on first use, never shown.

The private key is a P-256 key in PEM, kept in ``push-vapid.json`` (format version 1). It
leaves this object only through :meth:`VapidKeys.private_pem`, for the sender; it is in no
``repr``, no log and no error. The public half is what the page needs to subscribe.

A file that is foreign, of another version or damaged is moved aside and a new key is made;
``regenerated`` then says so, because subscriptions made against the old key cannot be sent
to any more.
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Optional

from embodiment.push._files import FileUnavailable, read_versioned, set_aside, write_versioned

VAPID_NAME = "push-vapid.json"
FORMAT_VERSION = 1
_KEY_FIELD = "private_pem"


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


class VapidKeys:
    """Loads the key file or makes it. ``ok`` is False when no key could be had or saved."""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._pem: Optional[bytes] = None
        self._public: Optional[str] = None
        self.ok = False
        #: True when this object made a new key although a file was there (set aside).
        self.regenerated = False
        #: True when this object made a key (no usable file): subscriptions made against
        #: an earlier key cannot be sent to (the push service answers 403).
        self.made = False
        self.unreadable = 0
        self.save_failures = 0
        #: Reads that failed for a passing reason: no key, nothing moved, none made.
        self.read_failures = 0
        self._open()

    def __repr__(self) -> str:
        return f"VapidKeys(ok={self.ok}, public={self._public!r})"

    def _adopt(self, pem: bytes) -> bool:
        """Take a PEM if it is a P-256 private key; fill the public half."""
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        try:
            key = serialization.load_pem_private_key(pem, password=None)
        except (ValueError, TypeError):
            return False
        if not isinstance(key, ec.EllipticCurvePrivateKey) or key.curve.name != "secp256r1":
            return False
        point = key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
        self._pem, self._public = pem, _b64url(point)
        return True

    def _make(self) -> bool:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        pem = ec.generate_private_key(ec.SECP256R1()).private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        if not write_versioned(self._path, FORMAT_VERSION, _KEY_FIELD, pem.decode("ascii")):
            self.save_failures += 1
            return False
        self.made = self._adopt(pem)
        return self.made

    def _open(self) -> None:
        try:
            stored, moved = read_versioned(self._path, FORMAT_VERSION, _KEY_FIELD)
        except FileUnavailable:
            # Not read, so not known to be bad: a new key would replace the one every
            # subscription was made against (review S3 of PR 133). No key this time.
            self.read_failures += 1
            return
        if isinstance(stored, str) and self._adopt(stored.encode("ascii", "ignore")):
            self.ok = True
            return
        if stored is not None:  # a file of the right shape holding something that is no key
            set_aside(self._path)
            moved = True
        if moved:
            self.unreadable += 1
            self.regenerated = True
        self.ok = self._make()

    def public_key(self) -> Optional[str]:
        """The public key as the page's ``applicationServerKey`` (base64url, no padding)."""
        return self._public

    def private_pem(self) -> Optional[bytes]:
        """The private key for the sender. Never log it, show it or put it in an error."""
        return self._pem
