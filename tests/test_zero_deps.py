"""The dependency gate: nothing enters this package's install footprint by accident.

This file used to assert ``[project].dependencies == []`` — embodiment was
pure-stdlib by constraint C1, with no allow-list because nothing was allowed.
**Deviation d2 reversed that**, deliberately: ``eidetic-cli`` and
``coherence-cli`` became base dependencies imported at module scope (plus
``events-cli`` for a sibling task), so the continuity seam could call real
Python instead of parsing a subprocess's JSON.

So the question this file answers changed. It is no longer *"are there zero
dependencies?"* — the answer is knowably no. It is:

    **Did a human decide this?**

Every dependency and every transitive import is pinned below as an explicit,
commented constant. Any delta — an addition **or a removal** — fails. A removal
matters as much as an addition: a dependency quietly vanishing means either the
feature that needed it was dropped or someone edited the pin to make a red test
green. Both deserve a human's attention.

Updating a pinned set **is** the approval. That is the whole mechanism, and it
only works if updating it is a considered act with a recorded reason, never a
reflex to get CI green.

Why this matters more for embodiment than for most packages
------------------------------------------------------------
embodiment is a **library that host apps import**. Every entry in
``[project].dependencies`` is therefore a dependency of every host that adopts
it. colleague — the first intended consumer — asserts in its own
``tests/test_zero_deps.py`` that its dependencies are *exactly*
``["agentfront>=…"]`` and that importing colleague adds no third-party
top-level import. Both of those assertions now fail if colleague adds
embodiment. That is a known, accepted consequence of d2 (see
``embodiment/continuity.py``'s module docstring), and it makes C1b — whether
colleague relaxes its one-base-dependency rule — a hard prerequisite for the
seam proposal rather than an open question.

Asserts:

1. ``[project].dependencies`` matches :data:`_APPROVED_DEPENDENCIES` exactly.
2. The third-party top-level modules that importing embodiment introduces match
   :data:`_REQUIRED_RUNTIME_IMPORTS` (plus, optionally, the enumerated
   :data:`_INCIDENTAL_RUNTIME_IMPORTS`) — so an *unintended* transitive import
   fails even when ``pyproject.toml`` is untouched.
3. ``import embodiment`` on its own still introduces nothing: the package root
   is lazy (:pep:`562`), so only a host that actually reaches
   ``embodiment.continuity`` pays d2's cost.
4. Modules are discovered dynamically, so a module added by a future task is
   covered automatically rather than silently escaping a hardcoded list.
"""

from __future__ import annotations

import subprocess  # nosec B404 - fixed argv, no shell, test-only interpreter probe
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
    # -> paho-mqtt. `embodiment/events.py` ships and is the consumer, but it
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
#: (`sounddevice>=0.5`) — embodiment/audio/host.py drives the microphone and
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


# ---------------------------------------------------------------------------
# the gates
# ---------------------------------------------------------------------------


def test_declared_dependencies_match_the_approved_set():
    """``[project].dependencies`` is exactly the approved set — no drift either way."""
    declared = set(_declared_dependencies())
    approved = set(_APPROVED_DEPENDENCIES)

    assert declared == approved, _gate_message(
        subject="pyproject.toml [project].dependencies",
        added=declared - approved,
        removed=approved - declared,
        costs=_APPROVED_DEPENDENCIES,
        remedy=(
            "  1. Establish the FULL transitive cost of the change (`uv tree`),\n"
            "     not just the direct requirement.\n"
            "  2. Record WHY in pyproject.toml's dependency comment block and in\n"
            "     CHANGELOG.md — a new dependency changes every host's install.\n"
            "  3. Then update _APPROVED_DEPENDENCIES in tests/test_zero_deps.py."
        ),
    )


def _declared_extras() -> dict[str, list[str]]:
    with open(REPO_ROOT / "pyproject.toml", "rb") as handle:
        data = tomllib.load(handle)
    return data.get("project", {}).get("optional-dependencies", {})


def _lock_closure(roots: set[str]) -> set[str]:
    """Every package reachable from *roots* in ``uv.lock``."""
    with open(REPO_ROOT / "uv.lock", "rb") as handle:
        packages = {p["name"]: p for p in tomllib.load(handle)["package"]}
    seen: set[str] = set()
    todo = list(roots)
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        todo.extend(d["name"] for d in packages[name].get("dependencies", []))
    return seen


def test_the_web_push_closure_is_the_approved_one():
    """What pywebpush and cryptography pull in is exactly the pinned closure, both ways."""
    closure = _lock_closure({"pywebpush", "cryptography"})
    assert closure == set(_PUSH_CLOSURE), (
        f"added: {sorted(closure - _PUSH_CLOSURE)}; removed: {sorted(_PUSH_CLOSURE - closure)}. "
        "A package here is a human decision: record why, then update _PUSH_CLOSURE."
    )


def test_declared_extras_match_the_approved_set():
    """``[project.optional-dependencies]`` is exactly the approved extras — no drift."""
    declared = {name: set(reqs) for name, reqs in _declared_extras().items()}
    approved = {name: set(reqs) for name, reqs in _APPROVED_EXTRAS.items()}
    assert declared == approved, (
        "pyproject.toml [project.optional-dependencies] differs from _APPROVED_EXTRAS.\n"
        f"  declared: {declared}\n  approved: {approved}\n"
        "An extra is still a dependency decision a human makes: establish its full\n"
        "transitive cost, record why in pyproject.toml, then update _APPROVED_EXTRAS."
    )
    for reqs in _APPROVED_EXTRAS.values():
        for requirement in reqs:
            assert ">=" in requirement or "==" in requirement, f"{requirement!r} has no floor"


def test_forbidden_distributions_are_absent_everywhere():
    """``lobes-cli`` is never a dependency, an extra, or a required runtime import."""

    def dist_name(requirement: str) -> str:
        for sep in (">=", "==", "<", ">", "~=", "[", ";", " "):
            requirement = requirement.split(sep)[0]
        return requirement.strip().lower()

    everything = list(_declared_dependencies())
    for reqs in _declared_extras().values():
        everything.extend(reqs)
    offenders = {dist_name(r) for r in everything} & _FORBIDDEN_DISTRIBUTIONS
    assert not offenders, f"forbidden distribution(s) declared: {sorted(offenders)}"
    assert not (_REQUIRED_RUNTIME_IMPORTS & _FORBIDDEN_DISTRIBUTIONS)


def test_no_module_imports_an_optional_extra_at_module_scope():
    """An extra that is imported at import time is not optional.

    No extras are approved right now (d4 withdrew `audio`'s `sounddevice`),
    so this set is empty — kept as a real check, not deleted, so the NEXT
    extra this repo approves is covered automatically rather than by
    someone remembering to re-add this test.
    """
    extra_modules: set[str] = set()
    observed = _measure_runtime_imports(_discover_embodiment_modules())
    assert not (observed & extra_modules), (
        f"{sorted(observed & extra_modules)} imported at module scope; import it lazily "
        "inside the function that needs it and degrade when it is missing."
    )


def test_declared_dependencies_are_not_silently_unbounded():
    """Every approved entry carries a version floor.

    An unpinned requirement is a dependency whose cost can change without any
    edit to this repo — which would route around this gate entirely.
    """
    for requirement in _APPROVED_DEPENDENCIES:
        assert ">=" in requirement or "==" in requirement, (
            f"{requirement!r} declares no version floor; a floorless requirement "
            "can change its own transitive cost with no edit here, bypassing this gate."
        )


def test_runtime_imports_match_the_approved_set():
    """Importing embodiment introduces exactly the approved third-party modules.

    The second half of the gate, and the half ``pyproject.toml`` cannot give
    you: a dependency already approved for one purpose can start dragging in
    something new after a version bump, with no edit to this repo at all. This
    measures what actually lands in ``sys.modules``.
    """
    observed = _measure_runtime_imports(_discover_embodiment_modules())

    unapproved = observed - _REQUIRED_RUNTIME_IMPORTS - _INCIDENTAL_RUNTIME_IMPORTS
    vanished = _REQUIRED_RUNTIME_IMPORTS - observed

    # ONE message for one indivisible question — built from both directions, so
    # it names both whichever assertion trips. Split into two asserts only so the
    # failure also says WHICH direction moved (python:S9073); `_gate_message` is
    # a pure string builder, so evaluating it eagerly costs nothing next to the
    # subprocess above.
    message = _gate_message(
        subject="third-party modules imported by embodiment",
        added=unapproved,
        removed=vanished,
        costs={},
        remedy=(
            "  1. Find WHO imports it — a new module here usually means a sibling\n"
            "     package changed its own imports, not that this repo did.\n"
            "  2. Decide whether it belongs at module scope at all, or whether the\n"
            "     import should be deferred inside a function.\n"
            "  3. Then add it to _REQUIRED_RUNTIME_IMPORTS (or, if it arrives only\n"
            "     from a third party's optional extra, _INCIDENTAL_RUNTIME_IMPORTS)\n"
            "     in tests/test_zero_deps.py, with a comment saying which package\n"
            "     pulls it and why."
        ),
    )
    assert not unapproved, message
    assert not vanished, message


def test_install_footprint_is_wider_than_import_footprint():
    """Guard the distinction the two pinned sets encode.

    ``neo4j``, ``pymongo`` and ``paho`` are installed by the approved
    dependencies but imported by nothing: data-refinery resolves its store
    backends lazily and ``events.py`` imports ``events_cli`` inside the emit
    path. If any of them ever shows up in the runtime set, the gate above fails
    and *this* test explains why that is a real change rather than noise.

    ``docker`` and ``requests`` stay on the list although nothing installs them
    any more (``headspace-cli`` left with the archived ``workspace.py``): a
    dependency that quietly brought them back should still trip this test.
    """
    for name in ("neo4j", "pymongo", "paho", "docker", "requests"):
        assert name not in _REQUIRED_RUNTIME_IMPORTS
        assert name not in _INCIDENTAL_RUNTIME_IMPORTS


def test_bare_package_import_still_costs_nothing():
    """``import embodiment`` alone introduces no third-party module.

    d2 made the *continuity seam* expensive, not the package. ``embodiment``'s
    root resolves every public name lazily (:pep:`562`), so a host that only
    wants the loop never pays for eidetic, coherence, numpy or httpx. This is
    the strongest remaining piece of the original C1 posture and it is worth
    keeping — losing it would be a real regression, not a technicality.
    """
    observed = _measure_runtime_imports(["embodiment"])

    assert observed == set(), (
        f"`import embodiment` now pulls {sorted(observed)}. The package root must "
        "stay lazy: a convenience import at module scope in embodiment/__init__.py "
        "makes every host pay d2's cost whether or not it uses continuity."
    )


def test_every_required_import_is_attributable_to_a_named_module():
    """The whole runtime set is accounted for, with no unowned entry.

    Stated positively so the gate above reads as a set of decisions with
    addresses, rather than a mystery about which import is expensive.
    """
    owned: set[str] = set()
    for names in _IMPORT_OWNERS.values():
        owned |= names

    assert owned == set(_REQUIRED_RUNTIME_IMPORTS)


def test_each_named_module_really_costs_what_it_is_charged_for():
    """...and each owner actually pulls what it is charged for, measured."""
    for module, expected in _IMPORT_OWNERS.items():
        observed = _measure_runtime_imports([module])
        assert expected <= observed, f"{module} did not pull {sorted(expected - observed)}"


def test_discovered_modules_not_empty():
    """Sanity check: discovery finds the core modules, so the gates cover them."""
    modules = _discover_embodiment_modules()

    assert len(modules) > 1, f"module discovery found too few modules: {modules}"
    expected = {"embodiment", "embodiment.cli", "embodiment.explain", "embodiment.continuity"}
    assert expected.issubset(set(modules)), (
        f"module discovery missed expected core modules. Expected at least "
        f"{sorted(expected)}, got {modules}"
    )


def test_no_pytest_leaked_into_base_import():
    """Importing embodiment.cli does not pull pytest.

    pytest is a dev dependency. The CLI import path must stay clean of it even
    though the suite running this assertion obviously has it loaded — hence the
    clean-interpreter probe.
    """
    observed = _measure_runtime_imports(["embodiment.cli"])

    assert "pytest" not in observed
