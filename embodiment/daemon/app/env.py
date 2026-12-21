"""embodiment.daemon.app.env, split out of :mod:`embodiment.daemon.app`.

What :func:`~embodiment.daemon.app.main` reads from the environment and builds before
the app: hosts and origins, the vector cache, the lanes, the speaker and the config.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterable, Mapping, Optional

from embodiment import memory as memory_module
from embodiment import vectors
from embodiment import voice_latency as voice_latency_module
from embodiment.arrivals import inlet as inlet_module
from embodiment.arrivals.store import ARRIVALS_NAME, ArrivalStore
from embodiment.daemon import arrival_turns as arrival_turns_module
from embodiment.daemon import arrival_voice as arrival_voice_module
from embodiment.daemon import barge_decider as barge_decider_module
from embodiment.daemon import context_strip as context_strip_module
from embodiment.daemon import device_voice as device_voice_module
from embodiment.daemon import push_relay as push_relay_module
from embodiment.daemon import spoken_fillers as spoken_fillers_module
from embodiment.daemon import spoken_stream as spoken_stream_module
from embodiment.daemon.app.codes import APP_BOOTSTRAP_DEGRADED, _describe
from embodiment.daemon.app.config import AppConfig
from embodiment.daemon.app.lanes import ConversationLane
from embodiment.daemon.app.library import (
    APP_LIBRARY_DEGRADED,
    APP_LIBRARY_INDEX_RETIRED,
    APP_LIBRARY_UNAVAILABLE,
    LIBRARY_DIRNAME,
    LIBRARY_INDEX_NAME,
    LibraryLane,
    build_library_lane,
)
from embodiment.daemon.app.names import (
    APP_SOURCE,
    DEFAULT_SPEAKER_ROLE,
    ENV_ALLOWED_HOSTS,
    ENV_BIND_PUBLIC,
    ENV_HTTP_BIND,
    ENV_LISTEN_ON_START,
    ENV_PUBLIC_HOSTNAME,
    ENV_S2S_ROLE,
    ENV_SPEAKER_ROLE,
    close_budget_for,
)
from embodiment.daemon.app.status import access_mode_of
from embodiment.daemon.lifecycle import DEFAULT_SHUTDOWN_DEADLINE, ENV_SHUTDOWN_DEADLINE
from embodiment.http import guard as guard_module
from embodiment.library import conversations as conversations_module
from embodiment.library import web as web_module
from embodiment.library.client import LibraryClient, LibraryConfig, LibraryError
from embodiment.library.index import DocumentIndex
from embodiment.library.retrieve import RetrieveClient
from embodiment.realtime.client import RealtimeConfig
from embodiment.runs import claims as run_claims_module
from embodiment.runs import lane as runs_lane_module
from embodiment.runs.book import RUNS_NAME, RunBook
from embodiment.runs.config import RunsConfig
from embodiment.runs.gate import gate_for_gateway

if TYPE_CHECKING:
    from embodiment.daemon.app.wiring import DaemonApp


def _env_flag(value: Optional[str]) -> bool:
    """An env var read as a flag. Only an explicit yes is a yes."""
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def parse_allowed_hosts(value: Optional[str]) -> tuple[str, ...]:
    """Split :data:`ENV_ALLOWED_HOSTS`. Order preserved, blanks and dupes dropped.

    Each entry is written the way an operator reads it off a browser's address
    bar — a name or address, optionally with a port. Nothing is resolved,
    looked up or guessed at: naming a tailnet address accepts that address and
    nothing else.
    """
    out: list[str] = []
    for item in str(value or "").split(","):
        host = item.strip()
        if host and host not in out:
            out.append(host)
    return tuple(out)


def guard_host_of(value: str) -> str:
    """The ``allowed_hosts`` form of an operator's entry: the hostname, no port.

    The guard compares a request's ``Host`` header **with the port removed**
    (``guard._hostname_of``), so an allow-list entry that keeps its port can
    never match anything — ``100.64.0.7:8823`` in the list, ``100.64.0.7`` on
    the wire. The ORIGIN check is the other way round: a browser sends the
    port in ``Origin``, so that form keeps it. Getting these two backwards is
    a refusal the operator would only discover on their phone, so the split
    is made here and pinned by a test against the real guard.
    """
    host = value.strip().lower()
    if host.startswith("["):
        closing = host.find("]")
        return host[: closing + 1] if closing != -1 else host
    return host.split(":", 1)[0]


def allowed_origins_for(hosts: Iterable[str]) -> tuple[str, ...]:
    """Both schemes for every allowed host: ``http://`` and ``https://``.

    Both, because the Host and the Origin do not have to agree about the
    scheme. A TLS terminator in front — ``tailscale serve``, a tunnel, a
    reverse proxy — presents ``https://<host>`` as the Origin on the
    dashboard's control POSTs while the ``Host`` header it forwards stays the
    same. Listing only the scheme the daemon itself speaks would refuse
    exactly the deployment that makes the dashboard usable off this box.
    """
    out: list[str] = []
    for host in hosts:
        cleaned = host.strip().lower().rstrip("/")
        if not cleaned:
            continue
        for scheme in ("http", "https"):
            origin = f"{scheme}://{cleaned}"
            if origin not in out:
                out.append(origin)
    return tuple(out)


def loopback_origin_hosts(port: int) -> tuple[str, ...]:
    """The ``host[:port]`` forms a browser puts in ``Origin`` for a loopback dashboard.

    The guard accepts every :data:`~embodiment.http.guard.DEFAULT_ALLOWED_HOSTS`
    entry as a ``Host`` with the port stripped, but an ``Origin`` keeps its
    port and a browser sends one on EVERY ``POST`` — so an Origin list built
    only from the operator's extra hosts refused Start/Stop/Mute on every
    default install (``http-refused-origin`` at ``http://127.0.0.1:8823``).
    Both the bound port and the bare host are listed (a reverse proxy on 80
    or 443 presents the bare form), and an IPv6 literal is bracketed the way
    a browser writes it; the unbracketed spellings the guard keeps for the
    ``Host`` comparison would never match an Origin and are not repeated.
    """
    out: list[str] = []
    for host in sorted(guard_module.DEFAULT_ALLOWED_HOSTS):
        cleaned = host.strip().lower()
        if ":" in cleaned and not cleaned.startswith("["):
            cleaned = f"[{cleaned}]"
        for form in (f"{cleaned}:{int(port)}", cleaned):
            if form not in out:
                out.append(form)
    return tuple(out)


#: The vector cache's directory under the state dir. 0700, its file 0600 (t4).
VECTOR_DIRNAME = "vectors"


def _private_vector_cache(state_dir: Any, early: list[tuple[str, str, str]]) -> Any:
    """The 0700 vector-cache dir under the state dir, or ``None`` (recorded).

    ``None`` — no state dir, or one that cannot hold a private directory —
    leaves semantic recall unconfigured: every semantic recall then demotes to
    keyword with a recorded degradation, rather than caching vectors somewhere
    nobody pinned (the cwd).
    """
    if state_dir is None:
        early.append((APP_BOOTSTRAP_DEGRADED, "vector cache: no state dir", APP_SOURCE))
        return None
    directory = Path(state_dir) / VECTOR_DIRNAME
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(directory, 0o700)
    except OSError as exc:
        early.append((APP_BOOTSTRAP_DEGRADED, f"vector cache: {_describe(exc)}", APP_SOURCE))
        return None
    return memory_module.vector_cache_for(directory)


def _conversation_lane(state_dir: Any, embedder: Any) -> ConversationLane:
    """Gwen's own conversation index (d8): ``<state>/conversations-index.json``, embedded
    through the same gemma2-embed role memory and the library use, by name."""
    index = DocumentIndex(
        Path(state_dir) / conversations_module.INDEX_NAME,
        embed=lambda text: embedder.embed(text, prompt=memory_module.DOCUMENT_PROMPT).vector,
        model_tag=vectors.EMBED_ROLE,
    )
    return ConversationLane(
        index=index,
        embed_query=lambda text: embedder.embed(text, prompt=memory_module.QUERY_PROMPT).vector,
    )


def retire_library_index(state_dir: Any) -> Optional[tuple[str, str]]:
    """Delete the retired library index, ``<state>/library/index.json``, if it is there.

    Gwen keeps no copy of the library any more (embodiment#107, no switch back: the
    rollback is the previous release, whose sync rebuilds it). Returns the ledger entry
    to record, ``(code, reason)``, or ``None`` when there was nothing to do (every start
    after the first). Only that one file: ``conversations-index.json`` is Gwen's own
    and sits elsewhere. Never raises.
    """
    if state_dir is None:
        return None
    path = Path(state_dir) / LIBRARY_DIRNAME / LIBRARY_INDEX_NAME
    try:
        if not path.is_file():
            return None
        path.unlink()
    except OSError as exc:
        return (APP_LIBRARY_DEGRADED, f"retired library index not removed: {_describe(exc)}")
    return (
        APP_LIBRARY_INDEX_RETIRED,
        "removed the retired library index (library/index.json); search is the library's own",
    )


def _library_lane_from_config(
    library: Optional[LibraryConfig],
    *,
    early: list[tuple[str, str, str]],
) -> Optional[LibraryLane]:
    """The library lane :func:`main` wires, or ``None``: unset, or unbuildable (recorded).

    Both clients are built from the one parsed config; nothing is written under the state dir.
    """
    if library is None:
        return None
    try:
        # One parsed config for both clients (code review of #110): the retrieve client
        # re-read the env, so the two could drift apart.
        client = LibraryClient(library.base_url, library.key)
        retrieve = RetrieveClient(library.base_url, library.key)
        return build_library_lane(
            client,
            retrieve,
            # Only links a library item lists (operator, 2026-10-24); the tool checks
            # that before this is called, and web.fetch_page allows public hosts only.
            fetch=web_module.fetch_page,
        )
    except (LibraryError, ValueError) as exc:
        early.append((APP_LIBRARY_UNAVAILABLE, f"library: {_describe(exc)}", APP_SOURCE))
        return None


def _early_sink(
    built: list["DaemonApp"], early: list[tuple[str, str, str]]
) -> Callable[[str], Callable[[str, str], None]]:
    """A ``source -> record`` factory: the app once built, else the ``early`` list."""

    def sink(source: str) -> Callable[[str, str], None]:
        def record(code: str, reason: str) -> None:
            if built:
                built[0]._record(code, reason, source=source)
            else:
                early.append((code, reason, source))

        return record

    return sink


def _runs_lane_from_env(
    environ: Mapping[str, str],
    base_dir: Path,
    early: list[tuple[str, str, str]],
    gateway: tuple[str, str] = ("", ""),
) -> tuple[Any, Any, Any]:
    """The runs lane's config, the lane (``None`` unless ``EMBODIMENT_RUNS_*`` are all set
    and valid: nothing is dispatched by default) and the arrivals store (D5 t15). The lane's
    gate is the gateway's decider (*gateway*: its url and key), on whenever the lane is."""
    config = RunsConfig.from_env(environ)
    if config.error is not None:
        early.append((config.error, "the EMBODIMENT_RUNS_* names; the runs lane is off", "runs"))
    book = RunBook(base_dir / RUNS_NAME)
    arrivals = ArrivalStore(
        base_dir / ARRIVALS_NAME,
        run_known=lambda run_id: book.get(run_id) is not None,
        run_active=book.is_unfinished,
    )
    if not config.enabled:
        return config, None, arrivals
    gate = gate_for_gateway(gateway[0], gateway[1], config.decider_domain)
    lane = runs_lane_module.RunsLane(config, book, arrivals, gate=gate)
    return config, lane, arrivals


def inlet_credential_for(state_dir: Any, *, enabled: bool) -> Optional[guard_module.InstallSecret]:
    """The event inlet's credential for this start, or ``None`` with the inlet off.

    Off (the default): nothing is read and nothing is written, so an upgrade adds no file to
    the state directory, and a credential file left from an earlier start is not used. On:
    the file is read, or minted when there is none.
    """
    if not enabled:
        return None
    return guard_module.load_or_create_inlet_credential(state_dir)


def speaker_role_from_env(value: Optional[str]) -> tuple[str, bool]:
    """:data:`ENV_SPEAKER_ROLE` read as ``(role, valid)``.

    Unset or blank: the default, valid. A role name (the rule a chosen role meets,
    :func:`~embodiment.voice_latency.combo_key`): that role, valid. Anything else: the
    default, invalid; a bad value never stops a start.
    """
    word = str(value or "").strip()
    if not word:
        return DEFAULT_SPEAKER_ROLE, True
    if voice_latency_module.combo_key(word) == word:
        return word, True
    return DEFAULT_SPEAKER_ROLE, False


def _config_from_env(realtime: RealtimeConfig, recall_mode: Any, verifier: Any) -> AppConfig:
    """The :class:`AppConfig` the environment asks for."""
    role, role_valid = speaker_role_from_env(os.environ.get(ENV_SPEAKER_ROLE))
    return AppConfig(
        role=role,
        role_valid=role_valid,
        gateway_url=realtime.gateway_url,
        api_key=realtime.api_key,
        # The runner's watchdog bound, exported by the lifecycle child; the
        # close budget is derived strictly below it (one clock, finding 1).
        shutdown_deadline=close_budget_for(
            os.environ.get(ENV_SHUTDOWN_DEADLINE) or DEFAULT_SHUTDOWN_DEADLINE
        ),
        bind=os.environ.get(ENV_HTTP_BIND) or AppConfig.bind,
        bind_public=_env_flag(os.environ.get(ENV_BIND_PUBLIC)),
        allowed_hosts=parse_allowed_hosts(os.environ.get(ENV_ALLOWED_HOSTS)),
        public_hostname=(os.environ.get(ENV_PUBLIC_HOSTNAME) or "").strip().lower() or None,
        recall_mode=recall_mode,
        access_mode=access_mode_of(verifier),
        s2s_role=(os.environ.get(ENV_S2S_ROLE) or "").strip() or None,
        listen_on_start=_env_flag(os.environ.get(ENV_LISTEN_ON_START)),
        proactive_turns=arrival_turns_module.proactive_switch(
            os.environ.get(arrival_turns_module.ENV_PROACTIVE_TURNS)
        ),
        proactive_turns_valid=arrival_turns_module.proactive_switch_valid(
            os.environ.get(arrival_turns_module.ENV_PROACTIVE_TURNS)
        ),
        event_inlet=inlet_module.inlet_switch(os.environ.get(inlet_module.ENV_EVENT_INLET)),
        event_inlet_valid=inlet_module.inlet_switch_valid(
            os.environ.get(inlet_module.ENV_EVENT_INLET)
        ),
        context_strip=context_strip_module.strip_switch(
            os.environ.get(context_strip_module.ENV_CONTEXT_STRIP)
        ),
        context_strip_valid=context_strip_module.strip_switch_valid(
            os.environ.get(context_strip_module.ENV_CONTEXT_STRIP)
        ),
        speech_level=os.environ.get(arrival_voice_module.ENV_SPEECH_LEVEL) or "",
        web_push=push_relay_module.push_switch(os.environ.get(push_relay_module.ENV_WEB_PUSH)),
        web_push_valid=push_relay_module.push_switch_valid(
            os.environ.get(push_relay_module.ENV_WEB_PUSH)
        ),
        run_claim_check=run_claims_module.claim_check_switch(
            os.environ.get(run_claims_module.ENV_RUN_CLAIM_CHECK)
        ),
        run_claim_check_valid=run_claims_module.claim_check_switch_valid(
            os.environ.get(run_claims_module.ENV_RUN_CLAIM_CHECK)
        ),
        device_voice=device_voice_module.device_voice_switch(
            os.environ.get(device_voice_module.ENV_DEVICE_VOICE)
        ),
        device_voice_valid=device_voice_module.device_voice_switch_valid(
            os.environ.get(device_voice_module.ENV_DEVICE_VOICE)
        ),
        barge_decider=barge_decider_module.barge_decider_switch(
            os.environ.get(barge_decider_module.ENV_BARGE_DECIDER)
        ),
        barge_decider_valid=barge_decider_module.barge_decider_switch_valid(
            os.environ.get(barge_decider_module.ENV_BARGE_DECIDER)
        ),
        **_spoken_switches(os.environ),
        **spoken_fillers_module.switches(os.environ),
    )


def _spoken_switches(env: Mapping[str, str]) -> dict[str, bool]:
    """The spoken stream and spoken thinking switches (both off unless set)."""
    stream = env.get(spoken_stream_module.ENV_SPOKEN_STREAM)
    thinking = env.get(spoken_stream_module.ENV_SPOKEN_THINKING)
    return {
        "spoken_stream": spoken_stream_module.stream_switch(stream),
        "spoken_stream_valid": spoken_stream_module.switch_valid(stream),
        "spoken_thinking_off": spoken_stream_module.thinking_off(thinking),
        "spoken_thinking_valid": spoken_stream_module.switch_valid(thinking),
    }


def _allowed_origins(config: AppConfig) -> frozenset:
    """Loopback FIRST: a default install's own dashboard sends an Origin on every POST
    (finding 2), then the operator's."""
    public = (config.public_hostname,) if config.public_hostname else ()
    return frozenset(
        allowed_origins_for((*loopback_origin_hosts(config.port), *config.allowed_hosts, *public))
    )
