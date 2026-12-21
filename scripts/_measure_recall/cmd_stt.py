"""``stt`` and ``senses``: transcription and chat latency (``scripts/measure-recall.py``)."""

from __future__ import annotations

import argparse
import json
import statistics
import struct
import time
import urllib.request
import uuid
from pathlib import Path

from _measure_recall.common import PCM_RATE, gateway_key, latency_summary, load_labels, percentile

from embodiment.daemon.app import http_complete
from embodiment.voice import VoiceConfig, http_synthesize


def wav_bytes(pcm: bytes, rate: int = PCM_RATE) -> bytes:
    header = b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt "
    header += struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16) + b"data"
    return header + struct.pack("<I", len(pcm)) + pcm


def multipart(fields: dict[str, str], name: str, data: bytes) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    body = b""
    for key, value in fields.items():
        head = f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n'
        body += f"{head}{value}\r\n".encode()
    body += (
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
            f"Content-Type: audio/wav\r\n\r\n"
        ).encode()
        + data
        + f"\r\n--{boundary}--\r\n".encode()
    )
    return body, f"multipart/form-data; boundary={boundary}"


def transcribe(gateway: str, role: str, wav: bytes) -> float:
    body, ctype = multipart({"model": role}, "clip.wav", wav)
    request = urllib.request.Request(  # noqa: S310 - operator-supplied http(s) gateway
        gateway.rstrip("/") + "/v1/audio/transcriptions",
        data=body,
        headers={"Content-Type": ctype, "Authorization": f"Bearer {gateway_key()}"},
        method="POST",
    )
    started = time.monotonic()
    with urllib.request.urlopen(request, timeout=120) as response:  # noqa: S310  # nosec B310
        response.read()
    return time.monotonic() - started


def cmd_stt(args: argparse.Namespace) -> int:
    out = Path(args.out)
    _, unrelated_q = load_labels(out)
    config = VoiceConfig(gateway_url=args.gateway, api_key=gateway_key())
    clips: list[tuple[float, float]] = []  # (audio seconds, transcription seconds)
    errors = 0
    sentences = unrelated_q[: args.sentences]
    pcms = []
    for text in sentences:
        try:
            pcms.append(http_synthesize(text, config))
        except Exception as exc:  # noqa: BLE001
            errors += 1
            print("synthesis failed:", type(exc).__name__)
    for group in (1, 2, 4):
        for start in range(0, len(pcms) - group + 1, group):
            pcm = b"".join(pcms[start : start + group])
            seconds = len(pcm) / 2 / PCM_RATE
            try:
                clips.append((seconds, transcribe(args.gateway, args.stt_role, wav_bytes(pcm))))
            except Exception as exc:  # noqa: BLE001
                errors += 1
                print("transcription failed:", type(exc).__name__)
    ratio = [t / s for s, t in clips if s > 0]
    result = {
        "n_clips": len(clips),
        "errors": errors,
        "audio_seconds": latency_summary([s * 1000 for s, _ in clips]),
        "transcribe_ms": latency_summary([t * 1000 for _, t in clips]),
        "seconds_per_audio_second": {
            "median": round(statistics.median(ratio), 3) if ratio else None,
            "p90": round(percentile(ratio, 0.9), 3) if ratio else None,
            "max": round(max(ratio), 3) if ratio else None,
        },
    }
    (out / "results-stt.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(json.dumps(result, indent=1))
    return 0


def cmd_senses(args: argparse.Namespace) -> int:
    out = Path(args.out)
    _, unrelated_q = load_labels(out)
    ms, errors = [], 0
    for text in (unrelated_q * 3)[: args.n]:
        started = time.monotonic()
        try:
            http_complete(
                [{"role": "user", "content": text}],
                api_key=gateway_key(),
                gateway_url=args.gateway,
                role=args.role,
                max_tokens=args.max_tokens,
                deadline=120.0,
            )
            ms.append((time.monotonic() - started) * 1000)
        except Exception as exc:  # noqa: BLE001
            errors += 1
            print("completion failed:", type(exc).__name__)
    result = {
        "role": args.role,
        "max_tokens": args.max_tokens,
        "errors": errors,
        **latency_summary(ms),
    }
    (out / "results-senses.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(json.dumps(result, indent=1))
    return 0


# ------------------------------------------------------------------------------ main
