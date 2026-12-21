"""The session's default ask detector (moved unchanged from :mod:`embodiment.session`)."""

from __future__ import annotations

import re
from typing import Optional

# ── the default ask detector ──────────────────────────────────────────────────

#: A small, stated heuristic — NOT a model call. Documented false negatives:
#: "please remember", "can you remember", "don't forget", any verb
#: conjugation beyond the four covered below (e.g. Hebrew plural imperatives),
#: an ask embedded mid-clause with no recognizable clause boundary before it
#: ("well anyway remember that milk" — one clause, trigger not at its start),
#: a filler word before the trigger that is NOT the one recognized address
#: ("hey, remember that milk" — "hey," is an ordinary first clause, not an
#: address, so per round 3 only the FIRST clause is ever eligible and this is
#: now a false negative, tightened deliberately), and — by design, per round
#: 2/3 — ANY utterance containing "?" anywhere, even one that also contains a
#: genuine imperative earlier ("Remember that? Are you sure?", or "remember
#: that the milk is gone? sorry, wrong chat", reads as a question and is
#: never treated as an ask). **Reported speech is a KNOWN, ACCEPTED false
#: positive, not fixed**: "remember that we won, he said, and it was 1998"
#: still matches, because "he said" makes the whole thing a quotation rather
#: than a command, and telling the two apart needs understanding the
#: sentence, which a regex heuristic cannot do — this is stated here rather
#: than attempted. The daemon may swap in a model-backed detector of the same
#: signature later.
#: Punctuation a transcriber can drop between the trigger word and its ``ש``.
#: Whisper writes «תזכרי, שהחלב נגמר» for the same breath it writes «תזכרי
#: שהחלב נגמר» as, and the operator says both are the same ask — measured on
#: the rig, where he opened with «תזכרי ש…» several times and one transcript
#: came back with the comma. Without this the comma turns the trigger into a
#: clause of its own (:data:`_CLAUSE_SPLIT_RE` splits on ``,``), leaving
#: «תזכרי» alone as the only eligible clause, which matches nothing.
#:
#: Deliberately NARROW: it rewrites punctuation ONLY where it sits directly
#: between a trigger word and a following ``ש``, so it can neither join two
#: real clauses nor make any utterance eligible that was not already about to
#: be. Everything after it — the address strip, the one-eligible-clause rule,
#: the negation and question prefixes — is unchanged.
_TRIGGER_PUNCTUATION_RE = re.compile(r"(^|\s)(תזכר[יו]|זכר[יו])\s*[,.:;־-]+\s*(ש)")

#: The Hebrew patterns capture the ``ש`` WITH the clause. It is a bound prefix
#: on the next word, not a detachable "that", and that word can begin with ש
#: on its own: stripping it turned «תזכרי שמי אורי» (remember, my name is
#: Ori) into «מי אורי» (who is Ori) — review finding 10. Keeping it is
#: lossless: the record reads exactly as the speaker said it.
_ASK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^תזכר[יו]\s*(ש.+)", re.DOTALL),
    re.compile(r"^זכר[יו]\s*(ש.+)", re.DOTALL),
    re.compile(r"(?i)^remember that\b(.*)", re.DOTALL),
)

#: A clause opening with any of these is a negation or a question frame, never
#: an imperative — checked in addition to (not instead of) requiring the
#: trigger itself to open the clause, which already rules out most of these
#: mechanically. Belt-and-suspenders, per this package's own "checked rather
#: than trusted" discipline (see e.g. ``daemon/state.py``'s session-id path
#: containment check).
_NEGATION_OR_QUESTION_PREFIXES: tuple[str, ...] = (
    "don't",
    "do not",
    "doesn't",
    "does not",
    "do you",
    "did you",
    "can you",
    "could you",
    "would you",
    "will you",
    "i ",
    "i'm",
    "i've",
    "i'd",
    "לא",
    "האם",
    "את ",
    "אתה ",
)

#: An optional address token before the imperative — "גוון," / "Gwen," — is
#: stripped before the clause is checked, so "Gwen, remember that milk" and
#: "Gwen remember that milk" are both recognized. This is the ONLY thing that
#: lets a clause other than the first be checked at all — see
#: :func:`default_ask_detector`.
_ADDRESS_PREFIX_RE = re.compile(r"^\s*(?:גוון|gwen)[\s,:]*", re.IGNORECASE)

#: Clause boundaries: a comma, sentence-ending punctuation, or a newline. The
#: trigger must OPEN the eligible clause — never merely appear somewhere
#: inside one — which is what keeps "I don't remember that he ever called me
#: back" and "do you remember that film we saw" from matching: the clause
#: each sits in starts with "I don't"/"do you", not with the trigger.
_CLAUSE_SPLIT_RE = re.compile(r"[,.!?;\n]+")


def default_ask_detector(text: str) -> Optional[str]:
    """The thing to remember, or ``None``. A heuristic, not a model call.

    Punctuation between the trigger and its ``ש`` is normalised away first
    (:data:`_TRIGGER_PUNCTUATION_RE`): «תזכרי, שהחלב נגמר» is the same ask as
    «תזכרי שהחלב נגמר», and only a transcriber's comma separates them.

    An utterance containing "?" ANYWHERE — not only at its end — is never an
    ask (round 3: "remember that the milk is gone? sorry, wrong chat" reads
    as a question that happened to be followed by an aside, not a command,
    even though "?" is nowhere near the end of the whole utterance).

    Otherwise, only ONE clause is ever eligible: the FIRST one (split on the
    punctuation in :data:`_CLAUSE_SPLIT_RE`) that is not consumed entirely by
    stripping a leading "Gwen,"/"גוון," address. That means the trigger may
    open the very first clause, or — only when the first clause is PURELY
    that recognized address and nothing else — the second. Any clause after
    that is never consulted (round 3: "don't you see, remember that we're
    all in this together" used to fall through to its second clause and
    match; it no longer does, because its first clause, "don't you see", is
    real content, not an address, so it is the only clause checked and it
    fails). The eligible clause counts only when it OPENS with one of
    :data:`_ASK_PATTERNS` and does not open with a negation or question
    prefix. This is deliberately biased toward false negatives over false
    positives — see the pattern tables above for exactly what is (and is
    not) covered, and ``tests/test_session.py``'s ``TestDefaultAskDetector``
    for the full positive/negative table, including the round-2 and round-3
    regressions (and the one round-3 case — reported speech — that is a
    documented, accepted false positive rather than a bug).

    Never raises on ordinary text; :meth:`Session.add_user` additionally
    guards against a detector — including this one — raising on adversarial
    input.
    """
    if not text:
        return None
    if "?" in text:
        return None

    text = _TRIGGER_PUNCTUATION_RE.sub(r"\1\2 \3", text)

    eligible_clause: Optional[str] = None
    for raw_clause in _CLAUSE_SPLIT_RE.split(text):
        clause = _ADDRESS_PREFIX_RE.sub("", raw_clause).lstrip()
        if not clause:
            # Purely the recognized address (or genuinely empty) - not
            # itself eligible, and does not consume the "first clause"
            # slot: the clause right after it gets to be first instead.
            continue
        eligible_clause = clause
        break
    if eligible_clause is None:
        return None

    lowered = eligible_clause.lower()
    if any(lowered.startswith(prefix) for prefix in _NEGATION_OR_QUESTION_PREFIXES):
        return None
    for pattern in _ASK_PATTERNS:
        match = pattern.match(eligible_clause)
        if match:
            extracted = match.group(1).strip()
            if extracted:
                return extracted
    return None
