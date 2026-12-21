"""embodiment.daemon.app.dx.setup — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The lanes' and the runs' setup. Split out of :mod:`embodiment.daemon.app` to keep each file
under 400 lines: the methods moved here unchanged and reach the rest of the app through
``self``.
"""

from __future__ import annotations

import threading
from collections import OrderedDict, deque
from pathlib import Path
from typing import Any, Optional

from embodiment import memory as memory_module
from embodiment import voice_latency as voice_latency_module
from embodiment.arrivals import inlet as inlet_module
from embodiment.arrivals.default import DEFAULT_NAME as DEFAULT_CONVERSATION_NAME
from embodiment.arrivals.default import DefaultConversation
from embodiment.daemon import arrival_turns as arrival_turns_module
from embodiment.daemon import arrival_voice as arrival_voice_module
from embodiment.daemon import context_strip as context_strip_module
from embodiment.daemon import inlet_host
from embodiment.daemon import push_relay as push_relay_module
from embodiment.daemon import todos as todos_module
from embodiment.daemon.app.codes import PERSONAS_FILENAME, _spawn_daemon_thread
from embodiment.daemon.app.lanes import ARRIVALS_SOURCE, AppLanes
from embodiment.daemon.app.roles import RoleHolder
from embodiment.daemon.app.turn_helpers import _no_playback, _nobody_holds_the_page, _whole_message
from embodiment.daemon.app.turns import (
    _LIBRARY_REPLY_MEMORY,
    _TEXT_TURN_MEMORY,
    _RecallSeen,
    _TextTurn,
    _VoiceTurn,
)
from embodiment.daemon.recall_events import BackgroundRecall, RecallEventsConfig
from embodiment.daemon.recordings import RECORDINGS_DIRNAME, RecordingStore, UtteranceTap
from embodiment.daemon.text_turns import TextTurns, TextTurnsConfig
from embodiment.personas import PersonaStore
from embodiment.runs import control as runs_control_module
from embodiment.runs import words as runs_words_module
from embodiment.translate import TranslationCache


class _SetupMixin:
    """DaemonApp: the lanes' and the runs' setup."""

    def _init_lanes(self, lanes: AppLanes) -> None:
        """The t16 lanes: background recall, typed turns, the drain worker.

        Split out of ``__init__`` only to keep that readable; it runs once, last,
        because every seam it builds closes over state set above.
        """
        self._lanes = lanes
        self._drain = lanes.drain
        #: The ONE conversation: a voice turn and a typed turn never interleave
        #: their session writes or their tool-round accounting. :class:`Session`
        #: holds no lock of its own, and both kinds of turn now reach it.
        self._conversation = threading.RLock()
        self._tls = threading.local()
        self._voice_turn: Optional[_VoiceTurn] = None
        self._floor_taken = False
        self._init_barge_hold(lanes.barge_decider)  # off by default: only counters
        self._recall_seen: "OrderedDict[str, _RecallSeen]" = OrderedDict()
        self._text_turns_recent: deque[_TextTurn] = deque(maxlen=_TEXT_TURN_MEMORY)
        self._chat_results: "OrderedDict[str, Optional[dict[str, Any]]]" = OrderedDict()
        self._translation_caches: "OrderedDict[tuple[str, str, str], TranslationCache]" = (
            OrderedDict()
        )
        #: Earlier conversations reopened for continuing (d5), least recent first.
        self._resumed: OrderedDict[str, Any] = OrderedDict()
        #: The operator's personas (t11) and each conversation's chosen persona id,
        #: keyed by session id. A conversation not listed speaks as the built-in.
        self._personas = PersonaStore(Path(self._state.dir) / PERSONAS_FILENAME)
        self._personas_folded = 0
        self._conversation_personas: OrderedDict[str, str] = OrderedDict()
        #: The conversation's model (t12): each conversation's chosen role, keyed as
        #: personas are; one holder the seam reads; the gateway's roles; voice latency.
        self._conversation_roles: OrderedDict[str, str] = OrderedDict()
        #: A conversation's language override (t14), keyed as personas are.
        self._conversation_languages: OrderedDict[str, str] = OrderedDict()
        self._role_holder = lanes.role_holder or RoleHolder(
            self._config.role, self._config.completion_deadline
        )
        self._capabilities = lanes.capabilities
        self._probe_spawn = lanes.probe_spawn or _spawn_daemon_thread
        self._voice_latency = voice_latency_module.VoiceLatency(
            Path(self._state.dir) / voice_latency_module.STORE_NAME
        )
        self._probing_roles: set[str] = set()
        self._probes_started = 0
        self._models_unavailable = 0
        self._voice_gated = 0
        #: Gwen's typed replies built from library text, so a later typed turn whose
        #: window still carries one is guarded (review of PR #98, 2026-10-24).
        self._library_replies: deque[str] = deque(maxlen=_LIBRARY_REPLY_MEMORY)
        self._text_serial = 0
        self._text_turns_run = 0
        self._text_follow_ups = 0
        self._text_busy = 0

        events_config = RecallEventsConfig(
            follow_up_window_s=self._config.follow_up_window_s,
            follow_up_threshold=self._config.follow_up_threshold,
        )
        self._recall_events = BackgroundRecall(
            recall=self._background_recall,
            complete=self._voice_complete,
            speak=self._voice_speak,
            stop_playback=self._voice_stop_playback,
            floor_held=self._floor_held,
            clock=self._clock,
            config=events_config,
            record=self._record_recall_event,
            spawn=lanes.recall_spawn,
        )
        self._recall_events.already_said = self._voice_already_said  # spoken stream (M1)
        # The typed turn runs the same orchestration with no speaker at all: its
        # "voice" collects the reply for the page, nobody can hold its floor,
        # and a whole message is one "sentence" — so a memory that lands after
        # the answer is ONE later chat message on the stream (c64), never audio.
        self._text_recall = BackgroundRecall(
            recall=self._background_recall,
            complete=self._text_complete,
            speak=self._text_speak,
            stop_playback=_no_playback,
            floor_held=_nobody_holds_the_page,
            clock=self._clock,
            config=events_config,
            record=self._record_recall_event,
            spawn=lanes.recall_spawn,
            split=_whole_message,
        )
        #: Every clip the page sends, kept as it arrived (d10); private, bounded.
        #: The room ear's sent audio, so each utterance is kept like a clip (d11).
        self._tap = UtteranceTap()
        self._utterance_starts: dict[str, int] = {}
        self._utterance_kept: dict[str, Any] = {}
        self._recordings = RecordingStore(
            Path(self._state.dir) / RECORDINGS_DIRNAME,
            on_degrade=lambda code, reason: self._record(code, reason, source="recordings"),
        )
        self._text_turns = TextTurns(
            run_text_turn=self._run_text_turn,
            session=self._locked_session,
            tts=lanes.tts,
            stt=lanes.stt,
            config=TextTurnsConfig(
                gateway_url=self._config.gateway_url,
                api_key=self._config.api_key,
                language=self._config.language,
            ),
            record=lambda code, reason: self._record(code, reason, source="text"),
            clock=self._clock,
            hold_conversation=self._hold_conversation,
            release_conversation=self._release_conversation,
            recordings=self._recordings,
        )

        self._drain_kick = threading.Event()
        self._drain_stop = threading.Event()
        self._drain_thread: Optional[threading.Thread] = None
        self._drain_kicks = 0
        self._drain_passes = 0
        self._drain_failures = 0
        self._drain_last_report: Optional[dict[str, Any]] = None
        self._embedder_seen = 0
        self._cache_seen = 0
        self._init_library(lanes.library)
        # The strip's points (D5 t20): chunked off every turn's thread, read from a snapshot.
        self._strip_extras = ""
        self._context_strip = context_strip_module.ContextStrip(
            source=self._strip_source,
            embed=context_strip_module.embed_with(lanes.embedder, memory_module.DOCUMENT_PROMPT),
            record=lambda code, reason: self._record(
                code, reason, source="context-strip", once=True
            ),
            enabled=self._config.context_strip,
            switch_valid=self._config.context_strip_valid,
        )
        self._settle_thread: Optional[threading.Thread] = None
        #: Whether each to-do is done, kept by Gwen (d16).
        self._todo_states = todos_module.TodoStates(Path(self._state.dir) / todos_module.TODOS_NAME)
        self._todos_marked = 0
        #: Set to make the settle watch look now (a conversation was ended) or exit.
        self._settle_kick = threading.Event()
        #: Conversations the operator ended with "New conversation": settled at once.
        self._ended_conversations: dict[str, float] = {}
        self._new_conversations = 0
        #: Summaries of ended conversations still being written; close() waits for them.
        self._session_closers: list[threading.Thread] = []
        self._settle_announced = 0
        self._settle_save_failures = 0
        self._conversations = lanes.conversations
        self._conversations_indexed = 0
        self._conversations_index_failures = 0
        self._conversations_waiting = 0
        self._init_mesh(lanes.mesh)
        self._init_runs(lanes)

    def _init_runs(self, lanes: AppLanes) -> None:
        """The runs lane (D5 t15), bound to this daemon's publish, ledger, scrub and log."""
        self._runs = lanes.runs
        self._runs_config = lanes.runs_config
        self._arrivals = lanes.arrivals
        # A turn the daemon starts for an arrival (D5 t17), and the arrivals' fence.
        self._arrival_turns = arrival_turns_module.ArrivalTurns(
            lanes.arrivals if lanes.arrivals is not None else getattr(lanes.runs, "arrivals", None),
            enabled=self._config.proactive_turns,
            switch_valid=self._config.proactive_turns_valid,
            clock=self._clock,
            still_waiting=self._arrival_still_waiting,
        )
        # The event inlet (D5 t18): a relayed event becomes an arrival and wakes the worker.
        self._inlet = inlet_module.EventInlet(
            lanes.arrivals if lanes.arrivals is not None else getattr(lanes.runs, "arrivals", None),
            inlet_module.InletHost(
                conversation_exists=lambda c: inlet_host.conversation_exists(
                    self._history(), self._session, c
                ),
                open_conversation=lambda c, source, kind: inlet_host.open_row(
                    self._state, c, source, kind
                ),
                publish=self._publish_and_kick,
                record=lambda code, reason: self._record(
                    code, reason, source=inlet_host.INLET_SOURCE
                ),
                open_for_events=lambda c: inlet_host.open_events_row(self._state, c),
                live_conversation=lambda: inlet_host.live_conversation(self._session),
                agent_conversation=lambda c: inlet_host.agent_conversation(
                    self._history(), self._mesh_session, c
                ),
            ),
            # The one default conversation for events (owner decision, 2026-12-15).
            default=DefaultConversation(Path(self._state.dir) / DEFAULT_CONVERSATION_NAME),
            enabled=self._config.event_inlet,
            switch_valid=self._config.event_inlet_valid,
        )
        store = (
            lanes.arrivals if lanes.arrivals is not None else getattr(lanes.runs, "arrivals", None)
        )
        self._push = push_relay_module.open_push(
            self._state.dir,
            self._config.public_hostname,
            store.unseen_count if store is not None else None,
            lambda code, reason: self._record(code, reason, source="push", once=True),
            switch_on=self._config.web_push,
        )
        self._push_off = self._push_off_status(store is not None)
        self._arrival_stop = threading.Event()
        self._arrival_host = arrival_turns_module.ArrivalHost(
            busy=self._arrival_busy,
            session_for=self._arrival_session,
            complete=self._arrival_complete,
            write=self._arrival_write,
            record=lambda code, reason: self._record(code, reason, source=ARRIVALS_SOURCE),
            silent=self._arrival_silent,
        )
        # An arrival in the audio (D5 t19): the tone, then her words at a gap.
        self._arrival_voice = arrival_voice_module.ArrivalVoice(
            arrival_voice_module.AudioHost(
                play=self._arrival_play,
                speak=self._speak_unpublished,
                live=self._live_voice_on,
                floor_held=self._arrival_floor_held,
                busy=self._arrival_speaking,
                record=lambda code, reason: self._record(code, reason, source=ARRIVALS_SOURCE),
                unseen=self._arrival_unseen,
            ),
            level=self._config.speech_level,
        )
        if self._runs is not None:
            self._runs.bind(
                publish=self._publish_and_kick,
                record=lambda code, reason, once=False: self._record(
                    code, reason, source="runs", once=once
                ),
                add_secret=self._add_secret,
                log=self._log,
            )
        self._run_control = None
        self._run_words = None
        #: The arrivals read and "mark seen" with the runs lane off (review S1 of PR 133);
        #: with the lane on, the run control serves them as before.
        self._arrivals_control = None
        if self._runs is not None:
            self._run_control = runs_control_module.RunControl(self._runs, self._runs.arrivals)
            self._run_words = runs_words_module.ByWords(self._run_control)
        elif store is not None:
            self._arrivals_control = runs_control_module.ArrivalsControl(
                store, self._publish_and_kick, self._clock
            )
        self._init_run_claims()
