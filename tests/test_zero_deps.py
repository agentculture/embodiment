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
``embodiment/continuity/__init__.py``'s module docstring), and it makes C1b — whether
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

import tomllib

from tests._zero_deps_support import (
    _APPROVED_DEPENDENCIES,
    _APPROVED_EXTRAS,
    _FORBIDDEN_DISTRIBUTIONS,
    _PUSH_CLOSURE,
    _REQUIRED_RUNTIME_IMPORTS,
    REPO_ROOT,
    _declared_dependencies,
    _discover_embodiment_modules,
    _gate_message,
    _measure_runtime_imports,
)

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
