"""The fixed texts of :mod:`embodiment.daemon.spoken_fillers`: the filler kinds, the phrases
per language and kind, and the think tool's name, description, parameters and result.

Split out to keep each file under 400 lines; :mod:`embodiment.daemon.spoken_fillers` re-exports
every name here, and nothing else imports this module directly.
"""

from __future__ import annotations

from typing import Any

KIND_TOOL = "tool"
KIND_SLOW = "slow"
KIND_STILL = "still"
KIND_THINK = "think"
#: The think tool called after her own words were already spoken: she says she is
#: reconsidering, so the thought answer that follows does not sound like a contradiction.
KIND_RETHINK = "rethink"
KINDS = (KIND_TOOL, KIND_SLOW, KIND_STILL, KIND_THINK, KIND_RETHINK)

#: The fixed phrases, per language and kind. Short (one to three words), Hebrew in the
#: feminine first person where a verb needs it. Rotated so no phrase is said twice in a row.
PHRASES: dict[str, dict[str, tuple[str, ...]]] = {
    "he": {
        KIND_TOOL: ("רגע, אני בודקת.", "שנייה, אני מחפשת.", "רק רגע.", "אני בודקת."),
        KIND_SLOW: ("הממ.", "רגע.", "שנייה."),
        KIND_STILL: ("עדיין בודקת.", "עוד רגע.", "אני עוד על זה."),
        KIND_THINK: ("הממ, אני חושבת.", "רגע, אני חושבת.", "אני חושבת על זה."),
        KIND_RETHINK: ("רגע, אני חושבת על זה שוב.", "רגע, אבדוק את זה שוב."),
    },
    "en": {
        KIND_TOOL: ("Let me check.", "One moment.", "Hold on.", "Checking."),
        KIND_SLOW: ("Hmm.", "Hold on.", "One sec."),
        KIND_STILL: ("Still on it.", "Almost there.", "Bear with me."),
        KIND_THINK: ("Hmm, let me think.", "Let me think.", "Thinking it over."),
        KIND_RETHINK: ("Wait, let me think about that.", "Hold on, let me rethink that."),
    },
}
#: The order phrases are synthesized ahead: the ones needed soonest first.
WARM_ORDER = (KIND_SLOW, KIND_TOOL, KIND_THINK, KIND_RETHINK, KIND_STILL)

THINK_TOOL = "think_it_through"
#: "Call it first" was added after the measurement of 2026-12-21: with the spoken stream on,
#: a model that wrote a first attempt (or a sentence about the question, in English) before
#: calling the tool had those words spoken aloud.
THINK_TOOL_DESCRIPTION = (
    "Turn on careful reasoning for your next step of this spoken answer. Call it only when "
    "the question needs careful reasoning or several steps (a calculation, a plan, a "
    "comparison, a tricky question), or when the person asks you to think. Do not call it "
    "for ordinary conversation, greetings, small talk or simple facts. When you call it, "
    "call it first, before writing any words: everything you write is spoken aloud at once. "
    "It takes no action and says nothing to the person by itself."
)
THINK_TOOL_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "reason": {"type": "string", "description": "Optional: why this needs thinking."}
    },
    "required": [],
}
#: What the model is given back: fixed text, never the reason it sent.
THINK_TOOL_RESULT = (
    "Thinking is on for your next step. Reason it through, then answer briefly, as speech."
)
#: The longest audit reason kept on the turn's row (it is never spoken or acted on).
MAX_REASON_CHARS = 200
