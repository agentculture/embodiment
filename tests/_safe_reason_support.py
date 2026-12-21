"""Shared fakes, fixtures and helpers for the ``test_safe_reason`` parts."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any, Iterable

from embodiment import safe_reason

EMBODIMENT_ROOT = Path(safe_reason.__file__).resolve().parent


#: The marker planted as the user's words / a tool argument / a memory record.
#: Deliberately unmistakable: no legitimate field is going to contain it, so a
#: hit is a hit.
MARKER = "ZQXMARKER-the-user-said-this"


# ── the shared property helper ────────────────────────────────────────────────


def walk_strings(value: Any, *, depth: int = 0) -> Iterable[str]:
    """Every string reachable from *value*, including through dataclasses.

    ``repr`` alone is not enough — a dataclass whose ``repr`` is customised, or
    a tuple of records, can hide a field — so this walks the structure *and*
    the tests also scan ``repr``. Two overlapping scans, because the failure
    being guarded against is precisely "we only looked where we expected".
    """
    if depth > 8:
        return
    if isinstance(value, str):
        yield value
        return
    if isinstance(value, (bytes, bytearray)):
        yield value.decode("utf-8", "replace")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            yield from walk_strings(key, depth=depth + 1)
            yield from walk_strings(item, depth=depth + 1)
        return
    if isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            yield from walk_strings(item, depth=depth + 1)
        return
    fields = getattr(value, "__dataclass_fields__", None)
    if fields:
        for name in fields:
            yield from walk_strings(getattr(value, name, None), depth=depth + 1)
        return
    mapping = getattr(value, "__dict__", None)
    if isinstance(mapping, dict):
        yield from walk_strings(mapping, depth=depth + 1)
        return
    yield repr(value)


def find_speech(marker: str, *surfaces: Any) -> list[str]:
    """Every place *marker* is reachable from *surfaces*. Empty means clean."""
    hits: list[str] = []
    for index, surface in enumerate(surfaces):
        for text in walk_strings(surface):
            if marker in text:
                hits.append(f"surface {index}: {text[:200]!r}")
        rendered = repr(surface)
        if marker in rendered:
            hits.append(f"surface {index} repr: {rendered[:200]!r}")
        to_dict = getattr(surface, "to_dict", None)
        if callable(to_dict):
            try:
                dumped = repr(to_dict())
            except Exception:  # noqa: BLE001  # a to_dict that raises is a different bug
                dumped = ""
            if marker in dumped:
                hits.append(f"surface {index} to_dict: {dumped[:200]!r}")
    return hits


def assert_no_speech(marker: str, *surfaces: Any) -> None:
    """THE shared assertion. Used by the turn, tools and memory suites alike."""
    hits = find_speech(marker, *surfaces)
    assert not hits, "speech reached a record:\n" + "\n".join(hits[:6])


def assert_speech_present(marker: str, *surfaces: Any) -> None:
    """The negative control: with the escape hatch on, the marker MUST appear.

    Without this, every ``assert_no_speech`` in the suite could be passing
    because the plumbing never ran.
    """
    assert find_speech(marker, *surfaces), "the unsafe escape hatch produced no message"


# ── exceptions that hide the marker in every corner they can ──────────────────


class Hostile(Exception):
    """An exception that carries the marker everywhere an exception can."""


def hostile_exception(marker: str) -> BaseException:
    """An exception with *marker* in its message, args, ``__cause__`` and notes."""
    cause = ValueError(f"cause says {marker}")
    exc = Hostile(f"message says {marker}", {"arg": marker})
    exc.__cause__ = cause
    exc.add_note(f"note says {marker}")
    return exc


# ── 2. the AST guard ──────────────────────────────────────────────────────────

#: Exactly what the guard rejects inside an ``except`` handler, outside
#: ``safe_reason.py``. Each is a way an exception's *message* becomes text.
REJECTED_PATTERNS = (
    "str(<caught exception>) / repr(…) / format(…)",
    "f-string interpolation of <caught exception>",
    "<caught exception>.args",
    "'{}'.format(<caught exception>) / '%s' % <caught exception>",
    "map(str, …<caught exception>…)",
    "traceback.format_exc / print_exc / format_exception / print_exception / format_tb",
    "logging.exception / logger.exception (attaches the active traceback)",
    "<caught exception> handed to an un-annotated log*/print*/warn*/emit* helper",
)


def _is_exception_annotation(node: ast.expr | None) -> bool:
    """Whether an annotation names an exception type.

    ``Optional[BaseException]`` and ``BaseException`` alike. This exists because
    the first version of this guard checked ``except`` handlers only — and
    ``turn.py`` sailed through it, because its handler passed ``exc`` to a
    *helper* that did the interpolation one function away. Moving the render
    out of the handler is the obvious refactor, so a guard that does not follow
    it is a guard that will be walked around without anyone meaning to.
    """
    if node is None:
        return False
    for child in ast.walk(node):
        if isinstance(child, ast.Name) and (
            child.id.endswith(("Error", "Exception")) or child.id == "BaseException"
        ):
            return True
    return False


def _handler_violations(source: str, module: str) -> list[str]:
    """Every rejected rendering of an exception, in a handler or a helper."""
    found: list[str] = []

    class Scan(ast.NodeVisitor):
        def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
            if node.name:
                for child in ast.walk(node):
                    found.extend(_uses(child, node.name, module, node.lineno))
            self.generic_visit(node)

        def _function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
            arguments = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
            for argument in arguments:
                if _is_exception_annotation(argument.annotation):
                    for child in ast.walk(node):
                        found.extend(_uses(child, argument.arg, module, node.lineno))
            self.generic_visit(node)

        visit_FunctionDef = _function  # type: ignore[assignment]
        visit_AsyncFunctionDef = _function  # type: ignore[assignment]

    Scan().visit(ast.parse(source))
    return sorted(set(found))


def _is_name(node: ast.AST, name: str) -> bool:
    return isinstance(node, ast.Name) and node.id == name


#: Calls that render an exception however they are handed one.
_RENDERERS = frozenset({"str", "repr", "format"})


#: Module-level calls that print a traceback whether or not the exception is
#: passed to them. ``traceback.format_exc()`` reads the *current* exception
#: from the interpreter, so it takes no argument and is still a full render.
_TRACEBACK_CALLS = frozenset(
    {"format_exc", "print_exc", "format_exception", "print_exception", "format_tb"}
)


#: ``logging.exception`` / ``logger.exception`` attach the active traceback to
#: the log record. No exception variable appears in the call at all.
_LOGGING_CALLS = frozenset({"exception"})


def _uses(node: ast.AST, name: str, module: str, lineno: int) -> list[str]:
    """Which rejected pattern *node* is, if any.

    Widened after review found five renderings the first version missed. Four
    of them do not mention the exception variable anywhere in the call —
    ``traceback.format_exc()`` and ``logger.exception(...)`` read the active
    exception from the interpreter — which is why "does this expression
    contain ``exc``?" was the wrong question to ask.
    """
    where = f"{module}:{getattr(node, 'lineno', lineno)}"

    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        if node.func.id in _RENDERERS and any(_is_name(a, name) for a in node.args):
            return [f"{where}: {node.func.id}({name})"]
        # map(str, …) / map(repr, …) over anything mentioning the exception.
        if node.func.id == "map" and node.args:
            renderer = node.args[0]
            if isinstance(renderer, ast.Name) and renderer.id in _RENDERERS:
                if any(
                    _is_name(child, name)
                    for argument in node.args[1:]
                    for child in ast.walk(argument)
                ):
                    return [f"{where}: map({renderer.id}, …{name}…)"]
        # A helper with no exception annotation, handed the exception.
        if (
            node.func.id not in _RENDERERS
            and node.func.id not in {"describe_exception", "safe_label", "name_fingerprint"}
            and any(_is_name(a, name) for a in node.args)
            and node.func.id.startswith(("log", "print", "warn", "emit", "helper"))
        ):
            return [f"{where}: {name} handed to {node.func.id}()"]

    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        if node.func.attr in _TRACEBACK_CALLS:
            return [f"{where}: {node.func.attr}() renders a traceback"]
        if node.func.attr in _LOGGING_CALLS:
            return [f"{where}: .exception() attaches the active traceback"]
        if node.func.attr == "format" and any(_is_name(a, name) for a in node.args):
            return [f"{where}: .format({name})"]

    if isinstance(node, ast.FormattedValue) and _is_name(node.value, name):
        return [f"{where}: f-string interpolation of {name}"]
    if isinstance(node, ast.Attribute) and node.attr == "args" and _is_name(node.value, name):
        return [f"{where}: {name}.args"]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        if _is_name(node.right, name) or (
            isinstance(node.right, ast.Tuple)
            and any(_is_name(item, name) for item in node.right.elts)
        ):
            return [f"{where}: %-formatting of {name}"]
    return []


#: The three named modules (and the two that share a name with one), by path under
#: ``embodiment/`` without ``.py``: a module that became a package is every file under it.
_NAMED_MODULES = ("turn", "tools", "memory", "library/tools", "cli/_commands/memory")


def _is_named(path: Path) -> bool:
    relative = path.relative_to(EMBODIMENT_ROOT).with_suffix("").as_posix()
    return any(relative == name or relative.startswith(name + "/") for name in _NAMED_MODULES)


def _mentions_safe_reason(paths: Iterable[Path]) -> bool:
    return any(
        "safe_reason" in path.read_text(encoding="utf-8")
        for path in paths
        if path.name != "safe_reason.py"
    )


def _modules_bound_by_the_guard() -> list[Path]:
    """Every package module that imports ``safe_reason`` — plus the three named.

    Dynamic on purpose: a module that adopts the sanitiser is a module that has
    accepted the rule, so the guard follows adoption rather than a list that
    goes stale the moment a fourth module lands. A module that was split into a
    package adopted it as a whole, so every module of a package directory in
    which one module names ``safe_reason`` is bound too.
    """
    bound: list[Path] = []
    for path in sorted(EMBODIMENT_ROOT.rglob("*.py")):
        if path.name == "safe_reason.py":
            continue
        directory = path.parent
        beside = directory != EMBODIMENT_ROOT and _mentions_safe_reason(directory.glob("*.py"))
        if _is_named(path) or _mentions_safe_reason([path]) or beside:
            bound.append(path)
    return bound
