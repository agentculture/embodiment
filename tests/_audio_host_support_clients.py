"""Shared fakes, helpers and fixtures for the ``test_audio_host`` parts (moved unchanged)."""

from __future__ import annotations

import json
import subprocess  # nosec B404 - test-only, fixed argv, real small Python children
import threading

from tests._audio_host_support import FakePwDumpState, _pw_device_nodes

# ---------------------------------------------------------------------------
# round 9 finding 1: identifying OUR child's stream node via client.id ->
# Client pipewire.sec.pid, not just an application.name match — measured
# live, a bare pw-play sets NEITHER pid field on its own Stream node, only
# on the Client object that owns it.
# ---------------------------------------------------------------------------


class ClientPidState(FakePwDumpState):
    """Streams carry NO ``application.process.id`` of their own (the
    production shape on the real box) — only a ``client.id`` pointing at a
    ``PipeWire:Interface:Client`` object that carries the real pid via
    ``pipewire.sec.pid``. *foreign* optionally adds a SECOND, unrelated
    pw-play Stream node ahead of ours in the dump (to prove ordering alone
    cannot pick the wrong one): ``"resolvable"`` gives it its own genuine
    (wrong) client pid, ``"no_pid"`` gives it no pid anywhere at all — and in
    that same mode, OUR own stream is ALSO given no resolvable pid anywhere,
    so neither candidate can be picked by anything but a (now-ambiguous)
    name match.
    """

    def __init__(self, *, foreign: str | None = None, **kwargs):
        super().__init__(**kwargs)
        self.foreign = foreign

    def dump_json(self) -> bytes | None:
        if not self.resolvable:
            return None
        objs = list(_pw_device_nodes())
        next_id = self._next_id

        if self.foreign is not None:
            foreign_stream_id = next_id
            next_id += 1
            foreign_client_id = None
            if self.foreign == "resolvable":
                foreign_client_id = next_id
                next_id += 1
                objs.append(
                    {
                        "id": foreign_client_id,
                        "type": "PipeWire:Interface:Client",
                        "info": {
                            "props": {
                                "pipewire.sec.pid": 999999,  # unrelated to any real pid
                                "application.name": "pw-play",
                            }
                        },
                    }
                )
            objs.append(
                {
                    "id": foreign_stream_id,
                    "type": "PipeWire:Interface:Node",
                    "info": {
                        "props": {
                            "media.class": "Stream/Output/Audio",
                            "application.name": "pw-play",
                            "node.name": f"foreign-{foreign_stream_id}",
                            **({"client.id": foreign_client_id} if foreign_client_id else {}),
                        }
                    },
                }
            )

        for stream in self._streams:
            stream_id = next_id
            next_id += 1
            client_id = None
            if self.foreign != "no_pid":
                client_id = next_id
                next_id += 1
                objs.append(
                    {
                        "id": client_id,
                        "type": "PipeWire:Interface:Client",
                        "info": {
                            "props": {
                                "pipewire.sec.pid": stream["pid"],
                                "application.name": (
                                    "pw-play"
                                    if stream["media_class"] == "Stream/Output/Audio"
                                    else "pw-record"
                                ),
                            }
                        },
                    }
                )
            objs.append(
                {
                    "id": stream_id,
                    "type": "PipeWire:Interface:Node",
                    "info": {
                        "props": {
                            "media.class": stream["media_class"],
                            "application.name": (
                                "pw-play"
                                if stream["media_class"] == "Stream/Output/Audio"
                                else "pw-record"
                            ),
                            "node.name": f"stream-{stream_id}",
                            **({"client.id": client_id} if client_id is not None else {}),
                            # deliberately NO application.process.id here —
                            # the production shape measured live.
                        }
                    },
                }
            )
            if stream["linked_to"] is not None:
                link_id = next_id
                next_id += 1
                if stream["media_class"] == "Stream/Output/Audio":
                    out_id, in_id = stream_id, stream["linked_to"]
                else:
                    out_id, in_id = stream["linked_to"], stream_id
                objs.append(
                    {
                        "id": link_id,
                        "type": "PipeWire:Interface:Link",
                        "info": {"output-node-id": out_id, "input-node-id": in_id},
                    }
                )
        self._next_id = next_id
        return json.dumps(objs).encode("utf-8")


# ---------------------------------------------------------------------------
# round 10: a name match must never fire on an UNSETTLED dump — the
# coordinator's live probe caught a foreign pw-play (already running,
# targeting the HDMI sink) fooling the FIRST poll, before our own stream
# node had even appeared, non-deterministically (fixtures mirror the shape
# of scratchpad/pwdump_live.json: a Client object + a Stream node whose
# pid is reachable only via that Client's client.id).
# ---------------------------------------------------------------------------


def _client_obj(obj_id: int, pid: int, name: str = "pw-play") -> dict:
    return {
        "id": obj_id,
        "type": "PipeWire:Interface:Client",
        "info": {"props": {"pipewire.sec.pid": pid, "application.name": name}},
    }


def _stream_node_obj(
    obj_id: int,
    *,
    client_id: int | None = None,
    name: str = "pw-play",
    media_class: str = "Stream/Output/Audio",
) -> dict:
    props: dict[str, object] = {
        "media.class": media_class,
        "application.name": name,
        "node.name": f"n{obj_id}",
    }
    if client_id is not None:
        props["client.id"] = client_id
    return {"id": obj_id, "type": "PipeWire:Interface:Node", "info": {"props": props}}


class _BlockingStdin:
    """A player stdin whose ``write`` parks until the test releases it, then
    behaves like a pipe that was closed underneath the writer: the flush
    raises. Models the window between the writer reading ``proc`` under the
    lock and its write landing, during which ``stop_playback()`` ran."""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.closed = False

    def write(self, data: bytes) -> int:
        self.entered.set()
        self.release.wait(timeout=5.0)
        if self.closed:
            raise ValueError("write to closed file")
        return len(data)

    def flush(self) -> None:
        if self.closed:
            raise ValueError("flush of closed file")

    def close(self) -> None:
        self.closed = True


class _StubPlayer:
    """A Popen-shaped player that never reads: alive until killed."""

    def __init__(self) -> None:
        self.stdin = _BlockingStdin()
        self.stdout = None
        self.stderr = None
        self.pid = -1
        self.returncode: int | None = None

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        if self.returncode is None:
            raise subprocess.TimeoutExpired(cmd="stub", timeout=timeout or 0.0)
        return self.returncode

    def kill(self) -> None:
        self.returncode = -9

    def terminate(self) -> None:
        self.returncode = -15
