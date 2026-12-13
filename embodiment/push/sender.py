"""The real sender: pywebpush, imported only when a push is actually sent.

The only outbound request this module makes is the one pywebpush makes: a POST to the
endpoint of the subscription it is given. It takes no other address, and a test pins that.
The result is a status code (or None when no answer came); it never raises for the network
and never puts an endpoint, a key or the payload in anything it returns.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

#: Seconds to wait for the push service to answer. pywebpush's own default is ten thousand.
SEND_TIMEOUT_S = 10.0
#: How long the push service may hold a push for a phone that is off (seconds).
TTL_S = 300


class WebPushSender:
    """``sender(subscription_info, payload, subject, urgency) -> status or None``."""

    def __init__(self, private_pem: Callable[[], Optional[bytes]]) -> None:
        self._private_pem = private_pem

    def __repr__(self) -> str:
        return "WebPushSender()"

    def __call__(
        self, subscription_info: dict[str, Any], payload: str, subject: str, urgency: str
    ) -> Optional[int]:
        import requests
        from py_vapid import Vapid
        from pywebpush import WebPushException, webpush

        pem = self._private_pem()
        if pem is None:
            return None
        try:
            answer = webpush(
                subscription_info=subscription_info,
                data=payload,
                vapid_private_key=Vapid.from_pem(pem),
                vapid_claims={"sub": subject},
                ttl=TTL_S,
                timeout=SEND_TIMEOUT_S,
                headers={"Urgency": urgency},
            )
        except WebPushException as err:
            return err.status_code
        except (requests.RequestException, ValueError, OSError):
            return None
        return int(getattr(answer, "status_code", 0)) or None
