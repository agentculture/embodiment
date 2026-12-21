"""Shared helpers for the ``test_arrivals_default`` parts."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from embodiment.arrivals import default as df
from embodiment.arrivals import store as st
from tests.test_arrivals_inlet import Host, Rig

CONV_ID = "conversation_id"

EXISTS = "exists"

LIVE = "live"

LIVE_ID = "conv-live"

K_DEFAULT = "default"

MISSING = "conv-nobody-has"

OTHER = "conv-other"


def default_rig(tmp_path: Path, host: Any = None) -> Rig:
    """A rig whose inlet keeps its default in the state file under *tmp_path*."""
    return Rig(tmp_path, host=host, default=df.DefaultConversation(tmp_path / df.DEFAULT_NAME))


def conv_of(rig: Rig, event_id: str) -> str:
    return rig.store.get(st.relay_key(event_id))[CONV_ID]


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return default_rig(tmp_path)


class SlowHost(Host):
    """A host whose existence check takes a moment, so two events overlap."""

    def conversation_exists(self, conversation_id: str) -> bool:
        time.sleep(0.01)
        return super().conversation_exists(conversation_id)


def with_live(rig: Rig, live: Any = LIVE_ID) -> Rig:
    """*rig*'s daemon has a live conversation (its id *live*, or none when None)."""
    rig.host.live = live
    if live is not None:
        rig.host.existing.add(live)
    return rig
