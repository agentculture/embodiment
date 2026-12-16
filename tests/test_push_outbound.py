"""The push module's outbound reach is pinned (claim c85): only a subscription's endpoint.

Read from the source, in the way ``tests/test_runs_client_cited.py`` pins the control client:
the module opens no socket of its own, imports no HTTP client at module scope, and imports
the one library that sends (pywebpush) only inside the real sender's call.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

PUSH_DIR = Path(__file__).resolve().parents[1] / "embodiment" / "push"
FILES = sorted(PUSH_DIR.glob("*.py"))

#: Imports a file of the module may make at module scope: standard library and itself.
_MODULE_SCOPE_OK = frozenset(
    {
        "__future__", "base64", "dataclasses", "hashlib", "ipaddress", "json", "os", "pathlib",
        "re", "tempfile", "threading", "time", "typing", "urllib.parse",
    }
)  # fmt: skip
#: What a function may import lazily, and in which file.
_LAZY_OK = {
    "keys.py": {"cryptography.hazmat.primitives", "cryptography.hazmat.primitives.asymmetric"},
    "sender.py": {"requests", "py_vapid", "pywebpush"},
}
_FORBIDDEN_NAMES = frozenset(
    {
        "socket", "create_connection", "urlopen", "HTTPSConnection", "HTTPConnection",
        "getaddrinfo", "Popen", "system", "popen", "post", "Session", "urlopen",
    }
)  # fmt: skip


def _names(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
    return found


def _module_scope_imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module if node.level == 0 else "embodiment.push")
    return found


def _lazy_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    top = {id(n) for n in tree.body}
    found: set[str] = set()
    for node in ast.walk(tree):
        if id(node) in top:
            continue
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
    return found


def test_the_module_has_files():
    assert {p.name for p in FILES} >= {"keys.py", "sender.py", "service.py", "subscriptions.py"}


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_module_scope_imports_are_standard_library_or_the_modules_own(path):
    extra = {m for m in _module_scope_imports(path) if not m.startswith("embodiment")}
    assert extra <= _MODULE_SCOPE_OK


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_lazy_imports_are_only_the_listed_ones(path):
    assert _lazy_imports(path) <= _LAZY_OK.get(path.name, set())


@pytest.mark.parametrize("path", [p for p in FILES if p.name != "sender.py"], ids=lambda p: p.name)
def test_only_the_sender_may_name_a_network_call(path):
    assert not (_names(path) & _FORBIDDEN_NAMES)


def test_the_sender_makes_one_call_and_it_takes_no_address_of_its_own():
    tree = ast.parse((PUSH_DIR / "sender.py").read_text(encoding="utf-8"))
    calls = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "webpush"
    ]
    assert len(calls) == 1
    keywords = {k.arg for k in calls[0].keywords}
    assert "subscription_info" in keywords
    assert not (keywords & {"url", "endpoint", "host"})
    assert not _names(PUSH_DIR / "sender.py") & {"socket", "urlopen", "Session", "post"}


def test_no_url_literal_is_in_the_module():
    for path in FILES:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert "://" not in node.value or node.value in {"https", "mailto"}
