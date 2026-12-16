"""What the runs lane may dispatch, read from the environment (D5, claims c12 and h6).

Authority to dispatch stays in configuration and on the server, never in a prompt: with
none of these names set the lane is off, no run tool is offered on any turn and nothing is
ever sent to the culture-agents core. The core's own allow-list still decides each submit;
this list only narrows what Gwen asks for.

Three names turn the lane on, and they are set together or not at all (a partial set is
off, with a declared code, like the Access names):

- :data:`ENV_AGENT`: Gwen's agent id on the core, a mesh id such as ``thor-gwen``. Runs
  are submitted for this agent and Gwen is recorded as their caller under the same id.
- :data:`ENV_HARNESS`: the harnesses she may ask for, comma separated; the first is the
  default (``opencode``, ``claude-code``, as the core offers them).
- :data:`ENV_REPOS`: the repositories (absolute paths on the core's host) or aliases she
  may name, comma separated; the first is the default. The owner names them one at a time.

Two names are optional:

- :data:`ENV_SOCKET`: the core's control socket. Unset, the cited client's own chain is
  used (``CULTURE_AGENTS_SOCKET``, then the runtime directory, then the state directory).
- :data:`ENV_DECIDER_DOMAIN`: the domain of the gateway's decider that gates every run
  tool call (:mod:`embodiment.runs.gate`); ``general`` when unset. The gate is on whenever
  the lane is: there is no ungated mode.

Pure: no I/O, never raises.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Mapping, Optional

ENV_AGENT = "EMBODIMENT_RUNS_AGENT"
ENV_HARNESS = "EMBODIMENT_RUNS_HARNESS"
ENV_REPOS = "EMBODIMENT_RUNS_REPOS"
ENV_SOCKET = "EMBODIMENT_RUNS_SOCKET"
#: The decider's domain on the gateway (``X-Lobes-Model: decider:<domain>``).
ENV_DECIDER_DOMAIN = "EMBODIMENT_RUNS_DECIDER_DOMAIN"
DEFAULT_DECIDER_DOMAIN = "general"
#: The three names that turn the lane on, together.
REQUIRED_ENV = (ENV_AGENT, ENV_HARNESS, ENV_REPOS)

#: A partial set of :data:`REQUIRED_ENV`: the lane stays off.
CONFIG_INCOMPLETE = "runs-config-incomplete"
#: A value that is not the shape its name needs: the lane stays off.
CONFIG_INVALID = "runs-config-invalid"

#: The core's mesh id rule: a node of 1 to 32 lowercase letters and digits, a hyphen, then
#: groups of lowercase letters, digits and underscores joined by single hyphens.
_MESH_ID = re.compile(r"[a-z0-9]{1,32}-[a-z0-9_]+(?:-[a-z0-9_]+)*")
MAX_MESH_ID_CHARS = 96
_HARNESS = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
MAX_REPO_CHARS = 512
MAX_CHOICES = 16


@dataclass(frozen=True)
class RunsConfig:
    """The lane's settings. ``enabled`` is False unless all three names are valid."""

    agent_id: str = ""
    harnesses: tuple[str, ...] = ()
    repos: tuple[str, ...] = ()
    socket: Optional[str] = None
    #: The decider's domain that gates run control (the gate is on whenever the lane is).
    decider_domain: str = DEFAULT_DECIDER_DOMAIN
    #: Why the lane is off although something was set (a declared code), else None.
    error: Optional[str] = None

    @property
    def enabled(self) -> bool:
        return self.error is None and bool(self.agent_id and self.harnesses and self.repos)

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "RunsConfig":
        values = {name: (environ.get(name) or "").strip() for name in REQUIRED_ENV}
        socket = (environ.get(ENV_SOCKET) or "").strip() or None
        domain = (environ.get(ENV_DECIDER_DOMAIN) or "").strip() or DEFAULT_DECIDER_DOMAIN
        present = [name for name, value in values.items() if value]
        if not present:
            return cls(socket=socket)
        if len(present) < len(REQUIRED_ENV):
            return cls(error=CONFIG_INCOMPLETE)
        agent = values[ENV_AGENT]
        harnesses = _split(values[ENV_HARNESS])
        repos = _split(values[ENV_REPOS])
        valid = (
            _mesh_id(agent)
            and harnesses
            and all(_HARNESS.fullmatch(h) for h in harnesses)
            and repos
            and all(_repo(r) for r in repos)
            and (socket is None or _repo(socket))
            and _HARNESS.fullmatch(domain) is not None
        )
        if not valid:
            return cls(error=CONFIG_INVALID)
        return cls(
            agent_id=agent, harnesses=harnesses, repos=repos, socket=socket, decider_domain=domain
        )


def _split(value: str) -> tuple[str, ...]:
    parts = tuple(dict.fromkeys(p.strip() for p in value.split(",") if p.strip()))
    return parts if len(parts) <= MAX_CHOICES else ()


def _mesh_id(value: str) -> bool:
    return len(value) <= MAX_MESH_ID_CHARS and _MESH_ID.fullmatch(value) is not None


def _repo(value: str) -> bool:
    """A path or an alias: bounded, and no control character."""
    return 0 < len(value) <= MAX_REPO_CHARS and all(ord(c) >= 0x20 and c != "\x7f" for c in value)
