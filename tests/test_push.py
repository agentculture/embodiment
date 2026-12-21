"""Web push (D5 task t12): the key, the subscriptions, the payload, the send (o11, c50, c85)."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from embodiment.push import keys as keys_module
from embodiment.push import service as service_module
from embodiment.push import subscriptions as subs_module
from embodiment.push.keys import VapidKeys
from embodiment.push.sender import SEND_TIMEOUT_S
from embodiment.push.service import PushService
from embodiment.push.subscriptions import SubscriptionStore
from tests import _push_support as _support
from tests._push_support import (
    ENDPOINT,
    HOST,
    SUBJECT,
    FakeSender,
    browser_keys,
    make,
    mode,
    real_service,
    subscription,
)

state = _support.state


# -- the signing key ----------------------------------------------------------------------
def test_key_is_made_once_with_mode_0600(state):
    first = VapidKeys(state / keys_module.VAPID_NAME)
    second = VapidKeys(state / keys_module.VAPID_NAME)
    assert first.ok
    assert mode(state / keys_module.VAPID_NAME) == 0o600
    assert first.public_key() == second.public_key()
    assert not second.regenerated


def test_public_key_is_an_uncompressed_p256_point(state):
    public = VapidKeys(state / keys_module.VAPID_NAME).public_key()
    raw = base64.urlsafe_b64decode(public + "=" * (-len(public) % 4))
    assert len(raw) == 65
    assert raw[0] == 4


def test_private_key_is_in_no_repr(state):
    keys = VapidKeys(state / keys_module.VAPID_NAME)
    pem = keys.private_pem().decode()
    body = pem.split("-----")[2].strip().replace("\n", "")[:20]
    assert body not in repr(keys)
    assert "PRIVATE" not in repr(keys)
    assert "PRIVATE" not in repr(PushService(keys, SubscriptionStore(state / "s.json"), SUBJECT))


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        json.dumps({"version": 9, "private_pem": "x"}),
        json.dumps({"version": 1, "private_pem": "no key"}),
    ],
)
def test_a_foreign_or_corrupt_key_file_is_moved_aside(state, content):
    path = state / keys_module.VAPID_NAME
    state.mkdir()
    path.write_text(content)
    keys = VapidKeys(path)
    assert keys.ok
    assert keys.regenerated
    assert (state / f"{keys_module.VAPID_NAME}.unreadable").read_text() == content
    assert mode(path) == 0o600


def test_a_key_that_cannot_be_saved_is_a_value(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    keys = VapidKeys(blocker / keys_module.VAPID_NAME)
    assert not keys.ok
    assert keys.save_failures == 1
    assert keys.public_key() is None


# -- the subscriptions --------------------------------------------------------------------
def test_a_subscription_is_kept_across_a_restart_at_0600(state):
    path = state / subs_module.SUBSCRIPTIONS_NAME
    sub = subscription()
    assert SubscriptionStore(path).add(sub).ok
    assert mode(path) == 0o600
    assert [s.endpoint for s in SubscriptionStore(path).all()] == [sub["endpoint"]]


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://push.example.test/x",
        "https://127.0.0.1/x",
        "https://[::1]/x",
        "https://localhost/x",
        "https://user:secret@push.example.test/x",
        "ftp://push.example.test/x",
        "https://push.example.test/x#frag",
        "https:///x",
        "",
        None,
        7,
        "https://push.example.test:notaport/x",
    ],
)
def test_an_endpoint_that_is_not_a_named_https_address_is_refused(state, endpoint):
    store = SubscriptionStore(state / "s.json")
    result = store.add({"endpoint": endpoint, "keys": browser_keys()})
    assert not result.ok
    assert result.refusal == subs_module.REFUSE_ENDPOINT
    assert store.all() == []


@pytest.mark.parametrize(
    "keys",
    [
        None,
        {},
        {"p256dh": "ok"},
        {"p256dh": "ok", "auth": 5},
        {"p256dh": "no spaces", "auth": "ok"},
    ],
)
def test_keys_of_the_wrong_shape_are_refused(state, keys):
    result = SubscriptionStore(state / "s.json").add({"endpoint": ENDPOINT, "keys": keys})
    assert result.refusal == subs_module.REFUSE_KEYS


def test_a_refusal_and_a_view_never_carry_the_endpoint(state):
    store = SubscriptionStore(state / "s.json")
    sub = subscription()
    result = store.add(sub)
    shown = repr(result) + repr(store.all()) + json.dumps(store.views())
    assert sub["endpoint"] not in shown
    assert sub["keys"]["auth"] not in shown
    assert store.views()[0]["host"] == HOST
    refused = store.add({"endpoint": "http://" + HOST + "/secret-path", "keys": sub["keys"]})
    assert "secret-path" not in repr(refused)


def test_the_same_endpoint_is_one_subscription_and_the_cap_holds(state):
    store = SubscriptionStore(state / "s.json")
    store.add(subscription("a"))
    store.add(subscription("a"))
    assert len(store.all()) == 1
    for n in range(subs_module.MAX_SUBSCRIPTIONS):
        store.add(subscription(f"n{n}"))
    assert len(store.all()) == subs_module.MAX_SUBSCRIPTIONS
    assert store.add(subscription("one-more")).refusal == subs_module.REFUSE_FULL


def test_remove_by_endpoint(state):
    store = SubscriptionStore(state / "s.json")
    sub = subscription()
    store.add(sub)
    assert store.remove(sub["endpoint"])
    assert not store.remove(sub["endpoint"])
    assert SubscriptionStore(state / "s.json").all() == []


def test_a_failed_save_keeps_the_memory_as_it_was(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    store = SubscriptionStore(blocker / "s.json")
    assert store.add(subscription()).refusal == subs_module.REFUSE_SAVE
    assert store.all() == []
    assert store.save_failures == 1


def test_a_damaged_subscription_file_is_moved_aside(state):
    path = state / subs_module.SUBSCRIPTIONS_NAME
    state.mkdir()
    path.write_text("{broken")
    store = SubscriptionStore(path)
    assert store.all() == []
    assert store.unreadable == 1
    assert Path(f"{path}.unreadable").exists()


def test_an_invalid_record_in_the_file_is_dropped(state):
    path = state / subs_module.SUBSCRIPTIONS_NAME
    state.mkdir()
    good = {**subscription(), "added_at": 1.0}
    bad = {"endpoint": "http://" + HOST + "/x", "keys": browser_keys(), "added_at": 1.0}
    path.write_text(json.dumps({"version": 1, "subscriptions": [good, bad, 5, {"added_at": 1}]}))
    assert [s.endpoint for s in SubscriptionStore(path).all()] == [good["endpoint"]]


# -- the payload and the send -------------------------------------------------------------
@pytest.mark.parametrize("level", ["normal", "urgent"])
def test_the_payload_is_the_level_and_a_count_and_nothing_else(state, level):
    service, fake = make(state)
    service.subscribe(subscription())
    result = service.notify(level, 3)
    assert result.sent == 1
    info, payload, subject, urgency = fake.calls[0]
    assert json.loads(payload) == {"level": level, "count": 3}
    assert list(json.loads(payload)) == ["count", "level"]
    assert subject == SUBJECT
    assert urgency == ("high" if level == "urgent" else "normal")
    assert info["endpoint"].startswith(ENDPOINT)


def test_notify_takes_no_text_so_none_can_leave(state):
    import inspect

    assert list(inspect.signature(PushService.notify).parameters) == ["self", "level", "count"]
    assert service_module.payload_for("urgent", 2) == '{"count":2,"level":"urgent"}'


def test_a_quiet_arrival_sends_nothing(state):
    service, fake = make(state)
    service.subscribe(subscription())
    result = service.notify("quiet", 4)
    assert result.skipped == service_module.SKIP_QUIET
    assert fake.calls == []
    assert service.skipped_total == 1


@pytest.mark.parametrize(
    ("level", "count", "reason"),
    [
        ("loud", 1, service_module.SKIP_LEVEL),
        (None, 1, service_module.SKIP_LEVEL),
        ("urgent", 0, service_module.SKIP_COUNT),
        ("urgent", True, service_module.SKIP_COUNT),
        ("urgent", "2", service_module.SKIP_COUNT),
    ],
)
def test_a_bad_level_or_count_sends_nothing(state, level, count, reason):
    service, fake = make(state)
    service.subscribe(subscription())
    assert service.notify(level, count).skipped == reason
    assert fake.calls == []


@pytest.mark.parametrize(
    "subject", ["", "gwen.example.test", "http://gwen.example.test", None, "mailto:"]
)
def test_a_bad_subject_sends_nothing(state, subject):
    service, fake = make(state, subject=subject)
    service.subscribe(subscription())
    assert service.notify("urgent", 1).skipped == service_module.SKIP_SUBJECT
    assert fake.calls == []


def test_a_mailto_subject_is_accepted(state):
    service, fake = make(state, subject="mailto:owner@example.test")
    service.subscribe(subscription())
    assert service.notify("normal", 1).sent == 1


def test_no_subscription_means_no_send(state):
    service, fake = make(state)
    assert service.notify("urgent", 1).skipped == service_module.SKIP_NONE


def test_a_missing_key_sends_nothing(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    service = PushService.open(blocker, SUBJECT, FakeSender())
    assert service.notify("urgent", 1).skipped == service_module.SKIP_KEY


def test_a_large_count_is_capped(state):
    service, fake = make(state)
    service.subscribe(subscription())
    service.notify("normal", 10**9)
    assert json.loads(fake.calls[0][1])["count"] == service_module.MAX_COUNT


@pytest.mark.parametrize("status", [404, 410])
def test_a_subscription_the_service_reports_gone_is_removed(state, status):
    gone, kept = subscription("gone"), subscription("kept")
    service, fake = make(state, FakeSender({gone["endpoint"]: status}))
    service.subscribe(gone)
    service.subscribe(kept)
    result = service.notify("urgent", 1)
    assert (result.sent, result.removed, result.failed) == (1, 1, 0)
    assert [s.endpoint for s in service.subscriptions.all()] == [kept["endpoint"]]
    assert service.removed_total == 1


@pytest.mark.parametrize("status", [None, 400, 429, 500, 503])
def test_other_failures_are_counted_and_the_subscription_stays(state, status):
    sub = subscription()
    service, _ = make(state, FakeSender({sub["endpoint"]: status}))
    service.subscribe(sub)
    result = service.notify("urgent", 1)
    assert (result.sent, result.failed, result.removed) == (0, 1, 0)
    assert len(service.subscriptions.all()) == 1
    assert service.failed_total == 1


def test_a_new_key_drops_subscriptions_made_against_the_old_one(state):
    first, _ = make(state)
    first.subscribe(subscription())
    (state / keys_module.VAPID_NAME).write_text("damaged")
    again, _ = make(state)
    assert again.keys.regenerated
    assert again.subscriptions.all() == []


def test_the_page_gets_the_public_key(state):
    service, _ = make(state)
    assert service.public_key() == service.keys.public_key()


def test_one_request_goes_to_the_endpoint_and_a_410_removes_it(state, monkeypatch):
    service, posts = real_service(state, monkeypatch, 410)
    sub = subscription()
    service.subscribe(sub)
    result = service.notify("urgent", 2)
    assert len(posts) == 1
    assert posts[0][0] == (sub["endpoint"],)
    assert posts[0][1]["timeout"] == SEND_TIMEOUT_S
    assert posts[0][1]["headers"]["Urgency"] == "high"
    assert result.removed == 1
    assert service.subscriptions.all() == []
