"""The dependency gate: runtime imports (split from ``test_zero_deps.py``)."""

from __future__ import annotations

from tests._zero_deps_support import (
    _IMPORT_OWNERS,
    _INCIDENTAL_RUNTIME_IMPORTS,
    _REQUIRED_RUNTIME_IMPORTS,
    _discover_embodiment_modules,
    _gate_message,
    _measure_runtime_imports,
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
