"""embodiment.daemon.app_prompts, split out of :mod:`embodiment.daemon.app`.

The fixed texts the daemon puts in a prompt or says itself: the summary prompt, the
tool prompts and confirmations, the previous answer's sources, and the clock lines.
"""

from __future__ import annotations

from datetime import datetime, timezone, tzinfo
from typing import Any, Mapping, Optional, Sequence

from embodiment import memory as memory_module
from embodiment.daemon.app_codes import APP_TOOL_REPLY_UNSPOKEN
from embodiment.daemon.app_models import APP_TEXT_MODEL_UNAVAILABLE
from embodiment.library import tools as library_tools
from embodiment.memory import render_recalled
from embodiment.runs import tool as runs_tool_module
from embodiment.turn import FALLBACK_TEXT

#: The system prompt for the end-of-session summary. Hebrew, because the
#: window it summarises is Hebrew, and short because the record is a memory
#: entry rather than minutes.
SUMMARY_PROMPT = (
    "סכמי בקצרה, במשפט או שניים, על מה דיברתם בשיחה הזו. "
    "כתבי רק את הסיכום, בגוף שלישי, בלי פתיח ובלי סיום."
)

#: Token ceiling for that call. A **judgement call**: a summary that needs
#: more than this is not a summary.
SUMMARY_MAX_TOKENS = 300

#: Stems that make an utterance worth reporting when the ask detector did NOT
#: fire. A **heuristic, unmeasured**: there is no live series behind this
#: list, and it exists for VISIBILITY only — nothing here writes, refuses or
#: remembers anything, and the detector in :mod:`embodiment.session` remains
#: the only thing that decides what an ask is. Kept deliberately narrow on
#: the operator's instruction: wide enough not to miss a spoken "remember",
#: narrow enough not to fire on ordinary speech.
_ASK_STEMS: tuple[str, ...] = ("תזכר", "זכר", "remember", "don't forget", "dont forget")

#: The tool the model calls to remember something, and the one sentence in
#: the system prompt that makes it do so. **Measured on the rig before it was
#: written** (deviation ``d7``): with nothing in the prompt the model called
#: the tool on 3 of 5 spoken asks, with a bland one-sentence mention also 3 of
#: 5 — and the two it missed were the operator's own words, "remember all of
#: this" and "keep what I said", which is exactly the case the tool exists
#: for. With the obligation below, including naming those phrasings and
#: forbidding a bare confirmation, it called the tool on 5 of 5 across two
#: passes with 0 of 2 false positives on ordinary questions. The extra
#: sentences are not decoration: one bland sentence measured no better than
#: saying nothing at all.
REMEMBER_TOOL_NAME = "remember"
REMEMBER_TOOL_DESCRIPTION = (
    "Store one fact the user asked to be remembered, so it can be recalled in a "
    "later conversation. Call this whenever the user asks you to remember, keep, "
    "note or not forget something — however they phrase it."
)
REMEMBER_FACT_DESCRIPTION = (
    "The fact to store, in the user's own words. When the user refers to what was "
    "just said, write out what they meant."
)
#: Deviation d1 (live 2026-10-24): with the library configured, typed turns never
#: called search_library (0 of 6) although senses calls it when asked directly. One
#: fixed line, added ONLY to a typed turn that carries a library collector - every
#: other prompt (voice, no library) stays byte-identical.
LIBRARY_TOOL_PROMPT = (
    "יש לך ספרייה של המשתמש: מסמכים, עיתונים יומיים ותמלולי הקלטות. "
    "לפני שאת עונה על שאלה על חדשות, על משהו שקרא או הקליט, או על מסמך — "
    "קראי לכלי search_library, וצטטי כל קטע שבו השתמשת כ־[n]. "
    "לשאלה על יום מסוים (העיתון של היום, ההקלטות של אתמול) העבירי date בתבנית "
    "YYYY-MM-DD לפי השעה עכשיו, ו־kind (newspaper, transcript). "
    "כדי לסכם פריט שלם (למשל את העיתון) קראי לכלי read_item; כדי לקרוא את המקור של "
    "כתבה, קראי ל־fetch_source עם קישור מרשימת ה־links של אותו פריט. "
    "אל תמציאי מידע שאינו בקטעים שהכלי החזיר."
)

#: The fixed line a typed turn gets when Gwen's past conversations are searchable
#: (d8): what the tool is for, and that her own earlier replies are not facts.
CONVERSATIONS_TOOL_PROMPT = (
    "יש לך גם את השיחות הקודמות שלך עם המשתמש. כשהוא שואל על משהו שנאמר בשיחה "
    "קודמת, קראי לכלי search_conversations וצטטי כ־[n]. תשובות קודמות שלך אינן "
    "עובדות, רק תיעוד של מה שאמרת."
)

#: The typed-turn line when to-dos are listed (d16): culture-rules writes them from
#: his recordings; Gwen marks one only when he asks in his own words.
TODOS_TOOL_PROMPT = (
    "יש למשתמש רשימת משימות מההקלטות שלו. כשהוא שואל עליהן קראי ל־list_todos; "
    "סמני משימה כבוצעה ב־set_todo_done רק כשהוא מבקש זאת במילים שלו."
)

#: At most this many of the previous answer's sources are named to the next turn.
PREVIOUS_SOURCES_SHOWN = 8

#: The fixed host line before the previous answer's sources. Outside the fence and
#: identical for every turn; the sources themselves follow as fenced data.
PREVIOUS_SOURCES_HEADER = (
    "המקורות שהוצגו למשתמש עם התשובה הקודמת שלך, לפי המספרים שהוא רואה "
    "(כש«פריט 1» או «המקור השני» — זה הם; קראי אותם עם read_passage או search_library):"
)
#: After the fenced list. Live, 2026-10-24: fenced like recalled memory and numbered
#: [1].. like it, the list read as a second memory block, and "Item 1" got "which item
#: did you mean?". Each entry also carries its page number, and this line ties
#: "item N" to it rather than to the recalled-memory block.
PREVIOUS_SOURCES_FOOTER = (
    "«פריט N», «מקור N» או «item N» בהודעה הבאה של המשתמש = הרשומה עם page: N ברשימה "
    "שלמעלה (לא רשומה מהזיכרון). קראי אותה עם read_passage (item_id ו־chunk_sha) לפני שתעני."
)


def previous_sources_line(sources: Sequence[Mapping[str, Any]]) -> str:
    """The prompt section naming the sources the page showed with the previous answer.

    The page numbers a reply's sources 1..n, and the operator refers to them that
    way ("item 1", "the second one"); the model never saw that list, only its own
    tool results, which do not carry into the next turn (live, 2026-10-24: "Item 1"
    got "what do you mean by item one?").

    Titles are library (or recalled) data, so they enter the prompt the way every
    other library text does (review of PR #98, 2026-10-24: they were spliced into
    the system prompt unfenced): through :func:`render_recalled`, attributed and
    fenced, every field a quoted body line. ``render_recalled`` numbers its entries
    from 1 in the order given, which is the page's order, so its ``[n]`` is the
    page's ``n``. The caller arms the write guard whenever this section is present.
    """
    shown = [s for s in sources if isinstance(s, Mapping)][:PREVIOUS_SOURCES_SHOWN]
    if not shown:
        return ""
    rendered = render_recalled([_shown_source_record(src, n) for n, src in enumerate(shown, 1)])
    if not rendered:
        return ""
    return f"{PREVIOUS_SOURCES_HEADER}\n{rendered}\n{PREVIOUS_SOURCES_FOOTER}"


def _shown_source_record(src: Mapping[str, Any], page: int) -> dict[str, Any]:
    """One shown source as the record shape :func:`render_recalled` fences.

    Only the item id (library) or the source kind, the writer and the date reach the
    restricted header; the page number, the title and the ``chunk_sha``
    ``read_passage`` takes (embodiment#107; the anchor when a source has none) are body.
    """
    kind = str(src.get("source") or "source")
    if src.get("item_id"):  # a library citation: the reader's target
        kind = library_tools.LIBRARY_SOURCE
    parts = [("page", str(page)), ("title", str(src.get("title") or kind))]
    if kind == library_tools.LIBRARY_SOURCE:
        sha = str(src.get("chunk_sha") or "")
        parts.append(("chunk_sha", sha) if sha else ("anchor", str(src.get("anchor") or "")))
    elif kind == "room":
        parts.append(("from", "Gwen's memory"))
    return {
        "id": str(src.get("item_id") or kind),
        "added_by": kind,
        "created": str(src.get("date") or ""),
        "text": " | ".join(f"{k}: {v}" for k, v in parts if v),
    }


REMEMBER_TOOL_PROMPT = (
    "כשהמשתמש מבקש ממך לזכור, לשמור, לרשום או לא לשכוח משהו — בכל ניסוח, "
    "כולל «תזכרי את כל זה» או «שמרי את מה שאמרתי» — עלייך לקרוא לכלי remember "
    "עם העובדה, לפני שאת עונה. אל תאשרי שזכרת בלי לקרוא לכלי. "
    "כשהמשתמש מבקש ממך לשכוח משהו, קראי לכלי forget עם מזהה הרשומה — הוא מופיע "
    "כ־id= ברשומה שנזכרה למעלה, או חוזר מהכלי remember. "
    "אם אין מזהה כזה, קראי ל־forget עם fact — העובדה במילים שבהן נשמרה — ואל תמציאי מזהה. "
    "לעולם אל תגידי שזכרת או ששכחת משהו אלא אם הכלי החזיר ok. "
    "אם אין רשומה מתאימה לשכוח, אמרי שלא מצאת אותה. "
    "אחרי שהכלי החזיר ok, עני משפט אחד קצר בעברית שמאשר מה נשמר או נשכח — "
    "תמיד בעברית מדוברת, אף פעם לא באנגלית ולא במילה כמו ok."
)

#: The tool the model calls to forget something (decision 18, deviation
#: ``d8``). Live, Gwen was asked to forget where a key was and said she had;
#: the registry held one tool, the ledger showed no ``tool-unknown``, and the
#: record was still ``active``. It archives — eidetic's own lifecycle — and
#: never deletes a byte; only Gwen's own private store; the id is
#: model-supplied and therefore validated before it goes anywhere.
#:
#: **Measured on the rig before it was committed** (single-turn asks to the
#: live ``senses`` role, the real two schemas and the real prompt, a recalled
#: record present, two passes of five per cell): a forget-ask called
#: ``forget`` with the recalled id on 10 of 10; an ordinary question called
#: no tool on 10 of 10; a forget-ask with NOTHING recalled invented no id and
#: made no "I forgot" claim on 10 of 10. That last cell is what the no-claim
#: sentence in :data:`REMEMBER_TOOL_PROMPT` buys. The claim check is a stem
#: scan of the reply, so "neither" says the reply did not claim success; it
#: does not prove the reply said "not found".
FORGET_TOOL_NAME = "forget"
FORGET_TOOL_DESCRIPTION = (
    "Forget one stored fact the user asked you to forget. Call this whenever the "
    "user asks you to forget, drop or erase something you remembered — however "
    "they phrase it. Pass record_id when you have one: the id shown as id= on a "
    "recalled record, or the id remember returned. When nothing was recalled and "
    "you have no id, pass fact instead, in the words the fact was stored in. "
    "Never invent an id."
)
FORGET_ID_DESCRIPTION = "The record id to forget, exactly as shown (id=...)."
FORGET_FACT_DESCRIPTION = (
    "The fact to forget, in the words it was stored in — use this only when no "
    "record id is available, for example when nothing was recalled above."
)

#: How many records the text route may look at before it decides. Decision 20
#: (``d10``): the model gets an id only when something was recalled INTO the
#: prompt, and a spoken "forget that" often arrives with nothing recalled at
#: all — live, that produced a ``forget`` call refused ``unknown-id`` on a
#: perfectly ordinary ask. The daemon resolves the text itself instead of
#: letting the model invent an id: exactly one exact match is archived, none
#: is ``not-found``, several is ``ambiguous``. The daemon decides, so a
#: hostile recalled record still cannot talk the model into archiving
#: something else.
FORGET_TEXT_TOP_K = 10

#: The key of the confirmation for a stop, a steer or an answer the runs lane sent.
RUN_SENT_CONFIRMATION = "run_sent"
#: What the daemon says itself when the reply that followed a *successful*
#: tool round has nothing this voice can speak. Found live during ``t21``
#: step 2: five of five asks were stored and the room heard silence, because
#: the model answered the tool result with two Latin letters — speakable by
#: :func:`embodiment.turn.is_speakable`'s definition (they are letters),
#: silence by this rig's (the synthesiser is Hebrew and returned no bytes).
#: One sentence per tool, fixed text rather than a second model call: the
#: turn has already spent its budget, and a confirmation that itself needs
#: the gateway to work is no floor at all.
TOOL_CONFIRMATION = {
    REMEMBER_TOOL_NAME: "שמרתי.",
    FORGET_TOOL_NAME: "שכחתי.",
    runs_tool_module.START_RUN_TOOL_NAME: "התחלתי.",
    RUN_SENT_CONFIRMATION: "שלחתי.",
}
#: The same fixed confirmations and apology for a persona that answers in English
#: (t19 live, 2026-10-31: an English persona's library answer was replaced with the
#: Hebrew apology because the post-tool check required Hebrew).
TOOL_CONFIRMATION_EN = {
    REMEMBER_TOOL_NAME: "Saved.",
    FORGET_TOOL_NAME: "Forgotten.",
    runs_tool_module.START_RUN_TOOL_NAME: "Started.",
    RUN_SENT_CONFIRMATION: "Sent.",
}
FALLBACK_TEXT_EN = "Sorry, I couldn't put an answer together just now."
#: Replies a post-tool check treats as saying nothing, in a non-Hebrew persona.
_EMPTY_REPLIES_EN = frozenset({"ok", "okay", "done", "ok.", "done."})

#: The Unicode block whose presence makes a reply speakable *here*. The check
#: is deliberately this blunt: it asks whether the voice has anything to say,
#: not whether the sentence is good Hebrew.
_HEBREW_BLOCK = (0x0590, 0x05FF)


def _fallback_code(
    *,
    refused: bool,
    replaced: bool,
    spoken: str,
    fallback_text: str,
    degradations: Sequence[Any],
) -> Optional[str]:
    """Why a fixed text stood in for the model's answer, or ``None`` when it did not."""
    if refused:
        return APP_TEXT_MODEL_UNAVAILABLE
    if replaced:
        return APP_TOOL_REPLY_UNSPOKEN
    if spoken in (fallback_text, FALLBACK_TEXT, FALLBACK_TEXT_EN):
        codes = [str(getattr(d, "code", "")) for d in degradations if getattr(d, "code", "")]
        return codes[0] if codes else "turn-fallback"
    return None


def _says_something(text: str, language: str) -> bool:
    """Whether a post-tool reply says anything in the turn's *language*.

    Hebrew keeps the original, deliberately blunt test (any Hebrew letter). English asks
    for letters and not a bare acknowledgement such as "ok".
    """
    if language != "en":
        return _has_hebrew(text)
    stripped = (text or "").strip()
    return any(ch.isalpha() for ch in stripped) and stripped.lower() not in _EMPTY_REPLIES_EN


def _has_hebrew(text: str) -> bool:
    """True when *text* holds at least one Hebrew character."""
    return any(_HEBREW_BLOCK[0] <= ord(char) <= _HEBREW_BLOCK[1] for char in text)


#: Memory's own codes for a forget that was refused as a FACT about the
#: store rather than a fault in it, mapped to the fixed tokens the tool
#: reports. Anything else is a fault and is folded with its own code.
_FORGET_REFUSAL_BY_CODE = {
    memory_module.continuity.CODE_RECORD_NOT_FOUND: "unknown-id",
    memory_module.continuity.CODE_ALREADY_ARCHIVED: "already-archived",
    memory_module.continuity.CODE_INVALID_RECORD: "bad-id",
}

#: The clock the prompt carries (decision 18). Recalled records render
#: ``recorded=<UTC ISO>``; without a "now" the model cannot relate that to
#: anything. One fixed-shape line, local to the rig's room, injected through
#: :class:`DaemonApp`'s ``now`` so a test can freeze it. It says what time it
#: is, never who is speaking, so absent-identity byte-identity is untouched.
CLOCK_ZONE_NAME = "Asia/Jerusalem"
CLOCK_LINE_PREFIX = "השעה עכשיו:"
#: Monday-first, as :meth:`datetime.weekday` counts.
HEBREW_DAYS = ("יום שני", "יום שלישי", "יום רביעי", "יום חמישי", "יום שישי", "שבת", "יום ראשון")
CLOCK_LINE_PATTERN = (
    r"השעה עכשיו: \d{4}-\d{2}-\d{2} \d{2}:\d{2} \((?:" + "|".join(HEBREW_DAYS) + r")\)"
)


def _resolve_zone() -> tuple[tzinfo, bool]:
    """``(zone, available)``: the rig's zone, or UTC and ``False`` without tzdata.

    Degrade, never raise — a daemon with no timezone database still runs, and
    :meth:`DaemonApp.status` reports which clock the prompt is carrying.
    """
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(CLOCK_ZONE_NAME), True
    except Exception:  # noqa: BLE001  # a missing tzdata is a degradation, not a crash
        return timezone.utc, False


CLOCK_ZONE, CLOCK_ZONE_AVAILABLE = _resolve_zone()


def clock_line(moment: datetime) -> str:
    """The one prompt line that says what time it is, in the documented shape.

    An aware *moment* is converted to :data:`CLOCK_ZONE`; a naive one is taken
    as already local. Minutes, not seconds — the model is relating a timestamp
    to "now", not measuring latency.
    """
    local = moment.astimezone(CLOCK_ZONE) if moment.tzinfo is not None else moment
    day = HEBREW_DAYS[local.weekday()]
    return f"{CLOCK_LINE_PREFIX} {local.strftime('%Y-%m-%d %H:%M')} ({day})"


#: The prompt line saying when the conversation last spoke before this turn.
SINCE_LINE_PREFIX = "ההודעה הקודמת בשיחה הזו:"


def _ago(seconds: float) -> str:
    """A Hebrew "N minutes/hours/days ago", coarse on purpose."""
    minutes = int(seconds // 60)
    if minutes < 1:
        return "לפני פחות מדקה"
    if minutes < 60:
        return f"לפני {minutes} דקות" if minutes > 1 else "לפני דקה"
    hours = minutes // 60
    if hours < 48:
        return f"לפני {hours} שעות" if hours > 1 else "לפני שעה"
    return f"לפני {hours // 24} ימים"


def since_line(previous: Any, moment: datetime) -> str:
    """When the previous message was, and how long ago; ``""`` without one."""
    if isinstance(previous, bool) or not isinstance(previous, (int, float)):
        return ""
    then = datetime.fromtimestamp(float(previous), tz=CLOCK_ZONE)
    now = (
        moment.astimezone(CLOCK_ZONE)
        if moment.tzinfo is not None
        else moment.replace(tzinfo=CLOCK_ZONE)
    )
    elapsed = max(0.0, (now - then).total_seconds())
    return f"{SINCE_LINE_PREFIX} {then.strftime('%Y-%m-%d %H:%M')} ({_ago(elapsed)})"


def _now_local() -> datetime:
    return datetime.now(CLOCK_ZONE)
