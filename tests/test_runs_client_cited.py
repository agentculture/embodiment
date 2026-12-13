"""The control client is cited from culture-agents, not imported: drift and outbound-call pins.

``embodiment/runs/client.py`` and ``embodiment/runs/client_events.py`` are the reference client
of the control API (culture-agents, ``reference/python-client/``, commit 28495b2), cited
together. The cited part of each (the lines from the begin marker to the end marker) is pinned by
hash; a change to it fails here on purpose, so that it is made upstream too. Beside the pin:

* the routes the client may request are a fixed set of templates under ``/v1/``;
* it speaks only over a Unix socket (no TCP connect, no TLS, no urllib request);
* neither file imports ``subprocess`` or anything but the standard library, and neither calls a
  shell or process-starting function.
"""

from __future__ import annotations

import ast
import hashlib
import os
import sys
from pathlib import Path

import pytest

import embodiment.runs.client as client_module
import embodiment.runs.client_events as events_module

REPO_ROOT = Path(__file__).resolve().parents[1]
_BEGIN = "# --- cited: begin ---"
_END = "# --- cited: end ---"
_SOURCE_COMMIT = "28495b2"
_UPSTREAM_DIR = "reference/python-client"
_UPSTREAM_ENV = "CULTURE_AGENTS_CHECKOUT"

#: name of the copy -> (upstream file name, sha256 of the cited part at the source commit)
_CITED = {
    "client": (
        "control_client.py",
        "4eab3f84c7e96422097f44603d916ad433969d53fb4a3085f5319b154afd65f0",
    ),
    "client_events": (
        "control_events.py",
        "96d394cf011c9482bf5c6c8c5451dd6165757608e0a172a6f2ad42cf2722795b",
    ),
}
_MODULES = {"client": client_module, "client_events": events_module}

#: Every route template the client may request, written the way the source spells it.
_ALLOWED_ROUTES = frozenset(
    {
        "/v1/version",
        "/v1/runs",
        "/v1/runs/{}",  # the f-string in _route, followed by one suffix below (or none)
    }
)
_ALLOWED_SUFFIXES = frozenset({"/events", "/result", "/steer", "/answer", "/cancel"})
_ALLOWED_IMPORTS = {
    "client": frozenset(
        {
            "http.client",
            "json",
            "os",
            "re",
            "socket",
            "time",
            "uuid",
            "dataclasses",
            "typing",
            "urllib.parse",
        }
    ),
    "client_events": frozenset({"time", "collections.abc", "typing"}),
}
_FORBIDDEN_CALLS = frozenset(
    {"system", "popen", "execv", "execve", "execvp", "spawnl", "spawnv", "fork", "Popen", "run"}
)
_TCP_NAMES = frozenset(
    {
        "AF_INET",
        "AF_INET6",
        "create_connection",
        "HTTPSConnection",
        "getaddrinfo",
        "gethostbyname",
        "urlopen",
        "SSLContext",
        "create_default_context",
    }
)


def _path(name: str) -> Path:
    return Path(_MODULES[name].__file__)


def _cited_part(text: str) -> str:
    lines = text.split("\n")
    return "\n".join(lines[lines.index(_BEGIN) : lines.index(_END) + 1]) + "\n"


def _digest(text: str) -> str:
    return hashlib.sha256(_cited_part(text).encode("utf-8")).hexdigest()


def _tree(name: str) -> ast.Module:
    return ast.parse(_path(name).read_text(encoding="utf-8"))


def _imports(tree: ast.Module) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
    return found


def _upstream_dir() -> Path | None:
    given = os.environ.get(_UPSTREAM_ENV)
    candidates = [Path(given)] if given else []
    candidates += [REPO_ROOT.parent / "culture-agents", REPO_ROOT.parents[1] / "culture-agents"]
    for root in candidates:
        if (root / _UPSTREAM_DIR / "control_client.py").is_file():
            return root / _UPSTREAM_DIR
    return None


# --- the drift test ------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(_CITED))
def test_cited_part_matches_the_pinned_hash(name):
    text = _path(name).read_text(encoding="utf-8")
    assert _digest(text) == _CITED[name][1]


@pytest.mark.parametrize("name", sorted(_CITED))
def test_the_header_records_the_source(name):
    head = _path(name).read_text(encoding="utf-8").split(_BEGIN)[0]
    assert "culture-agents" in head
    assert f"reference/python-client/{_CITED[name][0]}" in head
    assert _SOURCE_COMMIT in head


@pytest.mark.parametrize("name", sorted(_CITED))
def test_the_pin_notices_a_change(name):
    text = _path(name).read_text(encoding="utf-8")
    assert _digest(text.replace("import time", "import time  # x", 1)) != _CITED[name][1]


@pytest.mark.parametrize("name", sorted(_CITED))
def test_cited_part_matches_a_sibling_checkout_when_present(name):
    upstream = _upstream_dir()
    if upstream is None:
        pytest.skip("no culture-agents checkout beside this one")
    source = (upstream / _CITED[name][0]).read_text(encoding="utf-8")
    assert _cited_part(_path(name).read_text(encoding="utf-8")) == _cited_part(source)


# --- the outbound-call pins ----------------------------------------------------------------


def _route_templates(tree: ast.Module) -> tuple[set[str], set[str]]:
    """Every string under ``/v1/`` (an f-string as ``{}`` for each field), and every suffix
    passed to ``_route``."""
    routes: set[str] = set()
    suffixes: set[str] = set()
    inside = {id(v) for n in ast.walk(tree) if isinstance(n, ast.JoinedStr) for v in n.values}
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            parts = [
                v.value if isinstance(v, ast.Constant) else "{}"
                for v in node.values
                if not (isinstance(v, ast.FormattedValue) and v.value is not None and _is_suffix(v))
            ]
            text = "".join(parts)
            if text.startswith("/v1/"):
                routes.add(text)
        elif isinstance(node, ast.Constant) and id(node) not in inside:
            if isinstance(node.value, str) and node.value.startswith("/v1/"):
                routes.add(node.value)
        elif isinstance(node, ast.Call) and _called_name(node) == "_route" and len(node.args) > 1:
            arg = node.args[1]
            if isinstance(arg, ast.Constant):
                suffixes.add(arg.value)
    return routes, suffixes


def _is_suffix(value: ast.FormattedValue) -> bool:
    return isinstance(value.value, ast.Name) and value.value.id == "suffix"


def _called_name(node: ast.Call) -> str:
    func = node.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def test_the_client_requests_only_the_pinned_routes():
    routes, suffixes = _route_templates(_tree("client"))
    assert routes == set(_ALLOWED_ROUTES)
    assert suffixes == set(_ALLOWED_SUFFIXES)


def test_the_events_module_requests_no_route_of_its_own():
    routes, _ = _route_templates(_tree("client_events"))
    assert routes == set()


def test_the_route_pin_notices_a_new_route():
    planted = ast.parse(_path("client").read_text(encoding="utf-8") + '\nx = "/v1/other"\n')
    routes, _ = _route_templates(planted)
    assert routes != set(_ALLOWED_ROUTES)


def test_the_http_verbs_are_get_and_post_only():
    verbs = {
        node.args[0].value
        for node in ast.walk(_tree("client"))
        if isinstance(node, ast.Call)
        and _called_name(node) in {"_json", "_exchange"}
        and node.args
        and isinstance(node.args[0], ast.Constant)
    }
    assert verbs == {"GET", "POST"}


@pytest.mark.parametrize("name", sorted(_CITED))
def test_only_the_expected_standard_library_is_imported(name):
    imported = _imports(_tree(name))
    assert imported == set(_ALLOWED_IMPORTS[name])
    for module in imported:
        assert module.split(".")[0] in sys.stdlib_module_names


@pytest.mark.parametrize("name", sorted(_CITED))
def test_no_subprocess_no_shell_no_process_start(name):
    tree = _tree(name)
    assert "subprocess" not in {m.split(".")[0] for m in _imports(tree)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            assert _called_name(node) not in _FORBIDDEN_CALLS, ast.dump(node)


def test_the_client_speaks_only_over_a_unix_socket():
    tree = _tree("client")
    families = {
        n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr.startswith("AF_")
    }
    assert families == {"AF_UNIX"}
    names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    names |= {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    assert names.isdisjoint(_TCP_NAMES)


def test_the_only_connect_is_to_the_socket_path():
    connects = [
        n
        for n in ast.walk(_tree("client"))
        if isinstance(n, ast.Call)
        and _called_name(n) == "connect"
        and isinstance(n.func, ast.Attribute)
        and isinstance(n.func.value, ast.Name)
        and n.func.value.id == "sock"
    ]
    assert len(connects) == 1
    arg = connects[0].args[0]
    assert isinstance(arg, ast.Attribute)
    assert arg.attr == "_unix_path"
