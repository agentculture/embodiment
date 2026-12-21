"""embodiment.daemon.app_models, split out of :mod:`embodiment.daemon.app`.

The conversation's model (t12): chat results, the trace fields, the fixed texts for a
refused or gated role; and the recall bound (t23), derived from what it bounds.
"""

from __future__ import annotations

import math
import re
import uuid
from typing import Any, Optional

from embodiment import memory as memory_module
from embodiment import voice_latency as voice_latency_module
from embodiment.daemon.app_codes import CONVERSATION_PERSONAS_KEPT, _safe_name
from embodiment.library import conversations as conversations_module
from embodiment.library import tools as library_tools

# ── the conversation's model (t12) ────────────────────────────────────────────

#: The conversation's chosen chat role refused the turn: a 404 ``role_infeasible``, a
#: 503 ``role_unverified`` or a 429 from the gateway. Never retried and never sent to
#: another role. DISTINCT from the gateway-down path, which keeps
#: :data:`embodiment.turn.DEGRADED_SEAM_ABORTED` and the never-silent fallback line.
APP_TEXT_MODEL_UNAVAILABLE = "app-text-model-unavailable"
#: Typed results kept for ``GET /api/chat/{request_id}`` (operator, 2026-10-31: an answer
#: outlives its HTTP request and is recoverable after the page was left). Count-bounded,
#: oldest dropped first; in memory, so a restart forgets them (the log keeps the turn).
MAX_CHAT_RESULTS = 128
#: Conversations whose translations are kept (each cache is itself bounded).
TRANSLATION_CACHES_KEPT = 16
#: A named typed turn raised before it answered; its stored result says so (not pending).
APP_CHAT_TURN_FAILED = "app-chat-turn-failed"
#: The page's request id: a token, never a path or free text.
CHAT_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}\Z")


def _valid_request_id(value: Any) -> bool:
    return isinstance(value, str) and CHAT_REQUEST_ID_RE.match(value) is not None


#: The fields of a typed result the store keeps and serves (http_status stays internal).
CHAT_RESULT_FIELDS = ("ok", "reply", "sources", "turn_serial", "turn_ref", "code", "fallback")


def _fixed_reply(turn: Any) -> bool:
    """The turn's reply is a fixed text, not the model's words: the turn failed (no first
    completion, or the chosen role refused it) or a fixed text stood in for the answer. The
    run-claim check reads only what the model wrote."""
    return turn.result is None or bool(turn.unavailable) or bool(turn.fallback)


def _new_turn_ref() -> str:
    """An operator turn's reference (:data:`TURN_REF_FIELD`): unique across restarts, unlike
    a serial, so a run-claim correction can name the reply it corrects."""
    return uuid.uuid4().hex


def _late_result(result: dict[str, Any]) -> dict[str, Any]:
    """The stored late-answer result: the fields above, and ``silent`` only for a chosen
    silence (exactly ``True``), so the key is absent on every other answer."""
    kept = {k: result.get(k) for k in CHAT_RESULT_FIELDS}
    if result.get("silent") is True:
        kept["silent"] = True
    return kept


#: A spoken turn on a role whose voice latency is not measured (or still probing):
#: no completion was asked of it, and the fixed notice was spoken instead.
APP_VOICE_ROLE_GATED = "app-voice-role-gated"
#: A background voice-latency probe ended without enough samples (or could not start).
APP_VOICE_PROBE_UNMEASURED = "app-voice-probe-unmeasured"
#: The assistant record's trace (t12): the role, model and host the capabilities
#: snapshot reported for the turn's role (``None`` when the snapshot did not list it).
#: Not ``role``/``model``: ``role`` is the record's own speaker, ``model`` a clip's stt.
CHAT_ROLE_FIELD = "chat_role"
CHAT_MODEL_FIELD = "chat_model"
CHAT_HOST_FIELD = "chat_host"
#: On a gated spoken turn's record: the voice-latency state that gated it.
VOICE_GATE_FIELD = "voice_gate"
#: On a translated turn's record (t13): the role that translated, and the seconds the
#: chosen role and the translator each spent over the turn's completions.
TRANSLATE_VIA_FIELD = "translate_via"
CHAT_LATENCY_FIELD = "chat_latency"
TRANSLATE_LATENCY_FIELD = "translate_latency"
#: The tool arguments a translated turn replaces with the operator's own words (t13,
#: c37): what is searched is what the operator said, never the chosen model's English.
#: Ids (``read_passage``, ``set_todo_done``) pass through. ``remember`` is NOT here any
#: more (operator, 2026-10-31, review of #117 finding 5): the whole sentence as the record
#: made two facts one and left ``forget`` nothing to find. A translated ``remember`` now
#: stores the chosen model's English fact and keeps the operator's sentence beside it,
#: verbatim, as ``metadata[ORIGINAL_FIELD]``; ``forget`` by text matches either.
ORIGINAL_ARGUMENTS: dict[str, tuple[str, ...]] = {
    library_tools.SEARCH_TOOL: ("query",),
    conversations_module.SEARCH_TOOL: ("query",),
}
#: Where a translated record keeps the operator's own sentence (see above).
ORIGINAL_FIELD = "original"
#: A persona's ``language`` as the translator's target; ``none`` keeps v1's Hebrew.
TRANSLATION_LANGUAGES = {"he": "Hebrew", "en": "English"}
#: At most this many conversations keep a chosen role in memory (as for personas).
CONVERSATION_ROLES_KEPT = CONVERSATION_PERSONAS_KEPT
#: The longest gateway error body read to classify a refusal; the codes are short.
MAX_ERROR_BODY_BYTES = 65_536

_TEXT_MODEL_UNAVAILABLE_TEXT = (
    "המודל {role} לא זמין כרגע, ולכן לא עניתי. אפשר לבחור מודל אחר לשיחה."
)
_VOICE_GATE_TEXTS = {
    voice_latency_module.PROBING: (
        "המודל {role} עדיין נמדד לדיבור, ולכן הוא לא עונה בקול. בינתיים אפשר לכתוב לו."
    ),
    voice_latency_module.UNMEASURED: (
        "המודל {role} לא נמדד לדיבור, ולכן הוא לא עונה בקול. אפשר לכתוב לו או לבחור מודל אחר."
    ),
}


def text_model_unavailable_text(role: str) -> str:
    """What a turn says when its chosen role refused it: fixed text naming the role."""
    return _TEXT_MODEL_UNAVAILABLE_TEXT.format(role=_safe_name(role))


def voice_gate_text(role: str, state: str) -> str:
    """What a gated spoken turn says: probing, or unavailable (any other state)."""
    template = _VOICE_GATE_TEXTS.get(state, _VOICE_GATE_TEXTS[voice_latency_module.UNMEASURED])
    return template.format(role=_safe_name(role))


#: At most this many earlier conversations are kept open for continuing (d5); the
#: least recently continued is dropped first and reopened from its log if needed.
RESUMED_CONVERSATIONS = 8
#: The lexical index cannot tokenise the utterance's script, so a keyword
#: search over it can only ever return nothing. See
#: :meth:`DaemonApp._recall_blind_fallback`.
APP_RECALL_LEXICAL_BLIND = "app-recall-lexical-blind"
#: The active store the last semantic recall scored grew past a measured
#: ceiling (:data:`RECALL_COMFORTABLE_RECORDS`, then
#: :data:`RECALL_P90_CEILING_RECORDS`). Recorded once per upward crossing, never
#: per recall; the reason carries the ceiling and the count, nothing else.
APP_RECALL_STORE_LARGE = "app-recall-store-large"

# ── the recall bound (t23): derived from the quantity it bounds ───────────────
#
# 0.25 s used to bound EVERY recall. Since t16 the spoken turn no longer waits
# on recall — it waits the head start (``recall_events.DEFAULT_HEAD_START_S``,
# still 0.25 s) and the recall runs in the background — so the 0.25 s bound on
# the recall itself had become a clock sized against the wrong quantity
# (lesson 1): at 600 active records it abandoned 6.5% of semantic recalls, at
# 800 every one. The recall now gets its own bound, derived from what a
# semantic recall measurably costs: one query embed plus a scoring pass that is
# linear in the active store. Every number below is from this file:

#: The published measurement every constant in this block cites.
RECALL_RESULTS_DOC = "docs/live-test-results/2026-10-23-recall-gemma2.md"

#: Seconds. The query embed alone, p90: 161.1 ms (median 156.4, max 163.7,
#: n = 30). A network quantity (the proxied ``gemma2-embed`` lane), independent
#: of the store.
RECALL_EMBED_P90_S = 0.1611

#: Seconds per active record. Scoring is linear in the store: median latency at
#: 1000 records (286.4 ms) minus the median embed (156.4 ms), over 1000 records
#: = 0.13 ms (enumeration about a fifth of it, the pure-Python cosine the rest).
#: An uncached record costs only its enumeration; it is counted at full cost.
RECALL_SCORE_S_PER_RECORD = (0.2864 - 0.1564) / 1000

#: Seconds above the model for the lane's tail. Covers every measured call's max
#: over embed-p90-plus-scoring: the largest excess is 129 ms (1000 records, max
#: 420.0 ms) — except ONE 950.8 ms call at 800 records that the doc attributes to
#: lane jitter (1 of 1104 calls). A **judgement call** on that margin.
RECALL_SLACK_S = 0.15

#: Seconds. The most any one recall may take, whatever the store. A recall that
#: lands after the first completion can no longer go into the reply — only the
#: late path (a follow-up, OFF by default, or dropped) — so a longer bound buys
#: the reply nothing: the cap sits under the measured ``senses`` completion
#: (median 3.983 s, n = 30). The chat route's bound (``server.DEFAULT_CHAT_TIMEOUT_S``)
#: runs the recall alongside a completion, never after it, so the cap adds nothing
#: serial to a typed turn. The formula only reaches it beyond ~20 000 active
#: records, twenty times the largest store measured. An operator-suggested value.
RECALL_DEADLINE_CAP_S = 3.0

#: Active records. The largest store measured with no call over 0.25 s (400:
#: max 246.8 ms, 0 of 184) — "comfortable" in the doc's own word.
RECALL_COMFORTABLE_RECORDS = 400
#: Active records. Past this the measured p90 crosses 0.25 s (600: p90 239.7 ms
#: with 12 of 184 calls over; 800: p90 287.6 ms, every call over).
RECALL_P90_CEILING_RECORDS = 600

#: The status warning per level (1 = past comfortable, 2 = past the p90
#: ceiling). Counts and ceilings only; one rig, one lane — never a forecast.
RECALL_STORE_WARNINGS = {
    1: (
        "active store past ~400 records, the largest size measured with no recall "
        "over 0.25 s (one rig); recall latency rises with the store and the derived "
        "deadline grows with it"
    ),
    2: (
        "active store past ~600 records, where recall p90 measured over 0.25 s "
        "(one rig); recalls take longer and a slow embed lane lowers this ceiling"
    ),
}


def derive_recall_deadline(active_records: Optional[int], *, semantic: bool = True) -> float:
    """The bound on ONE background recall, in seconds, from the store it scores.

    ``semantic``: :data:`RECALL_EMBED_P90_S` + *active_records* ×
    :data:`RECALL_SCORE_S_PER_RECORD` + :data:`RECALL_SLACK_S`, clamped to
    [:data:`~embodiment.memory.DEFAULT_DEADLINE`, :data:`RECALL_DEADLINE_CAP_S`].
    An UNKNOWN size (``None``, negative, not a number) gives the cap: no size has
    been observed, and a guessed one would censor the recall that could tell us.

    Keyword (``semantic=False``): :data:`~embodiment.memory.DEFAULT_DEADLINE`,
    today's bound — no embed, and the keyword arm measured 3.3 ms at worst
    (n = 144), two orders under it. Pure; never raises.
    """
    floor = float(memory_module.DEFAULT_DEADLINE)
    if not semantic:
        return floor
    if isinstance(active_records, bool) or not isinstance(active_records, (int, float)):
        return RECALL_DEADLINE_CAP_S
    if not math.isfinite(active_records) or active_records < 0:
        return RECALL_DEADLINE_CAP_S
    raw = RECALL_EMBED_P90_S + float(active_records) * RECALL_SCORE_S_PER_RECORD + RECALL_SLACK_S
    return min(RECALL_DEADLINE_CAP_S, max(floor, raw))


def _store_level(active_records: Optional[int]) -> int:
    """0 below the comfortable ceiling, 1 past it, 2 past the p90 ceiling."""
    if active_records is None:
        return 0
    if active_records > RECALL_P90_CEILING_RECORDS:
        return 2
    if active_records > RECALL_COMFORTABLE_RECORDS:
        return 1
    return 0


#: :mod:`embodiment.memory`'s own code for a recall that ran out of time, and
#: its exact-match mode. Imported rather than written out — unlike the host
#: endpoint's codes, memory is importable from here — and named as constants
#: only to keep the call sites readable.
MEMORY_DEADLINE_EXCEEDED = memory_module.CODE_DEADLINE_EXCEEDED
MEMORY_MODE_EXACT = "exact"

#: How many words of an utterance the blind fallback tries, longest first. A
#: **judgement call**: the longest word carries the most meaning in Hebrew
#: (prefixes attach, so «המפתח» is a whole noun phrase), and two calls fit
#: inside a 250 ms recall deadline where five would not.
_FALLBACK_TERMS = 2
