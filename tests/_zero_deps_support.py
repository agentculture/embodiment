"""Shared helpers of the ``test_zero_deps`` parts."""

from __future__ import annotations

import subprocess
import sys
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# THE APPROVED SET — edit only as a deliberate, recorded decision
# ---------------------------------------------------------------------------

#: Exactly what ``pip install embodiment`` is approved to pull, with what each
#: entry actually costs. Approved under deviation d2; the rationale lives in
#: ``pyproject.toml``'s comment block and in CHANGELOG.md.
_APPROVED_DEPENDENCIES: dict[str, str] = {
    # -> data-refinery-cli[store] -> neo4j + pymongo. A graph driver and a
    #    Mongo driver land in every host, even though the default `files`
    #    backend uses neither.
    "eidetic-cli>=0.12": "pulls data-refinery-cli[store] -> neo4j + pymongo",
    # -> numpy + httpx (and httpx's own anyio/certifi/httpcore/idna).
    "coherence-cli>=0.6": "pulls numpy + httpx",
    # -> paho-mqtt. `embodiment/events/__init__.py` ships and is the consumer, but it
    #    imports `events_cli` LAZILY (inside the emit path), so paho-mqtt stays
    #    out of the measured top-level import set below.
    "events-cli>=0.10": "pulls paho-mqtt",
    # -> nothing. websockets declares zero Requires-Dist entries (17.1), so it is
    #    one package in every host. Approved for the realtime redesign (plan task
    #    t3): the lobes `/v1/realtime` client and the daemon's inbound endpoint.
    #    No module imports it yet, so it is absent from the runtime set below;
    #    the task that adds the first import (t6) adds it there, with an owner.
    "websockets>=15": "pulls nothing (zero Requires-Dist)",
    # Web push (D5 task t12), owner-approved 2026-12-12 "as needed", one of the two.
    # -> py-vapid, http-ece, requests (urllib3, charset-normalizer; certifi and idna
    #    were already here via httpx) and aiohttp (aiohappyeyeballs, aiosignal, attrs,
    #    frozenlist, multidict, propcache, yarl). aiohttp is a compiled async HTTP
    #    stack that embodiment's one synchronous send never uses; pywebpush imports it
    #    at its own import time, so embodiment imports pywebpush lazily, inside the sender.
    "pywebpush>=2": "pulls py-vapid, http-ece, requests and aiohttp (see _PUSH_CLOSURE)",
    # -> cffi (pycparser). Compiled; signs the VAPID token and makes the key.
    "cryptography>=43": "pulls cffi (pycparser)",
}


#: The whole install closure of the two web push dependencies, read from ``uv.lock`` by
#: :func:`test_the_web_push_closure_is_the_approved_one`. Which of the two pulls each in:
#: pywebpush -> aiohttp (aiohappyeyeballs, aiosignal, attrs, frozenlist, multidict,
#: propcache, yarl), http-ece, py-vapid, requests (certifi, charset-normalizer, idna,
#: urllib3), cryptography; cryptography -> cffi (pycparser). certifi and idna were
#: already installed through httpx, and typing-extensions (pulled by aiohttp and
#: cryptography) is a pure-Python single file; the other 17 (the two and 15 transitive) are new
#: with this task.
_PUSH_CLOSURE: frozenset[str] = frozenset(
    {
        "pywebpush", "cryptography", "aiohttp", "aiohappyeyeballs", "aiosignal", "attrs",
        "frozenlist", "multidict", "propcache", "yarl", "http-ece", "py-vapid", "requests",
        "certifi", "charset-normalizer", "idna", "urllib3", "cffi", "pycparser",
        "typing-extensions",
    }
)  # fmt: skip


#: Optional extras, pinned as exactly as the base set and for the same reason:
#: an extra is still a supply-chain decision, it is just one a host opts into.
#: Extras are NEVER imported at module scope by anything in the package, so they
#: cannot appear in the runtime-import set; the consumer imports lazily and
#: degrades to a recorded state when the extra is missing.
#:
#: Empty: deviation d4 (round 4 of plan task t7) withdrew the `audio` extra
#: (`sounddevice>=0.5`) — embodiment/audio/host/__init__.py drives the microphone and
#: speaker as subprocesses (`pw-record`/`pw-play`/`arecord`/`aplay`, found via
#: `shutil.which` at runtime) instead of an in-process PortAudio binding, so
#: there is no Python package left to pin here.
_APPROVED_EXTRAS: dict[str, dict[str, str]] = {}


#: Packages that must never be a dependency, in any form. `lobes-cli` is the
#: gateway embodiment talks to; it is reached over the network and its modules
#: are coupled to its own server machinery. Importing it would also drag its
#: `realtime` extra (torch, fastapi, silero-vad) toward every host.
_FORBIDDEN_DISTRIBUTIONS: frozenset[str] = frozenset({"lobes-cli", "lobes"})


#: Third-party top-level modules that importing **every** embodiment module
#: introduces. Measured, not guessed — see :func:`_measure_runtime_imports`.
#:
#: Note what is deliberately ABSENT: ``neo4j``, ``pymongo`` and ``paho`` are
#: *installed* by the approved dependencies but never *imported* at module scope
#: (data-refinery resolves its store backends lazily, and nothing here touches
#: events at import time). ``docker`` and ``requests`` left the install set
#: entirely when ``headspace-cli`` was removed with its only consumer, the
#: archived ``workspace.py`` (the realtime redesign's archive, plan task t1).
#: Install footprint and import footprint are different
#: costs and this file measures both separately — do not "fix" one to match
#: the other.
_REQUIRED_RUNTIME_IMPORTS: frozenset[str] = frozenset(
    {
        "coherence",  # the assess engine
        "data_refinery",  # eidetic's storage substrate
        "eidetic",  # the memory store
        "httpx",  # coherence's embedding client
        "idna",  # hard dependency of httpx._urls
        "numpy",  # coherence's scoring
    }
)


#: Which embodiment module each required runtime import is attributable to.
#: One cost, one address today: d2's continuity seam. A
#: required import owned by nothing would mean the package pays for something no
#: identified module asked for, so the two tests below check this map against
#: the pinned set *and* against a real measurement.
_IMPORT_OWNERS: dict[str, frozenset[str]] = {
    "embodiment.continuity": frozenset(
        {"coherence", "data_refinery", "eidetic", "httpx", "idna", "numpy"}
    ),
}


#: Modules that arrive only because httpx opportunistically imports its own
#: optional ``cli`` extra when it happens to be installed::
#:
#:     try:
#:         from ._main import main      # httpx/__init__.py
#:     except ImportError:
#:         ...
#:
#: They are present in this repo's dev environment (``rich``/``pygments`` come
#: via the dev toolchain) and absent from a bare production install. They are
#: enumerated rather than waved through: an unlisted module still fails. They
#: are kept in a separate tier only because their presence is decided by a
#: third party's optional extra, not by anything embodiment declares — so
#: pinning them as *required* would fail for a reason that has nothing to do
#: with this package's dependency posture.
_INCIDENTAL_RUNTIME_IMPORTS: frozenset[str] = frozenset({"click", "pygments", "rich"})


# Import-system builtins and packaging artifacts — never third party.
_KNOWN_IMPORT_BUILTINS = frozenset(
    {
        "importlib",
        "importlib_metadata",
        "pip",
        "pkg_resources",
        "__main__",
        "site",
        "sitecustomize",
        "usercustomize",
    }
)


# ---------------------------------------------------------------------------
# discovery + measurement
# ---------------------------------------------------------------------------


def _discover_embodiment_modules() -> list[str]:
    """Dynamically discover every module in the embodiment package.

    Returns fully-qualified names (e.g. ``embodiment.cli``). Kept dynamic so a
    module added by a future task is covered by these guards automatically,
    rather than escaping a hardcoded list that silently goes stale.
    """
    package_root = REPO_ROOT / "embodiment"
    assert package_root.is_dir(), f"embodiment package not found at {package_root}"

    modules = ["embodiment"]
    for py_file in sorted(package_root.rglob("*.py")):
        if "__pycache__" in py_file.parts:
            continue
        parts = py_file.relative_to(package_root).parts
        if parts[-1] == "__init__.py":
            if len(parts) > 1:
                modules.append("embodiment." + ".".join(parts[:-1]))
        else:
            modules.append("embodiment." + ".".join(parts[:-1] + (parts[-1][:-3],)))
    return sorted(set(modules))


# Run in a *clean* interpreter. Diffing ``sys.modules`` inside the pytest
# process would measure whatever pytest, its plugins and previously-run tests
# already dragged in — making the result depend on test ordering and on which
# xdist worker happened to run first. A subprocess makes the measurement a
# property of the package instead of a property of the run.
_PROBE = """
import importlib, json, sys

before = set(sys.modules)
for name in {modules!r}:
    importlib.import_module(name)
new = {{n.split(".")[0] for n in set(sys.modules) - before if n}}
print(json.dumps(sorted(
    n for n in new
    if n not in sys.stdlib_module_names
    and not n.startswith("embodiment")
    and not n.startswith("_")
    and n not in {builtins!r}
)))
"""


def _measure_runtime_imports(modules: list[str]) -> set[str]:
    """Import *modules* in a fresh interpreter; return the third-party top-levels."""
    import json

    proc = subprocess.run(  # nosec B603 - fixed argv, shell=False, no user input
        [
            sys.executable,
            "-c",
            _PROBE.format(modules=modules, builtins=set(_KNOWN_IMPORT_BUILTINS)),
        ],
        capture_output=True,
        text=True,
        check=True,
        cwd=REPO_ROOT,
    )
    return set(json.loads(proc.stdout))


def _declared_dependencies() -> list[str]:
    with open(REPO_ROOT / "pyproject.toml", "rb") as handle:
        data = tomllib.load(handle)
    return data.get("project", {}).get("dependencies", [])


def _gate_message(
    *, subject: str, added: set[str], removed: set[str], costs: dict[str, str], remedy: str
) -> str:
    """Build the failure message. **This message is the point of the file.**

    Someone hits this in CI without having read the test. It has to tell them
    exactly what approval is being requested, what it costs, and what to do —
    including that updating the pin is itself the act of approving.
    """
    lines = [
        "",
        "=" * 72,
        f"DEPENDENCY GATE — human approval required ({subject})",
        "=" * 72,
        "",
    ]
    if added:
        lines.append("  ADDED — present now, never approved:")
        for name in sorted(added):
            cost = costs.get(name)
            lines.append(f"    + {name}" + (f"   [cost: {cost}]" if cost else ""))
        lines.append("")
    if removed:
        lines.append("  REMOVED — approved before, gone now:")
        for name in sorted(removed):
            cost = costs.get(name)
            lines.append(f"    - {name}" + (f"   [was: {cost}]" if cost else ""))
        lines.append("")
    lines += [
        "embodiment is a library that host apps import, so everything here is",
        "also a dependency of every host that adopts it. That is why each entry",
        "is pinned by hand instead of allow-listed by pattern.",
        "",
        "A REMOVAL is not automatically good news: it means either a capability",
        "was dropped, or a pin was edited to turn a red test green. Both want a",
        "human to look.",
        "",
        "To proceed:",
        remedy,
        "",
        "Updating the pinned set IS the approval. Do not update it merely to",
        "make this test pass — record the reason first.",
        "=" * 72,
    ]
    return "\n".join(lines)
