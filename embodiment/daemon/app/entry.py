"""embodiment.daemon.app.entry, split out of :mod:`embodiment.daemon.app`.

The daemon's composition root: :func:`main` builds the daemon app from the environment.
"""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from typing import Any

from embodiment import memory as memory_module
from embodiment import vectors
from embodiment.arrivals import inlet as inlet_module
from embodiment.audio.features import FeatureExtractor
from embodiment.bus import Bus
from embodiment.capabilities import CapabilitiesPoller
from embodiment.daemon import barge_decider as barge_decider_module
from embodiment.daemon import drain as drain_module
from embodiment.daemon.app.codes import (
    APP_BOOTSTRAP_DEGRADED,
    APP_RECALL_MODE_UNKNOWN,
    _describe,
    _safe_reason_text,
)
from embodiment.daemon.app.env import (
    _allowed_origins,
    _config_from_env,
    _conversation_lane,
    _early_sink,
    _library_lane_from_config,
    _private_vector_cache,
    _runs_lane_from_env,
    guard_host_of,
    inlet_credential_for,
    retire_library_index,
)
from embodiment.daemon.app.lanes import MESH_JUDGE_ROLE, AppFactories, AppLanes, MeshLane
from embodiment.daemon.app.names import APP_SOURCE, ENV_RECALL_MODE, RECALL_MODES
from embodiment.daemon.app.roles import RoleHolder, gateway_seam, gateway_summariser
from embodiment.daemon.app.status import recall_mode_from_env
from embodiment.daemon.app.wiring import DaemonApp
from embodiment.daemon.state import DaemonState, resolve_state_dir
from embodiment.http import access as access_module
from embodiment.http import guard as guard_module
from embodiment.http import server as server_module
from embodiment.ingest.spool import Spool
from embodiment.library.client import LibraryConfig
from embodiment.memory import RoomMemory, SemanticRecall
from embodiment.mesh_asks import ASKS_NAME, AskBook
from embodiment.mesh_client import MeshClient, MeshConfig, PresenceGauge, take_agent_secret
from embodiment.realtime.client import RealtimeConfig, RealtimeEars
from embodiment.tools import ToolRegistry
from embodiment.voice import Voice, VoiceConfig, http_synthesize


def main() -> DaemonApp:
    """Build the daemon from the environment. Zero arguments; never raises.

    This is :data:`embodiment.daemon.lifecycle.DEFAULT_TARGET`'s factory: the
    daemon process imports it, calls it, and hands the result to
    :class:`~embodiment.daemon.lifecycle.DaemonRunner`. Every part that cannot
    be built degrades to a working stand-in and is recorded, because a daemon
    that refuses to start is a daemon whose host learns nothing.
    """
    # The ONE place this package imports the host endpoint, and it is inside
    # ``main`` on purpose: ``embodiment.daemon.app`` is the daemon's
    # composition root, and the import-graph rule (t7 criterion 3) allows a
    # host import here and nowhere else — not at module scope, not in a helper
    # beside it, and not in a function nested inside this one. Every other
    # module in this package depends on the AudioEndpoint protocol only.
    from embodiment.audio.host import HostEndpoint

    # Gwen's mesh account secret (culture#506, embodiment#121): read ONCE and removed
    # from the environment before anything here can start a child process.
    agent_secret = take_agent_secret(os.environ)
    state = DaemonState(resolve_state_dir())
    realtime = RealtimeConfig.from_env()
    secret = guard_module.load_or_create_install_secret(state.dir)
    if secret.code:
        state.ledger.append(secret.code, _safe_reason_text(secret.detail))
    # The library (t13): from the env ONLY (``grant run --inject
    # EMBODIMENT_LIBRARY_KEY=…``), never a file this daemon writes. Its key joins
    # every redaction list beside the gateway key and the install secret.
    library_config = LibraryConfig.from_env(os.environ)
    library_key = library_config.key if library_config is not None else ""
    # The event inlet's credential (D5 t14, c75): its own 0600 file, read or minted here
    # only when the inlet is turned on (owner decision, 2026-12-16), and then in every scrub
    # and redaction set beside the install secret. With the inlet off the guard is given no
    # credential and refuses every caller of the inlet.
    inlet = inlet_credential_for(
        state.dir, enabled=inlet_module.inlet_switch(os.environ.get(inlet_module.ENV_EVENT_INLET))
    )
    if inlet is not None and inlet.code:
        state.ledger.append(inlet.code, _safe_reason_text(inlet.detail))
    inlet_secret = inlet.secret if inlet is not None else ""
    secrets = tuple(
        s for s in (realtime.api_key, secret.secret, library_key, agent_secret, inlet_secret) if s
    )
    bus = Bus(redact=secrets)

    # Records that arrive before the app exists (an incomplete Access env is
    # recorded by verifier_from_env itself, at build time) wait here and are
    # replayed through the app's ONE recording path once it does.
    early: list[tuple[str, str, str]] = []
    built: list["DaemonApp"] = []
    sink = _early_sink(built, early)

    # The Access verifier (t3, t7): all-or-nothing team domain + audience, plus
    # the operator's email allow-list (EMBODIMENT_ACCESS_EMAILS). None when the
    # env is unset, and then the guard is byte-identical to before.
    verifier = access_module.verifier_from_env(on_degrade=sink("http"))
    recall_mode, known_mode = recall_mode_from_env(os.environ.get(ENV_RECALL_MODE))
    if not known_mode:
        early.append(
            (
                APP_RECALL_MODE_UNKNOWN,
                f"{ENV_RECALL_MODE} is not one of {', '.join(RECALL_MODES)}; kept semantic",
                APP_SOURCE,
            )
        )
    config = _config_from_env(realtime, recall_mode, verifier)

    base_dir = Path(state.dir) if state.dir is not None else Path(".")
    data_dir = base_dir / "memory"
    # Semantic recall (t12): the gemma2-embed role BY NAME, its vectors cached
    # 0700/0600 under the state dir (never committed, never beside the store's
    # public half), and the ingest scope read alongside gwen's own (t5).
    embedder = vectors.EmbedderClient(config.gateway_url, config.api_key, model=vectors.EMBED_ROLE)
    vector_cache = _private_vector_cache(state.dir, early)
    memory = RoomMemory(
        data_dir,
        scope=config.memory_scope,
        added_by=config.added_by,
        ingest_scope=memory_module.INGEST_SCOPE,
        semantic=SemanticRecall(
            embedder=embedder,
            vector_cache=vector_cache,
            similarity_threshold=config.similarity_threshold,
        ),
    )
    # The drain is the inbox's single writer. Spool degradations reach the
    # ledger through the drain's own forwarding — spool.on_degradation stays
    # unset, or each would be recorded twice.
    drain = drain_module.Drain(Spool.for_state_dir(state.dir), memory, record=sink("ingest"))
    retired = retire_library_index(state.dir)
    if retired is not None:
        early.append((*retired, "library"))
    library = _library_lane_from_config(library_config, early=early)
    tools = ToolRegistry()
    # The mesh residency (t15): on by default, EMBODIMENT_MESH=off for none. The client
    # is BUILT by start(), never here: building the daemon dials nothing.
    mesh_config = MeshConfig.from_env(os.environ, sasl_secret=agent_secret)
    mesh = MeshLane(
        config=mesh_config,
        book=AskBook(base_dir / ASKS_NAME),
        client_factory=(
            (lambda cfg, on_message: MeshClient(cfg, on_message=on_message))
            if mesh_config.enabled
            else None
        ),
        # "Was it for me?" on the small local model (operator, 2026-10-31).
        judge=MESH_JUDGE_ROLE,
        presence=PresenceGauge(),
    )

    runs_config, runs, arrivals = _runs_lane_from_env(
        os.environ, base_dir, early, (config.gateway_url, config.api_key)
    )

    holder = RoleHolder(config.role, config.completion_deadline)
    seam = gateway_seam(
        config,
        holder,
        presence=mesh.presence,
        # Late-bound: the app is built below, before any completion is asked.
        record=lambda code, reason: app._record(code, reason, once=True),
    )
    summarise = gateway_summariser(config, presence=mesh.presence)
    # The chat roles the gateway serves, polled from start (t2, t12). Its failures
    # are recorded ONCE per code: a dead gateway is a degradation, never a raise,
    # and a poll a minute must not grow the ledger by one record a minute.
    capabilities = CapabilitiesPoller(
        config.gateway_url,
        api_key=config.api_key or None,
        on_degrade=lambda code, reason: app._record(code, reason, source="capabilities", once=True),
    )

    def voice_factory(endpoint: Any) -> Voice:
        return Voice(
            endpoint=endpoint,
            config=VoiceConfig(gateway_url=config.gateway_url, api_key=config.api_key),
            bus=bus,
            features=FeatureExtractor(),
            synthesize=http_synthesize,
        )

    app = DaemonApp(
        config=config,
        state=state,
        bus=bus,
        memory=memory,
        # The RAW seam: the app binds it to ``tools`` itself, and a typed turn
        # binds it again to its own registry (memory + library tools, t13).
        complete=seam,
        tools=tools,
        # The client's own degradations (SESSION_DROPPED, AUDIO_DROPPED,
        # NOT_CONNECTED …) reach the ledger through this hook (finding 14);
        # ``app`` is bound below and the factory only runs on attach, after.
        # Once per code here: the client already collapses its repeating
        # faults, and the count in status() carries the magnitude.
        factories=AppFactories(
            ears=lambda rate: RealtimeEars(
                replace(realtime, input_sample_rate=rate),
                on_degrade=lambda record: app._fold("ears", record, once=True),
            ),
            endpoint=HostEndpoint,
            voice=voice_factory,
        ),
        summarise=summarise,
        # The bus already redacts these on its way out; this is the other
        # direction — what the GATEWAY sends back.
        redact=secrets,
        lanes=AppLanes(
            drain=drain,
            embedder=embedder,
            vector_cache=vector_cache,
            library=library,
            conversations=_conversation_lane(state.dir, embedder),
            capabilities=capabilities,
            role_holder=holder,
            mesh=mesh,
            runs=runs,
            runs_config=runs_config,
            arrivals=arrivals,
            barge_decider=barge_decider_module.client_for(
                config.barge_decider, config.gateway_url, config.api_key
            ),
        ),
    )
    built.append(app)
    for code, reason, source in early:
        app._record(code, reason, source=source)
    try:
        app._server = server_module.DashboardServer(
            config=server_module.ServerConfig(
                bind=server_module.resolve_bind(config.bind, bind_public=config.bind_public),
                port=config.port,
                bind_public=config.bind_public,
                redact=secrets,
            ),
            guard=guard_module.Guard(
                guard_module.GuardConfig(
                    install_secret=secret.secret,
                    allowed_hosts=guard_module.DEFAULT_ALLOWED_HOSTS
                    | frozenset(guard_host_of(host) for host in config.allowed_hosts),
                    allowed_origins=_allowed_origins(config),
                    public_hostname=config.public_hostname,
                    inlet_credential=inlet_secret,
                ),
                assertion_verifier=verifier,
                on_degrade=sink("http"),
            ),
            bus=bus,
            controls=app.controls(),
            # The server notifies on the FIRST occurrence of each code only;
            # once here keeps the ledger to that as well (finding 14).
            on_degrade=lambda code, reason: app._record(code, reason, source="http", once=True),
        )
    except Exception as exc:  # noqa: BLE001  # no dashboard is a degradation, not a crash
        app._record(APP_BOOTSTRAP_DEGRADED, f"dashboard: {_describe(exc)}")
    return app
