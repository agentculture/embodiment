"""embodiment.daemon.app — the daemon: ears → perception → memory → turn → voice.

Task ``t15`` of the ``realtime-embodiment-app`` plan. Everything the earlier
waves built exists in isolation; this module is the wiring, and nothing else.
It owns no transport, no audio device, no model client and no HTTP handler —
each of those is a *seam* it is handed, so every one of them can be faked
(which is how this module is tested; the live rig is ``t21``'s job).

What runs, and on which thread
------------------------------
* **The ears thread.** One daemon thread with its own asyncio loop, running
  :meth:`connect` and then the event stream of an ears-only realtime client
  (:mod:`embodiment.realtime.client`). Measured against the real array:
  ``session.created`` at 30 ms, end-of-speech to transcript median 161 ms and
  p90 209 ms, 0 dropped frames over 1971 frames. It never sends ``response.create`` —
  this daemon runs the turn itself, because memory (and later vision and
  tools) must reach the prompt. The thread does no work beyond classifying an
  event: a transcription is *queued*, never answered inline, so a slow turn
  cannot make the ear deaf.
* **The turn thread.** One daemon thread draining that bounded queue and
  running :meth:`DaemonApp.run_turn` — perception, recall, the model, the
  voice — one turn at a time.
* **The caller's thread.** :meth:`DaemonApp.run` blocks on the host's
  ``stop_event`` and, every ``poll_interval_s``, calls :meth:`DaemonApp.pump`:
  the bus's heartbeat/broker clock plus the drain of the played-audio feature
  frames the voice has traced since the last tick.
* **The endpoint's own capture thread** calls the frame callback this module
  installs. That callback is bound to the *generation* of the ear that was
  attached when capture started, so a displaced ear's late frame is dropped
  and counted rather than mixed into the live session (see "one ear").

What t16 (gwen-remembers-recordings) added
-------------------------------------------
* **Recall is off the voice turn's critical path.** The turn thread no longer
  waits on memory: :class:`~embodiment.daemon.recall_events.BackgroundRecall`
  starts the recall on its own job and asks for the reply at once. A memory
  that lands before the first sentence regenerates the reply with it; one that
  lands mid-reply regenerates only the unspoken remainder; one that lands after
  is at most one follow-up — OFF until t18 measures the window and threshold.
  The voice is handed ONE sentence at a time, so the dashboard's ``reply``
  events now arrive per sentence.
* **Typed turns** (the chat page, a transcribed clip) run the same
  orchestration with no speaker: :class:`~embodiment.daemon.text_turns.TextTurns`
  joins the same session; a late memory becomes one later ``reply`` event
  carrying the typed turn's ``turn_serial`` — never audio.
* **The drain worker thread.** :meth:`DaemonApp.pump` only kicks it; it runs
  one bounded :meth:`~embodiment.daemon.drain.Drain.drain_once` per kick and
  forwards the embedder's, the vector cache's and memory's own degradation
  lists to the ledger. Closed with a share BEFORE memory, after the summary.
* **Access.** :func:`main` reads the Access env (team domain, audience, email
  allow-list) and injects the verifier into the guard; status says only
  ``off`` / ``on`` / ``incomplete``.

One ear, and the handover is said out loud
------------------------------------------
Exactly one :class:`~embodiment.audio.endpoint.AudioEndpoint` is attached at
any moment — lobes has not validated concurrent realtime sessions, so two ears
would not merely be untidy, they would be two sessions. A second
:meth:`DaemonApp.attach_ear` either **pre-empts** (detach the first, attach the
second) or is **refused**, chosen by :attr:`AppConfig.preempt_ear`, and either
way it publishes exactly ONE ``state`` event naming both ears and appends one
ledger record (:data:`APP_EAR_PREEMPTED` / :data:`APP_EAR_REFUSED`). The whole
attach runs under one lock and the previous ear is fully torn down — capture
stopped, voice closed, endpoint detached and closed — before the new one is
installed, so there is never a moment with two live capture callbacks.

Hot mic on attach, mute in the capture path
-------------------------------------------
Attaching an ear starts capture immediately (``CLAUDE.md``: "Hot mic on
``start``, always visible, always mutable") and publishes a ``mic`` event
saying so. :meth:`DaemonApp.set_mute` calls the endpoint's own ``mute``, which
each endpoint enforces *before encode* in its capture path — never in a UI —
and publishes the new state.

Reaching the dashboard from another device
-------------------------------------------
:data:`ENV_HTTP_BIND`, :data:`ENV_BIND_PUBLIC` and :data:`ENV_ALLOWED_HOSTS`
(and the ``--http-bind`` / ``--bind-public`` / ``--allowed-host`` flags that
set them) move the dashboard off loopback. One thing to know before doing it,
measured on the tailnet: **plain http on a non-localhost address cannot vouch
for the dashboard's cookie.** The event stream authenticates by cookie; the
guard vouches for a cookie only with an allow-listed ``Origin`` or
``Sec-Fetch-Site: same-origin``; a same-origin ``EventSource`` GET sends no
``Origin`` at all, and browsers send ``Sec-Fetch-*`` only to *secure contexts*
(https, or localhost). So over plain http to a tailnet address every stream
request is refused ``http-refused-cookie-without-origin`` — ten of them, in
the run that found this — and the dashboard works only on localhost or behind
TLS. Put TLS in front (``tailscale serve`` pointing at ``127.0.0.1:8823`` is
the cheapest way, and makes the page a secure context);
:meth:`DaemonApp.status` reports ``http.secure_context_required`` so a host
can see when this applies rather than discovering it as ten refusals.

Clients are information, never input
------------------------------------
:meth:`DaemonApp.attach_client` / :meth:`DaemonApp.detach_client` maintain a
count that is published as a ``clients`` event and reported by
:meth:`DaemonApp.status`. Nothing on the turn or voice path reads it: the
daemon answers whether anyone is watching or not, and attaching a client
writes nothing to disk, touches no session, and leaves ``status()`` — minus
its own ``clients`` block — byte-identical.

Degrade, never raise; and never silently
----------------------------------------
No public method here raises for an environment problem. Every fault goes
through the ONE recording path, :meth:`DaemonApp._record`: it counts the code,
appends one ledger record (crash-durable, t4) and publishes one ``degradation``
bus event. A sub-module's own fault keeps that sub-module's own code
(``voice-tts-failed``, ``recall-deadline-exceeded``, ``turn-budget-exhausted``)
because that is the name a host would look for; codes this module invents for
its own faults are prefixed ``app-``. Exception text never becomes a reason:
:func:`embodiment.safe_reason.describe_exception` is the only renderer, so no
record, log line, event or status field can carry what was said, what the model
replied, a key, or an attacker's own string.

What is NOT here
----------------
No reconnect. A dropped realtime session is recorded and the daemon keeps
running deaf until it is restarted — reconnection is a policy with its own
clocks and is not in this task. No session rotation: one
:class:`~embodiment.session.Session` per daemon run, closed at shutdown. No
live dial: :func:`http_complete`'s wire shape is this module's best reading of
an OpenAI-compatible ``/v1/chat/completions`` on the lobes gateway and is
unverified against a running one (plan task ``t21``).
"""

from __future__ import annotations

from embodiment.daemon.app_dx_arrivals import _ArrivalsMixin
from embodiment.daemon.app_dx_barge import _BargeMixin
from embodiment.daemon.app_dx_capture import _CaptureMixin
from embodiment.daemon.app_dx_chat import _ChatMixin
from embodiment.daemon.app_dx_dashboard import _DashboardMixin
from embodiment.daemon.app_dx_drain import _DrainMixin
from embodiment.daemon.app_dx_ears import _EarsMixin
from embodiment.daemon.app_dx_init import _InitMixin
from embodiment.daemon.app_dx_library import _LibraryMixin
from embodiment.daemon.app_dx_lifecycle import _LifecycleMixin
from embodiment.daemon.app_dx_memory_tools import _MemoryToolsMixin
from embodiment.daemon.app_dx_mesh import _MeshMixin
from embodiment.daemon.app_dx_mesh_reply import _MeshReplyMixin
from embodiment.daemon.app_dx_mesh_turn import _MeshTurnMixin
from embodiment.daemon.app_dx_models import _ModelsMixin
from embodiment.daemon.app_dx_personas import _PersonasMixin
from embodiment.daemon.app_dx_recall import _RecallMixin
from embodiment.daemon.app_dx_record import _RecordMixin
from embodiment.daemon.app_dx_roles import _RolesMixin
from embodiment.daemon.app_dx_routes import _RoutesMixin
from embodiment.daemon.app_dx_runs import _RunsMixin
from embodiment.daemon.app_dx_seams import _SeamsMixin
from embodiment.daemon.app_dx_settle import _SettleMixin
from embodiment.daemon.app_dx_setup import _SetupMixin
from embodiment.daemon.app_dx_status import _StatusMixin
from embodiment.daemon.app_dx_threads import _ThreadsMixin
from embodiment.daemon.app_dx_todos import _TodosMixin
from embodiment.daemon.app_dx_tools import _ToolsMixin
from embodiment.daemon.app_dx_turn import _TurnMixin
from embodiment.daemon.app_dx_typed import _TypedMixin

# Re-exported: importers and tests reach these names through this module.
# fmt: off
# isort: off
import urllib.error  # noqa: F401
import urllib.request  # noqa: F401
from embodiment import (  # noqa: F401
    memory as memory_module, mesh_judge, mesh_tools, safe_reason, silence as silence_module,
    vectors, voice_latency as voice_latency_module,
)
from embodiment.arrivals import inlet as inlet_module  # noqa: F401
from embodiment.arrivals.default import (  # noqa: F401
    DEFAULT_NAME as DEFAULT_CONVERSATION_NAME, DefaultConversation,
)
from embodiment.audio.endpoint import SAMPLE_RATE_HZ as PLAYBACK_RATE_HZ, NullEndpoint  # noqa: F401
from embodiment.audio.features import FeatureExtractor  # noqa: F401
from embodiment.bus import MESH_EVENTS, fold_degradation  # noqa: F401
from embodiment.contract import ModelResponse  # noqa: F401
from embodiment.daemon import (  # noqa: F401
    arrival_turns as arrival_turns_module, arrival_voice as arrival_voice_module, context_strip as
    context_strip_module, drain as drain_module, inlet_host, push_relay as push_relay_module,
    reading as daemon_reading, todos as todos_module,
)
from embodiment.daemon.app_codes import (  # noqa: F401
    _STALE_FRAME_TOLERANCE, APP_BARGE_IN_STOP_TIMEOUT, APP_BOOTSTRAP_DEGRADED, APP_CAPTURE_FAILED,
    APP_CLOCK_FAILED, APP_CLOSED, APP_CONVERSATION_NOT_FOUND, APP_DRAIN_FAILED,
    APP_EAR_ATTACH_FAILED, APP_EAR_DETACH_FAILED, APP_EAR_PREEMPTED, APP_EAR_RATE_UNKNOWN,
    APP_EAR_REFUSED, APP_EAR_TEARDOWN_TIMEOUT, APP_EARS_CLOSE_INCOMPLETE, APP_EARS_REDIALLED,
    APP_EARS_STREAM_ENDED, APP_EARS_THREAD_FAILED, APP_EARS_UNAVAILABLE, APP_FEATURES_FAILED,
    APP_FORGET_REFUSED, APP_FRAME_FROM_STALE_EAR, APP_FRAMES_NO_SESSION, APP_FRAMES_REFUSED,
    APP_HTTP_UNAVAILABLE, APP_NO_ENDPOINT, APP_PERSONA_MISSING, APP_PERSONAS_DEGRADED,
    APP_PUBLISH_FAILED, APP_RECALL_FAILED, APP_RECALL_MODE_UNKNOWN, APP_REMEMBER_REFUSED,
    APP_REPLY_SECRET_SCRUBBED, APP_REPLY_TRUNCATED, APP_SHUTDOWN_INCOMPLETE, APP_STT_ERROR,
    APP_STT_FRAME_MALFORMED, APP_TEXT_FOLLOW_UP_UNROUTED, APP_TEXT_TURN_BUSY,
    APP_TOOL_REPLY_UNSPOKEN, APP_TRANSCRIPT_NOT_TEXT, APP_TURN_FAILED, APP_TURN_QUEUE_FULL,
    APP_VECTOR_CACHE_DEGRADED, BARGE_IN_STOP_BOUND_S, BARGE_IN_STOP_MARGIN_S,
    CONVERSATION_PERSONAS_KEPT, ENDPOINT_PLAYBACK_QUIET, MAX_FEATURE_DRAIN, PERSONA_MISSING_TEXT,
    PERSONAS_FILENAME, RECENT_TURNS, REMEMBER_FACT_MAX_CHARS, REPLY_REDACTED, TEARDOWN_DEADLINE_S,
    TRANSCRIPT_EMPTY, TRANSCRIPT_NOT_TEXT, TRANSCRIPT_SPEECH, WARMUP_SILENCE_S, classify_transcript,
)
from embodiment.daemon.app_config import (  # noqa: F401
    AppCloseReport, AppConfig, EarHandover, TurnTiming,
)
from embodiment.daemon.app_env import (  # noqa: F401
    VECTOR_DIRNAME, _config_from_env, _runs_lane_from_env, allowed_origins_for, guard_host_of,
    inlet_credential_for, loopback_origin_hosts, parse_allowed_hosts, retire_library_index,
    speaker_role_from_env,
)
from embodiment.daemon.app_http import (  # noqa: F401
    APP_STREAM_FAILED, MAX_STREAM_CHARS, STREAM_PUBLISH_INTERVAL_S, STREAM_STEP,
    TextModelUnavailable, _wire_tool_arguments, _wire_tool_calls, http_complete,
)
from embodiment.daemon.app_lanes import (  # noqa: F401
    APP_ACTION_RECORD_FORGED, APP_ARRIVAL_GUARDED_WRITE, APP_MESH_CLAIM_UNBACKED, APP_MESH_DOWN,
    APP_MESH_FAILED, APP_MESH_GUARDED_WRITE, APP_MESH_INBOX_FULL, APP_MESH_JUDGE_FAILED,
    APP_MESH_NICK_TAKEN, APP_MESH_REPLY_FAILED, APP_MESH_ROUTE_UNAVAILABLE, ARRIVAL_GUARDED_REASON,
    ARRIVALS_SOURCE, CHAT_ROUTED_FIELD, FETCH_SOURCE_TOOL, MESH_AGENT_FIELD,
    MESH_CONVERSATIONS_KEPT, MESH_EVENT_KIND, MESH_GUARDED_REASON, MESH_INBOUND_NOTE,
    MESH_INBOX_SIZE, MESH_JUDGE_ROLE, MESH_PENDING_ANSWERS, MESH_ROUTE_ROLES, MESH_VIA,
    WINDOW_DERIVED_NOTE, AppFactories, AppLanes, ConversationLane, MeshLane, nick_retry_wait,
)
from embodiment.daemon.app_library import (  # noqa: F401
    APP_CONVERSATIONS_INDEX_FAILED, APP_LIBRARY_DEGRADED, APP_LIBRARY_GUARDED_WRITE,
    APP_LIBRARY_INDEX_RETIRED, APP_LIBRARY_UNAVAILABLE, APP_TODO_NOT_SAVED, APP_TODOS_DEGRADED,
    LIBRARY_ANCHOR_BUDGET_S, LIBRARY_CATALOG_INTERVAL_S, LIBRARY_CATCH_UP_S,
    LIBRARY_DOCUMENT_CACHE_ITEMS, LIBRARY_GUARDED_REASON, LIBRARY_SEARCH_LIMIT,
    LIBRARY_UNAVAILABLE_CODE, NEW_CONVERSATION_WAIT_S, SETTLE_CHECK_S, TODO_CHECK_INTERVAL_S,
    TODO_ROUND_TRIP_BOUND_S, LibraryItemUnknown, LibraryLane, _LibraryDue, build_library_lane,
)
from embodiment.daemon.app_main import main  # noqa: F401
from embodiment.daemon.app_models import (  # noqa: F401
    APP_CHAT_TURN_FAILED, APP_RECALL_LEXICAL_BLIND, APP_RECALL_STORE_LARGE,
    APP_TEXT_MODEL_UNAVAILABLE, APP_VOICE_PROBE_UNMEASURED, APP_VOICE_ROLE_GATED, CHAT_HOST_FIELD,
    CHAT_LATENCY_FIELD, CHAT_MODEL_FIELD, CHAT_RESULT_FIELDS, CHAT_ROLE_FIELD,
    CONVERSATION_ROLES_KEPT, MAX_CHAT_RESULTS, MEMORY_DEADLINE_EXCEEDED, MEMORY_MODE_EXACT,
    ORIGINAL_FIELD, RECALL_COMFORTABLE_RECORDS, RECALL_DEADLINE_CAP_S, RECALL_EMBED_P90_S,
    RECALL_P90_CEILING_RECORDS, RECALL_RESULTS_DOC, RECALL_SCORE_S_PER_RECORD, RECALL_SLACK_S,
    RECALL_STORE_WARNINGS, RESUMED_CONVERSATIONS, TRANSLATE_LATENCY_FIELD, TRANSLATE_VIA_FIELD,
    TRANSLATION_CACHES_KEPT, TRANSLATION_LANGUAGES, VOICE_GATE_FIELD, derive_recall_deadline,
    text_model_unavailable_text, voice_gate_text,
)
from embodiment.daemon.app_names import (  # noqa: F401
    ACCESS_MODE_INCOMPLETE, ACCESS_MODE_OFF, ACCESS_MODE_ON, APP_CLOSE_SHARE, APP_SOURCE,
    CHAT_ROUTE, DEFAULT_SPEAKER_ROLE, ENV_ALLOWED_HOSTS, ENV_BIND_PUBLIC, ENV_HTTP_BIND,
    ENV_LISTEN_ON_START, ENV_PUBLIC_HOSTNAME, ENV_RECALL_MODE, ENV_S2S_ROLE, ENV_SPEAKER_ROLE,
    MAX_DEGRADATION_CODES, MAX_REASON_CHARS, RECALL_MODE_KEYWORD, RECALL_MODE_SEMANTIC,
    RECALL_MODES, WINDOW_HEADER, close_budget_for,
)
from embodiment.daemon.app_prompts import (  # noqa: F401
    CLOCK_LINE_PATTERN, CLOCK_LINE_PREFIX, CLOCK_ZONE, CLOCK_ZONE_AVAILABLE, CLOCK_ZONE_NAME,
    CONVERSATIONS_TOOL_PROMPT, FALLBACK_TEXT_EN, FORGET_FACT_DESCRIPTION, FORGET_ID_DESCRIPTION,
    FORGET_TEXT_TOP_K, FORGET_TOOL_DESCRIPTION, FORGET_TOOL_NAME, HEBREW_DAYS, LIBRARY_TOOL_PROMPT,
    PREVIOUS_SOURCES_FOOTER, PREVIOUS_SOURCES_HEADER, REMEMBER_FACT_DESCRIPTION,
    REMEMBER_TOOL_DESCRIPTION, REMEMBER_TOOL_NAME, REMEMBER_TOOL_PROMPT, RUN_SENT_CONFIRMATION,
    SINCE_LINE_PREFIX, SUMMARY_MAX_TOKENS, SUMMARY_PROMPT, TODOS_TOOL_PROMPT, TOOL_CONFIRMATION,
    TOOL_CONFIRMATION_EN, clock_line, previous_sources_line, since_line,
)
from embodiment.daemon.app_roles import (  # noqa: F401
    RoleHolder, _LiveText, gateway_seam, gateway_summariser,
)
from embodiment.daemon.app_sources import (  # noqa: F401
    chat_source, library_chat_source, paragraph_anchor, reader_anchor, user_turn_asks,
)
from embodiment.daemon.app_status import (  # noqa: F401
    _endpoint_rate_or_none, access_mode_of, drain_budget_for, recall_mode_from_env,
)
from embodiment.daemon.app_turn_helpers import _compose_prompt  # noqa: F401
from embodiment.daemon.app_turns import (  # noqa: F401
    _ChatTarget, _fallback_terms, _lexical_can_index, _previous_page_sources, _TextTurn,
    _Translation,
)
from embodiment.daemon.history import (  # noqa: F401
    CORRECTION_FIELD, CORRECTION_RUN_CLAIM, CORRECTS_FIELD, SETTLED_NAME, STAMP_GENERATED,
    STAMP_RECEIVED, STAMP_TRANSCRIBED, STAMP_WITNESSED, TURN_REF_FIELD, VIA_EVENT, VIA_SPOKEN,
    VIA_TYPED, ConversationHistory, SettledLedger, clip_via, settled, stamp, stamps,
)
from embodiment.daemon.lifecycle import DEFAULT_SHUTDOWN_DEADLINE  # noqa: F401
from embodiment.daemon.recall_events import (  # noqa: F401
    PURPOSE_FOLLOW_UP, BackgroundRecall, CompletionRequest, Recalled, RecallEventsConfig,
    Unprompted, UnpromptedEvent,
)
from embodiment.daemon.recordings import (  # noqa: F401
    RECORDINGS_DIRNAME, RecordingStore, UtteranceTap,
)
from embodiment.daemon.state import SESSIONS_DIRNAME, DaemonState  # noqa: F401
from embodiment.daemon.text_turns import TextTurns, TextTurnsConfig  # noqa: F401
from embodiment.daemon.todos import BY_OPERATOR, valid_todo_id  # noqa: F401
from embodiment.http import server as server_module  # noqa: F401
from embodiment.library import (  # noqa: F401
    conversations as conversations_module, reading as reading_module, tools as library_tools, web as
    web_module,
)
from embodiment.library.checklist import parse_group, recording_id_of  # noqa: F401
from embodiment.library.client import LibraryError  # noqa: F401
from embodiment.library.document import Document  # noqa: F401
from embodiment.library.markdown import clean_text as markdown_clean_text  # noqa: F401
from embodiment.library.todo_source import (  # noqa: F401
    UNAVAILABLE as TODOS_UNAVAILABLE, TodoSource,
)
from embodiment.memory import PRIVATE, render_recalled  # noqa: F401
from embodiment.mesh_asks import (  # noqa: F401
    EXPIRED, MAX_TEXT_CHARS as MESH_MAX_TEXT_CHARS, REFUSE_RATE, THREAD_PREFIX,
)
from embodiment.mesh_client import MeshClient, MeshMessage, PresenceGauge  # noqa: F401
from embodiment.perception import perceive  # noqa: F401
from embodiment.persona_prompt import compose_base, tool_prompt_language  # noqa: F401
from embodiment.personas import (  # noqa: F401
    BUILTIN_ID, LANGUAGES, Persona, PersonaError, PersonaStore, builtin_persona,
)
from embodiment.realtime import wire  # noqa: F401
from embodiment.realtime.client import RealtimeConfig, RealtimeEars  # noqa: F401
from embodiment.runs import (  # noqa: F401
    claims as run_claims_module, control as runs_control_module, lane as runs_lane_module, replies
    as runs_replies, tool as runs_tool_module, words as runs_words_module,
)
from embodiment.runs.book import TERMINAL_STATES as RUN_TERMINAL_STATES  # noqa: F401
from embodiment.runs.config import RunsConfig  # noqa: F401
from embodiment.session import (  # noqa: F401
    ASK_RECORD_TYPE, PERSONA_FIELD, STARTED_BY_FIELD as SESSION_STARTED_BY_FIELD, Session,
)
from embodiment.tools import BOUND_REGISTRY_ATTR, ToolRegistry, ToolSpec, bind_tools  # noqa: F401
from embodiment.translate import OriginalText, TranslationCache, translated_complete  # noqa: F401
from embodiment.turn import (  # noqa: F401
    DEGRADED_SEAM_ABORTED, FALLBACK_TEXT, SYSTEM_PROMPT, TurnConfig, TurnResult, turn as
    run_one_turn,
)
# isort: on

__all__ = [
    "APP_SOURCE", "CHAT_ROUTE", "WINDOW_HEADER", "MAX_REASON_CHARS", "MAX_DEGRADATION_CODES",
    "MAX_FEATURE_DRAIN", "APP_BOOTSTRAP_DEGRADED", "APP_CAPTURE_FAILED", "APP_FRAMES_NO_SESSION",
    "APP_FRAMES_REFUSED", "APP_REPLY_SECRET_SCRUBBED", "APP_REMEMBER_REFUSED", "REMEMBER_TOOL_NAME",
    "REMEMBER_TOOL_PROMPT", "FORGET_TOOL_NAME", "FORGET_TOOL_DESCRIPTION", "FORGET_ID_DESCRIPTION",
    "CLOCK_ZONE_NAME", "CLOCK_ZONE", "CLOCK_LINE_PREFIX", "CLOCK_LINE_PATTERN", "HEBREW_DAYS",
    "clock_line", "REMEMBER_FACT_MAX_CHARS", "REPLY_REDACTED", "RECENT_TURNS", "TurnTiming",
    "APP_EAR_TEARDOWN_TIMEOUT", "APP_BARGE_IN_STOP_TIMEOUT", "TEARDOWN_DEADLINE_S",
    "BARGE_IN_STOP_BOUND_S", "APP_RECALL_FAILED", "APP_RECALL_LEXICAL_BLIND",
    "APP_RECALL_STORE_LARGE", "RECALL_RESULTS_DOC", "RECALL_EMBED_P90_S",
    "RECALL_SCORE_S_PER_RECORD", "RECALL_SLACK_S", "RECALL_DEADLINE_CAP_S",
    "RECALL_COMFORTABLE_RECORDS", "RECALL_P90_CEILING_RECORDS", "RECALL_STORE_WARNINGS",
    "derive_recall_deadline", "ENDPOINT_PLAYBACK_QUIET", "APP_CLOSED", "APP_EARS_STREAM_ENDED",
    "APP_EARS_CLOSE_INCOMPLETE", "APP_EARS_REDIALLED", "APP_EAR_RATE_UNKNOWN",
    "APP_EARS_THREAD_FAILED", "APP_EARS_UNAVAILABLE", "APP_EAR_ATTACH_FAILED",
    "APP_EAR_DETACH_FAILED", "APP_EAR_PREEMPTED", "APP_EAR_REFUSED", "APP_FEATURES_FAILED",
    "APP_FRAME_FROM_STALE_EAR", "APP_HTTP_UNAVAILABLE", "APP_NO_ENDPOINT", "APP_PUBLISH_FAILED",
    "APP_SHUTDOWN_INCOMPLETE", "APP_STT_ERROR", "APP_STT_FRAME_MALFORMED", "TRANSCRIPT_EMPTY",
    "TRANSCRIPT_NOT_TEXT", "TRANSCRIPT_SPEECH", "APP_TRANSCRIPT_NOT_TEXT", "APP_TURN_FAILED",
    "APP_TURN_QUEUE_FULL", "AppConfig", "AppFactories", "AppCloseReport", "EarHandover",
    "DaemonApp", "http_complete", "gateway_seam", "gateway_summariser", "RoleHolder",
    "TextModelUnavailable", "APP_TEXT_MODEL_UNAVAILABLE", "APP_VOICE_ROLE_GATED",
    "APP_VOICE_PROBE_UNMEASURED", "CHAT_ROLE_FIELD", "CHAT_MODEL_FIELD", "CHAT_HOST_FIELD",
    "VOICE_GATE_FIELD", "TRANSLATE_VIA_FIELD", "CHAT_LATENCY_FIELD", "TRANSLATE_LATENCY_FIELD",
    "voice_gate_text", "text_model_unavailable_text", "ENV_HTTP_BIND", "ENV_BIND_PUBLIC",
    "ENV_ALLOWED_HOSTS", "ENV_PUBLIC_HOSTNAME", "APP_CLOSE_SHARE", "close_budget_for",
    "guard_host_of", "allowed_origins_for", "loopback_origin_hosts", "SUMMARY_PROMPT",
    "SUMMARY_MAX_TOKENS", "ENV_RECALL_MODE", "ENV_S2S_ROLE", "ENV_SPEAKER_ROLE",
    "DEFAULT_SPEAKER_ROLE", "speaker_role_from_env", "RECALL_MODE_SEMANTIC", "RECALL_MODE_KEYWORD",
    "RECALL_MODES", "ACCESS_MODE_OFF", "ACCESS_MODE_ON", "ACCESS_MODE_INCOMPLETE",
    "APP_RECALL_MODE_UNKNOWN", "APP_DRAIN_FAILED", "APP_VECTOR_CACHE_DEGRADED",
    "APP_TEXT_TURN_BUSY", "APP_TEXT_FOLLOW_UP_UNROUTED", "AppLanes", "chat_source",
    "drain_budget_for", "access_mode_of", "recall_mode_from_env", "main",
    # Re-exported: importers and tests reach these through this module, and
    # the code that used them here moved to the app_* modules beside it.
    "APP_LIBRARY_INDEX_RETIRED", "APP_STREAM_FAILED", "BARGE_IN_STOP_MARGIN_S", "CHAT_ROUTED_FIELD",
    "CONVERSATIONS_TOOL_PROMPT", "ConversationLane", "ENV_LISTEN_ON_START",
    "LIBRARY_DOCUMENT_CACHE_ITEMS", "LIBRARY_TOOL_PROMPT", "MAX_STREAM_CHARS", "MESH_JUDGE_ROLE",
    "MeshClient", "PREVIOUS_SOURCES_FOOTER", "PREVIOUS_SOURCES_HEADER", "PresenceGauge",
    "RealtimeConfig", "RealtimeEars", "SINCE_LINE_PREFIX", "STREAM_PUBLISH_INTERVAL_S",
    "STREAM_STEP", "TODOS_TOOL_PROMPT", "TODO_CHECK_INTERVAL_S", "TODO_ROUND_TRIP_BOUND_S",
    "VECTOR_DIRNAME", "WINDOW_DERIVED_NOTE", "_config_from_env", "_runs_lane_from_env",
    "_wire_tool_arguments", "_wire_tool_calls", "build_library_lane", "inlet_credential_for",
    "library_chat_source", "parse_allowed_hosts", "retire_library_index", "urllib",
]


class DaemonApp(
    _InitMixin, _SetupMixin, _RunsMixin, _ArrivalsMixin, _RecordMixin, _LifecycleMixin, _EarsMixin,
    _CaptureMixin, _TurnMixin, _SeamsMixin, _TypedMixin, _ChatMixin, _PersonasMixin, _RolesMixin,
    _ModelsMixin, _RoutesMixin, _ToolsMixin, _LibraryMixin, _SettleMixin, _MeshMixin,
    _MeshReplyMixin, _MeshTurnMixin, _TodosMixin, _DrainMixin, _MemoryToolsMixin, _RecallMixin,
    _ThreadsMixin, _BargeMixin, _DashboardMixin, _StatusMixin,
):
    """The wiring: one ear, one turn at a time, everything published."""
# fmt: on
