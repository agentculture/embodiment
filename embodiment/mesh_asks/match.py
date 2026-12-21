"""Answer matching for :mod:`embodiment.mesh_asks`.

Split out of it; ``mesh_asks`` re-exports every name here.

Answer matching. Since the operator's decision of 2026-10-31 (review of #117, d7) the
daemon first asks the "was it for me?" judge (:mod:`embodiment.mesh_judge`) whenever an
ask is listening (:meth:`AskBook.candidates`) and records its pick with
:meth:`AskBook.attach` (rule ``judged``). The deterministic rule below (it lives in
:func:`match_answer` ALONE so it can change) decides when the judge cannot. IRC has no
threads and it is not yet known whether agentirc carries IRCv3 reply tags, so:

0. agentirc has native threads: each ask is posted as its own thread, named from its ask id
   (:func:`thread_name`, valid for ``^[a-zA-Z0-9]([a-zA-Z0-9-]{0,30}[a-zA-Z0-9])?$``), and
   inbound messages carry an ``agentirc.io/thread`` tag. Rules are tried in this order and
   the one that matched is recorded (``Match.rule``) so the page can show it:

1. ``thread``: the message's thread name equals an open ask's thread: exact match;
2. ``reply_to``: if the caller passes ``reply_to`` (a msgid) and an open ask recorded that
   msgid, that ask matches exactly;
3. ``fallback``: otherwise a message matches only if it *addresses* ``own_nick`` (starts with
   ``nick:`` / ``nick,`` / ``nick `` or mentions it as a word) in the ask's channel, or is a
   direct message (``channel`` equals the sender's nick, which is how a DM ask is stored);
   it attaches to that channel's most recent open ask; when more than one ask is open in
   that channel the match is marked ``ambiguous`` (the page shows it).

"Late" means the answer arrived after the turn that asked had ended; the conversation id
is kept so the daemon can route it. Nothing here raises: failures come back as values.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional

ASKS_NAME = "mesh-asks.json"
#: Prefix of an ask's thread name; with the 16-hex ask id it is 25 characters, inside the
#: 32 agentirc allows.
THREAD_PREFIX = "gwen-ask-"
RULE_THREAD, RULE_REPLY_TO, RULE_FALLBACK = "thread", "reply_to", "fallback"
#: The "was it for me?" judge (:mod:`embodiment.mesh_judge`) chose the ask; rules 1-3
#: are the fallback when it cannot be asked (operator, 2026-10-31, review of #117).
RULE_JUDGED = "judged"

#: How long an ask stays open. Hours, not minutes: a peer agent answers when its own turn
#: comes round, and a two-hour-late answer must still land (marked late). 6 h covers a
#: working session; past it the ask is shown as expired, never dropped.
DEFAULT_EXPIRY_S = 6 * 3600.0
#: Cap on open asks at once: each is a promise to listen; unbounded asks would let a chatty
#: turn bury the operator's page and give a peer unbounded standing to start turns.
MAX_OPEN_ASKS = 8
#: Cap on expired/answered asks kept on disk (shown, never silently dropped before this).
MAX_KEPT_ASKS = 200
#: Rate cap on turns started by a mesh message: a looping peer must not drive Gwen's
#: model (and voice) at its own pace. 6 per 10 minutes is above any human-paced exchange.
MAX_MESH_TURNS = 6
MESH_TURN_WINDOW_S = 600.0
#: Asks allowed in one turn: one post per operator turn is the loop breaker.
MAX_ASKS_PER_TURN = 1
#: Caps on stored text, so the file stays bounded whatever a peer sends.
MAX_TEXT_CHARS = 2000
MAX_ANSWERS_PER_ASK = 20
#: How soon after an answer a plain line from the same sender in the same channel is
#: taken as that answer's next line (IRC sends a multi-line message one line at a time,
#: back to back). A judgement call, not a measurement (review of #117).
CONTINUATION_S = 5.0

OPEN, ANSWERED, EXPIRED = "open", "answered", "expired"
#: The post never reached the mesh (plan risk r8): closed at once, kept, never answered.
FAILED = "failed"

REFUSE_TURN_LIMIT = "ask-refused-one-per-turn"
REFUSE_MESH_TURN = "ask-refused-mesh-started-turn"
REFUSE_OPEN_CAP = "ask-refused-open-cap"
REFUSE_RATE = "mesh-turn-refused-rate"
REFUSE_SAVE = "ask-refused-save-failed"


@dataclass(frozen=True)
class Match:
    ask_id: str
    conversation_id: str
    ambiguous: bool
    late: bool
    rule: str = RULE_FALLBACK
    #: The ask had expired when this answer came; it still lands, marked (operator,
    #: 2026-10-31: "Yes. Via event"). Only exact matches (thread, reply-to) reach an
    #: expired ask; the nick-addressed fallback stays on open asks, so an ordinary mention
    #: long after an ask expired is a new conversation, not a stale answer.
    after_expiry: bool = False


def thread_name(ask_id: str) -> str:
    return f"{THREAD_PREFIX}{ask_id}"


#: The nick prefix agentirc reserves for the server's own notices.
SYSTEM_SENDER_PREFIX = "system-"


def _addresses(text: str, own_nick: str) -> bool:
    nick = re.escape(own_nick)
    return re.search(rf"(?<![\w-]){nick}(?![\w-])", text, re.IGNORECASE) is not None


def match_answer(
    asks: list[dict[str, Any]],
    own_nick: str,
    sender: str,
    channel: str,
    text: str,
    now: float,
    reply_to: Optional[str] = None,
    thread: Optional[str] = None,
) -> Optional[Match]:
    """The one matching rule (see the module docstring). ``None`` when nothing matches.

    A ``system-`` sender is the server (join notices, welcomes), never an agent answering:
    it matches nothing, not even in an ask's own thread (t19 live; review of #117)."""
    if sender.lower().startswith(SYSTEM_SENDER_PREFIX):
        return None
    open_asks = [a for a in asks if a.get("status") == OPEN and now < a["expires_at"]]
    # Exact matches also reach an ask that expired (or was already answered): a late
    # answer in the ask's own thread is still that ask's answer.
    exact_pool = [a for a in asks if a.get("status") in (OPEN, EXPIRED, ANSWERED)]
    chosen: Optional[dict[str, Any]] = None
    ambiguous = False
    rule = RULE_FALLBACK
    if thread:
        chosen = next((a for a in exact_pool if a.get("thread") == thread), None)
        rule = RULE_THREAD
    if chosen is None and reply_to:
        chosen = next((a for a in exact_pool if a.get("msgid") == reply_to), None)
        rule = RULE_REPLY_TO
    if chosen is None:
        rule = RULE_FALLBACK
        direct = channel.lower() == sender.lower()
        if not (direct or _addresses(text or "", own_nick)):
            return None
        same = [a for a in open_asks if a["channel"].lower() == channel.lower()]
        if not same:
            return None
        chosen = max(same, key=lambda a: a["posted_at"])
        ambiguous = len(same) > 1
    ended = chosen.get("turn_ended_at")
    after_expiry = chosen.get("status") == EXPIRED or now >= chosen["expires_at"]
    late = (ended is not None and now > ended) or after_expiry
    return Match(chosen["ask_id"], chosen["conversation_id"], ambiguous, late, rule, after_expiry)
