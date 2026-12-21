"""Part of the ``test_safe_reason`` suite: guard.

Split from ``tests/test_safe_reason.py``; helpers in ``tests/_safe_reason_support.py``.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from embodiment import safe_reason
from embodiment.safe_reason import describe_exception
from tests._safe_reason_support import (
    EMBODIMENT_ROOT,
    MARKER,
    REJECTED_PATTERNS,
    _handler_violations,
    _modules_bound_by_the_guard,
)


class TestNoExceptionMessageBecomesText:
    """The guard. Without it this fix survives exactly until the next edit."""

    def test_the_three_modules_are_all_covered(self) -> None:
        covered = set(_modules_bound_by_the_guard())
        for module in ("turn", "tools", "memory"):
            package = EMBODIMENT_ROOT / module
            files = (
                sorted(package.rglob("*.py")) if package.is_dir() else [package.with_suffix(".py")]
            )
            assert files, module
            assert set(files) <= covered, module

    @pytest.mark.parametrize(
        "path",
        _modules_bound_by_the_guard(),
        ids=lambda p: p.relative_to(EMBODIMENT_ROOT).as_posix(),
    )
    def test_no_handler_renders_its_exception(self, path: Path) -> None:
        violations = _handler_violations(path.read_text(encoding="utf-8"), path.name)
        assert not violations, (
            "an exception message becomes text here; use "
            "safe_reason.describe_exception instead:\n  " + "\n  ".join(violations)
        )

    def test_safe_reason_itself_is_exempt_and_needs_to_be(self) -> None:
        """The exemption is real: the sanitiser must touch the message."""
        source = (EMBODIMENT_ROOT / "safe_reason.py").read_text(encoding="utf-8")
        assert "str(" in source
        assert (EMBODIMENT_ROOT / "safe_reason.py") not in _modules_bound_by_the_guard()

    @pytest.mark.parametrize(
        "snippet",
        [
            "try:\n    f()\nexcept Exception as exc:\n    log(str(exc))\n",
            "try:\n    f()\nexcept Exception as exc:\n    log(repr(exc))\n",
            "try:\n    f()\nexcept Exception as exc:\n    log(f'failed: {exc}')\n",
            "try:\n    f()\nexcept Exception as exc:\n    log(exc.args)\n",
            "try:\n    f()\nexcept Exception as exc:\n    log('%s' % exc)\n",
            "try:\n    f()\nexcept Exception as exc:\n    log('{}'.format(exc))\n",
            "try:\n    f()\nexcept Exception as exc:\n    log('%s %s' % (1, exc))\n",
            # The escape the first version of this guard missed: the render
            # moved one function away from the handler.
            "def _record(code: str, exc: BaseException) -> str:\n    return f'{exc}'\n",
            "def _record(exc: Optional[BaseException]) -> str:\n    return str(exc)\n",
            "def _record(error: ValueError) -> str:\n    return repr(error)\n",
        ],
    )
    def test_the_guard_catches_a_planted_violation(self, snippet: str) -> None:
        """A test of the test: every rejected pattern really is rejected."""
        assert _handler_violations(snippet, "planted.py")

    def test_the_guard_follows_the_exception_out_of_the_handler(self) -> None:
        """Named separately because it is the escape that got past version one."""
        snippet = (
            "def _degradation(code: str, exc: BaseException) -> str:\n"
            "    return f'{type(exc).__name__}: {exc}'\n"
            "\n"
            "def run():\n"
            "    try:\n"
            "        f()\n"
            "    except Exception as exc:\n"
            "        return _degradation('c', exc)\n"
        )
        violations = _handler_violations(snippet, "helper.py")
        assert any("_degradation" not in v and "interpolation" in v for v in violations)

    @pytest.mark.parametrize(
        "snippet",
        [
            "try:\n    f()\nexcept Exception as exc:\n    log(describe_exception(exc))\n",
            "try:\n    f()\nexcept Exception as exc:\n    log(type(exc).__name__)\n",
            "try:\n    f()\nexcept Exception:\n    log('failed')\n",
            "def f(exc):\n    return str(exc)\n",
        ],
    )
    def test_the_guard_allows_what_it_should(self, snippet: str) -> None:
        assert _handler_violations(snippet, "fine.py") == []

    def test_the_rejected_patterns_are_documented(self) -> None:
        assert len(REJECTED_PATTERNS) == 8


class TestDeclaredCodesReplacedTheFreeTextHatch:
    """MAJOR: ``safe_detail`` carried charset-clean text straight through.

    ``exc.safe_detail = f"bad-{city}"`` rendered ``detail=bad-ZZMARKERZZ``.
    ``safe_label`` cannot remove text that is already ``[A-Za-z0-9._-]`` — it
    makes a string structurally safe, never contentless — so the old
    docstring's "costs a mangled label rather than a leak" was simply false for
    that case. Restriction was the wrong tool: the fix is that a tool may only
    name its fault with a code it DECLARED at registration, so the vocabulary
    is fixed before any user speaks.
    """

    def test_a_declared_code_is_rendered(self) -> None:
        exc = ValueError("raw")
        exc.code = "missing-city"
        described = describe_exception(exc, declared_codes=frozenset({"missing-city"}))
        assert "code=missing-city" in described

    def test_an_undeclared_code_is_not_rendered(self) -> None:
        """The negative control: a code the tool never declared."""
        exc = ValueError("raw")
        exc.code = f"bad-{MARKER}"
        described = describe_exception(exc, declared_codes=frozenset({"missing-city"}))
        assert MARKER not in described
        assert "undeclared-code" in described

    def test_free_text_cannot_ride_the_code_field(self) -> None:
        exc = ValueError("raw")
        exc.code = f"the user asked about {MARKER}"
        for declared in (frozenset(), frozenset({"missing-city"}), None):
            assert MARKER not in describe_exception(exc, declared_codes=declared)

    def test_no_code_is_rendered_without_a_declared_set(self) -> None:
        exc = ValueError("raw")
        exc.code = "missing-city"
        assert "code=" not in describe_exception(exc)

    def test_the_free_text_hatch_is_gone(self) -> None:
        """``safe_detail`` must not be readable by any path any more."""
        exc = ValueError("raw")
        exc.safe_detail = MARKER
        assert MARKER not in describe_exception(exc)
        assert MARKER not in describe_exception(exc, declared_codes=frozenset({MARKER}))
        # Checked over the AST, not as a substring: the docstrings explain
        # WHY the attribute was removed, and a scan that punishes writing that
        # down is a scan someone deletes. Same trap
        # ``tests/test_no_silent_degradation.py`` avoids for ``except: pass``.
        tree = ast.parse(Path(safe_reason.__file__).read_text(encoding="utf-8"))
        reads = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and node.value == "safe_detail"
        ]
        assert not reads, "safe_detail is still read somewhere in the module"

    def test_an_integer_code_is_still_an_http_status(self) -> None:
        """``code`` is overloaded; an int there is a status, not a fault name."""
        exc = ValueError("raw")
        exc.code = 404
        described = describe_exception(exc, declared_codes=frozenset({"x"}))
        assert "status=404" in described
        assert "undeclared-code" not in described

    def test_a_declared_code_is_still_charset_restricted(self) -> None:
        declared = "has spaces"
        exc = ValueError("raw")
        exc.code = declared
        described = describe_exception(exc, declared_codes=frozenset({declared}))
        assert " " not in described.split("code=")[1].split(",")[0]


class TestTheGuardCoversMoreRenderings:
    """MINOR: five ways to render an exception the first guard did not see."""

    @pytest.mark.parametrize(
        "snippet",
        [
            "try:\n    f()\nexcept Exception as exc:\n    log(format(exc))\n",
            "import traceback\ntry:\n    f()\nexcept Exception as exc:\n"
            "    log(traceback.format_exc())\n",
            "try:\n    f()\nexcept Exception as exc:\n    logging.exception('boom')\n",
            "try:\n    f()\nexcept Exception as exc:\n    logger.exception('boom')\n",
            "try:\n    f()\nexcept Exception as exc:\n    log(list(map(str, [exc])))\n",
            "def helper(e):\n    return str(e)\n"
            "try:\n    f()\nexcept Exception as exc:\n    log(helper(exc))\n",
            "try:\n    f()\nexcept Exception as exc:\n    log(traceback.format_exception(exc))\n",
        ],
    )
    def test_the_guard_catches_the_newly_covered_patterns(self, snippet: str) -> None:
        assert _handler_violations(snippet, "planted.py")

    @pytest.mark.parametrize(
        "snippet",
        [
            "try:\n    f()\nexcept Exception as exc:\n    log(describe_exception(exc))\n",
            "try:\n    f()\nexcept Exception as exc:\n    self._record(code, exc)\n",
            "try:\n    f()\nexcept Exception as exc:\n    log(format(count))\n",
            "try:\n    f()\nexcept Exception:\n    logging.warning('boom')\n",
        ],
    )
    def test_the_guard_still_allows_the_safe_shapes(self, snippet: str) -> None:
        assert _handler_violations(snippet, "fine.py") == []

    def test_the_package_still_passes_the_widened_guard(self) -> None:
        for path in _modules_bound_by_the_guard():
            assert _handler_violations(path.read_text(encoding="utf-8"), path.name) == []
