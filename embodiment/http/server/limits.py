"""The dashboard server's limits, deadlines and timeouts."""

from __future__ import annotations

from embodiment.daemon.text_turns import (
    MAX_CLIP_BYTES,
    MAX_TEXT_CHARS,
    SPEAK_DEADLINE_S,
    STT_DEADLINE_S,
)

#: The daemon's default port. A **judgement call**: high, fixed, and not a
#: port anything else on this rig listens on.
DEFAULT_PORT = 8823


#: Concurrent SSE streams. A **judgement call**: one operator with a couple of
#: browser tabs and a spare for a robot relay, bounded because each stream
#: costs a thread and a bus subscription.
DEFAULT_MAX_STREAMS = 8


#: Largest request body read. A **judgement call**: the biggest body any route
#: here accepts is ``{"muted": true}``.
DEFAULT_MAX_BODY_BYTES = 8192


#: How long an idle SSE thread blocks in ``Subscription.get`` before looking at
#: the stop flag again. Bounds shutdown latency, not throughput.
DEFAULT_STREAM_POLL_S = 0.5


#: How often an idle stream writes a ``:`` comment. A **judgement call**: far
#: under the 60 s that proxies and phones typically reap an idle connection at,
#: and cheap (one line).
DEFAULT_KEEPALIVE_S = 15.0


#: Per-connection socket timeout. A client that connects and sends nothing —
#: or stops reading mid-stream — releases its thread instead of pinning it.
DEFAULT_SOCKET_TIMEOUT_S = 30.0


#: How long a request waits for a control callable before giving up on it.
#: Derived from the quantity it bounds rather than picked round (``CLAUDE.md``
#: lesson 1): the bounded thing is a browser click on Start/Stop/Mute, so this
#: is the outer edge of "the page still feels like it answered". It does NOT
#: bound what the daemon does — a control that needs longer should return
#: promptly and report progress on the event stream.
DEFAULT_CONTROL_TIMEOUT_S = 5.0


#: Threads available to run control callables. A **judgement call**: four
#: controls exist and an operator clicks one at a time, so this is headroom,
#: not capacity.
DEFAULT_CONTROL_WORKERS = 4


#: How many control calls may be outstanding — running plus abandoned — before
#: new ones are refused. A timed-out callable cannot be killed (Python offers
#: no such thing), only abandoned, so without this bound a wedged control
#: would accumulate one leaked task per retry. A **judgement call**, sized at
#: twice the worker count.
MAX_CONTROL_INFLIGHT = 8


#: Threads available to the text routes (``/api/chat``, ``/api/speak``,
#: ``/api/clip``) — a pool of their OWN. One typed turn may hold a worker for
#: the chat bound (~65 s) and a clip for longer, so on the control pool four of
#: them would queue the privacy mute past its 5 s bound (review round d6). A
#: **judgement call**, the same headroom as the control pool: typed turns
#: serialise on the daemon's conversation anyway.
DEFAULT_TEXT_WORKERS = 4


#: How many text calls may be outstanding — running plus abandoned — before new
#: ones are refused with :data:`CONTROL_BUSY_CODE`. Same reasoning and the same
#: twice-the-workers sizing as :data:`MAX_CONTROL_INFLIGHT`, counted apart from it.
MAX_TEXT_INFLIGHT = 8


#: How long one chat turn waits for its recall before the first completion: the head
#: start (``recall_events.DEFAULT_HEAD_START_S``), which mirrors
#: ``embodiment.memory.DEFAULT_DEADLINE`` (0.25 s; a test pins the equality) - copied,
#: not imported, so this module does not load the memory layer. The recall itself runs
#: alongside the completion under the daemon's derived bound (t23,
#: ``daemon.app.derive_recall_deadline``, capped under one completion), so it adds
#: nothing serial past this.
CHAT_RECALL_S = 0.25


#: Bounds ONE ``senses`` completion. A **judgement call** on where the operator has
#: stopped waiting, now checked against a measurement: whole-completion time at
#: ``max_tokens`` 200 was median 3983 ms, p90 4337, max 5085 (n = 30, lapse l5 in
#: ``docs/live-test-results/2026-10-23-recall-gemma2.md``), so 30 s does not censor it.
CHAT_COMPLETION_S = 30.0


#: How many completions one chat request may cost: the turn's reply, plus the second one
#: t13 may add (a follow-up on a source). Sized for the larger.
CHAT_MAX_COMPLETIONS = 2


#: Added to every derived bound below: queueing on the control pool and the response
#: write. A **judgement call**.
CONTROL_SLACK_S = 5.0


#: Bounds ``/api/chat``: the recall, then every completion it may cost, then the slack
#: (0.25 + 2 * 30 + 5). The default 5 s control bound would 503 every real chat turn.
DEFAULT_CHAT_TIMEOUT_S = CHAT_RECALL_S + CHAT_MAX_COMPLETIONS * CHAT_COMPLETION_S + CONTROL_SLACK_S


#: Bounds ``/api/speak``: ``text_turns.speak_message`` stops synthesising at
#: ``SPEAK_DEADLINE_S`` and returns what it has; the request waits that plus the slack.
DEFAULT_SPEAK_TIMEOUT_S = SPEAK_DEADLINE_S + CONTROL_SLACK_S


#: Bounds ``/api/clip``: transcription (``STT_DEADLINE_S``), then the typed turn the
#: transcript runs as (the chat bound), then the slack.
DEFAULT_CLIP_TIMEOUT_S = STT_DEADLINE_S + DEFAULT_CHAT_TIMEOUT_S + CONTROL_SLACK_S


#: Bounds a JSON text body (chat, speak). ``MAX_TEXT_CHARS`` characters at the UTF-8
#: worst case of 4 bytes each, plus 1 KiB of JSON framing. The generic 8 KiB bound would
#: turn a 4000-character CJK message into a 413 instead of the text layer's own refusal.
TEXT_BODY_MAX_BYTES = MAX_TEXT_CHARS * 4 + 1024


#: The slowest uplink a clip upload is sized for: a phone on a poor day. A
#: **judgement call**, in bytes per second.
CLIP_UPLINK_FLOOR_BYTES_PER_S = 140_000


#: Bounds reading a clip body off the socket, in total. The per-recv socket timeout
#: (30 s) alone lets a client trickle ``MAX_CLIP_BYTES`` for hours. Derived: the byte
#: cap at the uplink floor (11 585 536 B / 140 KB/s = ~82.8 s; it was 120 s for 16 MiB).
CLIP_READ_DEADLINE_S = MAX_CLIP_BYTES / CLIP_UPLINK_FLOOR_BYTES_PER_S


#: Bounds ONE library catalog read (and a history read): the daemon's last listed
#: catalog, in memory. A **judgement call** on where a page load has stopped being one.
LIBRARY_READ_BOUND_S = 2.0


#: The library client's request deadline (``library.client.DEFAULT_DEADLINE``, and
#: ``library.retrieve.DEFAULT_DEADLINE``): copied, not imported, so this module does
#: not load the library.
LIBRARY_REQUEST_DEADLINE_S = 10.0


#: The daemon's bound on resolving one answer's reader anchors
#: (``daemon.app.LIBRARY_ANCHOR_BUDGET_S``), copied for the same reason.
LIBRARY_ANCHOR_BUDGET_S = 2.0


#: Bounds ONE reader read: the item's ``/text`` from the library (embodiment#107), one
#: GET under the client's request deadline. A longer body keeps arriving after the
#: route has answered 503, and the daemon's document cache serves the next open.
LIBRARY_ITEM_BOUND_S = LIBRARY_REQUEST_DEADLINE_S


#: Bounds ONE library search: one retrieve POST under the client's deadline, then the
#: hits' reader anchors under the daemon's anchor budget (embodiment#107).
LIBRARY_SEARCH_BOUND_S = LIBRARY_REQUEST_DEADLINE_S + LIBRARY_ANCHOR_BUDGET_S


#: Bounds ONE to-do read: the held library to-do lines reconciled with Gwen's marks;
#: sized to the search.
TODOS_READ_BOUND_S = 3.0


#: The request waits the callable's own bound plus the slack, never the 5 s control default.
DEFAULT_LIBRARY_TIMEOUT_S = LIBRARY_READ_BOUND_S + CONTROL_SLACK_S


DEFAULT_LIBRARY_ITEM_TIMEOUT_S = LIBRARY_ITEM_BOUND_S + CONTROL_SLACK_S


DEFAULT_LIBRARY_SEARCH_TIMEOUT_S = LIBRARY_SEARCH_BOUND_S + CONTROL_SLACK_S


DEFAULT_TODOS_TIMEOUT_S = TODOS_READ_BOUND_S + CONTROL_SLACK_S


#: The run routes: the lane's deadline (2 s) for each of up to two calls to the core, plus
#: the slack. **Chosen here**, not in the spec.
DEFAULT_RUNS_TIMEOUT_S = 2 * 2.0 + CONTROL_SLACK_S
