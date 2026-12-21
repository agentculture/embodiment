"""Names the ``app`` facade re-exports from outside the daemon package."""

from __future__ import annotations

import urllib.error
import urllib.request

from embodiment import memory as memory_module
from embodiment import (
    mesh_judge,
    mesh_tools,
    safe_reason,
)
from embodiment import silence as silence_module
from embodiment import (
    vectors,
)
from embodiment import voice_latency as voice_latency_module
from embodiment.arrivals import inlet as inlet_module
from embodiment.arrivals.default import DEFAULT_NAME as DEFAULT_CONVERSATION_NAME
from embodiment.arrivals.default import (
    DefaultConversation,
)
from embodiment.audio.endpoint import SAMPLE_RATE_HZ as PLAYBACK_RATE_HZ
from embodiment.audio.endpoint import NullEndpoint
from embodiment.audio.features import FeatureExtractor
from embodiment.bus import MESH_EVENTS, fold_degradation
from embodiment.contract import ModelResponse
from embodiment.daemon import arrival_turns as arrival_turns_module
from embodiment.daemon import arrival_voice as arrival_voice_module
from embodiment.daemon import context_strip as context_strip_module
from embodiment.daemon import drain as drain_module
from embodiment.daemon import (
    inlet_host,
)
from embodiment.daemon import push_relay as push_relay_module
from embodiment.daemon import reading as daemon_reading
from embodiment.daemon import todos as todos_module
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
from embodiment.library.todo_source import (
    TodoSource,
)
from embodiment.memory import PRIVATE, render_recalled
from embodiment.mesh_asks import (
    EXPIRED,
)
from embodiment.mesh_asks import MAX_TEXT_CHARS as MESH_MAX_TEXT_CHARS
from embodiment.mesh_asks import (
    REFUSE_RATE,
    THREAD_PREFIX,
)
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
from embodiment.session import (
    ASK_RECORD_TYPE,
    PERSONA_FIELD,
)
from embodiment.session import STARTED_BY_FIELD as SESSION_STARTED_BY_FIELD
from embodiment.session import (
    Session,
)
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
    "ASK_RECORD_TYPE",
    "BOUND_REGISTRY_ATTR",
    "BUILTIN_ID",
    "DEFAULT_CONVERSATION_NAME",
    "DEGRADED_SEAM_ABORTED",
    "DefaultConversation",
    "Document",
    "EXPIRED",
    "FALLBACK_TEXT",
    "FeatureExtractor",
    "LANGUAGES",
    "LibraryError",
    "MESH_EVENTS",
    "MESH_MAX_TEXT_CHARS",
    "MeshClient",
    "MeshMessage",
    "ModelResponse",
    "NullEndpoint",
    "OriginalText",
    "PERSONA_FIELD",
    "PLAYBACK_RATE_HZ",
    "PRIVATE",
    "Persona",
    "PersonaError",
    "PersonaStore",
    "PresenceGauge",
    "REFUSE_RATE",
    "RUN_TERMINAL_STATES",
    "RealtimeConfig",
    "RealtimeEars",
    "RunsConfig",
    "SESSION_STARTED_BY_FIELD",
    "SYSTEM_PROMPT",
    "Session",
    "THREAD_PREFIX",
    "TODOS_UNAVAILABLE",
    "TodoSource",
    "ToolRegistry",
    "ToolSpec",
    "TranslationCache",
    "TurnConfig",
    "TurnResult",
    "annotations",
    "arrival_turns_module",
    "arrival_voice_module",
    "bind_tools",
    "builtin_persona",
    "compose_base",
    "context_strip_module",
    "conversations_module",
    "daemon_reading",
    "drain_module",
    "fold_degradation",
    "inlet_host",
    "inlet_module",
    "library_tools",
    "markdown_clean_text",
    "memory_module",
    "mesh_judge",
    "mesh_tools",
    "parse_group",
    "perceive",
    "push_relay_module",
    "reading_module",
    "recording_id_of",
    "render_recalled",
    "run_claims_module",
    "run_one_turn",
    "runs_control_module",
    "runs_lane_module",
    "runs_replies",
    "runs_tool_module",
    "runs_words_module",
    "safe_reason",
    "server_module",
    "silence_module",
    "todos_module",
    "tool_prompt_language",
    "translated_complete",
    "urllib",
    "vectors",
    "voice_latency_module",
    "web_module",
    "wire",
]
