"""Throwaway probe for D5 task t2: web push and a service worker behind the zone's proxy.

Never built, linted or shipped. It is its own tiny server (standard library) so the always-on
unit is not touched. Run it with pywebpush for this command only:

    uv run --with pywebpush python docs/live-test-results/2026-12-13-web-push-probe-raw/probe.py \
        --port PORT --state DIR --origin https://PUBLIC-HOST --sw-version 1

State (the throwaway VAPID key, the subscriptions, the log) lives in DIR, outside the
repository, with mode 0600. Nothing with content is ever pushed: the payload is a level, a
count and the worker's version.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import struct
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from py_vapid import Vapid02
from pywebpush import WebPushException, webpush

HERE = Path(__file__).parent
NO_STORE = "no-store, max-age=0"


def png(size: int, rgb: tuple[int, int, int]) -> bytes:
    """A solid square PNG, enough for a home screen icon."""
    row = b"\x00" + bytes(rgb) * size

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    head = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress(row * size)) + chunk(b"IEND", b"")


class State:
    def __init__(self, directory: Path) -> None:
        self.dir = directory
        self.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        self.key_path = self.dir / "vapid-private.pem"
        self.subs_path = self.dir / "subscriptions.json"
        self.log_path = self.dir / "log.ndjson"
        if not self.key_path.exists():
            vapid = Vapid02()
            vapid.generate_keys()
            vapid.save_key(str(self.key_path))
            os.chmod(self.key_path, 0o600)
        self.vapid = Vapid02.from_file(str(self.key_path))

    def public_key(self) -> str:
        raw = self.vapid.public_key.public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    def subs(self) -> list[dict]:
        if not self.subs_path.exists():
            return []
        return json.loads(self.subs_path.read_text())

    def add_sub(self, sub: dict) -> int:
        subs = [s for s in self.subs() if s.get("endpoint") != sub.get("endpoint")] + [sub]
        self.subs_path.write_text(json.dumps(subs))
        os.chmod(self.subs_path, 0o600)
        return len(subs)

    def log(self, what: str, **more: object) -> None:
        line = {"t": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "what": what, **more}
        with self.log_path.open("a") as out:
            out.write(json.dumps(line) + "\n")
        os.chmod(self.log_path, 0o600)
        print(json.dumps(line), flush=True)


def send_all(state: State, origin: str, sw_version: str, level: str) -> list[dict]:
    results = []
    payload = json.dumps({"level": level, "count": 1, "sw": sw_version})
    for sub in state.subs():
        host = sub["endpoint"].split("/")[2]
        try:
            answer = webpush(
                subscription_info=sub,
                data=payload,
                vapid_private_key=str(state.key_path),
                vapid_claims={"sub": origin},
                ttl=300,
                headers={"Urgency": "high" if level == "urgent" else "normal"},
            )
            results.append({"push_service": host, "status": answer.status_code})
        except WebPushException as err:
            status = err.response.status_code if err.response is not None else None
            body = err.response.text[:300] if err.response is not None else str(err)[:300]
            results.append({"push_service": host, "status": status, "error": body})
    state.log("push sent", level=level, results=results)
    return results


def handler_for(state: State, origin: str, sw_version: str):
    files = {
        "/": ("index.html", "text/html; charset=utf-8"),
        "/sw.js": ("sw.js", "text/javascript; charset=utf-8"),
        "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:  # the probe has its own log
            return

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", NO_STORE)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj: object) -> None:
            self._send(code, json.dumps(obj).encode(), "application/json")

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?")[0]
            seen = {"path": path, "cf_cache": self.headers.get("CF-Cache-Status"), "ua": (self.headers.get("User-Agent") or "")[:80]}
            if path in files:
                name, ctype = files[path]
                text = (HERE / name).read_text().replace("__SW_VERSION__", sw_version)
                state.log("served", **seen)
                self._send(200, text.encode(), ctype)
            elif path in ("/icon-192.png", "/icon-512.png", "/apple-touch-icon.png"):
                self._send(200, png(192 if "192" in path or "apple" in path else 512, (0, 104, 74)), "image/png")
            elif path == "/vapid":
                self._json(200, {"key": state.public_key(), "sw": sw_version})
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            if length > 16_384:
                self._json(413, {"error": "too large"})
                return
            body = json.loads(self.rfile.read(length) or b"{}")
            if self.path == "/subscribe":
                count = state.add_sub(body)
                state.log("subscribed", push_service=body.get("endpoint", "").split("/")[2:3], count=count)
                self._json(200, {"subscriptions": count})
            elif self.path == "/send":
                self._json(200, {"results": send_all(state, origin, sw_version, body.get("level", "urgent"))})
            elif self.path == "/note":
                state.log("page note", note=str(body.get("note", ""))[:300])
                self._json(200, {"ok": True})
            else:
                self._json(404, {"error": "not found"})

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--origin", required=True, help="the public https origin, used as the VAPID subject")
    parser.add_argument("--sw-version", default="1")
    args = parser.parse_args()
    state = State(args.state)
    state.log("probe started", port=args.port, sw=args.sw_version)
    ThreadingHTTPServer(("127.0.0.1", args.port), handler_for(state, args.origin, args.sw_version)).serve_forever()


if __name__ == "__main__":
    main()
