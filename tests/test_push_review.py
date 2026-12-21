"""Web push after the review of t12 (S8, S9, S10).

- An endpoint is accepted only at a browser vendor's push service: an allow-list of host
  suffixes, https, the default port, no credentials, no trailing dot.
- A key made while subscriptions remain is a new key: the old subscriptions are dropped;
  a 403 from the push service removes that subscription (it is bound to another key).
- ``notify`` never raises: a bad input or a sender that raises is a counted failure.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from embodiment.push import keys as keys_module
from embodiment.push import subscriptions as subs_module
from embodiment.push.service import PushService
from tests._push_support import SUBJECT, FakeSender, browser_keys

REFUSED = [
    "https://127.1/x",
    "https://0177.0.0.1/x",
    "https://0x7f.0.0.1/x",
    "https://2130706433./x",
    "https://localhost./x",
    "https://router.lan/x",
    "https://127.0.0.1.nip.io/x",
    "https://fcm.googleapis.com:8443/fcm/send/x",
    "https://fcm.googleapis.com:443/fcm/send/x",
    "https://fcm.googleapis.com./fcm/send/x",
    "https://someone@fcm.googleapis.com/fcm/send/x",
    "http://fcm.googleapis.com/fcm/send/x",
    "https://evilfcm.googleapis.com/fcm/send/x",
    "https://fcm.googleapis.com.example.test/fcm/send/x",
    "https://notify.windows.com.example.test/w/x",
    "https://push.apple.com/x",
]
ACCEPTED = [
    "https://fcm.googleapis.com/fcm/send/dGVzdC1lbmRwb2ludA",
    "https://fcm.googleapis.com/wp/dGVzdC1lbmRwb2ludA",
    "https://updates.push.services.mozilla.com/wpush/v2/dGVzdC1lbmRwb2ludA",
    "https://web.push.apple.com/QGVzdC1lbmRwb2ludA",
    "https://wns2-par02p.notify.windows.com/w/dGVzdC1lbmRwb2ludA",
]
FCM = ACCEPTED[0]


@pytest.mark.parametrize("endpoint", REFUSED)
def test_an_endpoint_off_the_allow_list_is_refused(endpoint: str) -> None:
    assert subs_module.endpoint_refusal(endpoint) == subs_module.REFUSE_ENDPOINT


@pytest.mark.parametrize("endpoint", ACCEPTED)
def test_an_endpoint_at_a_push_service_is_accepted(endpoint: str) -> None:
    assert subs_module.endpoint_refusal(endpoint) is None


def _sub(tag: str) -> dict:
    return {"endpoint": f"{FCM}{tag}", "keys": browser_keys()}


def test_a_key_made_while_subscriptions_remain_drops_them(tmp_path: Path) -> None:
    state = tmp_path / "state"
    service = PushService.open(state, SUBJECT, FakeSender())
    assert service.subscribe(_sub("a")).ok
    (state / keys_module.VAPID_NAME).unlink()  # the key file is gone, the subscriptions stay
    again = PushService.open(state, SUBJECT, FakeSender())
    assert again.subscriptions.all() == []
    assert again.regenerations == 1


def test_a_key_made_with_no_subscriptions_is_no_regeneration(tmp_path: Path) -> None:
    service = PushService.open(tmp_path / "state", SUBJECT, FakeSender())
    assert service.regenerations == 0


def test_a_forbidden_answer_removes_that_subscription(tmp_path: Path) -> None:
    bound_elsewhere, kept = _sub("old"), _sub("new")
    sender = FakeSender({bound_elsewhere["endpoint"]: 403})
    service = PushService.open(tmp_path / "state", SUBJECT, sender)
    service.subscribe(bound_elsewhere)
    service.subscribe(kept)
    result = service.notify("urgent", 1)
    assert (result.sent, result.removed, result.failed) == (1, 1, 0)
    assert [s.endpoint for s in service.subscriptions.all()] == [kept["endpoint"]]
    assert service.removed_forbidden == 1


@pytest.mark.parametrize(
    ("level", "count"), [(["x"], 1), ({"a": 1}, 1), ("urgent", [1]), (None, None)]
)
def test_notify_never_raises_for_a_bad_input(tmp_path: Path, level: object, count: object) -> None:
    service = PushService.open(tmp_path / "state", SUBJECT, FakeSender())
    service.subscribe(_sub("a"))
    result = service.notify(level, count)  # type: ignore[arg-type]
    assert result.skipped is not None


def test_a_sender_that_raises_is_a_counted_failure(tmp_path: Path) -> None:
    def raising(*_args: object) -> int:
        raise RuntimeError("the push library broke")

    service = PushService.open(tmp_path / "state", SUBJECT, raising)
    service.subscribe(_sub("a"))
    result = service.notify("normal", 1)
    assert (result.sent, result.failed) == (0, 1)
    assert service.failed_total == 1
