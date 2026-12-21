"""embodiment.daemon.history_constants — the vocabulary of the history pane: origins and stamps.

Moved out of ``embodiment.daemon.history`` unchanged; ``history`` re-exports every name.
"""

from __future__ import annotations

import string

#: The newest this many session logs are listed.
MAX_CONVERSATIONS = 60


#: At most this many turns of one conversation are returned (the newest kept).
MAX_TURNS = 400


#: A conversation's title: its first question, cut to this many characters.
TITLE_CHARS = 120


#: Turn roles the page shows; anything else in a log is left out.
ROLES = ("user", "assistant")


#: How each turn arrived, and what it is worth as evidence (operator, 2026-10-24;
#: deviation d7): "A recording is truth (that it happened, not its content). A
#: transcript is less so, as AI was doing the translation." The session log keeps
#: ``via`` on the operator's turns from d7 on; Gwen's turns are always generated.
VIA_TYPED = "typed"


VIA_SPOKEN = "spoken"


VIA_RECORDED = "recorded"


VIA_UPLOADED = "uploaded"


VIA_CLIP = "clip"


VIA_GENERATED = "generated"


#: An operator turn logged before d7, when the log did not say how it arrived.
VIA_UNKNOWN = "unknown"


#: Another agent's message over the Culture mesh (q6 = c): the speaker in an agent
#: conversation is that agent, not the operator.
VIA_MESH = "mesh"


#: An event a workflow relayed through the inlet (D5 t18): the first row of a conversation
#: it starts, and nobody's words but the daemon's own note about it. Never the operator's.
VIA_EVENT = "event"


#: One line per tag, carried in every export so a reader (culture-rules, the
#: library's later quality/coherence scoring) never has to guess what a tag means.
EVIDENCE = {
    VIA_TYPED: "verbatim: the operator's own words, as typed",
    VIA_SPOKEN: (
        "transcribed: the operator spoke to the room microphone; that it was said is a"
        " fact, the words are an AI transcription"
    ),
    VIA_RECORDED: (
        "transcribed: the operator recorded it on the page; that it was said is a fact,"
        " the words are an AI transcription; the audio itself is kept when the turn"
        " names a recording"
    ),
    VIA_UPLOADED: (
        "transcribed: an uploaded audio file; that the file was given is a fact, who"
        " speaks in it is not known, the words are an AI transcription; the file itself"
        " is kept when the turn names a recording"
    ),
    VIA_CLIP: "transcribed: an audio clip; the words are an AI transcription",
    VIA_GENERATED: (
        "generated: Gwen's reply; a record that she said it, not evidence that it is true"
    ),
    VIA_UNKNOWN: "unknown: logged before turns recorded how they arrived",
    VIA_MESH: (
        "relayed: another agent's message over the Culture mesh, as its nick reported it;"
        " a record that it was sent, not evidence of who sent it or that it is true"
    ),
    VIA_EVENT: (
        "relayed: an event a workflow relayed to Gwen; the row is the daemon's note that it"
        " arrived, not words of the operator and not the event's text, which is an arrival"
    ),
}


_USER_VIAS = frozenset(
    {VIA_TYPED, VIA_SPOKEN, VIA_RECORDED, VIA_UPLOADED, VIA_CLIP, VIA_MESH, VIA_EVENT}
)


#: The words the page may send for a clip (``X-Clip-Origin``).
_CLIP_ORIGINS = frozenset({VIA_RECORDED, VIA_UPLOADED})


#: Typed timestamps (d12, operator: "everything must be timestamp, and timestamp
#: needs type"), the vocabulary asked of events-cli (events-cli#15). ``by`` names
#: who asserts a time that is not the daemon's own clock (``client``: a claim).
STAMP_CREATED = "created"


STAMP_RECORDED = "recorded"


STAMP_WITNESSED = "witnessed"


STAMP_RECEIVED = "received"


STAMP_TRANSCRIBED = "transcribed"


STAMP_GENERATED = "generated"


STAMP_TYPES = frozenset(
    {
        STAMP_CREATED,
        STAMP_RECORDED,
        STAMP_WITNESSED,
        STAMP_RECEIVED,
        STAMP_TRANSCRIBED,
        STAMP_GENERATED,
    }
)


_STAMP_BY = frozenset({"client"})


#: A conversation is SETTLED when nothing has been said in it for this long (d7):
#: then it is announced once, and announced again only after it is continued.
SETTLE_AFTER_S = 1800.0


#: The file that remembers which settled states were announced (0600, beside the
#: session logs' directory, never inside it so it is never listed as a conversation).
SETTLED_NAME = "conversations-settled.json"


_ID_CHARS = frozenset(string.ascii_letters + string.digits + "-_.")


_MAX_ID_CHARS = 128


_SHA256_CHARS = frozenset("0123456789abcdef")


#: Gwen's reply in a turn the daemon started for an arrival (D5 t17), and the arrivals it
#: answered: on the assistant row of the session log, and on the turn the page reads.
STARTED_BY_FIELD = "started_by"


STARTED_BY_ARRIVAL = "arrival"


ARRIVAL_IDS_FIELD = "arrival_ids"


_MAX_ARRIVAL_IDS = 8


#: Gwen's correction after a reply that claimed a run action no tool performed (D5, the
#: run-claim check, ``embodiment/runs/claims.py``): on the assistant row of the session log,
#: on the ``reply`` bus event and on the turn the page reads, so the page draws it as a quiet
#: line under the reply it names (:data:`CORRECTS_FIELD`).
CORRECTION_FIELD = "correction"


CORRECTION_RUN_CLAIM = "run-claim"


#: An operator turn's reference (D5): minted when the turn starts, unique across restarts, on
#: Gwen's reply row, on the typed reply's ``reply`` event and chat result, and on a spoken
#: turn's ``transcript`` event of the operator's words.
TURN_REF_FIELD = "turn_ref"


#: On a correction's row and its ``reply`` event: the :data:`TURN_REF_FIELD` of the reply it
#: corrects. The page and history attach a correction by it, never by position.
CORRECTS_FIELD = "corrects"


_REF_CHARS = frozenset(string.ascii_letters + string.digits + "-_")


_MAX_REF_CHARS = 64
