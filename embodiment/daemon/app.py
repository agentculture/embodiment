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

import asyncio
import contextlib
import json
import queue
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict, deque
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, cast

from embodiment import memory as memory_module
from embodiment import mesh_judge, mesh_tools, safe_reason
from embodiment import silence as silence_module
from embodiment import vectors
from embodiment import voice_latency as voice_latency_module
from embodiment.arrivals import inlet as inlet_module
from embodiment.arrivals.default import DEFAULT_NAME as DEFAULT_CONVERSATION_NAME
from embodiment.arrivals.default import DefaultConversation
from embodiment.audio.endpoint import SAMPLE_RATE_HZ as PLAYBACK_RATE_HZ
from embodiment.audio.endpoint import NullEndpoint
from embodiment.audio.features import FeatureExtractor
from embodiment.bus import MESH_EVENTS, fold_degradation
from embodiment.contract import ModelResponse
from embodiment.daemon import arrival_turns as arrival_turns_module
from embodiment.daemon import arrival_voice as arrival_voice_module
from embodiment.daemon import context_strip as context_strip_module
from embodiment.daemon import drain as drain_module
from embodiment.daemon import inlet_host
from embodiment.daemon import push_relay as push_relay_module
from embodiment.daemon import reading as daemon_reading
from embodiment.daemon import todos as todos_module
from embodiment.daemon.app_codes import (
    _EARS_CLOSE_GRACE_S,
    _STALE_FRAME_TOLERANCE,
    APP_BARGE_IN_STOP_TIMEOUT,
    APP_BOOTSTRAP_DEGRADED,
    APP_CAPTURE_FAILED,
    APP_CLOCK_FAILED,
    APP_CLOSED,
    APP_CONVERSATION_NOT_FOUND,
    APP_DRAIN_FAILED,
    APP_EAR_ATTACH_FAILED,
    APP_EAR_DETACH_FAILED,
    APP_EAR_PREEMPTED,
    APP_EAR_RATE_UNKNOWN,
    APP_EAR_REFUSED,
    APP_EAR_TEARDOWN_TIMEOUT,
    APP_EARS_CLOSE_INCOMPLETE,
    APP_EARS_REDIALLED,
    APP_EARS_STREAM_ENDED,
    APP_EARS_THREAD_FAILED,
    APP_EARS_UNAVAILABLE,
    APP_FEATURES_FAILED,
    APP_FORGET_REFUSED,
    APP_FRAME_FROM_STALE_EAR,
    APP_FRAMES_NO_SESSION,
    APP_FRAMES_REFUSED,
    APP_HTTP_UNAVAILABLE,
    APP_NO_ENDPOINT,
    APP_PERSONA_MISSING,
    APP_PERSONAS_DEGRADED,
    APP_PUBLISH_FAILED,
    APP_RECALL_FAILED,
    APP_RECALL_MODE_UNKNOWN,
    APP_REMEMBER_REFUSED,
    APP_REPLY_SECRET_SCRUBBED,
    APP_REPLY_TRUNCATED,
    APP_SHUTDOWN_INCOMPLETE,
    APP_STT_ERROR,
    APP_STT_FRAME_MALFORMED,
    APP_TEXT_FOLLOW_UP_UNROUTED,
    APP_TEXT_TURN_BUSY,
    APP_TOOL_REPLY_UNSPOKEN,
    APP_TRANSCRIPT_NOT_TEXT,
    APP_TURN_FAILED,
    APP_TURN_QUEUE_FULL,
    APP_VECTOR_CACHE_DEGRADED,
    BARGE_IN_STOP_BOUND_S,
    BARGE_IN_STOP_MARGIN_S,
    CONVERSATION_PERSONAS_KEPT,
    ENDPOINT_PLAYBACK_QUIET,
    MAX_FEATURE_DRAIN,
    PERSONA_MISSING_TEXT,
    PERSONAS_FILENAME,
    RECENT_TURNS,
    REMEMBER_FACT_MAX_CHARS,
    REPLY_REDACTED,
    TEARDOWN_DEADLINE_S,
    TRANSCRIPT_EMPTY,
    TRANSCRIPT_NOT_TEXT,
    TRANSCRIPT_SPEECH,
    WARMUP_SILENCE_S,
    _as_text,
    _describe,
    _finite_or_none,
    _is_timeout,
    _safe_name,
    _safe_reason_text,
    _spawn_daemon_thread,
    classify_transcript,
)
from embodiment.daemon.app_config import (
    _UTTERANCES_HELD,
    AppCloseReport,
    AppConfig,
    EarHandover,
    TurnTiming,
    _EarsSession,
    _Heard,
)
from embodiment.daemon.app_dx_arrivals import _ArrivalsMixin
from embodiment.daemon.app_dx_capture import _CaptureMixin
from embodiment.daemon.app_dx_chat import _ChatMixin
from embodiment.daemon.app_dx_ears import _EarsMixin
from embodiment.daemon.app_dx_init import _InitMixin
from embodiment.daemon.app_dx_lifecycle import _LifecycleMixin
from embodiment.daemon.app_dx_record import _RecordMixin
from embodiment.daemon.app_dx_runs import _RunsMixin
from embodiment.daemon.app_dx_seams import _SeamsMixin
from embodiment.daemon.app_dx_setup import _SetupMixin
from embodiment.daemon.app_dx_turn import _TurnMixin
from embodiment.daemon.app_dx_typed import _TypedMixin
from embodiment.daemon.app_env import (
    VECTOR_DIRNAME,
    _config_from_env,
    _runs_lane_from_env,
    allowed_origins_for,
    guard_host_of,
    inlet_credential_for,
    loopback_origin_hosts,
    parse_allowed_hosts,
    retire_library_index,
    speaker_role_from_env,
)
from embodiment.daemon.app_http import (
    APP_STREAM_FAILED,
    MAX_STREAM_CHARS,
    STREAM_PUBLISH_INTERVAL_S,
    STREAM_STEP,
    TextModelUnavailable,
    _reasoning_only,
    _wire_tool_arguments,
    _wire_tool_calls,
    http_complete,
)
from embodiment.daemon.app_lanes import (
    _MESH_NOTICES,
    APP_ACTION_RECORD_FORGED,
    APP_ARRIVAL_GUARDED_WRITE,
    APP_MESH_CLAIM_UNBACKED,
    APP_MESH_DOWN,
    APP_MESH_FAILED,
    APP_MESH_GUARDED_WRITE,
    APP_MESH_INBOX_FULL,
    APP_MESH_JUDGE_FAILED,
    APP_MESH_NICK_TAKEN,
    APP_MESH_REPLY_FAILED,
    APP_MESH_ROUTE_UNAVAILABLE,
    ARRIVAL_GUARDED_REASON,
    ARRIVALS_SOURCE,
    CHAT_ROUTED_FIELD,
    FETCH_SOURCE_TOOL,
    MESH_AGENT_FIELD,
    MESH_CONVERSATIONS_KEPT,
    MESH_EVENT_KIND,
    MESH_GUARDED_REASON,
    MESH_INBOUND_NOTE,
    MESH_INBOX_SIZE,
    MESH_JUDGE_ROLE,
    MESH_PENDING_ANSWERS,
    MESH_ROUTE_ROLES,
    MESH_VIA,
    WINDOW_DERIVED_NOTE,
    AppFactories,
    AppLanes,
    ConversationLane,
    MeshLane,
    _no_mesh_ask,
    nick_retry_wait,
)
from embodiment.daemon.app_library import (
    APP_CONVERSATIONS_INDEX_FAILED,
    APP_LIBRARY_DEGRADED,
    APP_LIBRARY_GUARDED_WRITE,
    APP_LIBRARY_INDEX_RETIRED,
    APP_LIBRARY_UNAVAILABLE,
    APP_TODO_NOT_SAVED,
    APP_TODOS_DEGRADED,
    LIBRARY_ANCHOR_BUDGET_S,
    LIBRARY_CATALOG_INTERVAL_S,
    LIBRARY_CATCH_UP_S,
    LIBRARY_DOCUMENT_CACHE_ITEMS,
    LIBRARY_GUARDED_REASON,
    LIBRARY_SEARCH_LIMIT,
    LIBRARY_UNAVAILABLE_CODE,
    NEW_CONVERSATION_WAIT_S,
    SETTLE_CHECK_S,
    TODO_CHECK_INTERVAL_S,
    TODO_ROUND_TRIP_BOUND_S,
    LibraryItemUnknown,
    LibraryLane,
    _catalog_meta,
    _LibraryDue,
    _text_or_empty,
    _TodosUnavailable,
    build_library_lane,
)
from embodiment.daemon.app_main import main
from embodiment.daemon.app_models import (
    APP_CHAT_TURN_FAILED,
    APP_RECALL_LEXICAL_BLIND,
    APP_RECALL_STORE_LARGE,
    APP_TEXT_MODEL_UNAVAILABLE,
    APP_VOICE_PROBE_UNMEASURED,
    APP_VOICE_ROLE_GATED,
    CHAT_HOST_FIELD,
    CHAT_LATENCY_FIELD,
    CHAT_MODEL_FIELD,
    CHAT_RESULT_FIELDS,
    CHAT_ROLE_FIELD,
    CONVERSATION_ROLES_KEPT,
    MAX_CHAT_RESULTS,
    MEMORY_DEADLINE_EXCEEDED,
    MEMORY_MODE_EXACT,
    ORIGINAL_FIELD,
    RECALL_COMFORTABLE_RECORDS,
    RECALL_DEADLINE_CAP_S,
    RECALL_EMBED_P90_S,
    RECALL_P90_CEILING_RECORDS,
    RECALL_RESULTS_DOC,
    RECALL_SCORE_S_PER_RECORD,
    RECALL_SLACK_S,
    RECALL_STORE_WARNINGS,
    RESUMED_CONVERSATIONS,
    TRANSLATE_LATENCY_FIELD,
    TRANSLATE_VIA_FIELD,
    TRANSLATION_CACHES_KEPT,
    TRANSLATION_LANGUAGES,
    VOICE_GATE_FIELD,
    _fixed_reply,
    _late_result,
    _new_turn_ref,
    _store_level,
    _valid_request_id,
    derive_recall_deadline,
    text_model_unavailable_text,
    voice_gate_text,
)
from embodiment.daemon.app_names import (
    _EARS_CLOSE_WAIT_SHARE,
    _EARS_LOOP_WAIT_SHARE,
    _EARS_STEP_END,
    _EARS_STEP_FRACTION,
    _SUMMARY_STEP_FRACTION,
    ACCESS_MODE_INCOMPLETE,
    ACCESS_MODE_OFF,
    ACCESS_MODE_ON,
    APP_CLOSE_SHARE,
    APP_SOURCE,
    CHAT_ROUTE,
    DEFAULT_SPEAKER_ROLE,
    ENV_ALLOWED_HOSTS,
    ENV_BIND_PUBLIC,
    ENV_HTTP_BIND,
    ENV_LISTEN_ON_START,
    ENV_PUBLIC_HOSTNAME,
    ENV_RECALL_MODE,
    ENV_S2S_ROLE,
    ENV_SPEAKER_ROLE,
    MAX_DEGRADATION_CODES,
    MAX_REASON_CHARS,
    RECALL_MODE_KEYWORD,
    RECALL_MODE_SEMANTIC,
    RECALL_MODES,
    WINDOW_HEADER,
    close_budget_for,
)
from embodiment.daemon.app_prompts import (
    _ASK_STEMS,
    _FORGET_REFUSAL_BY_CODE,
    CLOCK_LINE_PATTERN,
    CLOCK_LINE_PREFIX,
    CLOCK_ZONE,
    CLOCK_ZONE_AVAILABLE,
    CLOCK_ZONE_NAME,
    CONVERSATIONS_TOOL_PROMPT,
    FALLBACK_TEXT_EN,
    FORGET_FACT_DESCRIPTION,
    FORGET_ID_DESCRIPTION,
    FORGET_TEXT_TOP_K,
    FORGET_TOOL_DESCRIPTION,
    FORGET_TOOL_NAME,
    HEBREW_DAYS,
    LIBRARY_TOOL_PROMPT,
    PREVIOUS_SOURCES_FOOTER,
    PREVIOUS_SOURCES_HEADER,
    REMEMBER_FACT_DESCRIPTION,
    REMEMBER_TOOL_DESCRIPTION,
    REMEMBER_TOOL_NAME,
    REMEMBER_TOOL_PROMPT,
    RUN_SENT_CONFIRMATION,
    SINCE_LINE_PREFIX,
    SUMMARY_MAX_TOKENS,
    SUMMARY_PROMPT,
    TODOS_TOOL_PROMPT,
    TOOL_CONFIRMATION,
    TOOL_CONFIRMATION_EN,
    _fallback_code,
    _now_local,
    _says_something,
    clock_line,
    previous_sources_line,
    since_line,
)
from embodiment.daemon.app_roles import (
    RoleHolder,
    _LiveText,
    _mesh_presence,
    gateway_seam,
    gateway_summariser,
)
from embodiment.daemon.app_sources import (
    _catalog_entry,
    _library_code,
    _LockedSession,
    _parse_todo_item,
    _RecordedRetrieve,
    _typed_sources,
    _TypedReply,
    chat_source,
    library_chat_source,
    paragraph_anchor,
    reader_anchor,
    user_turn_asks,
)
from embodiment.daemon.app_status import (
    _access_status,
    _drop_archived,
    _endpoint_degraded,
    _endpoint_rate_or_none,
    _http_status,
    _memory_status,
    _playback_conditions,
    _probe,
    _rendered_ids,
    _safe_record_id,
    _semantic_available,
    _semantic_view,
    _session_status,
    _target_verification,
    access_mode_of,
    drain_budget_for,
    recall_mode_from_env,
)
from embodiment.daemon.app_turn_helpers import (
    _actions_trace,
    _answered,
    _as_seam,
    _compose_prompt,
    _continuation,
    _fell_back,
    _logged_field,
    _logged_persona,
    _matching_ids,
    _mesh_addressed,
    _mesh_health_of,
    _no_playback,
    _nobody_holds_the_page,
    _note_actions,
    _replay_after_tool_round,
    _reply_text,
    _spoken_cut,
    _stop_after_refusal,
    _target_trace,
    _tool_prompts,
    _voice_final,
    _whole_message,
    _with_original,
)
from embodiment.daemon.app_turns import (
    _LIBRARY_REPLY_MEMORY,
    _RECALL_INDEX_SIZE,
    _TEXT_TURN_MEMORY,
    _ChatTarget,
    _fallback_terms,
    _ForgetTextRefusal,
    _lexical_can_index,
    _MeshInbound,
    _normalised_fact,
    _operator_turn,
    _previous_page_sources,
    _RecallSeen,
    _TextTurn,
    _Translation,
    _VoiceTurn,
)
from embodiment.daemon.history import (
    CORRECTION_FIELD,
    CORRECTION_RUN_CLAIM,
    CORRECTS_FIELD,
    SETTLED_NAME,
    STAMP_GENERATED,
    STAMP_RECEIVED,
    STAMP_TRANSCRIBED,
    STAMP_WITNESSED,
    TURN_REF_FIELD,
    VIA_EVENT,
    VIA_SPOKEN,
    VIA_TYPED,
    ConversationHistory,
    SettledLedger,
    clip_via,
    settled,
    stamp,
    stamps,
)
from embodiment.daemon.lifecycle import DEFAULT_SHUTDOWN_DEADLINE
from embodiment.daemon.recall_events import (
    PURPOSE_FOLLOW_UP,
    BackgroundRecall,
    CompletionRequest,
    Recalled,
    RecallEventsConfig,
    Unprompted,
    UnpromptedEvent,
)
from embodiment.daemon.recordings import RECORDINGS_DIRNAME, RecordingStore, UtteranceTap
from embodiment.daemon.state import SESSIONS_DIRNAME, DaemonState
from embodiment.daemon.text_turns import TextTurns, TextTurnsConfig
from embodiment.daemon.todos import BY_OPERATOR, valid_todo_id
from embodiment.http import server as server_module
from embodiment.library import conversations as conversations_module
from embodiment.library import reading as reading_module
from embodiment.library import tools as library_tools
from embodiment.library import web as web_module
from embodiment.library.checklist import parse_group, recording_id_of
from embodiment.library.client import LibraryError
from embodiment.library.document import Document
from embodiment.library.markdown import clean_text as markdown_clean_text
from embodiment.library.todo_source import UNAVAILABLE as TODOS_UNAVAILABLE
from embodiment.library.todo_source import TodoSource
from embodiment.memory import PRIVATE, render_recalled
from embodiment.mesh_asks import EXPIRED
from embodiment.mesh_asks import MAX_TEXT_CHARS as MESH_MAX_TEXT_CHARS
from embodiment.mesh_asks import REFUSE_RATE, THREAD_PREFIX
from embodiment.mesh_client import MeshClient, MeshMessage, PresenceGauge
from embodiment.perception import perceive
from embodiment.persona_prompt import compose_base, tool_prompt_language
from embodiment.personas import (
    BUILTIN_ID,
    LANGUAGES,
    Persona,
    PersonaError,
    PersonaStore,
    builtin_persona,
)
from embodiment.realtime import wire
from embodiment.realtime.client import RealtimeConfig, RealtimeEars
from embodiment.runs import claims as run_claims_module
from embodiment.runs import control as runs_control_module
from embodiment.runs import lane as runs_lane_module
from embodiment.runs import replies as runs_replies
from embodiment.runs import tool as runs_tool_module
from embodiment.runs import words as runs_words_module
from embodiment.runs.book import TERMINAL_STATES as RUN_TERMINAL_STATES
from embodiment.runs.config import RunsConfig
from embodiment.session import ASK_RECORD_TYPE, PERSONA_FIELD
from embodiment.session import STARTED_BY_FIELD as SESSION_STARTED_BY_FIELD
from embodiment.session import Session
from embodiment.tools import BOUND_REGISTRY_ATTR, ToolRegistry, ToolSpec, bind_tools
from embodiment.translate import OriginalText, TranslationCache, translated_complete
from embodiment.turn import (
    DEGRADED_SEAM_ABORTED,
    FALLBACK_TEXT,
    SYSTEM_PROMPT,
    TurnConfig,
    TurnResult,
)
from embodiment.turn import turn as run_one_turn

__all__ = [
    "APP_SOURCE",
    "CHAT_ROUTE",
    "WINDOW_HEADER",
    "MAX_REASON_CHARS",
    "MAX_DEGRADATION_CODES",
    "MAX_FEATURE_DRAIN",
    "APP_BOOTSTRAP_DEGRADED",
    "APP_CAPTURE_FAILED",
    "APP_FRAMES_NO_SESSION",
    "APP_FRAMES_REFUSED",
    "APP_REPLY_SECRET_SCRUBBED",
    "APP_REMEMBER_REFUSED",
    "REMEMBER_TOOL_NAME",
    "REMEMBER_TOOL_PROMPT",
    "FORGET_TOOL_NAME",
    "FORGET_TOOL_DESCRIPTION",
    "FORGET_ID_DESCRIPTION",
    "CLOCK_ZONE_NAME",
    "CLOCK_ZONE",
    "CLOCK_LINE_PREFIX",
    "CLOCK_LINE_PATTERN",
    "HEBREW_DAYS",
    "clock_line",
    "REMEMBER_FACT_MAX_CHARS",
    "REPLY_REDACTED",
    "RECENT_TURNS",
    "TurnTiming",
    "APP_EAR_TEARDOWN_TIMEOUT",
    "APP_BARGE_IN_STOP_TIMEOUT",
    "TEARDOWN_DEADLINE_S",
    "BARGE_IN_STOP_BOUND_S",
    "APP_RECALL_FAILED",
    "APP_RECALL_LEXICAL_BLIND",
    "APP_RECALL_STORE_LARGE",
    "RECALL_RESULTS_DOC",
    "RECALL_EMBED_P90_S",
    "RECALL_SCORE_S_PER_RECORD",
    "RECALL_SLACK_S",
    "RECALL_DEADLINE_CAP_S",
    "RECALL_COMFORTABLE_RECORDS",
    "RECALL_P90_CEILING_RECORDS",
    "RECALL_STORE_WARNINGS",
    "derive_recall_deadline",
    "ENDPOINT_PLAYBACK_QUIET",
    "APP_CLOSED",
    "APP_EARS_STREAM_ENDED",
    "APP_EARS_CLOSE_INCOMPLETE",
    "APP_EARS_REDIALLED",
    "APP_EAR_RATE_UNKNOWN",
    "APP_EARS_THREAD_FAILED",
    "APP_EARS_UNAVAILABLE",
    "APP_EAR_ATTACH_FAILED",
    "APP_EAR_DETACH_FAILED",
    "APP_EAR_PREEMPTED",
    "APP_EAR_REFUSED",
    "APP_FEATURES_FAILED",
    "APP_FRAME_FROM_STALE_EAR",
    "APP_HTTP_UNAVAILABLE",
    "APP_NO_ENDPOINT",
    "APP_PUBLISH_FAILED",
    "APP_SHUTDOWN_INCOMPLETE",
    "APP_STT_ERROR",
    "APP_STT_FRAME_MALFORMED",
    "TRANSCRIPT_EMPTY",
    "TRANSCRIPT_NOT_TEXT",
    "TRANSCRIPT_SPEECH",
    "APP_TRANSCRIPT_NOT_TEXT",
    "APP_TURN_FAILED",
    "APP_TURN_QUEUE_FULL",
    "AppConfig",
    "AppFactories",
    "AppCloseReport",
    "EarHandover",
    "DaemonApp",
    "http_complete",
    "gateway_seam",
    "gateway_summariser",
    "RoleHolder",
    "TextModelUnavailable",
    "APP_TEXT_MODEL_UNAVAILABLE",
    "APP_VOICE_ROLE_GATED",
    "APP_VOICE_PROBE_UNMEASURED",
    "CHAT_ROLE_FIELD",
    "CHAT_MODEL_FIELD",
    "CHAT_HOST_FIELD",
    "VOICE_GATE_FIELD",
    "TRANSLATE_VIA_FIELD",
    "CHAT_LATENCY_FIELD",
    "TRANSLATE_LATENCY_FIELD",
    "voice_gate_text",
    "text_model_unavailable_text",
    "ENV_HTTP_BIND",
    "ENV_BIND_PUBLIC",
    "ENV_ALLOWED_HOSTS",
    "ENV_PUBLIC_HOSTNAME",
    "APP_CLOSE_SHARE",
    "close_budget_for",
    "guard_host_of",
    "allowed_origins_for",
    "loopback_origin_hosts",
    "SUMMARY_PROMPT",
    "SUMMARY_MAX_TOKENS",
    "ENV_RECALL_MODE",
    "ENV_S2S_ROLE",
    "ENV_SPEAKER_ROLE",
    "DEFAULT_SPEAKER_ROLE",
    "speaker_role_from_env",
    "RECALL_MODE_SEMANTIC",
    "RECALL_MODE_KEYWORD",
    "RECALL_MODES",
    "ACCESS_MODE_OFF",
    "ACCESS_MODE_ON",
    "ACCESS_MODE_INCOMPLETE",
    "APP_RECALL_MODE_UNKNOWN",
    "APP_DRAIN_FAILED",
    "APP_VECTOR_CACHE_DEGRADED",
    "APP_TEXT_TURN_BUSY",
    "APP_TEXT_FOLLOW_UP_UNROUTED",
    "AppLanes",
    "chat_source",
    "drain_budget_for",
    "access_mode_of",
    "recall_mode_from_env",
    "main",
    # Re-exported: importers and tests reach these through this module, and
    # the code that used them here moved to the app_* modules beside it.
    "APP_LIBRARY_INDEX_RETIRED",
    "APP_STREAM_FAILED",
    "BARGE_IN_STOP_MARGIN_S",
    "CHAT_ROUTED_FIELD",
    "CONVERSATIONS_TOOL_PROMPT",
    "ConversationLane",
    "ENV_LISTEN_ON_START",
    "LIBRARY_DOCUMENT_CACHE_ITEMS",
    "LIBRARY_TOOL_PROMPT",
    "MAX_STREAM_CHARS",
    "MESH_JUDGE_ROLE",
    "MeshClient",
    "PREVIOUS_SOURCES_FOOTER",
    "PREVIOUS_SOURCES_HEADER",
    "PresenceGauge",
    "RealtimeConfig",
    "RealtimeEars",
    "SINCE_LINE_PREFIX",
    "STREAM_PUBLISH_INTERVAL_S",
    "STREAM_STEP",
    "TODOS_TOOL_PROMPT",
    "TODO_CHECK_INTERVAL_S",
    "TODO_ROUND_TRIP_BOUND_S",
    "VECTOR_DIRNAME",
    "WINDOW_DERIVED_NOTE",
    "_config_from_env",
    "_runs_lane_from_env",
    "_wire_tool_arguments",
    "_wire_tool_calls",
    "build_library_lane",
    "inlet_credential_for",
    "library_chat_source",
    "parse_allowed_hosts",
    "retire_library_index",
    "urllib",
]


class DaemonApp(
    _InitMixin,
    _SetupMixin,
    _RunsMixin,
    _ArrivalsMixin,
    _RecordMixin,
    _LifecycleMixin,
    _EarsMixin,
    _CaptureMixin,
    _TurnMixin,
    _SeamsMixin,
    _TypedMixin,
    _ChatMixin,
):
    """The wiring: one ear, one turn at a time, everything published."""

    # ── personas (t11): the conversation's persona, snapshotted per turn ────

    @property
    def personas(self) -> PersonaStore:
        """The operator's persona store (``<state>/personas.json``, 0600)."""
        return self._personas

    def conversation_persona_id(self, conversation: Optional[str] = None) -> str:
        """The persona id *conversation* speaks as (``None``: the live one).

        The built-in's id for a conversation nobody chose one for. An earlier
        conversation is reopened (d5), which reads its persona back from its
        transcript. The id is returned even when that persona was since deleted:
        :meth:`conversation_persona` says whether it still exists.
        """
        if conversation is None:
            with self._lock:
                session = self._session
        else:
            session = self._session_for(conversation)
        if session is None:
            return BUILTIN_ID
        return self._session_persona_id(session)

    def conversation_persona(self, conversation: Optional[str] = None) -> Optional[Persona]:
        """The persona *conversation* speaks as, or ``None`` when it is missing."""
        persona = self._personas.get(self.conversation_persona_id(conversation))
        self._fold_personas()
        return persona

    def set_conversation_persona(
        self, persona_id: str, conversation: Optional[str] = None
    ) -> Optional[Persona]:
        """Make *conversation* (``None``: the live one) speak as *persona_id*.

        Returns the persona, or ``None`` when there is no such persona or no such
        conversation (nothing changes then). A turn already running keeps the
        persona it started with; the next turn takes this one.
        """
        persona = self._personas.get(persona_id) if isinstance(persona_id, str) else None
        self._fold_personas()
        if persona is None:
            return None
        if conversation is None:
            session = self._ensure_session()
        else:
            session = self._session_for(conversation)
        if session is None:
            return None
        key = self._persona_key(conversation, session)
        with self._lock:
            self._keep_persona(key, persona.id)
        if isinstance(session, Session):
            session.persona_id = persona.id
        self._maybe_probe(self._session_role(session))  # its default role, if chosen so
        return persona

    def conversation_language(self, conversation: Optional[str] = None) -> Optional[str]:
        """The language override chosen for *conversation* (``None``: the live one), or
        ``None`` when it speaks its persona's own language."""
        if conversation is None:
            with self._lock:
                session = self._session
        else:
            session = self._session_for(conversation)
        return self._session_language(session)

    def set_conversation_language(
        self, language: Any, conversation: Optional[str] = None
    ) -> Optional[str]:
        """Make *conversation* speak *language* (``he``, ``en`` or ``none``) in place of
        its persona's, for this conversation only. Returns the language, or ``None``
        (nothing changes) for a language that is not one of those or no such
        conversation. A running turn keeps its language; the next one takes this."""
        if language not in LANGUAGES:
            return None
        session = (
            self._ensure_session() if conversation is None else self._session_for(conversation)
        )
        if session is None:
            return None
        key = self._persona_key(conversation, session)
        with self._lock:
            self._conversation_languages[key] = language
            self._conversation_languages.move_to_end(key)
            while len(self._conversation_languages) > CONVERSATION_PERSONAS_KEPT:
                self._conversation_languages.popitem(last=False)
        return language

    def _session_language(self, session: Any) -> Optional[str]:
        key = self._persona_key(None, session) if session is not None else None
        with self._lock:
            return self._conversation_languages.get(key) if key is not None else None

    def _session_for(self, conversation: str) -> Optional[Any]:
        """The live session when *conversation* is its id, else the reopened one."""
        live = self._current_session_log()
        if live is not None and live.stem == conversation:
            with self._lock:
                return self._session
        return self._resumed_session(conversation)

    def _persona_key(self, conversation: Optional[str], session: Any = None) -> Optional[str]:
        """The map key: the conversation's id, or the live session's (``""`` for a
        session without one); ``None`` while no live session exists."""
        if conversation:
            return conversation
        if session is None:
            with self._lock:
                session = self._session
        if session is None:
            return None
        sid = getattr(session, "session_id", None)
        return sid if isinstance(sid, str) else ""

    def _keep_persona(self, key: str, persona_id: str) -> None:
        """Record *key*'s persona, bounded. Caller holds ``self._lock``."""
        self._conversation_personas[key] = persona_id
        self._conversation_personas.move_to_end(key)
        while len(self._conversation_personas) > CONVERSATION_PERSONAS_KEPT:
            self._conversation_personas.popitem(last=False)

    def _session_persona_id(self, session: Any) -> str:
        """*session*'s persona id: the one chosen for it, else the one it carries
        (read back from its log on continue), else the built-in's."""
        if session is None:
            return BUILTIN_ID
        key = self._persona_key(None, session)
        with self._lock:
            chosen = self._conversation_personas.get(key) if key is not None else None
        if chosen is not None:
            return chosen
        carried = getattr(session, "persona_id", None) if isinstance(session, Session) else None
        return carried if isinstance(carried, str) and carried else BUILTIN_ID

    def _session_persona(self, session: Any) -> tuple[str, Optional[Persona]]:
        """The persona snapshot for a turn in *session*: (id, persona or ``None``)."""
        persona_id = self._session_persona_id(session)
        persona = self._personas.get(persona_id)
        self._fold_personas()
        if isinstance(session, Session) and session.persona_id is None:
            session.persona_id = persona_id
        language = self._session_language(session)
        if persona is not None and language is not None and language != persona.language:
            persona = replace(persona, language=language)
        return persona_id, persona

    def _typed_persona_id(self) -> Optional[str]:
        """The running typed turn's persona snapshot, for its assistant record."""
        turn = getattr(self._tls, "text_turn", None)
        return turn.persona_id if turn is not None else None

    def _persona_base(self, persona: Persona, path: str) -> str:
        """The base prompt: :func:`compose_base`, unless the built-in runs under a
        configured base prompt other than the shipped one, which stands as given."""
        if persona.builtin and self._config.system_prompt != SYSTEM_PROMPT:
            return self._config.system_prompt
        return compose_base(persona, path)

    def _persona_missing_result(self) -> TurnResult:
        """The turn's answer when its persona is gone: recorded, fixed, no model call."""
        self._record(
            APP_PERSONA_MISSING, "the conversation's persona is missing; the turn answered nothing"
        )
        return TurnResult(spoken=PERSONA_MISSING_TEXT, exit_reason=APP_PERSONA_MISSING)

    def _refuse_missing_persona(self) -> Optional[dict[str, Any]]:
        """A typed turn's refusal, before it writes anything, when its persona is gone."""
        session = getattr(self._tls, "conversation_session", None)
        if session is None:
            with self._lock:
                session = self._session
        _, persona = self._session_persona(session)
        if persona is not None:
            return None
        self._record(
            APP_PERSONA_MISSING, "the conversation's persona is missing; the turn was refused"
        )
        return {
            "ok": False,
            "reply": PERSONA_MISSING_TEXT,
            "sources": [],
            "turn_serial": None,
            "code": APP_PERSONA_MISSING,
            "http_status": 409,
        }

    def _fold_personas(self) -> None:
        """Record every persona-store degradation not yet recorded (its fixed token)."""
        reasons = list(self._personas.degradations)
        with self._lock:
            start, self._personas_folded = self._personas_folded, len(reasons)
        for reason in reasons[start:]:
            self._record(APP_PERSONAS_DEGRADED, reason)

    # ── the conversation's model (t12): one holder, the trace, the voice gate ──

    @property
    def voice_latency(self) -> voice_latency_module.VoiceLatency:
        """Per-role voice latency (``<state>/voice-latency.json``, 0600)."""
        return self._voice_latency

    def conversation_role(self, conversation: Optional[str] = None) -> str:
        """The chat role *conversation* (``None``: the live one) asks.

        The role chosen for it, else (on continue) the one its log names, else its
        persona's ``default_role`` — the configured speaker for the built-in.
        """
        if conversation is None:
            with self._lock:
                session = self._session
        else:
            session = self._session_for(conversation)
        return self._session_role(session)

    def set_conversation_role(self, role: Any, conversation: Optional[str] = None) -> Optional[str]:
        """Make *conversation* (``None``: the live one) ask *role*; the role, or ``None``.

        Refused (``None``, nothing changes) unless the latest capabilities snapshot
        lists *role* as a chat role — the configured speaker is always accepted, so
        going back to it never depends on a poll — or when there is no such
        conversation. A running turn keeps its role; the next one takes this. A role
        whose voice latency is unmeasured starts ONE background probe.
        """
        if voice_latency_module.combo_key(role) != role:
            return None
        if role != self._config.role and self._listed(role) is None:
            return None
        session = (
            self._ensure_session() if conversation is None else self._session_for(conversation)
        )
        if session is None:
            return None
        key = self._persona_key(conversation, session)
        with self._lock:
            self._keep_role(key, role)
        self._maybe_probe(role)
        return role

    def _keep_role(self, key: str, role: str) -> None:
        """Record *key*'s role, bounded. Caller holds ``self._lock``."""
        self._conversation_roles[key] = role
        self._conversation_roles.move_to_end(key)
        while len(self._conversation_roles) > CONVERSATION_ROLES_KEPT:
            self._conversation_roles.popitem(last=False)

    def _session_role(self, session: Any) -> str:
        chosen = self._chosen_role(session)
        if chosen is not None:
            return chosen
        persona = self._personas.get(self._session_persona_id(session))
        if persona is None or persona.builtin:
            return self._config.role
        return persona.default_role

    def _snapshot(self) -> Any:
        """The latest capabilities snapshot, or ``None`` (no poller, or it failed)."""
        if self._capabilities is None:
            return None
        try:
            return self._capabilities.snapshot()
        except Exception as exc:  # noqa: BLE001  # an injected poller is not trusted
            self._record(APP_BOOTSTRAP_DEGRADED, f"capabilities: {_describe(exc)}", once=True)
            return None

    def _listed(self, role: str) -> Optional[Any]:
        """The snapshot's entry for *role*, or ``None`` when it does not list it."""
        snapshot = self._snapshot()
        for entry in getattr(snapshot, "roles", ()) or ():
            if getattr(entry, "role", None) == role:
                return entry
        return None

    def _default_target(self) -> _ChatTarget:
        role, deadline = self._config.role, self._config.completion_deadline
        entry = self._listed(role)
        return _ChatTarget(
            role=role,
            deadline=deadline,
            model=getattr(entry, "model", None) or None,
            host=getattr(entry, "host", None) or None,
        )

    def _turn_target(self, session: Any, *, spoken: bool, query: str = "") -> _ChatTarget:
        """The role ONE turn asks and its bound, snapshotted when the turn begins.

        The configured speaker (senses, unless :data:`ENV_SPEAKER_ROLE` names another)
        keeps the text completion deadline on every path, byte for byte. Any other role
        answers a typed turn under that same bound (the same quantity: one text
        completion), and a SPOKEN turn only when its voice latency is measured, under
        the deadline derived from that measurement; otherwise the turn is gated
        (``gate`` names the state).
        """
        role = self._session_role(session)
        routed = self._mesh_route(session, role, query, spoken)
        if routed is not None:
            role = routed
        entry = self._listed(role)
        deadline = self._config.completion_deadline
        gate: Optional[str] = None
        if spoken and role != self._config.role:
            with self._lock:
                probing = role in self._probing_roles
            state = voice_latency_module.PROBING if probing else self._voice_latency.state(role)
            derived = self._voice_latency.spoken_deadline(role)
            if state == voice_latency_module.MEASURED and derived is not None:
                deadline = derived
            else:
                gate = (
                    state
                    if state != voice_latency_module.MEASURED
                    else voice_latency_module.UNMEASURED
                )
        return _ChatTarget(
            role=role,
            deadline=deadline,
            model=getattr(entry, "model", None) or None,
            host=getattr(entry, "host", None) or None,
            gate=gate,
            routed="mesh-request" if routed is not None else None,
        )

    def _mesh_route(self, session: Any, role: str, query: str, spoken: bool) -> Optional[str]:
        """The role an explicit mesh request runs on instead of the default speaker, or
        ``None`` (operator, 2026-11-01: senses claimed an ask it never made).

        Only when the operator's words ask for a mesh question, the conversation is on the
        configured speaker by default (no role chosen for it, by the operator or a persona),
        and the persona may ask. Cortex, else worker, whichever is ready; a spoken turn
        only takes one whose voice latency is measured (a gated role would be silent)."""
        lane = self._mesh
        if lane is None or not lane.config.enabled or not query or role != self._config.role:
            return None
        if self._chosen_role(session) is not None:
            return None
        _, persona = self._session_persona(session)
        if persona is not None and not persona.mesh_enabled:
            return None
        if not mesh_tools.explicit_mesh_request(query):
            return None
        for candidate in MESH_ROUTE_ROLES:
            entry = self._listed(candidate)
            if entry is None or not getattr(entry, "ready", False):
                continue
            if spoken and self._voice_latency.state(candidate) != voice_latency_module.MEASURED:
                continue
            with self._lock:
                self._mesh_counts["routed_turns"] += 1
            return candidate
        self._record(
            APP_MESH_ROUTE_UNAVAILABLE,
            "an explicit mesh request stayed on the default speaker: no routed role ready",
            source="mesh",
            once=True,
        )
        return None

    def _operator_words(self, message: str) -> str:
        """*message* when the operator wrote it; ``""`` on a turn an agent started (an
        agent's words never route a turn, only the operator's explicit request)."""
        return "" if getattr(self._tls, "mesh_inbound", None) else message

    def _chosen_role(self, session: Any) -> Optional[str]:
        """The role CHOSEN for *session* (by the operator), or ``None``."""
        key = self._persona_key(None, session) if session is not None else None
        with self._lock:
            return self._conversation_roles.get(key) if key is not None else None

    def _reply_checks(
        self, turn: Any, spoken: str, english: bool, tool_calls: Iterable[str]
    ) -> str:
        """The checks no model is trusted with (2026-11-01): forged ``[done: ...]`` lines go,
        the turn's real actions are noted, and a claimed ask with no post is corrected."""
        spoken, forged = mesh_tools.strip_action_records(spoken)
        if forged:
            self._record(
                APP_ACTION_RECORD_FORGED,
                f"{forged} [done: ...] line(s) in a reply were removed",
                source="mesh",
            )
        if turn is None:
            return spoken
        _note_actions(turn, tool_calls)
        return self._mesh_claim_check(turn, spoken, english)

    def _mesh_claim_check(self, turn: Any, spoken: str, english: bool) -> str:
        """*spoken*, with a fixed correction when it claims a mesh ask this turn never
        posted (2026-11-01 live run). Never trusts the model: a pattern, not a judge."""
        if self._mesh is None or turn.mesh_posts or not mesh_tools.claims_mesh_ask(spoken):
            return spoken
        with self._lock:
            self._mesh_counts["claims_unbacked"] += 1
        self._record(
            APP_MESH_CLAIM_UNBACKED,
            "a reply claimed a mesh ask and none was posted; a correction was added",
            source="mesh",
        )
        turn.actions.append("claimed an ask on Culture chat; nothing was sent")
        correction = mesh_tools.CLAIM_CORRECTION_EN if english else mesh_tools.CLAIM_CORRECTION_HE
        return f"{spoken}\n\n{correction}"

    def _typed_trace(self) -> dict[str, Any]:
        """The running typed turn's role/model/host, for its assistant record."""
        turn = getattr(self._tls, "text_turn", None)
        if turn is None:
            return {}
        return {
            **self._language_trace(turn.persona_id, turn.persona),
            **_target_trace(turn.target, turn.translation),
            **_actions_trace(turn),
        }

    def _language_trace(self, persona_id: str, persona: Optional[Persona]) -> dict[str, Any]:
        """``{"language": ...}`` when the turn spoke a language other than its persona's own
        (the conversation's override, t14); empty otherwise, so a record is unchanged."""
        stored = self._personas.get(persona_id)
        if persona is None or stored is None or persona.language == stored.language:
            return {}
        return {"language": persona.language}

    def _maybe_probe(self, role: str) -> None:
        """Start ONE background voice-latency probe of *role* when it is unmeasured.

        Through the real seam, under the text completion deadline (a probe call IS
        one completion; a tighter bound would censor the very latency it measures,
        lesson 1). The configured speaker is exempt. Never raises.
        """
        if role == self._config.role:
            return
        if self._voice_latency.state(role) != voice_latency_module.UNMEASURED:
            return
        with self._lock:
            if role in self._probing_roles:
                return
            self._probing_roles.add(role)
            self._probes_started += 1

        def job() -> None:
            try:
                outcome = self._voice_latency.probe(
                    role, lambda prompt: self._probe_call(role, prompt)
                )
            finally:
                with self._lock:
                    self._probing_roles.discard(role)
            if outcome.get("state") != voice_latency_module.MEASURED:
                self._record(
                    APP_VOICE_PROBE_UNMEASURED,
                    f"role {_safe_name(role)}: {outcome.get('samples', 0)} samples, "
                    f"{outcome.get('failures', 0)} failures",
                )

        try:
            self._probe_spawn(job)
        except Exception as exc:  # noqa: BLE001  # a probe that cannot start is recorded
            with self._lock:
                self._probing_roles.discard(role)
            self._record(APP_VOICE_PROBE_UNMEASURED, f"spawn: {_describe(exc)}")

    def _probe_call(self, role: str, prompt: str) -> None:
        """One probe completion of *role* through the daemon's own seam."""
        seam = self._seam if self._seam is not None else self._complete
        with self._role_holder.using(role, self._config.completion_deadline):
            seam([{"role": "user", "content": prompt}])

    def _unavailable_result(self, refusal: TextModelUnavailable, result: TurnResult) -> TurnResult:
        """The turn's answer when its chosen role refused: recorded, fixed, distinct."""
        with self._lock:
            self._models_unavailable += 1
        self._record(
            APP_TEXT_MODEL_UNAVAILABLE,
            f"role {refusal.role} answered {refusal.status} {refusal.token}; not retried",
        )
        kept = tuple(d for d in result.degradations if d.code != DEGRADED_SEAM_ABORTED)
        return TurnResult(
            spoken=text_model_unavailable_text(refusal.role),
            degradations=kept,
            tool_calls=result.tool_calls,
            steps=result.steps,
            exit_reason=APP_TEXT_MODEL_UNAVAILABLE,
            packet=result.packet,
        )

    def _voice_gated_result(self, target: _ChatTarget) -> TurnResult:
        """A spoken turn on a role not yet measured for voice: no completion, a notice."""
        gate = target.gate or voice_latency_module.UNMEASURED
        with self._lock:
            self._voice_gated += 1
        self._record(
            APP_VOICE_ROLE_GATED,
            f"role {_safe_name(target.role)} is {gate} for voice; it was not asked",
        )
        return TurnResult(
            spoken=voice_gate_text(target.role, gate), exit_reason=APP_VOICE_ROLE_GATED
        )

    def _start_capabilities(self) -> None:
        if self._capabilities is None:
            return
        try:
            self._capabilities.start()
        except Exception as exc:  # noqa: BLE001  # no role list is a degradation
            self._record(APP_BOOTSTRAP_DEGRADED, f"capabilities: {_describe(exc)}")

    def _stop_capabilities(self) -> bool:
        if self._capabilities is None:
            return True
        try:
            self._capabilities.stop()
        except Exception as exc:  # noqa: BLE001  # a stop that raises is a stop that failed
            self._record(APP_SHUTDOWN_INCOMPLETE, f"capabilities: {_describe(exc)}")
            return False
        return True

    def _models_status(self) -> dict[str, Any]:
        """``status()["models"]``: the live conversation's role and gate, the roles."""
        snapshot = self._snapshot()
        with self._lock:
            session = self._session
            probing = sorted(self._probing_roles)
            counts = (self._probes_started, self._models_unavailable, self._voice_gated)
        target = self._turn_target(session, spoken=True)
        return {
            "role": target.role,
            "model": target.model,
            "host": target.host,
            "voice_gate": target.gate,
            "speaker": {
                "setting": ENV_SPEAKER_ROLE,
                "role": self._config.role,
                "valid": self._config.role_valid,
            },
            "roles": [
                {
                    "role": getattr(r, "role", None),
                    "model": getattr(r, "model", None),
                    "ready": getattr(r, "ready", None),
                    "host": getattr(r, "host", None),
                    "voice": self._voice_latency.state(getattr(r, "role", None)),
                    "voice_p90_s": self._voice_latency.p90(getattr(r, "role", None)),
                }
                for r in (getattr(snapshot, "roles", ()) or ())
            ],
            "conversations": self._live_conversation_settings(),
            "stale": getattr(snapshot, "stale", True) if snapshot is not None else True,
            "age_s": getattr(snapshot, "age", None) if snapshot is not None else None,
            "voice_latency": self._voice_latency.snapshot(),
            "probing": probing,
            "probes_started": counts[0],
            "unavailable": counts[1],
            "voice_gated": counts[2],
        }

    def _live_conversation_settings(self) -> list[dict[str, Any]]:
        """Each live (the current and the reopened) conversation's persona, role, language."""
        with self._lock:
            live = self._session
            sessions = [(live, True), *((r, False) for r in self._resumed.values())]
        out = []
        for session, is_live in sessions:
            if session is None:
                continue
            out.append(
                {
                    "conversation": getattr(session, "session_id", None),
                    "live": is_live,
                    "persona": self._session_persona_id(session),
                    "role": self._session_role(session),
                    "language": self._session_language(session),
                }
            )
        return out

    # ── the HTTP routes' callables (t14): personas, models, a conversation's settings ──

    def _control_personas(self) -> dict[str, Any]:
        personas = [p.to_dict() for p in self._personas.list()]
        self._fold_personas()
        return {"personas": personas, "builtin_id": BUILTIN_ID}

    def _persona_call(self, call: Callable[[], Any]) -> dict[str, Any]:
        try:
            result = call()
        except PersonaError as exc:
            self._fold_personas()
            return {"code": exc.code}
        self._fold_personas()
        return result

    def _control_persona_create(self, fields: dict[str, Any]) -> dict[str, Any]:
        fields = dict(fields)
        if "persona_id" in fields:  # the store's own parameter name is not a field
            return {"code": "unknown_field"}
        pid = fields.pop("id", None)
        return self._persona_call(
            lambda: {"persona": self._personas.create(persona_id=pid, **fields).to_dict()}
        )

    def _control_persona_update(self, persona_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        if "persona_id" in fields:
            return {"code": "unknown_field"}
        return self._persona_call(
            lambda: {"persona": self._personas.update(persona_id, **fields).to_dict()}
        )

    def _control_persona_delete(self, persona_id: str) -> dict[str, Any]:
        def delete() -> dict[str, Any]:
            if self._personas.delete(persona_id):
                return {"deleted": persona_id}
            return {"code": "not_found"}

        return self._persona_call(delete)

    def _control_models(self) -> dict[str, Any]:
        """``GET /api/models``: the roles the gateway reported, with each one's voice-latency
        state; never a key (the snapshot carries none)."""
        models = self._models_status()
        return {
            "roles": [
                {
                    "role": r["role"],
                    "model": r["model"],
                    "ready": r["ready"],
                    "host": r["host"],
                    "voice": r["voice"],
                    "voice_p90_s": r["voice_p90_s"],
                }
                for r in models["roles"]
            ],
            "stale": models["stale"],
            "age_s": models["age_s"],
            "conversation_role": self.conversation_role(),
            "conversation": self._live_choices(),
        }

    def _live_choices(self) -> dict[str, Any]:
        """The live conversation's persona, and the model and language CHOSEN for it
        (``None`` where none was: the persona's own applies), so a reloaded page shows
        what the next turn will use rather than the defaults."""
        with self._lock:
            session = self._session
        key = self._persona_key(None, session) if session is not None else None
        with self._lock:
            persona = self._conversation_personas.get(key) if key is not None else None
        return {
            # CHOSEN values only (review #2 of #122): a default reported here would come
            # back as an explicit choice on every chat
            "persona": persona,
            "model": self._chosen_role(session),
            "language": self._session_language(session),
        }

    def _control_conversation_settings(
        self,
        conversation: Optional[str],
        persona: Optional[str],
        model: Optional[str],
        language: Optional[str],
        apply: bool,
    ) -> dict[str, Any]:
        """Validate (``apply`` false) or apply the optional persona, model and language of
        one request. Validation changes nothing; a refusal is ``{"code": ...}``."""
        refused = self._settings_refusal(conversation, persona, model, language)
        if refused is None and apply:
            refused = self._apply_settings(conversation or None, persona, model, language)
        return {"code": refused}

    def _settings_refusal(
        self,
        conversation: Optional[str],
        persona: Optional[str],
        model: Optional[str],
        language: Optional[str],
    ) -> Optional[str]:
        """The refusal code for one request's settings, or ``None``; changes nothing."""
        if persona is not None and self._personas.get(persona) is None:
            self._fold_personas()
            return "unknown_persona"
        if model is not None and (
            voice_latency_module.combo_key(model) != model
            or (model != self._config.role and self._listed(model) is None)
        ):
            return "unknown_model"
        if language is not None and language not in LANGUAGES:
            return "bad_language"
        if conversation and self._session_for(conversation) is None:
            return APP_CONVERSATION_NOT_FOUND
        return None

    def _apply_settings(
        self,
        target: Optional[str],
        persona: Optional[str],
        model: Optional[str],
        language: Optional[str],
    ) -> Optional[str]:
        """Apply the validated settings to *target*; the refusal code, or ``None``."""
        if persona is not None and self.set_conversation_persona(persona, target) is None:
            return "unknown_persona"
        if model is not None and self.set_conversation_role(model, target) is None:
            return "unknown_model"
        if language is not None and self.set_conversation_language(language, target) is None:
            return "bad_language"
        return None

    # ── the library lane (t13): typed-turn tools, the write guard, the routes ──

    def _turn_tool_prompt(self, collector: Optional[Any], persona: Optional[Persona] = None) -> str:
        """:meth:`_turn_tool_prompt_base`, plus the fixed ask_culture line when it is
        offered (t15) — never with the mesh switched off."""
        silent = silence_module.prompt_line(
            tool_prompt_language(persona if persona is not None else builtin_persona())
        )
        if self._arrival_turn_here() is not None:
            return silent  # a daemon-started turn is offered stay_silent only (c73)
        base = self._turn_tool_prompt_base(collector, persona)
        mesh = self._mesh_prompt_line(persona)
        runs = runs_replies.prompt_line(
            self._runs,
            self._arrivals,
            self._run_control,
            self._runs_turn(),
            tool_prompt_language(persona if persona is not None else builtin_persona()),
        )
        return "\n".join(line for line in (base, mesh, runs, silent) if line)

    def _turn_tool_prompt_base(
        self, collector: Optional[Any], persona: Optional[Persona] = None
    ) -> str:
        """The fixed tool lines for ONE completion: remember/forget, plus the library
        line only when this turn carries a library collector (d1).

        In the persona's prompt language (t11): the Hebrew constants here for
        ``"he"`` (the built-in's, byte for byte), else :func:`english_tool_prompts`.
        """
        prompts = _tool_prompts(persona if persona is not None else builtin_persona())
        base = prompts["REMEMBER"] if self._config.remember_tool else ""
        if collector is not None and self._conversations is not None and self._seam is not None:
            conv = prompts["CONVERSATIONS"]
            base = f"{base}\n{conv}" if base else conv
        if collector is not None and self._todos_available() and self._seam is not None:
            todos = prompts["TODOS"]
            base = f"{base}\n{todos}" if base else todos
        if collector is None or self._library is None or self._seam is None:
            return base
        library = prompts["LIBRARY"]
        turn = self._text_turn_here()
        previous = previous_sources_line(turn.previous_sources) if turn is not None else ""
        if previous:
            library = f"{library}\n{previous}"
        return f"{base}\n{library}" if base else library

    def _arm_library_guard(self, turn: _TextTurn) -> None:
        """Mark *turn*'s collector when library-derived text reaches its prompt
        without a citation (review of PR #98, 2026-10-24).

        Two ways: the previous answer's sources are named to it
        (:func:`previous_sources_line`), or its window carries one of Gwen's
        replies built from library text — a clip turn's, say, whose sources the
        page never showed. Either way a remember/forget the operator's own words
        do not ask for is refused, as in the turn that read the library.
        """
        collector = turn.collector
        if collector is None:
            return
        with self._lock:
            derived = set(self._library_replies)
        in_window = any(
            m.get("role") == "assistant" and m.get("content") in derived for m in turn.window
        )
        if turn.previous_sources or in_window:
            collector.mark_library_text()

    def _counted(self, spec: Any) -> Any:
        """*spec* with its fn counting calls by tool name (d1: a counter that moves)."""
        inner = spec.fn

        def counted(*args: Any, **kwargs: Any) -> Any:
            with self._lock:
                self._library_tool_calls[spec.name] = self._library_tool_calls.get(spec.name, 0) + 1
            return inner(*args, **kwargs)

        return replace(spec, fn=counted)

    def _turn_tools(
        self,
        collector: Optional[Any],
        translation: Optional[_Translation] = None,
        target: Optional[_ChatTarget] = None,
    ) -> tuple[Callable[..., Any], ToolRegistry]:
        """The completion seam and registry for ONE completion.

        No collector (every voice turn, c39; every turn with no library) and no
        translation: the shared registry, exactly as before the library. With one, a
        registry built for this turn — the memory tools plus ``search_library``/
        ``read_passage`` closed over the turn's own collector — bound to the raw seam
        so the schemas reach the wire.

        A translated turn (t13) binds the same tools to the translated seam
        (:meth:`_translated_seam`), each executor named in :data:`ORIGINAL_ARGUMENTS`
        wrapped with :func:`bind_original` so it receives the operator's own words.
        """
        if self._seam is None:
            return self._complete, self._tools
        mesh = self._mesh_turn_specs()
        runs = self._runs_turn_specs()
        started = self._arrival_turn_here() is not None  # read-only tools only (c73)
        plain = translation is None and not (mesh or runs or started)
        if plain and not self._has_typed_tools(collector):
            return self._complete, self._tools
        registry = ToolRegistry()
        pinned = translation.pinned if translation is not None else None

        def add(spec: ToolSpec) -> None:
            if started and spec.name not in arrival_turns_module.ARRIVAL_TURN_TOOLS:
                return
            registry.add(spec if pinned is None else _with_original(spec, pinned))

        for spec in (*self._tools.specs.values(), *mesh, *runs):
            add(spec)
        if collector is not None:
            self._add_library_tools(add, collector)
        seam = (
            self._seam
            if translation is None
            else self._translated_seam(self._seam, translation, target or self._default_target())
        )
        return bind_tools(seam, registry), registry

    def _has_typed_tools(self, collector: Optional[Any]) -> bool:
        """A turn with a collector has tools of its own when there is a library, the past
        conversations or the to-dos to offer."""
        if collector is None:
            return False
        return (
            self._library is not None
            or self._conversations is not None
            or bool(self._todos_available())
        )

    def _add_library_tools(self, add: Callable[[ToolSpec], Any], collector: Any) -> None:
        """A typed turn's library, to-do and past-conversation tools, counted."""
        lane, past = self._library, self._conversations
        if lane is not None:
            for spec in library_tools.build_retrieve_tools(
                _RecordedRetrieve(self, lane.retrieve),
                lane.catalog.metas,
                self._recorded_documents,
                collector,
                chunks=lane.chunks,
            ):
                add(self._counted(spec))
            for spec in reading_module.build_document_reading_tools(
                self._recorded_documents, collector, fetch=self._arrival_guarded_fetch(lane.fetch)
            ):
                add(self._counted(spec))
        if self._todos_available():
            for spec in todos_module.build_todo_tools(
                list_items=self._todo_items,
                set_done=lambda todo_id, done: self._set_todo(todo_id, done, todos_module.BY_GWEN),
                asked=self._operator_asks_to_mark,
                render=self._render_todos,
            ):
                add(self._counted(spec))
        if past is not None:
            add(
                self._counted(
                    conversations_module.build_conversation_tool(
                        past.index,
                        past.embed_query,
                        collector,
                        exclude=self._conversations_in_play,
                        threshold=past.threshold,
                    )
                )
            )

    def _timed_spoken(
        self, complete: Callable[..., Any], target: _ChatTarget, translation: Any
    ) -> Callable[..., Any]:
        """*complete*, each call timed into the voice-latency store for *target*'s role.

        A call cut off by its deadline is kept as a censored sample AT the deadline; a
        refusal or any other failure is no sample (it measured nothing about speed)."""
        store = self._voice_latency
        via = getattr(translation, "via", None)

        def timed(messages: Any, *args: Any, **kwargs: Any) -> Any:
            start = self._clock()
            try:
                reply = complete(messages, *args, **kwargs)
            except BaseException as exc:
                if _is_timeout(exc):
                    store.add_sample(target.role, target.deadline, via, censored=True)
                raise
            store.add_sample(target.role, self._clock() - start, via)
            return reply

        registry = getattr(complete, BOUND_REGISTRY_ATTR, None)
        if registry is not None:
            setattr(timed, BOUND_REGISTRY_ATTR, registry)
        return timed

    def _translation_cache(self, conversation: str, via: str, language: str) -> TranslationCache:
        """The one cache of *conversation*'s translations by *via* into *language*."""
        key = (conversation, via, language)
        with self._lock:
            cache = self._translation_caches.get(key)
            if cache is None:
                cache = self._translation_caches[key] = TranslationCache()
            self._translation_caches.move_to_end(key)
            while len(self._translation_caches) > TRANSLATION_CACHES_KEPT:
                self._translation_caches.popitem(last=False)
            return cache

    def _turn_translation(self, persona: Persona, query: str) -> Optional[_Translation]:
        """The running turn's translation when *persona* has ``translate_via`` set (t13).

        One per turn: a turn's later completions (remainder, tool rounds) reuse it, so
        its latencies add up on the turn's record. ``None`` without ``translate_via``;
        also ``None``, recorded, when the daemon was handed a prebound seam (the
        translator cannot be put in front of it).
        """
        via = persona.translate_via
        if not via:
            return None
        if self._seam is None:
            self._record(
                APP_BOOTSTRAP_DEGRADED,
                "translation: the seam is prebound; translate_via was not applied",
                once=True,
            )
            return None
        turn: Any = self._text_turn_here() or self._voice_turn_here()
        existing = getattr(turn, "translation", None)
        if isinstance(existing, _Translation) and existing.via == via:
            return existing
        pinned = OriginalText()
        pinned.original = query  # the operator's words, never a loop-composed message
        language = TRANSLATION_LANGUAGES.get(persona.language, "Hebrew")
        conversation = str(getattr(turn, "mesh_conversation", "") or "")
        translation = _Translation(
            via=via,
            language=language,
            pinned=pinned,
            cache=self._translation_cache(conversation, via, language),
        )
        if turn is not None:
            turn.translation = translation
        return translation

    def _translated_seam(
        self, raw: Callable[..., Any], translation: _Translation, target: _ChatTarget
    ) -> Callable[..., ModelResponse]:
        """:func:`translated_complete` over the daemon's seam: the chosen role answers in
        English under its own bound, ``translate_via`` translates under the text
        completion deadline (one completion each), and both latencies land on the turn.
        """
        holder = self._role_holder
        # Live text (d5): the translator's calls carry the operator's words and recall
        # into English and the reply back -- none of it is Gwen's answer -- and the
        # chosen role's English draft is not the answer the operator gets. So only the
        # chosen role's REASONING reaches the page; both still stream when the turn
        # does, so their clocks bound silence (review of #117, finding 1).
        # Read at call time: the seam may be built before the turn's block opens.

        def chosen(messages: list[dict[str, Any]], tools: Any = None) -> ModelResponse:
            page = holder.sink()
            only = _reasoning_only(page) if page is not None else None
            with (
                holder.using(target.role, target.deadline, stream=holder.streams()),
                holder.streaming(only),
            ):
                return raw(messages, tools)

        def senses(messages: list[dict[str, Any]], tools: Any = None) -> ModelResponse:
            with (
                holder.using(
                    translation.via, self._config.completion_deadline, stream=holder.streams()
                ),
                holder.streaming(None),
            ):
                return raw(messages)  # no tool schema reaches the translator

        inner = translated_complete(
            chosen,
            senses,
            chosen_role=target.role,
            senses_role=translation.via,
            language=translation.language,
            clock=self._clock,
            cache=translation.cache,
        )

        def seam(messages: list[dict[str, Any]], tools: Any = None) -> ModelResponse:
            reply = inner(messages, tools)
            translation.chat_latency += reply.chosen_latency
            translation.translate_latency += reply.translate_latency
            return reply

        return seam

    def _todos_available(self) -> bool:
        """The to-do tools are bound when the library is: the to-dos are its items."""
        return self._todo_source is not None

    def _operator_asks_to_mark(self) -> bool:
        """set_todo_done's guard: the operator's own words in this typed turn ask (d16)."""
        turn = self._text_turn_here()
        if turn is not None and turn.mesh_inbound is not None:
            return False  # an agent's words are never the operator's (c14)
        if self._arrival_turn_here() is not None:
            self._refuse_in_arrival_turn("set_todo_done")
            return False
        asked = turn is not None and todos_module.user_asks_to_mark(turn.query)
        if not asked and turn is not None and self._arrival_turns.carries(turn):
            self._record(
                APP_ARRIVAL_GUARDED_WRITE,
                "set_todo_done: an arrival's text was in context and the operator did not ask",
            )
        return asked

    def _conversations_in_play(self) -> set[str]:
        """The live conversation and the one this turn continues: never searched (d8)."""
        ids = {getattr(self._session, "session_id", None)}
        turn = self._text_turn_here()
        ids.add(getattr(turn, "conversation", None))
        return {i for i in ids if i}

    def live_turn_held(self) -> bool:
        """The to-do check's gate: True while a live turn holds the conversation.

        A voice turn in flight or queued, a typed turn holding the conversation, or
        the speaker still playing. Never raises.
        """
        with self._lock:
            if self._turns_in_flight > 0 or self._typed_in_flight > 0:
                return True
            if self._turn_queue.qsize() > 0:
                return True
            endpoint = self._ear_endpoint
        try:
            return bool(endpoint is not None and endpoint.playing)
        except Exception:  # noqa: BLE001  # an endpoint fault is recorded on its own path
            return False

    def _library_guard(self, tool: str, *spans: str) -> bool:
        """c31: True (refuse) when library text is in this turn's context and the
        operator's own words in the current user turn do not ask for this write.

        The span checked is the first non-blank of *spans* — the fact, else the id.

        Only a typed turn carries a collector, so a voice turn is never guarded (it
        has no library text). Counted and recorded with the tool's name only.
        """
        span = next((s.strip() for s in spans if s.strip()), "")
        turn = self._text_turn_here()
        collector = turn.collector if turn is not None else None
        if not span or collector is None or not collector.library_text_in_context:
            # No span: the tool's own checks refuse it (``bad-id``); not a guard case.
            return False
        if user_turn_asks(turn.query, tool, span):
            return False
        with self._lock:
            self._library_guarded_writes += 1
            guarded = self._library_guarded_writes
        self._record(
            APP_LIBRARY_GUARDED_WRITE,
            f"{tool}: library text was in context and the user turn did not ask (#{guarded})",
        )
        return True

    def _start_library_worker(self) -> None:
        """The library worker: the to-do check and the catalog listing, each on its clock.

        Not a sync (embodiment#107): nothing is downloaded, extracted or embedded; one
        metadata ``list_items`` per catalog interval and the to-do source's own reads.
        """
        lane = self._library
        if lane is None:
            return
        thread = threading.Thread(
            target=self._library_worker, name="embodiment-library", daemon=True
        )
        try:
            thread.start()
        except Exception as exc:  # noqa: BLE001  # no worker: the catalog stays as listed
            self._record(APP_LIBRARY_UNAVAILABLE, f"library worker: {_describe(exc)}")
            return
        self._library_thread = thread

    def _library_worker(self) -> None:
        """A to-do check and a catalog listing now, then each on its own clock, until close."""
        lane = self._library
        due = _LibraryDue()
        while lane is not None and not lane.stop.is_set():
            wait = self._library_step(due, time.monotonic)
            lane.stop.wait(max(0.01, wait))

    def _library_step(self, due: "_LibraryDue", now: Callable[[], float]) -> float:
        """Run what is due on the library worker; return the seconds until the next.

        Two clocks on one thread (s22): the to-do check every ``todo_interval_s``
        (c8) and the catalog listing every ``interval_s``. One thread, so they never
        overlap. A check a live turn deferred comes back after :data:`LIBRARY_CATCH_UP_S`.
        """
        lane = self._library
        if lane is None:
            return LIBRARY_CATALOG_INTERVAL_S
        todo_interval = float(lane.todo_interval_s)
        if self._todo_source is not None and now() >= due.todo:
            ran = self._todo_check()
            due.todo = now() + (todo_interval if ran else min(LIBRARY_CATCH_UP_S, todo_interval))
        if not lane.stop.is_set() and now() >= due.catalog:
            self._catalog_tick()
            due.catalog = now() + float(lane.interval_s)
        nxt = due.catalog if self._todo_source is None else min(due.catalog, due.todo)
        return max(0.0, nxt - now())

    def _todo_check(self) -> bool:
        """ONE to-do check (c8): read the library's to-do items, then reconcile the
        marks and re-send the ones still due (c21). Never raises.

        Returns False when a live turn held the conversation: nothing was read and
        the worker comes back soon. Marks are reconciled ONLY after a check that read
        every item: :meth:`TodoStates.reconcile` drops a mark whose line is absent,
        and a line is not absent because the library was down.
        """
        source = self._todo_source
        if source is None:
            return True
        if self.live_turn_held():
            with self._lock:
                self._todo_checks_deferred += 1
            return False
        try:
            checked = source.check()
        except Exception as exc:  # noqa: BLE001  # the source promises not to; say so anyway
            checked = {"available": False, "code": TODOS_UNAVAILABLE}
            safe_reason.describe_exception(exc)
        if not checked.get("available"):
            code = str(checked.get("code") or TODOS_UNAVAILABLE)
            if self._todos_down != code:
                self._todos_down = code
                reason = f"to-do check: {safe_reason.safe_label(code)}"
                self._record(APP_TODOS_DEGRADED, reason, source="todos")
            return True
        if self._todos_down is not None:
            self._todos_down = None
            self._publish("state", {"component": "todos", "status": "online"})
        lines = [line for group in source.groups() for line in group["lines"]]
        self._note_unreadable_item(checked.get("code"))
        complete = bool(checked.get("complete", True))
        _shown, due, _counters = self._todo_states.reconcile(lines, prune=complete)
        self._todos_loaded = True
        self._resend_due(due)
        return True

    def _note_unreadable_item(self, item_code: Any) -> None:
        """Record an unreadable to-do item once per code; the others are still served
        (code review of #109)."""
        if item_code and item_code != self._todos_item_code:
            reason = f"to-do item unreadable: {safe_reason.safe_label(str(item_code))}"
            self._record(APP_TODOS_DEGRADED, reason, source="todos")
        self._todos_item_code = str(item_code) if item_code else None

    def _resend_due(self, due: list[dict]) -> None:
        """Publish a ``todo`` event for each mark still waiting for the library."""
        if not due:
            return
        items = {item["id"]: item for item in self._todo_flat()}
        for mark in due:
            item = items.get(mark["id"])
            if item is not None:
                self._publish_todo(item, mark["done"], mark["at"], mark["by"])
                with self._lock:
                    self._todo_resends_published += 1

    def _catalog_tick(self) -> Optional[str]:
        """ONE catalog listing; its fault recorded once per transition. Never raises.

        Returns the listing's fixed code, or ``None`` when it was read.
        """
        lane = self._library
        if lane is None:
            return None
        code = lane.catalog.refresh()
        if not lane.stop.is_set():
            self._library_outcome("catalog", code)
        return code

    def _library_outcome(self, part: str, code: Optional[str]) -> None:
        """Record a library *part*'s fault on the transition into it; say when it
        recovers. One record per transition, never one per failed call (C3)."""
        with self._lock:
            before = self._library_faults.get(part)
            if code is None:
                self._library_faults.pop(part, None)
            else:
                self._library_faults[part] = code
        if code is None:
            if before is not None:
                self._publish("state", {"component": "library", "status": "online", "part": part})
            return
        if code != before:
            reason = f"library {part}: {safe_reason.safe_label(code)}"
            self._record(APP_LIBRARY_DEGRADED, reason, source="library")

    def _recorded_documents(self, item_id: Any) -> Document:
        """The lane's document provider, its library faults recorded (an unknown item
        is not one: nothing was asked of the library)."""
        lane = self._library
        if lane is None:
            raise LibraryItemUnknown(str(item_id))
        try:
            document = lane.documents(item_id)
        except LibraryError as exc:
            self._library_outcome("documents", _library_code(exc))
            raise
        self._library_outcome("documents", None)
        return document

    def _reading_document(self, item_id: Any) -> Document:
        """The reader's provider: the lane's documents, in the reader's own exceptions.

        An item not in the catalog is *gone* when it had a saved position and *not found*
        otherwise; a catalog never listed says nothing about the item, so it is
        unavailable; a library failure is unavailable."""
        lane = self._library
        positions = self._reading_positions
        if lane is None:
            raise daemon_reading.ItemUnavailable()
        try:
            return self._recorded_documents(item_id)
        except LookupError:
            if lane.catalog.items() is None:
                raise daemon_reading.ItemUnavailable() from None
            if positions is not None and positions.get(str(item_id)) is not None:
                raise daemon_reading.ItemGone() from None
            raise daemon_reading.ItemNotFound() from None
        except LibraryError:
            raise daemon_reading.ItemUnavailable() from None

    def _reading_listed(self, item_id: str) -> Optional[bool]:
        """Is *item_id* in the catalog: a lookup, never a /text fetch (``None`` when the
        catalog has not been listed yet, which says nothing about the item)."""
        lane = self._library
        if lane is None or lane.catalog.items() is None:
            return None
        return lane.catalog.meta(item_id) is not None

    def _reading_list(self) -> dict[str, Any]:
        """``Controls.reading_list``: the saved positions, ``gone`` flagged."""
        reader = self._reader
        return {"positions": reader.listing() if reader is not None else []}

    def _reading_status(self) -> dict[str, Any]:
        reader = self._reader
        positions = self._reading_positions
        if reader is None or positions is None:
            return {"configured": False}
        counters = reader.counters()
        return {
            "configured": True,
            **counters,
            "served": counters["units_served"],
            "heard": counters["units_heard"],
            "refused": counters["heard_refused"],
            "positions": len(positions.all()),
            "save_failures": positions.save_failures,
            "unreadable": positions.unreadable,
        }

    def _anchored(self, sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """*sources* with each retrieved passage's reader anchor (h3); see
        :meth:`_anchor_for`. Sources that are not retrieved passages pass unchanged."""
        if self._library is None:
            return sources
        started = time.monotonic()
        out = []
        for source in sources:
            sha = str(source.get("chunk_sha") or "")
            item_id = str(source.get("item_id") or "")
            if not sha or not item_id or source.get("source") != library_tools.LIBRARY_SOURCE:
                out.append(source)
                continue
            out.append({**source, "anchor": self._anchor_for(item_id, sha, started)})
        return out

    def _anchor_for(self, item_id: str, chunk_sha: str, started: float) -> str:
        """The reader anchor of a retrieved passage: the first paragraph of its item's
        ``/text`` that matches the chunk's own text (the matching ``read_passage``
        uses), else ``""`` so the reader opens at the item's start. A document not
        cached is fetched only within :data:`LIBRARY_ANCHOR_BUDGET_S` of *started*.
        Never raises."""
        lane = self._library
        chunk = lane.chunks.get((item_id, chunk_sha)) if lane is not None else None
        if lane is None or not chunk:
            return ""
        document = lane.documents.cached(item_id)
        remaining = LIBRARY_ANCHOR_BUDGET_S - (time.monotonic() - started)
        if document is None and remaining > 0:
            document = self._document_within(item_id, remaining)
        return reader_anchor(document, chunk) if document is not None else ""

    def _document_within(self, item_id: str, timeout_s: float) -> Optional[Document]:
        """The item's document if it arrives within *timeout_s*, else ``None`` (code review
        of #110: the budget was checked only before a fetch, so one fetch could run on the
        client's whole deadline past it, and LIBRARY_SEARCH_BOUND_S did not bound the
        route). The fetch runs on a daemon thread and, if late, still fills the cache."""
        got: dict[str, Any] = {}
        done = threading.Event()

        def fetch() -> None:
            try:
                got["document"] = self._recorded_documents(item_id)
            except Exception as exc:  # noqa: BLE001  # recorded there; no anchor: item's start
                got["error"] = safe_reason.describe_exception(exc)
            finally:
                done.set()

        threading.Thread(target=fetch, name="library-anchor", daemon=True).start()
        done.wait(timeout_s)
        document = got.get("document")
        return document if isinstance(document, Document) else None

    # ── settled conversations (deviation d7) ─────────────────────────────────

    def _start_settle_watch(self) -> None:
        """Announce each conversation once it has gone quiet. Never raises.

        Operator, 2026-10-24: export a conversation when it goes quiet, not on a
        schedule. Every :data:`SETTLE_CHECK_S` the watch lists the session logs and
        publishes one ``conversation`` event (id, last, turns -- never text) per
        conversation quiet for :data:`~embodiment.daemon.history.SETTLE_AFTER_S`
        whose last turn was not yet announced. culture-rules triggers on it and runs
        ``embodiment history export --id``; a continued conversation settles again.
        """
        thread = threading.Thread(target=self._settle_worker, name="embodiment-settle", daemon=True)
        try:
            thread.start()
        except Exception as exc:  # noqa: BLE001  # no watch: nothing is announced, said aloud
            self._record(APP_BOOTSTRAP_DEGRADED, f"settle watch: {_describe(exc)}")
            return
        self._settle_thread = thread

    def _settle_worker(self) -> None:
        ledger = SettledLedger(Path(self._state.dir) / SETTLED_NAME)
        announced = ledger.load()
        while not self._worker_stop.is_set():
            self._settle_tick(ledger, announced, time.time())
            self._settle_kick.wait(SETTLE_CHECK_S)
            self._settle_kick.clear()

    def _settle_tick(self, ledger: SettledLedger, announced: dict[str, float], now: float) -> int:
        """One look: publish what settled, remember it. Returns how many. Never raises."""
        try:
            with self._lock:
                ended = frozenset(self._ended_conversations)
            listed = self._history().conversations()["conversations"]
            due = settled(listed, announced, now, ended=ended)
        except Exception as exc:  # noqa: BLE001  # a log listing must not end the watch
            self._record(APP_TURN_FAILED, f"settle watch: {_describe(exc)}")
            return 0
        for summary in due:
            self._publish(
                "conversation",
                {
                    "id": summary["id"],
                    "status": "settled",
                    "last": summary["last"],
                    "turns": summary["turns"],
                },
            )
            announced[summary["id"]] = float(summary["last"])
        if due:
            with self._lock:
                # Ended skips the quiet period ONCE: a conversation continued later
                # settles by the normal rule (review of PR #101).
                for summary in due:
                    self._ended_conversations.pop(summary["id"], None)
            saved = ledger.save(announced)
            with self._lock:
                self._settle_announced += len(due)
                self._settle_save_failures += 0 if saved else 1
        self._index_conversations(announced)
        return len(due)

    def _index_conversations(self, announced: dict[str, float]) -> None:
        """Index what has settled into Gwen's own conversation index (d8). Never raises.

        The catalog is every announced conversation whose last turn is the one it
        was announced at (still settled); one continued since is out until it
        settles again. A live turn is never kept waiting: the tick skips.
        """
        lane = self._conversations
        if lane is None or self.live_turn_held():
            return
        try:
            listed = self._history().conversations()["conversations"]
            settled_ids = [c["id"] for c in listed if announced.get(c["id"]) == c["last"]]
            result = conversations_module.index_settled(lane.index, self._history(), settled_ids)
        except Exception as exc:  # noqa: BLE001  # IndexRefused, or a log fault
            with self._lock:
                self._conversations_index_failures += 1
            self._record(APP_CONVERSATIONS_INDEX_FAILED, _describe(exc), once=True)
            return
        with self._lock:
            self._conversations_indexed += result["indexed"]
            self._conversations_waiting = result["waiting"]

    def _stop_settle(self, deadline: float) -> bool:
        thread = self._settle_thread
        if thread is None:
            return True
        thread.join(timeout=max(0.05, deadline))
        return not thread.is_alive()

    def _stop_library(self, deadline: float) -> bool:
        """Stop the library worker inside *deadline*. A GET in flight is bounded by the
        client's own deadline, not this one, and is then reported unfinished."""
        lane = self._library
        if lane is None:
            return True
        lane.stop.set()
        thread = self._library_thread
        if thread is None:
            return True
        thread.join(timeout=max(0.05, deadline))
        return not thread.is_alive()

    # ── the mesh residency (t15) ──────────────────────────────────────────

    def _start_mesh(self) -> None:
        """Build and start the mesh client (switch on), and its worker. Never raises.

        Off — ``EMBODIMENT_MESH=off`` or no factory — builds no client and starts no
        worker: nothing is ever sent, and ``ask_culture`` is a recorded refusal.
        """
        lane = self._mesh
        if lane is None:
            return
        try:
            seen = {a["ask_id"] for a in lane.book.all() if a.get("status") == EXPIRED}
        except Exception as exc:  # noqa: BLE001  # the book never raises; a fault is recorded
            self._record(APP_MESH_FAILED, f"asks: {_describe(exc)}", source="mesh")
            seen = set()
        with self._lock:
            # Asks that expired before this start were announced by the run they
            # expired in (or, while it was down, are shown by the book): not again.
            self._mesh_expired |= seen
        if not lane.config.enabled or lane.client_factory is None:
            self._publish("state", {"component": "mesh", "status": "off"})
            return
        self._mesh_connect()
        thread = threading.Thread(target=self._mesh_worker, name="embodiment-mesh", daemon=True)
        self._mesh_thread = thread
        thread.start()

    def _mesh_connect(self) -> None:
        lane = self._mesh
        if lane is None or lane.client_factory is None:
            return
        try:
            client = lane.client_factory(lane.config, self._on_mesh_message)
            if lane.presence is not None:
                lane.presence.attach(client)  # before start: the first 001 carries it
            client.start()
        except Exception as exc:  # noqa: BLE001  # degrade, never raise: no mesh this run
            self._record(APP_MESH_DOWN, f"client: {_describe(exc)}", source="mesh")
            return
        self._mesh_client = client

    def _stop_mesh(self, deadline: float) -> bool:
        """Stop the worker and close the client within *deadline*. True when both did."""
        lane = self._mesh
        if lane is None:
            return True
        self._mesh_stop.set()
        if lane.presence is not None:
            lane.presence.attach(None)
        share = max(0.05, float(deadline) / 2)
        client = self._mesh_client
        graceful = True
        if client is not None:
            report = client.close(deadline=share)
            graceful = bool(getattr(report, "graceful", True)) if report is not None else True
        thread = self._mesh_thread
        if thread is not None:
            thread.join(timeout=share)
            graceful = graceful and not thread.is_alive()
        return graceful

    def _on_mesh_message(self, message: MeshMessage) -> None:
        """The client's callback, on ITS loop thread: count, queue, return at once."""
        with self._lock:
            self._mesh_counts["inbound"] += 1
        if self._stopping or self._mesh_stop.is_set():
            return
        try:
            self._mesh_inbox.put_nowait(message)
        except queue.Full:
            with self._lock:
                self._mesh_counts["inbox_dropped"] += 1
            self._record(
                APP_MESH_INBOX_FULL,
                "a mesh message was dropped: the inbox is full",
                source="mesh",
                once=True,
            )

    def _mesh_worker(self) -> None:
        lane = self._mesh
        assert lane is not None  # nosec B101 - started only with a lane
        wait = max(0.01, float(lane.tick_s))
        while not self._mesh_stop.is_set():
            try:
                message: Optional[MeshMessage] = self._mesh_inbox.get(timeout=wait)
            except queue.Empty:
                message = None
            if message is not None and not self._mesh_stop.is_set():
                self._safely(
                    lambda inbound=message: self._mesh_handle(inbound), APP_MESH_FAILED, "mesh"
                )
            self._safely(self._mesh_tick, APP_MESH_FAILED, "mesh-tick")

    def _mesh_handle(self, message: MeshMessage) -> None:
        """One inbound message: an answer to one of Gwen's asks, a mention, or chatter."""
        lane = self._mesh
        if lane is None or self._stopping:
            return
        where = message.channel or message.sender
        try:
            self._mesh_dispatch(lane, message, where)
        finally:
            # Context for the next judgement: every line, after it was judged itself, except
            # a pure self-report, which carries nothing and could read as "settled".
            if not mesh_judge.is_status_line(message.text):
                self._mesh_recent.add(where, message.sender, message.text, message.thread or None)

    def _mesh_dispatch(self, lane: MeshLane, message: MeshMessage, where: str) -> None:
        if mesh_judge.is_status_line(message.text):
            # Every sentence is a self-report ("I've responded to ...", "I will continue to
            # monitor ..."): no answer in it, so neither the judge nor the rules see it, and
            # it is not joined to an answer as a continuation (live run, 2026-11-01)
            with self._lock:
                self._mesh_counts["status_lines_skipped"] += 1
            if _mesh_addressed(message):
                self._mesh_agent_turn(message)
            return
        if not (message.thread or message.mention) and message.text:
            # A plain line right after an answer from the same sender is its next line
            # (IRC sends each line on its own; review of #117).
            more = lane.book.continuation(message.sender, where, message.text)
            if more is not None:
                self._mesh_answer_continued(message, more)
                return
        matched = self._mesh_match(lane, message, where)
        if matched is not None:
            self._mesh_answer_arrived(message, matched)
        elif _mesh_addressed(message):
            self._mesh_agent_turn(message)

    def _mesh_match(
        self, lane: MeshLane, message: MeshMessage, where: str
    ) -> Optional[dict[str, Any]]:
        """The ask *message* answers: the judge's call when it can make one, else the rules.

        The judge (operator, 2026-10-31: "Was it for me?") runs only while an ask is
        listening in that channel or thread, so ordinary chatter costs no model call.
        """
        thread = message.thread or None
        if lane.judge is not None and message.text:
            candidates = lane.book.candidates(message.sender, where, thread)
            if candidates:
                verdict = self._mesh_judge(lane, message, candidates)
                if verdict is not None and verdict.ok:
                    if verdict.ask_id is None:
                        return None
                    return lane.book.attach(verdict.ask_id, message.sender, where, message.text)
        if message.thread or message.mention:
            return lane.book.answer(
                lane.config.nick, message.sender, where, message.text, thread=thread
            )
        return None

    def _mesh_judge(
        self, lane: MeshLane, message: MeshMessage, candidates: list[dict[str, Any]]
    ) -> Optional[mesh_judge.Verdict]:
        """One judge call, counted; ``None`` past the budget. A failure is recorded."""
        if not self._mesh_judge_budget.take():
            with self._lock:
                self._mesh_counts["judge_over_budget"] += 1
            self._record(
                APP_MESH_JUDGE_FAILED,
                "over the judge budget: the rules decided",
                source="mesh",
                once=True,
            )
            return None
        complete = lane.judge
        if isinstance(complete, str):
            role = complete

            def complete(messages: list[dict[str, Any]]) -> Any:
                return self._judge_complete(role, messages)

        with self._lock:
            self._mesh_counts["judge_calls"] += 1
        where = message.channel or message.sender
        verdict = mesh_judge.judge(
            complete,
            own_nick=lane.config.nick,
            asks=candidates,
            recent=self._mesh_recent.lines(where),
            sender=message.sender,
            text=message.text,
            thread=message.thread or None,
        )
        with self._lock:
            if not verdict.ok:
                self._mesh_counts["judge_failed"] += 1
            elif verdict.ask_id is None:
                self._mesh_counts["judge_not_answers"] += 1
            else:
                self._mesh_counts["judge_answers"] += 1
        if not verdict.ok:
            self._record(
                APP_MESH_JUDGE_FAILED, f"{verdict.reason}: the rules decided", source="mesh"
            )
        return verdict

    def _judge_complete(self, role: str, messages: list[dict[str, Any]]) -> Any:
        """The judge's completion on the daemon's own seam, as *role*, no tools."""
        seam = self._seam
        if seam is None:
            raise RuntimeError("no seam for the judge")
        with (
            self._role_holder.using(role, mesh_judge.JUDGE_DEADLINE_S),
            self._role_holder.streaming(None),
        ):
            return seam(messages)

    def _mesh_answer_continued(self, message: MeshMessage, more: Mapping[str, Any]) -> None:
        """Join a continued line to its answer while it waits; queue it if one was read."""
        conversation = str(more.get("conversation_id") or "")
        ask_id = str(more.get("ask_id") or "")
        with self._lock:
            self._mesh_counts["answer_lines_continued"] += 1
            pending = self._mesh_answers.setdefault(conversation, [])
            waiting = next(
                (
                    a
                    for a in reversed(pending)
                    if a["ask_id"] == ask_id and a["nick"] == message.sender
                ),
                None,
            )
            if waiting is not None:
                waiting["text"] = f"{waiting['text']}\n{message.text}"[:MESH_MAX_TEXT_CHARS]
            elif len(pending) < MESH_PENDING_ANSWERS:
                pending.append({"nick": message.sender, "text": message.text, "ask_id": ask_id})
            self._mesh_answers.move_to_end(conversation)

    def _mesh_answer_arrived(self, message: MeshMessage, matched: Mapping[str, Any]) -> None:
        """An answer to an ask: its conversation's next turn reads it, fenced (c14)."""
        conversation = str(matched.get("conversation_id") or "")
        ask_id = str(matched.get("ask_id") or "")
        with self._lock:
            self._mesh_counts["asks_answered"] += 1
            pending = self._mesh_answers.setdefault(conversation, [])
            if len(pending) < MESH_PENDING_ANSWERS:
                pending.append({"nick": message.sender, "text": message.text, "ask_id": ask_id})
            self._mesh_answers.move_to_end(conversation)
            while len(self._mesh_answers) > MESH_CONVERSATIONS_KEPT:
                self._mesh_answers.popitem(last=False)
        self._publish_mesh(
            "answer_arrived",
            conversation,
            ask_id=ask_id,
            nick=message.sender,
            channel=message.channel,
            thread=message.thread or None,
            text=message.text,
            late=bool(matched.get("late")),
            after_expiry=bool(matched.get("after_expiry")),
            ambiguous=bool(matched.get("ambiguous")),
            rule=matched.get("rule"),
        )
        self._mesh_notice(
            f"mesh-answer-{ask_id}",
            self._mesh_notice_text("answered", message.sender, conversation),
        )

    def _mesh_agent_turn(self, message: MeshMessage) -> None:
        """An agent wrote to Gwen: a normal turn in that agent's conversation (q6, q9).

        Rate-capped and unable to ask (c38: ``AskBook.begin_turn(mesh_started=True)``);
        the agent's words are fenced in the prompt and the write guard is armed with no
        operator words, so remember / forget / set_todo_done always refuse here (c14).
        The reply is published to the page (the ``reply`` event) before it is sent.
        """
        lane = self._mesh
        assert lane is not None  # nosec B101 - called from the mesh worker only
        turn_id = self._next_mesh_turn_id("mesh")
        began = lane.book.begin_turn(turn_id, mesh_started=True)
        if not began.ok:
            self._mesh_refused(began.refusal or REFUSE_RATE)
            return
        try:
            found = self._mesh_conversation(message.sender)
            if found is None:
                return
            session, conversation = found
            self._publish_mesh(
                "agent_contacted",
                conversation,
                nick=message.sender,
                channel=message.channel,
                thread=message.thread or None,
                direct=message.direct,
                text=message.text,
            )
            self._mesh_notice(
                f"mesh-agent-{conversation}",
                self._mesh_notice_text("contacted", message.sender, conversation),
            )
            with self._lock:
                self._mesh_counts["agent_turns"] += 1
            self._tls.mesh_inbound = _MeshInbound(
                nick=message.sender,
                text=message.text,
                turn_id=turn_id,
                channel=message.channel,
                thread=message.thread,
                direct=message.direct,
            )
            self._tls.conversation_session = session
            self._tls.text_turn = None
            try:
                result = self._text_turns.handle_text(message.text, via=MESH_VIA)
            finally:
                self._tls.mesh_inbound = None
                self._tls.conversation_session = None
        finally:
            lane.book.end_turn(turn_id)
        if result.silent:
            return  # Gwen chose not to answer the agent (issue 90): counted, not a failure
        reply = result.reply if result.ok else ""
        if not reply:
            with self._lock:
                self._mesh_counts["reply_failures"] += 1
            self._record(
                APP_MESH_REPLY_FAILED,
                f"the agent turn gave no reply: {_safe_name(result.code or 'empty')}",
                source="mesh",
            )
            return
        sent = self._mesh_send_reply(message, reply)
        self._publish_mesh(
            "gwen_replied",
            conversation,
            nick=message.sender,
            channel=message.channel,
            thread=message.thread or None,
            direct=message.direct,
            text=reply,
            sent=sent,
        )

    def _mesh_send_reply(self, message: MeshMessage, reply: str) -> bool:
        """Back where it came from: its thread, its channel (addressed), or a DM."""
        client = self._mesh_client
        sent = False
        if client is not None and not self._stopping:
            try:
                if message.thread and message.channel:
                    sent = bool(client.reply_thread(message.channel, message.thread, reply))
                elif message.channel:
                    sent = bool(client.send(message.channel, f"{message.sender}: {reply}"))
                else:
                    sent = bool(client.send(message.sender, reply))
            except Exception as exc:  # noqa: BLE001  # a dead client is a failed send
                self._record(APP_MESH_REPLY_FAILED, _describe(exc), source="mesh")
                sent = False
        with self._lock:
            self._mesh_counts["replies_sent" if sent else "reply_failures"] += 1
        if not sent:
            self._record(
                APP_MESH_REPLY_FAILED, "the mesh client did not accept the reply", source="mesh"
            )
        return sent

    def _mesh_conversation(self, nick: str) -> Optional[tuple[Any, str]]:
        """The agent's open conversation (made on its first message): (session, id)."""
        key = nick.casefold()
        with self._lock:
            session = self._mesh_agents.get(key)
            if session is not None:
                self._mesh_agents.move_to_end(key)
                return session, str(session.session_id)
        try:
            session = Session(
                self._state,
                self._memory,
                added_by=self._config.added_by,
                ask_detector=_no_mesh_ask,
            )
        except Exception as exc:  # noqa: BLE001  # no session is a recorded skip, not a raise
            self._record(APP_MESH_FAILED, f"conversation: {_describe(exc)}", source="mesh")
            return None
        conversation = str(session.session_id)
        with self._lock:
            self._mesh_agents[key] = session
            while len(self._mesh_agents) > MESH_CONVERSATIONS_KEPT:
                self._mesh_agents.popitem(last=False)
            self._mesh_nicks[conversation] = nick
            while len(self._mesh_nicks) > CONVERSATION_PERSONAS_KEPT:
                self._mesh_nicks.popitem(last=False)
        return session, conversation

    def mesh_conversations(self) -> dict[str, str]:
        """Every agent conversation this run opened, by session id, with the agent's nick."""
        with self._lock:
            return dict(self._mesh_nicks)

    def _mesh_session(self, conversation: str) -> Optional[Any]:
        with self._lock:
            return next(
                (s for s in self._mesh_agents.values() if s.session_id == conversation), None
            )

    def _next_mesh_turn_id(self, kind: str) -> str:
        with self._lock:
            self._mesh_turn_seq += 1
            return f"{kind}-{self._mesh_turn_seq}"

    def _mesh_refused(self, code: str) -> None:
        """Every mesh refusal, counted by code and recorded (c38): ``record`` of the tool."""
        safe = _safe_name(code)
        with self._lock:
            self._mesh_refusals[safe] = self._mesh_refusals.get(safe, 0) + 1
        self._record(safe, "a mesh bound refused", source="mesh")

    def _publish_mesh(self, event: str, conversation: str, **fields: Any) -> None:
        if event not in MESH_EVENTS:  # the bus would refuse it; say which, here
            self._record(APP_MESH_FAILED, f"unknown mesh event {_safe_name(event)}")
            return
        self._publish(
            MESH_EVENT_KIND,
            {"event": event, "conversation_id": conversation, "at": time.time(), **fields},
        )

    def _voice_reply_in_flight(self) -> bool:
        """``busy`` for the mesh notices: a spoken reply is being composed or voiced."""
        return self._voice_turn is not None

    def _mesh_notice(self, key: str, text: str) -> None:
        """One spoken notice through :class:`Unprompted`: live voice on, floor free."""
        if self._voice is None or self._ear_endpoint is None or self._stopping:
            with self._lock:
                self._mesh_counts["notices_skipped_voice_off"] += 1
            return
        self._mesh_notices.offer(UnpromptedEvent(source="mesh", key=key, text=text))

    def _mesh_notice_text(self, what: str, nick: str, conversation: str) -> str:
        session = self._mesh_session(conversation)
        if session is None:
            with self._lock:
                live = self._session
                session = live if getattr(live, "session_id", None) == conversation else None
                session = session or self._resumed.get(conversation)
        _, persona = self._session_persona(session)
        language = self._session_language(session) if session is not None else None
        language = language or (persona.language if persona is not None else "he")
        return _MESH_NOTICES[what]["en" if language == "en" else "he"].format(nick=nick)

    def _mesh_tick(self) -> None:
        """Expired asks (one event each), client up/down transitions, the r7 retry."""
        lane = self._mesh
        if lane is None:
            return
        for ask in lane.book.all():
            ask_id = ask.get("ask_id")
            if ask.get("status") != EXPIRED or ask_id in self._mesh_expired:
                continue
            with self._lock:
                self._mesh_expired.add(ask_id)
                self._mesh_counts["asks_expired"] += 1
            self._publish_mesh(
                "ask_expired",
                str(ask.get("conversation_id") or ""),
                ask_id=ask_id,
                channel=ask.get("channel"),
                thread=ask.get("thread"),
            )
        self._mesh_watch_client(lane)

    def _mesh_watch_client(self, lane: MeshLane) -> None:
        client = self._mesh_client
        if client is None:
            return
        if self._mesh_retry_at is not None:
            if self._clock() >= self._mesh_retry_at:
                self._mesh_retry(client)
            return
        state = getattr(client, "state", "")
        if state == "nick-taken":
            self._mesh_nick_taken(client, lane)
            return
        health = _mesh_health_of(state)
        if health is None or health == self._mesh_health:
            return
        self._mesh_health = health
        if health == "up":
            # Registered again: a later drop may use the r7 retry again (review of #117,
            # finding 7 -- it was once per daemon lifetime). Still once per drop: a retry
            # that meets 433 again is recorded, never looped.
            self._mesh_retried = False
            self._publish("state", {"component": "mesh", "status": "online"})
            return
        records = tuple(getattr(client, "degradations", ()) or ())
        # The newest record's code, or "" when there is none (no indexing on an empty tuple).
        last = next((getattr(r, "code", "") for r in reversed(records)), "")
        self._record(APP_MESH_DOWN, _safe_name(last or state), source="mesh")

    def _mesh_nick_taken(self, client: Any, lane: MeshLane) -> None:
        """The client met 433: the one r7 retry is scheduled, or it is recorded once."""
        if self._mesh_health == "nick-taken":
            return
        counts = (client.status() or {}).get("counts", {})
        if int(counts.get("registrations", 0) or 0) > 0 and not self._mesh_retried:
            # r7: at RECONNECT her own ghost may still hold the nick. Quiet until
            # the one retry; recorded only if it persists.
            wait = lane.nick_retry_wait_s
            wait = nick_retry_wait(lane.config) if wait is None else float(wait)
            self._mesh_retry_at = self._clock() + max(0.0, wait)
            self._publish("state", {"component": "mesh", "status": "nick-retry-pending"})
            return
        self._mesh_health = "nick-taken"
        self._record(APP_MESH_NICK_TAKEN, "433 ERR_NICKNAMEINUSE", source="mesh")

    def _mesh_retry(self, client: Any) -> None:
        """The one r7 retry: close the client that met 433, build and start a new one."""
        lane = self._mesh
        assert lane is not None  # nosec B101 - called from the tick with a lane
        self._mesh_retry_at = None
        self._mesh_retried = True
        with self._lock:
            self._mesh_counts["nick_retries"] += 1
        self._safely(
            lambda: client.close(deadline=lane.config.close_deadline), APP_MESH_FAILED, "close"
        )
        self._mesh_client = None
        self._mesh_health = None
        self._mesh_connect()

    # -- the mesh inside a turn --------------------------------------------------------

    def _turn_here(self) -> Optional[Any]:
        """The typed or spoken turn THIS thread is running, if any."""
        return self._text_turn_here() or self._voice_turn_here()

    def _mesh_begin(self, turn: Any, conversation: str, inbound: Optional[_MeshInbound]) -> None:
        """Give *turn* its ask-book id, and the mesh text it reads, fenced (c14)."""
        lane = self._mesh
        if lane is None:
            return
        turn.mesh_conversation = conversation
        collector = mesh_tools.MeshCollector()
        if inbound is not None:
            turn.mesh_inbound = inbound
            turn.mesh_turn_id = inbound.turn_id  # begun as mesh-started by the caller
            turn.prompt_query = "\n".join(
                [
                    MESH_INBOUND_NOTE,
                    mesh_tools.fence_mesh_answer(inbound.nick, inbound.text, collector=collector),
                ]
            )
            turn.window = [
                (
                    {**m, "content": mesh_tools.fence_mesh_answer(inbound.nick, m["content"])}
                    if m.get("role") == "user"
                    else m
                )
                for m in turn.window
            ]
            turn.mesh = collector
        else:
            turn.mesh_turn_id = self._next_mesh_turn_id("turn")
            lane.book.begin_turn(turn.mesh_turn_id)
        with self._lock:
            answers = self._mesh_answers.pop(conversation, [])
        turn.mesh_taken = list(answers)
        if answers:
            turn.mesh_block = "\n\n".join(
                mesh_tools.fence_mesh_answer(
                    a["nick"], a["text"], ask_id=a["ask_id"], collector=collector
                )
                for a in answers
            )
            turn.mesh = collector

    def _mesh_end(self, turn: Any) -> None:
        lane = self._mesh
        if lane is not None and turn.mesh_turn_id:
            lane.book.end_turn(turn.mesh_turn_id)
        taken = getattr(turn, "mesh_taken", None)
        if taken and not getattr(turn, "mesh_consumed", False):
            # No completion answered with them (failed, superseded, refused, gated):
            # back at the front of the queue for the conversation's next turn.
            conversation = getattr(turn, "mesh_conversation", "")
            with self._lock:
                pending = self._mesh_answers.setdefault(conversation, [])
                pending[:0] = taken
                del pending[MESH_PENDING_ANSWERS:]
            turn.mesh_taken = []

    def _mesh_offered(self, turn: Any) -> bool:
        """``ask_culture`` is bound for *turn*: a lane, a turn id, a persona that allows it."""
        if self._mesh is None or turn is None or not turn.mesh_turn_id or self._seam is None:
            return False
        persona = turn.persona
        return persona is None or bool(persona.mesh_enabled)

    def _mesh_turn_specs(self) -> tuple[ToolSpec, ...]:
        """This turn's ``ask_culture`` (c50): on every turn while the lane exists.

        Switched off, the tool is still bound and refuses (``ask-refused-mesh-off``,
        recorded); nothing is sent, and no prompt line invites it.
        """
        lane = self._mesh
        turn = self._turn_here()
        if lane is None or not self._mesh_offered(turn):
            return ()
        conversation = turn.mesh_conversation
        specs = mesh_tools.build_mesh_tools(
            lane.config,
            lane.book,
            self._mesh_poster(conversation),
            turn_id=turn.mesh_turn_id,
            conversation_id=conversation,
            record=self._mesh_refused,
        )
        return tuple(self._arrival_guarded_ask(spec) for spec in specs)

    def _mesh_create_thread(self, channel: str, thread: str, text: str) -> bool:
        """One THREAD CREATE through the live client; ``False`` when it was not sent."""
        client = self._mesh_client
        if client is None or self._stopping:
            return False
        try:
            return bool(client.create_thread(channel, thread, text))
        except Exception as exc:  # noqa: BLE001  # a dead client is a failed post
            self._record(APP_MESH_FAILED, f"post: {_describe(exc)}", source="mesh")
            return False

    def _mesh_poster(self, conversation: str) -> Callable[[str, str, str], bool]:
        """``post`` for ``ask_culture``: one THREAD CREATE; a failed post closes the ask (r8)."""

        def post(channel: str, thread: str, text: str) -> bool:
            lane = self._mesh
            ask_id = thread[len(THREAD_PREFIX) :] if thread.startswith(THREAD_PREFIX) else ""
            if lane is None:
                return False
            if not self._mesh_create_thread(channel, thread, text):
                if ask_id:
                    lane.book.fail(ask_id)
                return False
            with self._lock:
                self._mesh_counts["asks_posted"] += 1
            here = self._turn_here()
            if here is not None:
                here.mesh_posts.append(channel)
                here.actions.append(f"asked Culture chat on {channel}")
            self._mesh_recent.add(channel, lane.config.nick, text, thread)
            expires = next(
                (a.get("expires_at") for a in lane.book.all() if a.get("ask_id") == ask_id), None
            )
            self._publish_mesh(
                "ask_posted",
                conversation,
                ask_id=ask_id,
                channel=channel,
                thread=thread,
                text=text,
                expires_at=expires,
            )
            return True

        return post

    def _mesh_prompt_line(self, persona: Optional[Persona]) -> str:
        """The fixed ask_culture line, in the persona's tool language, when it is offered."""
        lane = self._mesh
        turn = self._turn_here()
        if lane is None or not self._mesh_offered(turn):
            return ""
        if not lane.config.enabled or lane.config.error or self._mesh_client is None:
            return ""
        return mesh_tools.mesh_prompt_line(
            tool_prompt_language(persona if persona is not None else builtin_persona())
        )

    def _mesh_guard(self, tool: str, *spans: str) -> bool:
        """c14: True (refuse) when another agent's text is in this turn and the operator's
        own words do not ask for this write. In an agent-started turn there are none."""
        turn = self._turn_here()
        if turn is None or turn.mesh is None:
            return False
        span = next((s.strip() for s in spans if isinstance(s, str) and s.strip()), "")
        operator = "" if turn.mesh_inbound is not None else turn.query
        if not mesh_tools.mesh_write_guard(turn.mesh, tool, span, operator, user_turn_asks):
            return False
        with self._lock:
            self._mesh_counts["guarded_writes"] += 1
            guarded = self._mesh_counts["guarded_writes"]
        self._record(
            APP_MESH_GUARDED_WRITE,
            f"{tool}: another agent's text was in context and the operator did not ask "
            f"(#{guarded})",
        )
        return True

    def _mesh_user_extra(self) -> dict[str, Any]:
        """The agent's nick beside its turn in the log, for an agent-started turn."""
        inbound = getattr(self._tls, "mesh_inbound", None)
        return {MESH_AGENT_FIELD: inbound.nick} if inbound is not None else {}

    def _mesh_status(self) -> Optional[dict[str, Any]]:
        """``status.mesh`` (c45, c53): state, nick, visible servers, counters that move."""
        lane = self._mesh
        if lane is None:
            return None
        client = self._mesh_client
        state = "off"
        servers: tuple[str, ...] = ()
        presence: Optional[dict[str, Any]] = None
        sasl: Optional[str] = None
        if client is not None:
            state = str(getattr(client, "state", "") or "unknown")
            try:
                servers = tuple(client.servers())
            except Exception:  # noqa: BLE001  # a probe that fails reads as none visible
                servers = ()
            presence = _mesh_presence(client)
            sasl = getattr(client, "sasl_state", None)
        try:
            asks = lane.book.all()
        except Exception:  # noqa: BLE001  # the book never raises; belt and braces
            asks = []
        with self._lock:
            counts = dict(self._mesh_counts)
            refusals = dict(self._mesh_refusals)
            retry_pending = self._mesh_retry_at is not None
        return {
            "enabled": bool(lane.config.enabled and not lane.config.error),
            "state": state,
            "nick": lane.config.nick,
            "servers": list(servers),
            "channels": list(lane.config.channels),
            **counts,
            "asks_open": sum(1 for a in asks if a.get("status") == "open"),
            "refusals": sum(refusals.values()),
            "refusal_codes": refusals,
            "nick_retry_pending": retry_pending,
            "notices": self._mesh_notices.status(),
            "conversations": len(self.mesh_conversations()),
            "presence": presence,
            # off | pending | authenticated | unavailable | refused; never the secret
            "sasl": sasl if isinstance(sasl, str) else None,
        }

    def _library_list(self) -> dict[str, Any]:
        """``Controls.library_list``: the last catalog the worker listed, never a live GET.

        Before any listing has succeeded the route answers 503 ``library_unavailable``.
        While the latest listing failed it serves the last good list, with ``listed_at``
        and ``stale`` (the failure's code): a page loaded in that window used to get no
        items at all for up to a listing interval (code review of #110).
        """
        lane = self._library
        if lane is None:
            return {"items": []}
        items = lane.catalog.items()
        if items is None:
            return {"items": [], "code": LIBRARY_UNAVAILABLE_CODE}
        answer: dict[str, Any] = {
            "items": [_catalog_entry(item) for item in items],
            "listed_at": _finite_or_none(lane.catalog.listed_at),
        }
        if lane.catalog.down is not None:
            answer["stale"] = str(lane.catalog.down)
        return answer

    def _library_get(self, item_id: int) -> Optional[dict[str, Any]]:
        """``Controls.library_get``: one item's paragraphs from the library's ``/text``
        (document.py), each with its reader anchor; ``None`` for an item not in the
        catalog, 503 ``library_unavailable`` when the library cannot answer."""
        lane = self._library
        if lane is None:
            return None
        meta = lane.catalog.meta(item_id)
        if meta is None:
            if lane.catalog.items() is None:
                return {"code": LIBRARY_UNAVAILABLE_CODE}  # never listed: not "no such item"
            return None
        try:
            document = self._recorded_documents(item_id)
        except LookupError:
            return None
        except LibraryError:
            return {"code": LIBRARY_UNAVAILABLE_CODE}
        return {
            "item": {
                **_catalog_meta(meta),
                "author": _text_or_empty(getattr(meta, "author", "")),
            },
            "passages": [
                {
                    "anchor": paragraph_anchor(s, p),
                    "heading": _text_or_empty(section.heading),
                    "text": paragraph,
                    "start_s": None,
                    "end_s": None,
                    "speaker": "",
                }
                for s, section in enumerate(document.sections)
                for p, paragraph in enumerate(section.paragraphs)
            ],
        }

    def _library_search(self, query: str) -> dict[str, Any]:
        """``Controls.library_search``: one retrieve call (the library's own index), each
        hit with its catalog date and reader anchor; 503 when retrieve fails."""
        lane = self._library
        if lane is None:
            return {"hits": []}
        try:
            passages = _RecordedRetrieve(self, lane.retrieve).retrieve(query, LIBRARY_SEARCH_LIMIT)
        except LibraryError:
            return {"hits": [], "code": LIBRARY_UNAVAILABLE_CODE}
        started = time.monotonic()
        hits = []
        for passage in passages:
            item_id = str(passage.item_id)
            lane.chunks[(item_id, str(passage.chunk_sha))] = str(passage.text)
            meta = lane.catalog.meta(item_id)
            hits.append(
                {
                    "item_id": item_id,
                    "title": _text_or_empty(passage.title),
                    "kind": _text_or_empty(passage.kind),
                    "created_at": _catalog_meta(meta)["created_at"] if meta is not None else "",
                    "anchor": self._anchor_for(item_id, str(passage.chunk_sha), started),
                    "heading": "",
                    "text": _text_or_empty(passage.text),
                    "score": round(float(passage.score), 4),
                    "start_s": None,
                    "end_s": None,
                    "chunk_no": int(passage.chunk_no),
                    "chunk_sha": str(passage.chunk_sha),
                }
            )
        return {"hits": hits}

    def _todos(self) -> dict[str, Any]:
        """``Controls.todos``: the library's to-do items, one group per item (c4).

        Never a live GET: the page reads what the last to-do check held. With no
        library, or before the first check read every item, or while the source is
        degraded, the answer is a declared code the route refuses with (c22) — an
        empty list would read as "nothing to do".
        """
        source = self._todo_source
        if source is None:
            return {"groups": [], "code": server_module.LIBRARY_NOT_CONFIGURED_CODE}
        if not self._todos_loaded or not source.status().get("available"):
            return {"groups": [], "code": TODOS_UNAVAILABLE}
        return {"groups": self._todo_groups()}

    def _todo_groups(self) -> list[dict[str, Any]]:
        """The held to-do items in ``/api/todos``'s shape, newest item first.

        Each line shows Gwen's pending mark until the library agrees with it, then the
        library's state (:meth:`TodoStates.shown`, read-only: a page load confirms,
        drops and counts nothing).
        """
        source = self._todo_source
        if source is None:
            return []
        groups = []
        for held in source.groups():
            lines = held["lines"]
            title = markdown_clean_text(_text_or_empty(held.get("title")))
            recording = next((r for r in (recording_id_of(x.id) for x in lines) if r), "")
            created = _text_or_empty(held.get("created_at"))
            shown = self._todo_states.shown(lines)
            groups.append(
                {
                    "recording_id": recording,
                    "title": title,
                    "date": parse_group(title, "").date,
                    "items": [
                        {
                            "id": line.id,
                            "text": line.text,
                            "created": created,
                            "done": bool(view["done"]),
                            "done_at": _finite_or_none(view["done_at"]),
                            "done_by": view["done_by"] or None,
                        }
                        for line, view in zip(lines, shown)
                    ],
                }
            )
        return groups

    def _todo_flat(self) -> list[dict[str, Any]]:
        """Every held to-do, flat, with its recording's title and day."""
        return [
            {**item, "recording_id": g["recording_id"], "title": g["title"], "date": g["date"]}
            for g in self._todo_groups()
            for item in g["items"]
        ]

    def _todo_items(self) -> list[dict[str, Any]]:
        """``list_todos``' lines: the same lines the page shows, or a fault, never none.

        A source not read yet, or degraded, raises: the tool reports a failure to the
        model instead of "There are no to-dos" (c22, the operator's page and Gwen's
        list show the same lines).
        """
        source = self._todo_source
        if source is None or not self._todos_loaded or not source.status().get("available"):
            raise _TodosUnavailable(TODOS_UNAVAILABLE)
        return self._todo_flat()

    def _set_todo(self, todo_id: str, done: bool, by: str) -> Optional[dict[str, Any]]:
        """Mark one to-do and tell culture-rules (d16, c5). None: no such to-do.

        The ``todo`` event's ``id`` is the checklist id and its ``recording_id`` the
        Pocket recording id in it, which is what culture-rules' flip rule reads; the
        mark stays Gwen's pending one until the library line agrees (each to-do check
        re-sends it until then, through :meth:`_publish_todo` too).
        """
        item = next((i for i in self._todo_flat() if i["id"] == todo_id), None)
        if item is None:
            return None
        state = self._todo_states.set(todo_id, done, by)
        if state is None:
            self._record(APP_TODO_NOT_SAVED, f"{_safe_name(todo_id)}: state not saved")
            return {**item, "saved": False}
        with self._lock:
            self._todos_marked += 1
        self._publish_todo(item, state["done"], state["at"], by)
        return {**item, "done": state["done"], "done_at": state["at"], "done_by": by}

    def _publish_todo(self, item: Mapping[str, Any], done: bool, at: float, by: str) -> None:
        """The ONE ``todo`` event, for a mark and for each re-send of it (same ``at``)."""
        todo_id = item["id"]
        self._publish(
            "todo",
            {
                "id": todo_id,
                "done": done,
                "at": at,
                "by": by,
                "recording_id": recording_id_of(todo_id) or item.get("recording_id") or "",
                "title": item["title"],
                "date": item["date"],
                "text": item["text"],
                "timestamps": stamps(stamp(STAMP_RECEIVED, at)),
            },
        )

    def _todos_status(self) -> dict[str, Any]:
        """``status.todos`` (c22): what the source read, and what became of the marks."""
        source = self._todo_source
        lane = self._library
        if source is None:
            block: dict[str, Any] = {
                "configured": False,
                "available": False,
                "code": server_module.LIBRARY_NOT_CONFIGURED_CODE,
                "items": 0,
                "lines": 0,
            }
        else:
            block = source.status()
            block["last_check_at"] = _finite_or_none(block.get("last_check_at"))
        with self._lock:
            block.update(
                {
                    "loaded": self._todos_loaded,
                    "check_interval_s": lane.todo_interval_s if lane is not None else None,
                    "checks_deferred": self._todo_checks_deferred,
                    "resends_published": self._todo_resends_published,
                    "marked": self._todos_marked,
                    "save_failures": self._todo_states.save_failures,
                }
            )
        block.update(self._todo_states.counters())
        return block

    def _control_todo_set(self, todo_id: Any, done: Any) -> dict[str, Any]:
        """``Controls.todo_set``: the page's checkbox (by the operator)."""
        if not valid_todo_id(todo_id) or not isinstance(done, bool):
            return {"todo": None, "code": "todo-bad-request"}
        marked = self._set_todo(todo_id, done, BY_OPERATOR)
        if marked is None:
            return {"todo": None, "code": "todo-unknown"}
        return {"todo": marked, "code": "" if marked.get("saved", True) else "todo-not-saved"}

    def _render_todos(self, items: list[dict[str, Any]]) -> str:
        """To-dos for the prompt: fenced as untrusted (model-written, from transcripts)."""
        turn = self._text_turn_here()
        if turn is not None and turn.collector is not None:
            turn.collector.mark_library_text()
        records = [
            {
                "id": item["id"] or "todo",
                "added_by": "todos",
                "created": item.get("date") or "",
                "text": (
                    f"status: {'done' if item['done'] else 'open'} | "
                    f"recording: {item['title']} ({item['date']})\n{item['text']}"
                ),
            }
            for item in items
        ]
        return memory_module.render_recalled(records, max_chars=600)

    def _settle_status(self) -> dict[str, Any]:
        thread = self._settle_thread
        with self._lock:
            return {
                "settle_watch_running": bool(thread is not None and thread.is_alive()),
                "settled_announced": self._settle_announced,
                "settled_save_failures": self._settle_save_failures,
                "started_new": self._new_conversations,
                "todos_marked": self._todos_marked,
                "todo_save_failures": self._todo_states.save_failures,
                "indexed": self._conversations_indexed,
                "index_failures": self._conversations_index_failures,
                "index_waiting": self._conversations_waiting,
                "searchable": self._conversations is not None,
            }

    def _library_status(self) -> dict[str, Any]:
        """The library block: the live catalog and the retrieve counters (embodiment#107).

        A silent no-op shows as zeros, never as health: ``calls`` and ``calls_ok`` move
        only when retrieve was asked, ``failures_by_code`` only when it failed.
        """
        lane = self._library
        if lane is None:
            return {"configured": False}
        retrieve = _probe(lane.retrieve) or {"unavailable": True}
        catalog = lane.catalog.status()
        thread = self._library_thread
        with self._lock:
            worker = {
                "running": bool(thread is not None and thread.is_alive()),
                "interval_s": lane.interval_s,
                "todo_interval_s": lane.todo_interval_s,
            }
            faults = dict(self._library_faults)
            tool_calls = {
                name: self._library_tool_calls.get(name, 0)
                for name in (
                    "list_todos",
                    "set_todo_done",
                    "search_library",
                    "read_passage",
                    "read_item",
                    "fetch_source",
                    "search_conversations",
                )
            }
        return {
            "configured": True,
            **catalog,
            "last_listed_at": _finite_or_none(catalog.get("last_listed_at")),
            "gets": lane.catalog.gets,
            "calls": int(retrieve.get("calls", 0) or 0),
            "calls_ok": int(retrieve.get("calls_ok", 0) or 0),
            "failures_by_code": dict(retrieve.get("failures_by_code") or {}),
            "last_latency_s": _finite_or_none(retrieve.get("last_latency_s")),
            "documents": lane.documents.status(),
            "faults": faults,
            "worker": worker,
            "tool_calls": tool_calls,
        }

    # ── the drain worker and the memory lanes' own degradations ──────────

    def _start_drain_worker(self) -> None:
        """One worker thread: the inbox drain and the lanes' degradation forwarding."""
        lanes = self._lanes
        if self._drain is None and lanes.embedder is None and lanes.vector_cache is None:
            if not callable(getattr(self._memory, "drain_abandoned", None)):
                return
        thread = threading.Thread(target=self._drain_worker, name="embodiment-drain", daemon=True)
        try:
            thread.start()
        except Exception as exc:  # noqa: BLE001  # no worker: nothing drains, said aloud
            self._record(APP_DRAIN_FAILED, f"worker: {_describe(exc)}")
            return
        self._drain_thread = thread

    def _kick_drain(self) -> None:
        if self._drain_thread is None:
            return
        with self._lock:
            self._drain_kicks += 1
        self._drain_kick.set()

    def _drain_worker(self) -> None:
        """Wake on each heartbeat's kick, run ONE bounded pass, forward degradations."""
        while not self._drain_stop.is_set():
            self._drain_kick.wait()
            self._drain_kick.clear()
            if self._drain_stop.is_set():
                break
            self._drain_pass(drain_budget_for(self._config.poll_interval_s))

    def _drain_pass(self, budget: float) -> None:
        """One drain pass plus the forwarding. Never raises."""
        drain = self._drain
        if drain is not None:
            try:
                report = drain.drain_once(budget)
            except Exception as exc:  # noqa: BLE001  # the drain promises not to; count anyway
                with self._lock:
                    self._drain_failures += 1
                self._record(APP_DRAIN_FAILED, _describe(exc), source="ingest")
            else:
                to_dict = getattr(report, "to_dict", None)
                with self._lock:
                    self._drain_passes += 1
                    self._drain_last_report = to_dict() if callable(to_dict) else None
        self._forward_lane_degradations()

    def _forward_lane_degradations(self) -> None:
        """t4/t12 keep their degradations as lists; this is where they reach the ledger.

        The embedder's TRANSITIONS (online → offline), the vector cache's own
        faults, and memory's abandoned-worker ledger (which is where the
        backfill records an offline embedder). Each list is read from where
        the last pass stopped, so each fact is recorded once.
        """
        transitions = list(getattr(self._lanes.embedder, "transitions", ()) or ())
        with self._lock:
            start, self._embedder_seen = self._embedder_seen, len(transitions)
        for entry in transitions[start:]:
            state, reason = (tuple(entry) + ("", ""))[:2]
            if state == "offline":
                self._record(
                    memory_module.CODE_EMBEDDER_OFFLINE,
                    f"the embedder ({vectors.EMBED_ROLE}) went offline: {reason}",
                    source="embedder",
                )
            else:
                self._publish("state", {"component": "embedder", "status": "online"})
        problems = list(getattr(self._lanes.vector_cache, "degradations", ()) or ())
        with self._lock:
            start, self._cache_seen = self._cache_seen, len(problems)
        for problem in problems[start:]:
            self._record(APP_VECTOR_CACHE_DEGRADED, problem, source="memory")
        drain_abandoned = getattr(self._memory, "drain_abandoned", None)
        if not callable(drain_abandoned):
            return
        try:
            drained = drain_abandoned()
        except Exception as exc:  # noqa: BLE001  # memory is a seam
            self._record(APP_RECALL_FAILED, f"abandoned: {_describe(exc)}")
            return
        for degradation in getattr(drained, "records", ()) or ():
            self._fold("memory", degradation)
        dropped = getattr(drained, "dropped", 0)
        if isinstance(dropped, int) and dropped > 0:
            self._record("memory-abandoned-dropped", f"{dropped} abandoned record(s) evicted")

    def _stop_drain(self, deadline: float) -> bool:
        """Stop the worker, then ONE last bounded pass while memory still writes."""
        started = self._clock()
        budget = max(0.05, float(deadline))
        self._drain_stop.set()
        self._drain_kick.set()
        thread = self._drain_thread
        if thread is not None:
            thread.join(timeout=budget / 2)
            if thread.is_alive():
                return False
        remaining = budget - (self._clock() - started)
        if self._drain is not None and remaining > 0:
            self._drain_pass(remaining * drain_module.HEARTBEAT_SHARE)
        else:
            self._forward_lane_degradations()
        return True

    def _start_backfill(self) -> None:
        """t12's bounded background backfill: uncached records gain vectors, off the turn."""
        start = getattr(self._memory, "start_backfill", None)
        if not callable(start):
            return
        try:
            start()
        except Exception as exc:  # noqa: BLE001  # memory is a seam
            self._record(APP_BOOTSTRAP_DEGRADED, f"backfill: {_describe(exc)}")

    def _stop_backfill(self, deadline: float) -> bool:
        stop = getattr(self._memory, "stop_backfill", None)
        if not callable(stop):
            return True
        try:
            return bool(stop(max(0.05, deadline)))
        except Exception as exc:  # noqa: BLE001  # memory is a seam
            self._record(APP_SHUTDOWN_INCOMPLETE, f"backfill: {_describe(exc)}")
            return False

    def _tool_counts(self) -> tuple[int, int, int, int, int, int, int, int]:
        """The tool counters, as one snapshot to difference against.

        ``[0]`` is every tool call, the library's included: a completion where only
        ``search_library``/``read_passage`` ran is a tool round too (review of PR
        #98, 2026-10-24: counting memory tools only let a late recall re-run a
        searched turn and left a bare "ok" after a search unanswered). ``[4]`` is
        the library's share, so the answer can name the tool that ran. The run tools'
        calls are in ``[0]`` too, and ``[6]`` and ``[7]`` count the runs they started and
        the stops, steers and answers they sent (``[5]`` is all their calls).
        """
        runs = self._runs.tool_counts() if self._runs is not None else (0, 0, 0)
        with self._lock:
            library = sum(self._library_tool_calls.values())
            return (
                self._remember_tool_calls + self._forget_tool_calls + library + runs[0],
                self._remember_tool_written,
                self._forget_tool_written,
                self._remember_tool_refused + self._forget_tool_refused,
                library,
                *runs,
            )

    def _answer_tool_step(
        self, spoken: str, before: tuple[int, ...], *, language: str = "he", silent: bool = False
    ) -> str:
        """Keep d7's promise that a tool round is never silent.

        The turn just called a tool. If the model's answer to the tool result
        holds nothing this voice can say — no Hebrew at all, which is what an
        "ok" is — the room hears nothing and no counter moves, which is
        exactly the failure mode ``C3`` names: attentive-looking and not
        there. So the daemon says it itself.

        What it says is bounded by what actually happened, because a
        confirmation is a claim: the fixed sentence for the tool that
        **wrote**, and otherwise the generic apology. A refused store must
        never be answered with "I saved it".

        A *silent* turn (the model called ``stay_silent``, issue 90) chose to say
        nothing: a confirmation spoken after it would defeat the choice, so none is.
        """
        after = self._tool_counts()
        honest = None if silent else runs_replies.honest_after(self._runs, before, after, language)
        if honest is not None:  # a refused run tool: never the model's own claim (D5 live test)
            return honest
        if silent or after[0] == before[0] or _says_something(spoken, language):
            return spoken
        confirmations = TOOL_CONFIRMATION_EN if language == "en" else TOOL_CONFIRMATION
        apology = FALLBACK_TEXT_EN if language == "en" else FALLBACK_TEXT
        if after[1] > before[1]:
            tool, replacement = REMEMBER_TOOL_NAME, confirmations[REMEMBER_TOOL_NAME]
        elif after[2] > before[2]:
            tool, replacement = FORGET_TOOL_NAME, confirmations[FORGET_TOOL_NAME]
        elif after[6] > before[6]:
            tool = runs_tool_module.START_RUN_TOOL_NAME
            replacement = confirmations[tool]
        elif after[7] > before[7]:
            tool, replacement = RUN_SENT_CONFIRMATION, confirmations[RUN_SENT_CONFIRMATION]
        elif after[0] - before[0] == after[4] - before[4]:
            tool, replacement = "library", apology  # only library tools ran
        else:
            tool, replacement = "none", apology
        with self._lock:
            self._tool_replies_answered += 1
            answered = self._tool_replies_answered
        # The reason carries the tool and a COUNT. The reply itself is speech
        # and never enters a record.
        self._record(
            APP_TOOL_REPLY_UNSPOKEN,
            f"{tool}: the reply after the tool round said nothing in {language} "
            f"({len(spoken)} chars); spoke the fixed confirmation (#{answered})",
        )
        self._publish(
            "state",
            {"component": "voice", "status": "confirmed", "reason": f"tool-reply-unspoken:{tool}"},
        )
        return replacement

    def _noted_silence(self, result: TurnResult, path: str) -> bool:
        """True when *result* chose silence (``stay_silent``, issue 90), which is then
        counted and published with its reason. Never a degradation: the model asked."""
        if result.silence is None:
            return False
        if self._arrival_turn_here() is None:  # a daemon-started turn's waits (N12)
            self._publish_silence(result.silence, path)
        return True

    def _publish_silence(self, reason: str, path: str) -> None:
        self._silences.note()
        event = silence_module.silence_event(self._scrub_reply(reason), path)
        self._publish(silence_module.SILENCE_EVENT_KIND, event)

    def _note_timing(self, timing: TurnTiming) -> None:
        """Keep one turn's measurement where a reader can find it. Never raises."""
        with self._lock:
            self._recent_turns.append(timing.to_dict())

    def _is_superseded(self, serial: int) -> bool:
        with self._lock:
            return self._superseded_serial == serial

    def _publish_reply(self, text: str, *, superseded: bool) -> None:
        """The app's own reply publish, for replies the voice never sees.

        :class:`~embodiment.voice.Voice` publishes the reply it is about to
        speak; this is the other two cases — no voice at all, and a reply
        dropped because the room moved on — so a dashboard sees every reply
        either way, and can tell which kind it was.
        """
        self._publish("reply", {"text": text, "superseded": superseded})

    def _remember_tool(self, fact: object = "", **_ignored: Any) -> str:
        """The ``remember`` tool: the model's own way to keep a fact. Never raises.

        The operator's decision (``d7``): "we can't have the exact «תזכרי ש»
        as key — it needs to be the model calling that tool." The spoken
        detector stays, counted, as a FALLBACK for the phrasings it does
        match; this is the primary path, and it works on any phrasing the
        model recognises as a request to remember.

        Writes through the same :class:`~embodiment.memory.RoomMemory` the
        detector used — the private store, deadline-bounded — so there is one
        kind of "the user asked me to keep this" in the store rather than two
        that a later reader has to reconcile.

        Returns a short structured line the model can speak from. It carries
        the record id and never the fact: the model already has the fact, and
        a tool result is one more place text could leak from.
        """
        with self._lock:
            self._remember_tool_calls += 1
        text = fact if isinstance(fact, str) else ""
        stripped = text.strip()
        if not isinstance(fact, str):
            return self._refuse_remember("not-text")
        if not stripped:
            return self._refuse_remember("empty")
        if len(stripped) > REMEMBER_FACT_MAX_CHARS:
            return self._refuse_remember("too-long")
        if self._library_guard(REMEMBER_TOOL_NAME, stripped):
            return self._refuse_remember(LIBRARY_GUARDED_REASON, recorded=True)
        if self._mesh_guard(REMEMBER_TOOL_NAME, stripped):
            return self._refuse_remember(MESH_GUARDED_REASON, recorded=True)
        if self._arrival_guard(REMEMBER_TOOL_NAME, stripped):
            return self._refuse_remember(ARRIVAL_GUARDED_REASON, recorded=True)
        original = self._turn_original()
        try:
            result = self._memory.remember(
                stripped,
                visibility=PRIVATE,
                record_type=ASK_RECORD_TYPE,
                metadata={ORIGINAL_FIELD: original} if original else None,
                added_by=self._config.added_by,
            )
        except Exception as exc:  # noqa: BLE001  # memory is a seam; a turn never dies on it
            self._record(APP_REMEMBER_REFUSED, f"store: {_describe(exc)}")
            return self._refuse_remember("store-failed", recorded=True)
        if not getattr(result, "ok", False):
            degradation = getattr(result, "degradation", None)
            if degradation is not None:
                self._fold("memory", degradation)
            return self._refuse_remember("store-refused", recorded=True)
        record_id = _safe_record_id(getattr(result, "record_id", ""))
        with self._lock:
            self._remember_tool_written += 1
            written = self._remember_tool_written
        self._publish(
            "state",
            {
                "component": "memory",
                "status": "remembered",
                "record_id": record_id,
                "remembered": written,
                "source": "tool",
            },
        )
        return f"ok: stored as {record_id}" if record_id else "ok: stored"

    def _turn_original(self) -> str:
        """The operator's own words on a TRANSLATED turn on this thread, else ``""``.

        Set by the daemon from the turn's query (:meth:`_turn_translation`), never from
        a tool argument, so a model cannot supply its own "original"."""
        turn: Any = self._text_turn_here() or self._voice_turn_here()
        translation = getattr(turn, "translation", None)
        if not isinstance(translation, _Translation):
            return ""
        original = translation.pinned.original
        return original if isinstance(original, str) else ""

    def _refuse_remember(self, reason: str, *, recorded: bool = False) -> str:
        """Count a refusal, say so on the bus, and tell the model why. Never text.

        *reason* is a fixed token from this method's own vocabulary, never
        anything the model supplied — the fact itself is exactly what must not
        reach a record, a log or an event.
        """
        with self._lock:
            self._remember_tool_refused += 1
            refused = self._remember_tool_refused
        if not recorded:
            self._record(APP_REMEMBER_REFUSED, reason)
        self._publish(
            "state",
            {
                "component": "memory",
                "status": "refused",
                "reason": _safe_name(reason),
                "refused": refused,
                "source": "tool",
            },
        )
        return f"refused: {reason}"

    def _forget_tool(self, record_id: object = "", fact: object = "", **_ignored: Any) -> str:
        """The ``forget`` tool: the model's own way to drop a fact. Never raises.

        Decision 18 (``d8``). Archives through :meth:`RoomMemory.forget` —
        eidetic's own lifecycle, in Gwen's private store, deadline-bounded —
        and never deletes a byte. The id is what the model said, so it is
        untrusted: restricted to :func:`_safe_record_id`'s charset here and
        again inside memory, and refused with a fixed token otherwise.

        Returns a short structured line: ``ok: forgot <id>`` or ``refused:
        <reason>``. The prompt forbids the model from claiming it forgot
        anything unless it saw the ``ok``.
        """
        with self._lock:
            self._forget_tool_calls += 1
        if not isinstance(record_id, str) or not isinstance(fact, str):
            return self._refuse_forget("not-text")
        # Before the d10 lookup: a guarded forget must not even read the store.
        if self._library_guard(FORGET_TOOL_NAME, fact, record_id):
            return self._refuse_forget(LIBRARY_GUARDED_REASON, recorded=True)
        if self._mesh_guard(FORGET_TOOL_NAME, fact, record_id):
            return self._refuse_forget(MESH_GUARDED_REASON, recorded=True)
        if self._arrival_guard(FORGET_TOOL_NAME, fact, record_id):
            return self._refuse_forget(ARRIVAL_GUARDED_REASON, recorded=True)
        stripped = record_id.strip()
        if not stripped and fact.strip():
            # Decision 20 (d10): no id to pass, because nothing was recalled.
            resolved = self._forget_id_for_text(fact.strip())
            if not isinstance(resolved, str):
                return self._refuse_forget(resolved.reason)
            stripped = resolved
        if not stripped or _safe_record_id(stripped) != stripped:
            return self._refuse_forget("bad-id")
        try:
            result = self._memory.forget(stripped, visibility=PRIVATE)
        except Exception as exc:  # noqa: BLE001  # memory is a seam; a turn never dies on it
            self._record(APP_FORGET_REFUSED, f"store: {_describe(exc)}")
            return self._refuse_forget("store-failed", recorded=True)
        if not getattr(result, "ok", False):
            return self._forget_store_refused(result)
        with self._lock:
            self._forget_tool_written += 1
            written = self._forget_tool_written
        self._publish(
            "state",
            {
                "component": "memory",
                "status": "forgotten",
                "record_id": stripped,
                "forgotten": written,
                "source": "tool",
            },
        )
        return f"ok: forgot {stripped}"

    def _forget_store_refused(self, result: Any) -> str:
        """The refusal line for a forget the store answered without ``ok``."""
        code = getattr(result, "code", None)
        reason = _FORGET_REFUSAL_BY_CODE.get(code)
        if reason is not None:
            # A fact about the store, not a fault in it: one ledger line,
            # the fixed token, and never the id the model supplied.
            return self._refuse_forget(reason)
        degradation = getattr(result, "degradation", None)
        if degradation is not None:
            self._fold("memory", degradation)
        return self._refuse_forget("store-refused", recorded=degradation is not None)

    def _forget_id_for_text(self, text: str) -> "str | _ForgetTextRefusal":
        """The id of the ONE record whose text is exactly *text* (``d10``).

        The match is the daemon's, not the model's: an exact-mode recall in
        Gwen's own private store, then an equality check on the record text
        with the Unicode form and the surrounding whitespace normalised —
        substring hits do not count, because "forget the key" must not archive
        "the key is in the blue drawer AND the spare is with the neighbour".
        Zero matches and several matches are distinct refusals, so the model
        can say which happened instead of guessing.
        """
        wanted = _normalised_fact(text)
        try:
            result = self._memory.recall(
                # The NORMALISED text is what goes to the store too: an exact
                # (substring) search for a sentence the transcriber spaced
                # differently finds nothing at all, and "I could not find it"
                # would then mean "you said it slightly differently".
                wanted,
                mode=MEMORY_MODE_EXACT,
                deadline=self._recall_deadline_now(semantic_configured=False),
                top_k=FORGET_TEXT_TOP_K,
            )
        except Exception as exc:  # noqa: BLE001  # memory is a seam; a turn never dies on it
            self._record(APP_FORGET_REFUSED, f"lookup: {_describe(exc)}")
            return _ForgetTextRefusal("store-failed")
        matches = _matching_ids(self._records_of(result), wanted)
        if not matches:
            # A translated turn stored the model's English with the operator's own
            # sentence beside it (operator, 2026-10-31): forget searches both. No recall
            # mode reads metadata, so the kept originals are enumerated, then compared
            # by the same exact equality.
            try:
                kept = self._memory.list_own(
                    deadline=self._recall_deadline_now(semantic_configured=False),
                    record_type=ASK_RECORD_TYPE,
                )
            except Exception as exc:  # noqa: BLE001  # memory is a seam; a turn never dies on it
                self._record(APP_FORGET_REFUSED, f"lookup: {_describe(exc)}")
                return _ForgetTextRefusal("store-failed")
            matches = _matching_ids(self._records_of(kept), wanted)
        if not matches:
            return _ForgetTextRefusal("not-found")
        if len(set(matches)) > 1:
            return _ForgetTextRefusal("ambiguous")
        return matches[0]

    def _refuse_forget(self, reason: str, *, recorded: bool = False) -> str:
        """Count a forget refusal, say so on the bus, tell the model why. Never the id.

        *reason* is a fixed token from this method's vocabulary — ``not-text``,
        ``bad-id``, ``unknown-id``, ``already-archived``, ``not-found``,
        ``ambiguous``, ``store-failed``, ``store-refused`` — never anything
        the model supplied.
        """
        with self._lock:
            self._forget_tool_refused += 1
            refused = self._forget_tool_refused
        if not recorded:
            self._record(APP_FORGET_REFUSED, reason)
        self._publish(
            "state",
            {
                "component": "memory",
                "status": "refused",
                "reason": _safe_name(reason),
                "refused": refused,
                "source": "tool",
                "tool": FORGET_TOOL_NAME,
            },
        )
        return f"refused: {reason}"

    def _clock_line(self) -> str:
        """The prompt's clock line, or ``""`` — recorded — if the clock fails.

        With a previous message in the conversation being answered (the live one, or
        the one this turn continues), a second line says when it was and how long
        ago (operator, 2026-10-24: "Does Gwen know dates and how long was it since
        last message?").
        """
        try:
            now = self._now()
            line = clock_line(now)
        except Exception as exc:  # noqa: BLE001  # a turn never waits on a clock
            self._record(APP_CLOCK_FAILED, _describe(exc), once=True)
            return ""
        session = getattr(self._tls, "conversation_session", None) or self._session
        previous = getattr(session, "previous_turn_at", None)
        since = since_line(previous, now)
        return f"{line}\n{since}" if since else line

    def _spoken_metadata(self) -> dict[str, Any]:
        """A spoken turn's log fields: how it arrived, its recording, its times (d7, d11, d12)."""
        heard = getattr(self._tls, "heard", None)
        meta: dict[str, Any] = {"via": VIA_SPOKEN}
        if heard is None:
            return meta
        if heard.recording:
            meta["recording"] = heard.recording
        meta["timestamps"] = stamps(
            stamp(STAMP_WITNESSED, heard.witnessed), stamp(STAMP_TRANSCRIBED, heard.transcribed)
        )
        return meta

    def _note_ask(self, session: Any, text: str) -> None:
        """Add the user turn and COUNT what the explicit-ask path did with it.

        ``Session.add_user`` already detects a spoken "remember that …" and
        writes it through :class:`~embodiment.memory.RoomMemory` (t11). What
        was missing was any way to see a ZERO: the operator asked Gwen to
        remember something, she said she would, and nothing downstream could
        show whether a record had been written, refused, deferred, or never
        detected at all. These counters are that view.
        """
        try:
            outcome = session.add_user(text, metadata=self._spoken_metadata())
        except Exception as exc:  # noqa: BLE001  # the session is a seam
            self._record(APP_TURN_FAILED, f"add_user: {_describe(exc)}")
            return
        if outcome is None:
            self._note_missed_ask(text)
            return
        with self._lock:
            self._asks_detected += 1
            if getattr(outcome, "remembered", False):
                self._asks_remembered += 1
                status = "remembered"
            elif getattr(outcome, "deferred", False):
                self._asks_deferred += 1
                status = "deferred"
            else:
                self._asks_failed += 1
                status = "refused"
            counts = (self._asks_detected, self._asks_remembered, self._asks_failed)
        self._publish(
            "state",
            {
                "component": "memory",
                "status": f"ask-{status}",
                "asks_detected": counts[0],
                "remembered": counts[1],
                "remember_failed": counts[2],
            },
        )

    def _note_missed_ask(self, text: str) -> None:
        """An utterance that SOUNDS like an ask but matched no pattern.

        A heuristic, and only ever a heuristic: it decides nothing, writes
        nothing and refuses nothing — it exists so that a spoken ask the
        detector did not recognise is visible instead of silent, which is the
        exact failure the operator hit (he asked, she agreed, and nothing
        anywhere showed that no record had been written). Counting EVERY
        non-ask would be noise, so only an utterance carrying one of a few
        remember-stems is reported.
        """
        lowered = text.lower()
        if not any(stem in lowered for stem in _ASK_STEMS):
            return
        with self._lock:
            self._asks_missed += 1
            count = self._asks_missed
        self._publish(
            "state",
            {"component": "memory", "status": "ask-not-detected", "ask_not_detected": count},
        )

    def _recall(self, text: str) -> _RecallSeen:
        """The ONE place recall reaches a prompt, bounded by its own deadline.

        Counted at every step, because the failure this replaces was a silent
        zero: live, Gwen was told where a key was, wrote the record, was asked
        about it after a restart and answered without it — and
        ``status()["recall"]`` said ``mode: lexical, calls: 1`` with no
        degradation, which is indistinguishable from a recall that found
        nothing because there was nothing to find. ``hits`` and ``rendered``
        are what tell those two apart.
        """
        started = self._clock()
        configured, before = _semantic_view(_probe(self._memory))
        deadline = self._recall_deadline_now(configured)
        result = self._recall_once(text, self._config.recall_mode, deadline)
        self._observe_store(before, result)
        records = self._records_of(result)
        semantic = getattr(result, "mode", None) == memory_module.RECALL_MODE_SEMANTIC
        relevance = _finite_or_none(getattr(result, "relevance", None)) if semantic else None

        # d5 under semantic recall (t16's decision). The exact-substring
        # fallback exists because KEYWORD recall cannot tokenise Hebrew — a
        # blind search. Semantic recall is not blind: zero records from it
        # means nothing cleared the similarity threshold, which is c52's
        # "returns nothing when nothing is relevant" working as specified, and
        # an exact-substring rescue would put back exactly the unrelated
        # memories the threshold keeps out. So the fallback runs only when the
        # recall that ACTUALLY ran was lexical — keyword by configuration, or a
        # semantic request the store demoted (embedder down: still blind).
        if not records and not semantic and not _lexical_can_index(text):
            records = self._recall_blind_fallback(text, started, deadline)

        # Belt over braces (d8). ``continuity.recall`` applies eidetic's
        # lifecycle filter, verified by test — but a forgotten fact that comes
        # back in the prompt is the whole feature failing silently, so the
        # daemon drops an archived record itself and COUNTS it: a non-zero
        # count says the seam below stopped filtering.
        records, hidden = _drop_archived(records)

        rendered = self._render(records)
        rendered_ids = _rendered_ids(records) if rendered else ()
        with self._lock:
            self._recall_last_hits = len(records)
            self._recall_hits_total += len(records)
            self._recall_archived_hidden += hidden
            if not records:
                self._recall_empty_total += 1
            rendered_count = len(records) if rendered else 0
            self._recall_rendered_total += rendered_count
            counts = (len(records), rendered_count)
            self._recall_last_ids = rendered_ids
        self._publish(
            "state",
            {
                "component": "recall",
                "status": "searched" if counts[0] else "empty",
                "last_hits": counts[0],
                "rendered": counts[1],
                "archived_hidden": hidden,
            },
        )
        return _RecallSeen(
            rendered=rendered,
            ids=rendered_ids,
            records=tuple(records) if rendered else (),
            relevance=relevance,
        )

    def _recall_deadline_now(self, semantic_configured: bool) -> float:
        """The bound the next recall gets: configured, or derived (t23)."""
        pinned = _finite_or_none(self._config.recall_deadline)
        if pinned is not None:
            return pinned
        semantic = semantic_configured and self._config.recall_mode == RECALL_MODE_SEMANTIC
        with self._lock:
            active = self._active_records
        return derive_recall_deadline(active, semantic=semantic)

    def _observe_store(self, before: Optional[tuple[int, int]], result: Any) -> None:
        """Learn the active store size from the recall that just ran. Never raises.

        No store scan: the size is read from memory's own semantic counters —
        one query embed and one ``cached_hits + uncached_skipped`` bump per
        scored recall, the number of active records it enumerated. A sample is
        taken only when THIS recall scored (mode ``semantic``) and exactly one
        embed happened in its window; a concurrent recall's counts are not read
        as a size. A missed deadline forgets the size, so the next recall gets
        the cap and measures again instead of being censored by a stale count.
        """
        # Nothing here can raise: _probe and _semantic_view never do, and the
        # degradations are the ones _recall_once already iterated.
        if any(
            getattr(d, "code", "") == MEMORY_DEADLINE_EXCEEDED
            for d in getattr(result, "degradations", ()) or ()
        ):
            with self._lock:
                self._active_records = None
            return
        if before is None or getattr(result, "mode", None) != RECALL_MODE_SEMANTIC:
            return
        _, after = _semantic_view(_probe(self._memory))
        if after is None or after[0] - before[0] != 1:
            return
        active = after[1] - before[1]
        if active < 0:
            return
        with self._lock:
            self._active_records = active
            previous, self._store_level = self._store_level, _store_level(active)
            level = self._store_level
        for crossed in range(previous + 1, level + 1):
            ceiling = (RECALL_COMFORTABLE_RECORDS, RECALL_P90_CEILING_RECORDS)[crossed - 1]
            self._record(
                APP_RECALL_STORE_LARGE,
                f"active store {active} records, past the measured {ceiling}",
            )

    def _recall_once(self, query: str, mode: str, deadline: float) -> Any:
        """One bounded call into memory. Counts and folds; never raises."""
        try:
            result = self._memory.recall(
                query,
                deadline=max(0.01, deadline),
                mode=mode,
                top_k=self._config.recall_top_k,
                visibility=PRIVATE,
            )
        except Exception as exc:  # noqa: BLE001  # memory is a seam; a turn never waits on it
            with self._lock:
                self._recall_errors += 1
            self._record(APP_RECALL_FAILED, _describe(exc))
            return None
        with self._lock:
            self._recall_calls += 1
            self._recall_mode = getattr(result, "mode", None)
        for degradation in getattr(result, "degradations", ()) or ():
            if getattr(degradation, "code", "") == MEMORY_DEADLINE_EXCEEDED:
                with self._lock:
                    self._recall_deadline_exceeded += 1
            self._fold("memory", degradation)
        return result

    def _recall_blind_fallback(self, text: str, started: float, deadline: float) -> list[Any]:
        """The lexical index cannot see this utterance. Say so, then try again.

        eidetic's keyword/BM25 tokeniser is ``[a-z0-9]+``
        (``eidetic/memory/scoring.py``), so a Hebrew utterance tokenises to
        the EMPTY list: no query terms, no document terms, no hits, ``ok``
        true and not one degradation anywhere. Gwen speaks Hebrew, so on this
        rig that is every recall she will ever make — the live miss was not a
        ranking problem, it was a search that could not see its own index.

        This is an upstream defect and not ours to patch, so the workaround is
        narrow and LOUD: recorded as :data:`APP_RECALL_LEXICAL_BLIND` the
        first time, then the longest words of the utterance are tried in
        ``exact`` mode, which matches by substring and therefore works in any
        script. Whatever is left of the recall deadline bounds it; nothing
        here is retried forever, and a turn still answers without memory
        rather than waiting for it.
        """
        self._record(
            APP_RECALL_LEXICAL_BLIND,
            "the lexical index cannot tokenise this script; falling back to exact",
            once=True,
        )
        for word in _fallback_terms(text):
            remaining = deadline - (self._clock() - started)
            if remaining <= 0:
                break
            result = self._recall_once(word, MEMORY_MODE_EXACT, remaining)
            records = self._records_of(result)
            if records:
                with self._lock:
                    self._recall_fallback_hits += 1
                return records
        return []

    @staticmethod
    def _records_of(result: Any) -> list[Any]:
        return list(getattr(result, "records", []) or []) if result is not None else []

    def _render(self, records: list[Any]) -> str:
        """The ONE render. A render fault costs the memory, never the turn."""
        if not records:
            return ""
        try:
            return render_recalled(records)
        except Exception as exc:  # noqa: BLE001  # a render fault must not lose the turn
            with self._lock:
                self._recall_errors += 1
            self._record(APP_RECALL_FAILED, f"render: {_describe(exc)}")
            return ""

    def _window(self, session: Any) -> list[dict[str, str]]:
        if session is None:
            return []
        try:
            messages = session.messages()
        except Exception as exc:  # noqa: BLE001  # the session is a seam
            self._record(APP_TURN_FAILED, f"window: {_describe(exc)}")
            return []
        return [m for m in messages if isinstance(m, dict)][:-1]

    def _ensure_session(self) -> Any:
        with self._lock:
            if self._session is not None:
                return self._session
        try:
            factory = self._session_factory or (
                lambda: Session(self._state, self._memory, added_by=self._config.added_by)
            )
            session = factory()
        except Exception as exc:  # noqa: BLE001  # a turn happens with or without a session
            self._record(APP_TURN_FAILED, f"session: {_describe(exc)}")
            return None
        with self._lock:
            self._session = session
        return session

    def _fold_voice(self, voice: Any) -> None:
        """Record every voice degradation this app has not already recorded."""
        records = list(getattr(voice, "degradations", ()) or ())
        with self._lock:
            start, self._voice_folded = self._voice_folded, len(records)
        for degradation in records[start:]:
            self._fold("voice", degradation)

    def _fold_session(self, session: Any) -> None:
        try:
            records = list(session.degradations)
        except Exception as exc:  # noqa: BLE001  # the session is a seam
            self._record(APP_TURN_FAILED, f"session degradations: {_describe(exc)}")
            return
        with self._lock:
            start, self._session_folded = self._session_folded, len(records)
        for degradation in records[start:]:
            self._fold("session", degradation)

    # ── the threads ──────────────────────────────────────────────────────

    def _start_turn_thread(self) -> None:
        thread = threading.Thread(target=self._turn_worker, name="embodiment-turn", daemon=True)
        self._turn_thread = thread
        thread.start()

    def _turn_worker(self) -> None:
        while not self._worker_stop.is_set():
            try:
                heard = self._turn_queue.get(timeout=0.1)
            except queue.Empty:
                continue
            except Exception as exc:  # noqa: BLE001  # a queue fault must not kill the worker
                self._record(APP_TURN_FAILED, _describe(exc))
                continue
            self._run_heard(heard)

    def _stop_turn_thread(self, deadline: float) -> bool:
        thread = self._turn_thread
        if thread is None:
            return True
        thread.join(timeout=max(0.05, deadline))
        return not thread.is_alive()

    def _ensure_ears_session(self, ear: str, endpoint: Any) -> None:
        """Dial a session that declares THIS ear's rate. Never raises.

        Decision 15 (issue #85): the session's ``input_sample_rate`` is what
        the attached endpoint says it delivers — 16 kHz native from the host
        array, 24 kHz from a browser ear — and this module never assumes
        either. The rate is part of the session's own URL, so it cannot be
        changed under a live session: a handover to an ear with a different
        rate RE-DIALS, which is why the client arrives here as a factory
        rather than as an object built before any ear existed.
        """
        rate = self._endpoint_rate(ear, endpoint)
        if self._ears is not None and rate == self._ears_rate:
            return
        if self._ears is not None:
            self._stop_ears_session(self._config.shutdown_deadline * _EARS_STEP_FRACTION)
            self._ears_redials += 1
            self._record(
                APP_EARS_REDIALLED,
                f"{self._ears_rate} Hz -> {rate} Hz for ear {ear}",
            )
        self._start_ears_session(rate)

    def _endpoint_rate(self, ear: str, endpoint: Any) -> int:
        """What this endpoint says it delivers. Never assumed, never raised."""
        try:
            rate = int(endpoint.sample_rate)
        except Exception as exc:  # noqa: BLE001  # an endpoint without the property
            self._record(APP_EAR_RATE_UNKNOWN, f"{_safe_name(ear)}: {_describe(exc)}")
            return int(wire.INPUT_SAMPLE_RATE)
        if rate <= 0:
            self._record(APP_EAR_RATE_UNKNOWN, f"{_safe_name(ear)}: {rate}")
            return int(wire.INPUT_SAMPLE_RATE)
        return rate

    def _start_ears_session(self, rate: int) -> None:
        """Build a client for *rate* and put it on its own thread. Never raises."""
        try:
            self._ears = self._ears_factory(rate)
        except Exception as exc:  # noqa: BLE001  # a factory is a seam, not a promise
            self._ears = None
            self._record(APP_EARS_UNAVAILABLE, f"factory: {_describe(exc)}")
            return
        self._ears_rate = rate
        self._tap.reset(rate)  # a new session's stream time starts at zero (d11)
        self._ears_sessions += 1
        session = _EarsSession(client=self._ears, rate=rate)
        self._publish(
            "state",
            {"component": "ears", "status": "dialling", "input_sample_rate": rate},
        )
        thread = threading.Thread(
            target=self._ears_main, args=(session,), name="embodiment-ears", daemon=True
        )
        session.thread = thread
        self._ears_session = session
        self._ears_thread = thread
        thread.start()

    def _stop_ears_session(self, deadline: float) -> bool:
        """Close the current session and reap its thread. Never raises.

        A thread that outlives *deadline* is recorded and left to finish on
        its own: it holds its session record, so whatever it closes on the
        way out is its own client and its own loop, not the next session's.
        """
        stopped = self._stop_ears(max(0.05, deadline))
        if not stopped:
            self._record(
                APP_EARS_CLOSE_INCOMPLETE,
                "the previous session's thread outlived the redial bound; it closes its own client",
            )
        self._ears_thread = None
        self._ears_loop = None
        self._ears_session = None
        return stopped

    def _is_current(self, session: _EarsSession) -> bool:
        """Whether *session* is still the one the app is listening through."""
        return self._ears_session is session

    def _ears_main(self, session: _EarsSession) -> None:
        loop = asyncio.new_event_loop()
        session.loop = loop
        if self._is_current(session):
            self._ears_loop = loop
        try:
            asyncio.set_event_loop(loop)
            loop.run_until_complete(self._listen(session))
        except Exception as exc:  # noqa: BLE001  # the ear may die; the daemon may not
            self._record(APP_EARS_THREAD_FAILED, _describe(exc))
        finally:
            try:
                loop.close()
            except Exception:  # noqa: BLE001  # a loop that will not close is counted, not raised
                self._record(APP_EARS_THREAD_FAILED, "event loop would not close")
            # Only OUR loop is cleared: after a redial this attribute names
            # the new session's loop, which is not this thread's to touch.
            if self._ears_loop is loop:
                self._ears_loop = None

    async def _listen(self, session: _EarsSession) -> None:
        ears = session.client
        try:
            connected = await ears.connect()
        except Exception as exc:  # noqa: BLE001  # the client promises False, not an exception
            self._record(APP_EARS_UNAVAILABLE, _describe(exc))
            return
        if self._stopping:
            # A stop that arrived while the handshake was in flight. Without
            # this the thread would go on to serve an event stream nobody is
            # going to close (found by a 2-in-25 flake on close(): the ears
            # step burned its whole slice joining a thread parked in
            # ``events()``), and the real client would leave its WebSocket
            # open behind it.
            await self._shut_ears_down(session)
            return
        if not connected:
            if self._is_current(session):
                self._ears_connected = False
            self._record(APP_EARS_UNAVAILABLE, "the gateway did not give us a session")
            self._publish("state", {"component": "ears", "status": "unavailable"})
            return
        if self._is_current(session):
            self._ears_connected = True
        self._publish("state", {"component": "ears", "status": "listening"})
        requested = False
        try:
            async for event in ears.events():
                if self._stopping:
                    break
                self._on_event(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001  # any transport fault ends the stream
            self._record(APP_EARS_STREAM_ENDED, _describe(exc))
        finally:
            if self._is_current(session):
                self._ears_connected = False
            # ``closed`` is set by the daemon's own stop BEFORE the client is
            # asked to close (``_shut_ears_down``), so reading it here — before
            # this path sets it — tells a requested stop from a peer's.
            requested = session.closed.is_set()
            # Whatever ended the stream — a stop, a peer close, a transport
            # fault — the client is closed from inside its own loop, which is
            # the only thread that can close it gracefully.
            await self._shut_ears_down(session)
        if not self._stopping and not requested:
            self._record(APP_EARS_STREAM_ENDED, "the event stream ended; no reconnect in t15")
            self._publish("state", {"component": "ears", "status": "ended"})

    def _on_event(self, event: Any) -> None:
        """Classify ONE server event. Runs on the ears thread; never blocks on a turn."""
        try:
            if isinstance(event, wire.TranscriptionCompleted):
                with self._lock:
                    self._floor_taken = False
                    kept = self._utterance_kept.pop(event.item_id, None)
                self.submit_transcript(event.text, kept=kept)
            elif isinstance(event, wire.SpeechStarted):
                # Who holds the floor, for a follow-up nobody asked for. Cleared
                # by speech_stopped or the transcription; a stuck flag only ever
                # silences follow-ups, never a reply (see _floor_held).
                with self._lock:
                    self._floor_taken = True
                    self._note_utterance_start(event)
                self._barge_in()
            elif isinstance(event, wire.SpeechStopped):
                with self._lock:
                    self._floor_taken = False
                self._keep_utterance(event)
                # The start of t21's measurement, taken where it happens.
                at_ms = getattr(event, "at_ms", None)
                with self._lock:
                    self._pending_eos = (
                        self._clock(),
                        time.time(),
                        at_ms if isinstance(at_ms, int) else None,
                    )
            elif isinstance(event, wire.ServerError):
                self._record(APP_STT_ERROR, f"code={_safe_name(event.code)}")
            elif isinstance(event, wire.MalformedEvent):
                self._record(APP_STT_FRAME_MALFORMED, "a frame did not decode")
            elif isinstance(event, wire.SessionCreated):
                self._publish("state", {"component": "ears", "status": "session"})
            elif isinstance(event, wire.SessionClosed):
                self._record(APP_EARS_STREAM_ENDED, "the server closed the session")
        except Exception as exc:  # noqa: BLE001  # one bad event never ends the stream
            self._record(APP_EARS_THREAD_FAILED, _describe(exc))

    # ── the room's utterances, kept like clips (deviation d11) ───────────────

    def _note_utterance_start(self, event: Any) -> None:
        """Under the lock: remember an onset's stream time by item id (bounded)."""
        at_ms = getattr(event, "at_ms", None)
        if isinstance(at_ms, int):
            self._utterance_starts[event.item_id] = at_ms
            while len(self._utterance_starts) > _UTTERANCES_HELD:
                self._utterance_starts.pop(next(iter(self._utterance_starts)))

    def _keep_utterance(self, event: Any) -> None:
        """Cut the utterance from the tap and keep it; link it for its transcript.

        Operator, 2026-10-24: "room microphone - confirmed. We keep that as well as
        if sent as recording." Never raises: a cut that is not held (a stop with no
        onset, audio already trimmed) keeps nothing, and the turn runs as before.
        """
        with self._lock:
            start = self._utterance_starts.pop(event.item_id, None)
        cut = self._tap.cut(start, getattr(event, "at_ms", None))
        if cut is None:
            return
        wav, witnessed, duration = cut
        ref = self._recordings.save(
            wav,
            extension="wav",
            content_type="audio/wav",
            via=VIA_SPOKEN,
            duration_s=duration,
            timestamps=stamps(stamp(STAMP_WITNESSED, witnessed)),
        )
        with self._lock:
            self._utterance_kept[event.item_id] = {"recording": ref, "witnessed": witnessed}
            while len(self._utterance_kept) > _UTTERANCES_HELD:
                self._utterance_kept.pop(next(iter(self._utterance_kept)))

    def _barge_in(self) -> None:
        """Speech onset while we are talking: stop our own speaker. We own barge-in.

        An ears-only session never receives ``response.interrupted`` and lobes
        accepts ``aec_mode`` without acting on it, so this is the whole of the
        daemon's barge-in: on ``speech_started`` during playback, stop our own
        output. Measured on the rig after t7 round 5: the endpoint's
        ``stop_playback`` (close the player's stdin, ``SIGKILL`` it) takes
        **1 ms** and discarded 52320 queued samples — it was 1.3 s before that
        round, when the player was asked to terminate politely. The voice's
        own bookkeeping (dropping the pacing buffer, counting the discarded
        samples) is in-memory and runs after it, inside the 200 ms bound
        :data:`embodiment.voice.BARGE_IN_BOUND_S` states.

        Stopping the speaker is only half of it. Observed live: the operator
        barged in, Gwen started the turn for what he said, he began speaking
        AGAIN while senses was still generating — and that second
        ``speech_started`` had nothing to stop, because nothing was playing
        yet. The reply then arrived and played over him. So a
        ``speech_started`` that lands while a turn is IN FLIGHT supersedes
        that turn: see :meth:`_supersede_turn_in_flight`.
        """
        self._supersede_turn_in_flight()
        voice, endpoint = self._voice, self._ear_endpoint
        speaking = bool(getattr(voice, "speaking", False))
        playing = False
        if endpoint is not None:
            try:
                playing = bool(endpoint.playing)
            except Exception as exc:  # noqa: BLE001  # an endpoint probe is not trusted
                self._record(APP_CAPTURE_FAILED, f"playing: {_describe(exc)}")
        if voice is None or not (speaking or playing):
            return

        def stop_speaking() -> None:
            # No verdict, for the same reason as _reap_endpoints: a stop that
            # RAISED is recorded by _safely; this bound asks only whether it
            # RETURNED, and conflating the two would report a timeout for a
            # speaker that answered immediately with an error.
            self._safely(voice.on_speech_started, APP_TURN_FAILED, "barge-in")

        if not self._bounded(stop_speaking, BARGE_IN_STOP_BOUND_S):
            # The speaker did not stop in the time the VOICE says it needs.
            # Recorded and counted, and then we carry on: this runs on the
            # ears thread, and a thread parked on a device that will not
            # answer is a daemon that has stopped listening — a far worse
            # outcome than a reply that keeps playing for a moment. The turn
            # is already marked superseded, so the reply will not be spoken.
            with self._lock:
                self._barge_in_stop_timeouts += 1
            self._record(
                APP_BARGE_IN_STOP_TIMEOUT,
                f"the speaker did not stop inside {BARGE_IN_STOP_BOUND_S}s",
                once=True,
            )
        self._fold_voice(voice)

    def _supersede_turn_in_flight(self) -> None:
        """A turn whose reply must not be spoken, because the room moved on.

        Marks the turn that is currently between "transcript accepted" and
        "reply handed to the voice". When that reply comes back it is dropped
        rather than spoken, counted on ``status()["turns"]["superseded"]``,
        and published as a ``reply`` event carrying ``superseded: true`` so a
        dashboard can still show what she would have said.

        **Not undone.** If the commit that follows turns out to be empty —
        noise, breath, decision 14's seven-a-minute — the dropped reply is not
        resurrected: the operator's word is that a lost reply beats a late
        one, and an answer arriving after the room has moved on is the defect
        this exists to prevent, not a prize to be salvaged.
        """
        with self._lock:
            if self._turn_serial == 0 or self._turns_in_flight == 0:
                return
            if self._superseded_serial == self._turn_serial:
                return
            self._superseded_serial = self._turn_serial
            self._turns_superseded += 1
            count = self._turns_superseded
        self._publish("state", {"component": "turn", "status": "superseded", "superseded": count})

    async def _shut_ears_down(
        self, session: _EarsSession, deadline: Optional[float] = None
    ) -> None:
        """Close *session*'s ears from INSIDE their own loop. Idempotent; never raises.

        The ONE place ``ears.close`` is awaited. *deadline* is the bound the
        CLIENT is given, and it is the caller's business because the caller is
        the one waiting: :meth:`_stop_ears` passes the slice it will wait for,
        while the listening coroutine — which nobody is waiting on — passes
        the whole shutdown deadline. Measured on the rig before this was
        derived: the client was handed the full 5 s shutdown deadline while
        the outer wait was half the ears step's slice, so the outer timed out
        first and recorded ``app-ears-thread-failed: close: TimeoutError``
        against an ear that was closing perfectly well (CLAUDE.md lesson 1 —
        a clock sized against the wrong quantity becomes the measurement).

        ``session.close_done`` is set on the way out whichever path ran, so
        a waiter outside the loop never needs a future linked across it.
        """
        if session.closed.is_set():
            return
        session.closed.set()
        bound = deadline
        if bound is None:
            bound = self._ears_close_bound or self._config.shutdown_deadline
        try:
            report = await session.client.close(max(0.05, float(bound)))
        except Exception as exc:  # noqa: BLE001  # the client promises a report, not silence
            self._record(APP_EARS_THREAD_FAILED, f"close: {_describe(exc)}")
        else:
            if getattr(report, "graceful", True) is False:
                # The client's own report is what says whether the handshake
                # completed — not our clock running out on it.
                self._record(APP_EARS_CLOSE_INCOMPLETE, "the close handshake did not complete")
        finally:
            session.close_done.set()

    def _stop_ears(self, deadline: float) -> bool:
        """Tell the ear to stop and wait, bounded, for its thread. Never raises.

        The wait is on a plain :class:`threading.Event`, not on a future
        returned by ``run_coroutine_threadsafe``. That linkage is what put a
        20-line traceback into ``daemon.err`` on a live stop: cancelling the
        wrapper after its loop had closed made ``concurrent.futures`` call
        ``call_soon_threadsafe`` on a closed loop, and the resulting
        ``RuntimeError: Event loop is closed`` is printed by the futures
        machinery from a callback no caller can catch. Nothing is linked
        across the loop boundary now — the coroutine is created ON the loop
        thread, and the only thing crossing back is an event being set.

        Three further guards, each for a way this step was measured burning
        its whole slice for nothing:

        * a thread that has already finished needs nothing scheduled;
        * a loop that is not running never runs what is scheduled on it, so
          it is checked first and the schedule is skipped; and
        * the wait for the close takes only a share of the slice, so the join
          afterwards still has time to observe the thread finishing.
        """
        session = self._ears_session
        thread = self._ears_thread
        if session is None or thread is None or not thread.is_alive():
            return True
        loop = self._await_ears_loop(deadline)
        close_bound = max(0.05, deadline * _EARS_CLOSE_WAIT_SHARE)
        if (
            loop is not None
            and loop.is_running()
            and not loop.is_closed()
            and not session.closed.is_set()
            and self._schedule_ears_close(session, loop, close_bound)
        ):
            # Strictly longer than what the client itself was given, so a
            # client answering inside its own bound always wins the race
            # against this wait.
            session.close_done.wait(timeout=close_bound + _EARS_CLOSE_GRACE_S)
        thread.join(timeout=max(0.05, deadline))
        return not thread.is_alive()

    def _schedule_ears_close(
        self, session: _EarsSession, loop: asyncio.AbstractEventLoop, bound: float
    ) -> bool:
        """Ask the ears loop to close its client, from its own thread. Never raises.

        The coroutine is built inside the callback, on the loop's thread, so a
        loop that closes before the callback runs leaves no un-awaited
        coroutine behind and nothing to cancel.
        """

        def spawn() -> None:
            loop.create_task(self._shut_ears_down(session, bound))

        try:
            loop.call_soon_threadsafe(spawn)
        except RuntimeError:
            # The loop closed between the check and here, which means the
            # listener's own finally has already closed the ear.
            return False
        return True

    def _await_ears_loop(self, deadline: float) -> Optional[asyncio.AbstractEventLoop]:
        """The ears loop, waiting a slice of *deadline* for the thread to make one.

        ``start()`` immediately followed by ``close()`` used to find the loop
        absent, skip the close entirely, and then join a thread that was only
        just getting going — so the ear was never told to stop. A bounded
        wait closes that window from this side; :meth:`_listen`'s own
        ``_stopping`` check closes it from the other.
        """
        thread = self._ears_thread
        if thread is None or not thread.is_alive():
            return self._ears_loop
        limit = self._clock() + max(0.05, deadline) * _EARS_LOOP_WAIT_SHARE
        while self._ears_loop is None and self._clock() < limit:
            time.sleep(0.005)
        return self._ears_loop

    # ── the dashboard ────────────────────────────────────────────────────

    def controls(self) -> server_module.Controls:
        """The control callables the dashboard server binds to, chat page included."""
        return server_module.Controls(
            start_voice=self._control_start_voice,
            stop_voice=self._control_stop_voice,
            new_conversation=self._control_new_conversation,
            personas=self._control_personas,
            persona_create=self._control_persona_create,
            persona_update=self._control_persona_update,
            persona_delete=self._control_persona_delete,
            models=self._control_models,
            conversation_settings=self._control_conversation_settings,
            todo_set=self._control_todo_set,
            set_mute=self._control_set_mute,
            status=self.status,
            chat=self._control_chat,
            chat_result=self._control_chat_result,
            speak=self._control_speak,
            clip=self._control_clip,
            # Unbound without a library: the routes answer 503 library-not-configured.
            library_list=self._library_list if self._library is not None else None,
            reading_list=self._reading_list if self._reader is not None else None,
            context_points=self._context_strip.read,
            reading_next=self._reader.next if self._reader is not None else None,
            reading_heard=self._reader.heard if self._reader is not None else None,
            reading_clear=self._reader.clear if self._reader is not None else None,
            library_get=self._library_get if self._library is not None else None,
            library_search=self._library_search if self._library is not None else None,
            # From the library's to-do items; without one it answers a declared code.
            todos=self._todos,
            # The history pane: the session logs, read only (operator, 2026-10-24).
            conversations=self._history().conversations,
            conversation=self._history().conversation,
            # The run routes and the arrivals read (D5 t16); the run routes none without the
            # runs lane, the arrivals read and "mark seen" whenever the store exists (S1).
            **runs_control_module.runs_controls(self._run_control),
            **runs_control_module.arrivals_controls(self._arrivals_control),
            **push_relay_module.push_controls(self._push.service if self._push else None),
            event_inlet=self._inlet.accept,
            **self._inlet.default_controls(),
        )

    def _history(self) -> ConversationHistory:
        """The past conversations, read from this state dir's session logs."""
        return ConversationHistory(
            Path(self._state.dir) / SESSIONS_DIRNAME, current=self._current_session_log
        )

    def _current_session_log(self) -> Optional[Path]:
        """The live session's log path, so the history pane can mark it; None without one."""
        with self._lock:
            session = self._session
        log = getattr(session, "transcript", None)
        path = getattr(log, "_path", None)  # the bounded log keeps its path private
        return Path(path) if path else None

    def _control_start_voice(self) -> dict[str, Any]:
        if self._ear_name is not None:
            return {"ear": self._ear_name, "handover": None}
        self._attach_default_ear()
        return {"ear": self._ear_name, "handover": None}

    def _control_stop_voice(self) -> dict[str, Any]:
        handover = self.detach_ear()
        return {"ear": self._ear_name, "handover": handover.to_dict()}

    def _control_new_conversation(self) -> dict[str, Any]:
        """``Controls.new_conversation``: end the live conversation and start afresh.

        Operator, 2026-10-24: there was no "new conversation". The live session is
        swapped out under the conversation lock (so no typed or spoken turn is half
        written into it), its summary is written in the background like a stop's,
        and it is settled at once -- indexed for search_conversations now, not after
        the 30-minute quiet period. The next turn opens a new session lazily.
        """
        # Inside the HTTP control's own deadline (review of PR #101): a wait past it
        # would answer "failed" to the page and then swap the session unseen.
        if not self._conversation.acquire(timeout=NEW_CONVERSATION_WAIT_S):
            return {"started": False, "ended": None, "reason": "busy"}
        try:
            with self._lock:
                old, self._session = self._session, None
                self._new_conversations += 1
        finally:
            self._conversation.release()
        ended = getattr(old, "session_id", None)
        if old is not None:
            with self._lock:
                if ended:
                    self._ended_conversations[ended] = time.time()
            closer = threading.Thread(
                target=self._close_one_session,
                args=(old, self._config.session_summary_deadline),
                name="embodiment-session-close",
                daemon=True,
            )
            with self._lock:
                self._session_closers = [t for t in self._session_closers if t.is_alive()]
                self._session_closers.append(closer)
            closer.start()
        self._settle_kick.set()
        return {"started": True, "ended": ended}

    def _control_set_mute(self, muted: bool) -> dict[str, Any]:
        return self.set_mute(muted)

    def _start_server(self) -> None:
        """Start the dashboard, if one was handed in.

        The server is constructed with ``controls=app.controls()`` (see
        :func:`main`) rather than bound here — :class:`DashboardServer` takes
        its controls at construction and has no rebinding seam.
        """
        server = self._server
        if server is None or not self._config.http_enabled:
            return
        try:
            server.start()
        except Exception as exc:  # noqa: BLE001  # no dashboard is a degradation, not a crash
            self._record(APP_HTTP_UNAVAILABLE, _describe(exc))

    def _stop_server(self, deadline: float) -> bool:
        server = self._server
        if server is None:
            return True
        try:
            server.shutdown(max(0.05, deadline))
        except Exception as exc:  # noqa: BLE001  # a server that will not stop is recorded
            self._record(APP_HTTP_UNAVAILABLE, f"shutdown: {_describe(exc)}")
            return False
        return True

    # ── the rest of shutdown ─────────────────────────────────────────────

    def _close_voice(self, deadline: float) -> bool:
        voice = self._voice
        if voice is None:
            return True
        self._fold_voice(voice)
        return self._safely(lambda: voice.close(max(0.05, deadline)), APP_TURN_FAILED, "voice")

    def _close_session(self, deadline: float) -> bool:
        """Close the session, which is where the end-of-session summary is written.

        The summary is attempted inside this step's share of the shutdown
        budget — a summariser is a model call, and a stop that waits on one
        without a bound is a stop that does not come back. Its ABSENCE is
        named rather than left to be inferred from a missing record:
        ``status()["memory"]["summary_skip_reason"]`` carries t11's own reason
        (``session-summary-not-provided`` when no summariser was wired at all,
        which is what a daemon built without a senses seam will report).
        """
        # An ended conversation's summary may still be running: it finishes before
        # memory closes, inside this step's share (review of PR #101).
        end = time.monotonic() + max(0.05, deadline)
        with self._lock:
            closers = list(self._session_closers)
        for closer in closers:
            closer.join(timeout=max(0.0, end - time.monotonic()))
        return self._close_one_session(self._session, max(0.05, end - time.monotonic()))

    def _close_one_session(self, session: Any, deadline: float) -> bool:
        """Close *session*, writing its summary inside *deadline*. Never raises."""
        if session is None:
            return True
        with self._lock:
            self._summary_attempted += 1
        try:
            report = session.close(self._scrubbing_summariser(), deadline=max(0.05, deadline))
        except Exception as exc:  # noqa: BLE001  # the session is a seam
            self._record(APP_TURN_FAILED, f"session close: {_describe(exc)}")
            with self._lock:
                self._summary_skip_reason = "close-raised"
            return False
        landed = bool(getattr(report, "summary_landed", False))
        with self._lock:
            if landed:
                self._summary_written += 1
                self._summary_skip_reason = None
            else:
                self._summary_skip_reason = _safe_name(
                    getattr(report, "summary_skip_reason", None) or "unknown"
                )
        for degradation in getattr(report, "degradations", ()) or ():
            self._fold("session", degradation)
        return True

    def _close_memory(self, deadline: float) -> bool:
        try:
            report = self._memory.close(deadline=max(0.05, deadline))
        except Exception as exc:  # noqa: BLE001  # memory is a seam
            self._record("app-memory-close-failed", _describe(exc))
            return False
        for degradation in getattr(report, "degradations", ()) or ():
            self._fold("memory", degradation)
        return not getattr(report, "unconfirmed", ())

    def _close_bus(self, deadline: float) -> bool:
        try:
            self._bus.close(max(0.05, deadline))
        except Exception:  # noqa: BLE001  # the bus is closing; there is nowhere left to publish
            with self._lock:
                self._publish_errors += 1
            return False
        return True

    def _ingest_status(self) -> Optional[dict[str, Any]]:
        """The drain's own status (the inbox counts first) plus its worker's."""
        if self._drain is None:
            return None
        probed = _probe(self._drain) or {"unavailable": True}
        thread = self._drain_thread
        with self._lock:
            worker = {
                "running": bool(thread is not None and thread.is_alive()),
                "kicks": self._drain_kicks,
                "passes": self._drain_passes,
                "failures": self._drain_failures,
                "budget_s": drain_budget_for(self._config.poll_interval_s),
                "last_report": self._drain_last_report,
            }
        return {**probed, "worker": worker}

    def _log(self, event: str, **fields: Any) -> None:
        """One operational-log line. Never carries transcript text."""
        try:
            self._state.operational_log.write(event, **fields)
        except Exception:  # noqa: BLE001  # the log promises never to raise; count anyway
            with self._lock:
                self._ledger_errors += 1

    # ── status ───────────────────────────────────────────────────────────

    def status(self) -> dict[str, Any]:
        """A JSON-safe snapshot of every part. Never raises; never carries speech."""
        try:
            return self._status()
        except Exception as exc:  # noqa: BLE001  # a status probe must never raise
            self._record("app-status-failed", _describe(exc))
            return {"running": False, "detail": "status probe failed"}

    def _status(self) -> dict[str, Any]:
        with self._lock:
            counts = dict(self._degradation_counts)
            clients = {"count": self._clients, "remote": self._remote_clients}
            transcripts = {
                "received": self._transcripts_received,
                "empty_commits": self._empty_commits,
                "not_text": self._transcripts_not_text,
            }
            turns = {
                "completed": self._turns_completed,
                "in_flight": self._turns_in_flight,
                "superseded": self._turns_superseded,
                "barge_in_stop_timeouts": self._barge_in_stop_timeouts,
                # The last RECENT_TURNS measurements, newest last, so a reader
                # can compute a median and a p90 from status alone.
                "recent": list(self._recent_turns),
                "dropped": self._turns_dropped,
                "failed": self._turns_failed,
                "queued": self._turn_queue.qsize(),
                "chosen_silence": self._silences.count,
            }
            audio = {
                "frames_captured": self._frames_captured,
                "frames_forwarded": self._frames_forwarded,
                "frames_refused": self._frames_refused,
                "frames_from_stale_ear": self._stale_frames,
                "frames_dropped_no_session": self._frames_dropped_no_session,
                "stale_frame_tolerance": _STALE_FRAME_TOLERANCE,
            }
            recall_mode = self._recall_mode
            recall_calls = self._recall_calls
            publish_errors = self._publish_errors
            ledger_errors = self._ledger_errors
            session = self._session
        semantic_status = _probe(self._memory)
        with self._lock:
            active_records, store_level = self._active_records, self._store_level
        access, http = _access_status(self._config, _http_status(self._server, self._config))
        return {
            "running": self._started and not self._closed,
            "closed": self._closed,
            # The browser-ear contract t18 reads. Fixed at False/None in v1 —
            # this daemon starts no RemoteEndpoint — but present, so the web
            # app branches on a value rather than on a missing key.
            "realtime_ear_enabled": bool(self._config.realtime_ear_enabled),
            "realtime_ws_url": self._config.realtime_ws_url or None,
            "ear": {
                # ``active`` is the ear's NAME ("host", "browser", "null") or
                # None when nothing is attached — a string, never a bool. A
                # predicate wanting "is an ear attached" asks
                # ``active is not None``; the name is what distinguishes the
                # host array from a browser ear in the same field.
                "active": self._ear_name,
                "kind": (
                    _safe_name(type(self._ear_endpoint).__name__)
                    if self._ear_endpoint is not None
                    else None
                ),
                "degraded": _endpoint_degraded(self._ear_endpoint),
                "generation": self._generation,
                "handovers": self._handovers,
                "refusals": self._refusals,
                "preempt_policy": self._config.preempt_ear,
                # Mine, not the client's: ``ears`` below is the realtime
                # client's own report and this module never writes into it.
                "sample_rate": _endpoint_rate_or_none(self._ear_endpoint),
                # t7 round 7: the endpoint verifies that its child is really
                # linked to the node it asked for, rather than to whatever
                # the server picked. Surfaced here so a dashboard — and t21's
                # acceptance run — can assert BOTH before the first turn:
                # a playback stream on the wrong sink is Gwen talking to the
                # monitor, and a capture stream on the wrong source is Gwen
                # listening to it.
                **_target_verification(self._ear_endpoint),
                **_playback_conditions(self._ear_endpoint),
                "teardown_timeouts": self._teardown_timeouts,
                "unreaped_endpoints": len(self._unreaped_endpoints),
                "warmups": self._warmups,
                "warmup_failures": self._warmup_failures,
                "declared_sample_rate": self._ears_rate,
                "sessions": self._ears_sessions,
                "redials": self._ears_redials,
                "muted": self._muted(),
                "mute_intent": self._mute_intent,
                "endpoint": _probe(self._ear_endpoint),
            },
            "clients": clients,
            # What the EAR delivered. Separate from ``turns`` because an empty
            # commit is a transcript that never became one, and separate from
            # ``ears`` because that key is the realtime client's own report,
            # which this module never writes into.
            "transcripts": transcripts,
            "turns": turns,
            "audio": audio,
            "recall": {
                "mode": recall_mode,
                "calls": recall_calls,
                "hits_total": self._recall_hits_total,
                "last_hits": self._recall_last_hits,
                "rendered_total": self._recall_rendered_total,
                "empty_total": self._recall_empty_total,
                "deadline_exceeded": self._recall_deadline_exceeded,
                "errors": self._recall_errors,
                "lexical_fallback_hits": self._recall_fallback_hits,
                "archived_hidden_total": self._recall_archived_hidden,
                "last_rendered_ids": list(self._recall_last_ids),
                # The bound the NEXT recall gets (t23): derived from the store
                # the last semantic recall scored, unless configured. The turn's
                # wait for memory is the head start, under recall_events.
                "deadline_s": self._recall_deadline_now(_semantic_view(semantic_status)[0]),
                "deadline_derived": _finite_or_none(self._config.recall_deadline) is None,
                "deadline_cap_s": RECALL_DEADLINE_CAP_S,
                "active_records": active_records,
                "store_warning": RECALL_STORE_WARNINGS.get(store_level),
                "configured_mode": self._config.recall_mode,
                "semantic": _semantic_available(self._memory),
                # The embedder IN EFFECT, by role name (t12): configured,
                # online at its last real call, and why not. None for a
                # memory with no semantic surface at all.
                "embedder": (semantic_status or {}).get("embedder"),
                "semantic_recall": semantic_status,
            },
            "memory": {
                **_memory_status(self._memory),
                "remember_tool_calls": self._remember_tool_calls,
                "remember_tool_written": self._remember_tool_written,
                "remember_tool_refused": self._remember_tool_refused,
                "forget_tool_calls": self._forget_tool_calls,
                "forget_tool_written": self._forget_tool_written,
                "forget_tool_refused": self._forget_tool_refused,
                "tool_replies_answered": self._tool_replies_answered,
                "asks_detected": self._asks_detected,
                "remembered": self._asks_remembered,
                "remember_failed": self._asks_failed,
                "remember_deferred": self._asks_deferred,
                "ask_not_detected": self._asks_missed,
                "summary_attempted": self._summary_attempted,
                "summary_written": self._summary_written,
                "summary_skip_reason": self._summary_skip_reason,
                "library_guarded_writes": self._library_guarded_writes,
            },
            "session": _session_status(session),
            "recall_events": {
                "voice": self._recall_events.status(),
                "text": self._text_recall.status(),
            },
            "text_turns": {
                "run": self._text_turns_run,
                "follow_ups_published": self._text_follow_ups,
                "busy": self._text_busy,
                "degradations": len(self._text_turns.degradations),
            },
            "ingest": self._ingest_status(),
            "library": self._library_status(),
            "reading": self._reading_status(),
            "todos": self._todos_status(),
            "conversations": self._settle_status(),
            "recordings": self._recordings.status(),
            # The mode and the guard's counters, ONCE. The team domain, the audience
            # and the allow-listed emails are configuration a dashboard viewer has no
            # business reading.
            "access": access,
            "speech_to_speech": {"role": self._config.s2s_role or None, "enabled": False},
            "models": self._models_status(),
            "mesh": self._mesh_status(),
            "runs": self._runs_status(),
            "run_claims": self._run_claims.status(),
            "proactive": self._arrival_turns.status(),
            "arrival_audio": self._arrival_voice.status(),
            "inlet": self._inlet.status(),
            "arrivals": self._arrivals_status(),
            "context_strip": self._context_strip.status(),
            "push": self._push.status() if self._push else self._push_off,
            "clock": {"zone": CLOCK_ZONE_NAME, "zone_available": CLOCK_ZONE_AVAILABLE},
            "ears": _probe(self._ears),
            "voice": _probe(self._voice),
            "http": http,
            "bus": {
                "degradation_counts": dict(getattr(self._bus, "degradation_counts", {}) or {}),
                "hook_errors": int(getattr(self._bus, "hook_errors", 0) or 0),
            },
            "state": self._state.status(),
            "degradations": counts,
            "replies_scrubbed": self._replies_scrubbed,
            "publish_errors": publish_errors,
            "ledger_errors": ledger_errors,
        }
