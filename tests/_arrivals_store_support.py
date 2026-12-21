"""Shared helpers for the ``test_arrivals_store`` parts."""

from __future__ import annotations

from embodiment.arrivals import store as st

DAY = 24 * 3600.0

START = 10_000_000.0

RELAY_SOURCE = "relay"

RUN_ID = "run-1"

#: The store's key of the relayed event "e1" (the helper below relays by default).
E1 = st.relay_key("e1")


class Clock:
    def __init__(self, t=START):
        self.t = t

    def __call__(self):
        return self.t


def make(tmp_path, clock=None, known=(), **kw):
    return st.ArrivalStore(
        tmp_path / st.ARRIVALS_NAME,
        clock or Clock(),
        run_known=lambda rid: rid in known,
        **kw,
    )


def add(s, event_id="e1", at=START, **kw):
    args = {"level": st.NORMAL, "source": RELAY_SOURCE, "text": "hello"}
    args.update(kw)
    return s.add(event_id, at=at, **args)


def _write_count(s, monkeypatch):
    writes = []
    real = s._save
    monkeypatch.setattr(s, "_save", lambda arrivals: writes.append(1) or real(arrivals))
    return writes


# -- what the count cap prunes first (review of t18, finding 5) -------------------------


def _run_arrival(s, event_id, run_id=RUN_ID, at=START):
    return add(s, event_id=event_id, at=at, run_id=run_id, origin=st.ORIGIN_RUN, kind="question")


def _kept(s):
    return [a["arrival_id"] for a in s.list()]
