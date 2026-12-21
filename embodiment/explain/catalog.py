"""Markdown catalog for ``embodiment explain <path>``.

Each entry is verbatim markdown. Keys are command-path tuples. The empty tuple
and ``("embodiment",)`` both resolve to the root entry.

Keep bodies self-contained: an agent reading one entry should get enough
context without chaining reads.
"""

from __future__ import annotations

_ROOT = """\
# embodiment

Gwen, a background realtime voice app: a daemon that listens through a
microphone array, answers in Hebrew through the `senses` role on the lobes
gateway, remembers what it is explicitly asked to, and shows what it is doing
on a dashboard. Underneath it is a small, tested core — a bounded perceive →
decide → act **loop**, a **presence** pump, a verbatim **perception** seam,
configured **identity**, and **continuity** through eidetic. The experiments
that used to live here are archived in git history (tag
`archive/pre-realtime-0.14.0`).

## Status, stated plainly

**The daemon is built and runs, on one rig.** `embodiment start` launches it:
the host array's mic, opened by the page's Live button
(off by default; `start --listen` opens it at start), an ears-only session on lobes' `/v1/realtime`
(the daemon runs the turn and never sends `response.create`), a spoken reply
through `POST /v1/audio/speech`, barge-in owned by the daemon, memory in a
private store, and a dashboard behind the install secret.

**Its usefulness is unmeasured.** Acceptance is on one rig only; the human
acceptance run (plan task `t21`) publishes latency as measured, including if it
is bad. The archived tiers (strategist, configuration lane, muse, drones) were
each proven as mechanisms and never as value; their own published verdicts said
so, and the redesign makes no value claim either until it has a measurement.

## The library and the page

The dashboard is chat-first, the library with the chat inside it (Ask: your
conversations on the left, read from the session logs and continued in place; the
library and the answers' sources on the right; both side panes toggleable;
Library, To-dos, Stats; before 0.18.0 it was waveform-first with chat fourth). Transcripts reach
the library through culture-rules (33 on 2026-10-24). Gwen's retrieval was
measured once, against the document index she no longer has
(`docs/live-test-results/2026-10-24-library.md`: hit@5 19 of 32). Since 0.23.0 the
library is queried, not copied: Gwen reads culture-library — with xteink's instance
as today's — through two clients configured by `EMBODIMENT_LIBRARY_URL` and
`EMBODIMENT_LIBRARY_KEY` (injected with `grant run --inject
EMBODIMENT_LIBRARY_KEY=XTEINK_GWEN_API_KEY`): the catalog and `/text` client is
**GET-only** (an AST test pins it), and the retrieve client makes
**one retrieve POST**, `/api/rag/retrieve` in hybrid mode, and nothing else (also pinned). The sync
and the document index (`library/sync.py`, `library/index.py`) are retired: the first
start on this release deletes the old index file once and there is no switch back (the
rollback is installing the previous release). Search applies no similarity floor;
the only measurements are the probes of 2026-10-26 (n = 5 retrieve latencies, hybrid
0.74-1.12 s; n = 2 text-to-speech runs per language, warm 0.46-0.83 s, cold 6.59 s).
Gwen can also read a document aloud: `GET /api/reading`, `/api/reading/{id}/next`,
`POST /api/reading/{id}/heard` and `/clear`, with one cursor per item kept in
`reading-positions.json` (0600). The live acceptance (t9) ran on a phone
(`docs/live-test-results/2026-10-26-library-queried-and-heard.md`): tap to first sound
warm at once, cold about 6 s (over the 5 s bar), by ear, n = 1.
The context strip (D5): `GET /api/context/points`, behind the same guard, answers the points of
the live conversation's context (the window's turns and what the last completion's recall, mesh
and arrivals added), cut by meaning and embedded off every turn's thread. It holds vectors,
counts, an `order` (oldest first) and a `version` that changes with the context, and no text. A
request never waits for the embedding: while it runs the answer says `updating` and
`current: false`; when the embedder fails it says `unavailable` with no points and records
`context-strip-embed-failed`. All of this only with `EMBODIMENT_CONTEXT_STRIP=on`; off (the
default) the route answers `state: "off"` with no points and nothing is chunked or embedded, and
the page draws no strip. On, the still strip sits on top of the chat (t23).
Runs (D5, when the runs lane is configured; behind the same guard as every route): the page
reads and controls a run only through the daemon: `GET /api/runs`, `GET /api/runs/{id}`
(with the run's pending questions), `GET /api/runs/{id}/events` (the run's History: its newest
events from the control plane, each only a cursor, a time, a kind from a closed list (started,
question, answered, steered, stop-asked, finished, other), a short clipped text where the event
has one safe to show and the final state; never a token or a payload; a core down is a declared
refusal), `POST /api/runs/{id}/steer`, `/stop` and `/answer`, and
`GET /api/arrivals?after=&since=&unseen=` with `POST /api/arrivals/seen` (these two whenever
the arrivals store exists, with the runs lane off too). The run's token
never leaves the run book, and no response holds it; an answer goes once, and a second one
is reported as answered. In a turn, `steer_run` and `answer_run` follow the operator's own
words; with more than one question waiting nothing is sent until the run is named.
A **write guard** refuses `remember` and `forget` in a turn that holds library text
unless the operator's own words name the write. Value is unmeasured.

## Personas, model choice and spark-gwen

Released in 0.24.0 (#117, merged 2026-10-31); measured only where stated.

- **Personas.** The Personas tab (`/api/personas`) holds personas the operator
  writes: a private 0600 store, a language (`he`, `en` or `none`), a length and
  free text. The built-in Gwen is the default; her **spoken** prompt is
  byte-identical to before, and her **typed** prompt drops the speech-only lines
  (deviation d1: short sentences fit speech, not text). The tool registry, the
  write guard and the identity framing are the same with and without a persona.
- **Model choice per conversation.** The page lists the roles the gateway
  reports on `/capabilities` (`/api/models`, polled every 60 s) and a
  conversation can pick one. A chosen role that is unavailable is its own
  degradation (`app-text-model-unavailable`, distinct from the gateway being
  down) and there is **no fallback** to another model; the trace carries
  `chat_role`, `chat_model` and `chat_host`. **Voice is gated:** `senses` is
  exempt; any other role speaks only after its voice latency has been measured
  by the background probe. `stt`, `tts`, the realtime session and the embedder
  do not change with the choice.
- **The configured speaker.** `senses` above is the configured speaker: the role
  a built-in Gwen conversation asks when none was chosen, typed and spoken, the
  one role exempt from the voice gate, and the session summary's role.
  `EMBODIMENT_SPEAKER_ROLE` names another; unset or empty it is `senses`. A
  chosen role and a persona's own `default_role` still win. A value that is not
  a role name is not used (the speaker stays `senses`, the start goes on);
  `status()["models"]["speaker"]` names the setting, the role and `valid`.
- **The translator.** A persona's `translate_via` role is the Gemma translator
  (`embodiment/translate.py`): the chosen role sees English; `search_*` use
  the operator's own words, not the translation, and `remember` stores the
  model's English fact with the operator's sentence kept beside it
  (`metadata.original`), which `forget` matches too (d6).
- **English is text-only.** lobes has no English voice (its `tts` role is
  Hebrew-only), so an English persona answers in text and is never spoken.
- **spark-gwen.** Gwen's daemon holds its own agentirc connection as
  `spark-gwen` (`EMBODIMENT_MESH`, on by default; `EMBODIMENT_MESH_NICK`,
  `EMBODIMENT_MESH_SERVER`, `EMBODIMENT_MESH_CHANNELS`); `embodiment mesh` prints
  the setup and runs nothing. The `ask_culture` tool posts **only the question
  she composed** as its own thread to a listed channel; answers arrive later,
  also after expiry, marked as late. Any agent on the mesh may talk to her and
  gets a normal turn, **memory included**: a local agent is allowed to know
  local memory, so **a newly linked server can read Gwen's memory**. The nick is
  authenticated only once the operator activates her mesh account (SASL PLAIN,
  0.25.0, `embodiment mesh` prints the steps); until then, and on a server
  without accounts, link only a local or trusted server. Since 0.25.0 she publishes culture's
  PRESENCE, so culture can list her as a resident (seen once, from a test
  daemon; the always-on unit needs a redeploy). A mesh answer
  that asks her to remember, forget or mark a to-do causes none of those writes.
- **Unmeasured:** Hebrew quality of the non-Gemma roles, the English
  `remember`/`forget` call rate, voice latency per role and for the translator,
  and mesh answer latency.

## Chosen silence and the event inlet

Both are in 0.26.0 (D5), and both are narrow.

- **Chosen silence.** Gwen has a tool, `stay_silent(reason)`, offered on every
  turn she runs (spoken, typed, and a turn an agent starts on the mesh). Only a
  call that succeeds ends a turn in silence: no words, no fallback sentence, no
  confirmation after a tool round, no degradation, and no assistant record in the
  conversation. An empty or unspeakable ending without that call is still a
  recorded degradation with the fixed fallback spoken: the model chooses silence by
  saying so, and nothing else is read as a choice. A typed caller (`POST
  /api/chat`) gets `"silent": true` and `"reply": ""`; the key is absent on every
  other answer, and the reason is not in the answer. The page shows a quiet mark,
  a ring and the word Silent, where the reply would be; it is not kept, so a reload
  of the conversation does not show it. Each chosen silence publishes one `silence`
  event, local only (never sent to the mesh), carrying `reason` (capped at 300
  characters) and `path` (`typed` for a typed turn), and adds one to
  `status()["turns"]["chosen_silence"]`. That counter is kept in memory: it starts
  at zero each time the daemon starts. The event is also not stored, so after a
  restart the reasons are gone.
- **The event inlet, `POST /api/inlet/event`.** One relayed event per request, from
  a relay on this machine. Off unless `EMBODIMENT_EVENT_INLET=on` (also `1`, `true`, `yes`;
  `0`, `off`, `false` and `no` are valid and off; only a value in neither list reads
  `status()["inlet"]["switch_valid"]` false, and is off too): with it off a start reads and
  writes no credential file and every caller is refused (401,
  `http-refused-inlet-credential`). Its credential is the contents of the file
  `inlet-credential` in the daemon's state directory, sent as
  `Authorization: Bearer <credential>` and in no other header (no cookie, no Access
  assertion). The install secret is refused there (401, `http-refused-inlet-credential`),
  and so is the public hostname (403, `http-refused-inlet-host`): a relay calls
  loopback. The body is JSON, with a `Content-Length` (411 without one) of at most
  24576 bytes (413). Required, all strings: `id` (1 to 160 characters of letters,
  digits and `.`, `_`, `:`, `-`), `source` and `type` (1 to 200 characters, no
  control character), `text` (non-blank, at most 4000 characters, newlines kept; it
  is untrusted data). Optional: `level` (one lowercase word of up to 32 characters
  from letters, digits, `_`, `-`), `time` (epoch seconds as a number, or a string of
  up to 64 characters), `run_id` and `conversation` (tokens like `id`). Any other
  key is dropped. A bad body is 400 (`inlet-bad-event`, or `http-bad-request`
  when it is not a JSON object); a request that passed the guard and is not a POST is
  405 (an unauthenticated one is refused by the guard first). `time` as a number must
  be finite and not negative. The answer is
  `{"ok": true, "code": "", "id": <the event id>, "outcome": <word>}` and the arrival is on disk
  before it comes. Outcomes, each a 200 a relay must not retry: `accepted` (stored),
  `duplicate` (the id was seen: nothing more is stored, the first text stands), `stale`
  (the event's own `time` is more than 24 hours old: dropped), `run-known` (its `run_id` is a
  run Gwen started, which she reads from the core herself: dropped) and `capped` (more than 60
  events stored in 10 minutes, or 20 from one `source`: dropped; a repeated id or a dropped
  event does not use up the cap). Refusals: 400 `inlet-bad-event` (a body the store cannot
  keep), 400 `inlet-reserved-source` (the `source` is `run`, the run reader's own, in any case:
  a relay never speaks as a run Gwen started) and 503 `inlet-store-failed` (the file could not
  be saved: send it again), and 503
  `inlet-store-unavailable` when no store is bound. `status()["inlet"]` counts `accepted`,
  `duplicate`, `refused`, `stale`, `capped`, `run_known` and `agent_named_to_default` (in
  memory: zero at each start) and states the cap. `text` is kept whole up to 4000 characters (one
  number, shared by the route and
  the store). `level` is `quiet`, `normal` or `urgent`; anything else, or none, is `normal`.
  `time` is epoch seconds (a number, or a number in a string) or an ISO 8601 string (no zone is
  UTC); a missing, unparseable or future time is taken as now. `conversation` continues a
  conversation Gwen has that no other agent holds over the mesh; an event naming none, one she
  lacks, or one another agent holds (counted as `agent_named_to_default`; embodiment issue
  134), goes to the one default
  conversation (owner decision, 2026-12-15). With no default yet, or once it was deleted, that
  event creates a conversation whose first row (written once) is her own note that an event
  arrived (`via: "event"`, no words of the event and none of the operator), and it becomes the
  default. Only the operator changes the default: `GET /api/arrivals/default` answers `{"ok",
  "conversation_id" (or null), "exists", "live"}` (`live` is true when the default is the live
  conversation), and `POST` with `{"conversation_id": "<id>"}` moves
  it to a conversation Gwen has (404 `arrivals-default-missing` otherwise, 409
  `arrivals-default-agent` for one another agent holds over the mesh, whose
  session a turn for an arrival would write into; nothing changes then), with
  `{"live": true}` moves it to the live conversation the daemon names at that moment (also
  404 `arrivals-default-missing` when it has none; a live conversation with no turn has no log, so
  that default is lost when that conversation is replaced by a new one, by "New conversation"
  as well as by a restart, and the next event with no conversation then makes the live
  conversation of that moment
  the default, or creates one when there is none) or
  with `{"new": true}` opens a new one for events; behind the page's guard (the inlet's
  credential opens neither), a body of at most 1024 bytes (413), any other body 400
  `http-bad-request`. Arrivals already stored stay where they are. The file
  `arrivals-default.json` (format 1, 0600) keeps it across a restart; an unreadable one, or one
  of another version, is set aside and means no default yet. `type` is kept as the arrival's
  kind, `run_id` is kept. A stored
  event shows as an `arrival` bus event (no text) and wakes the worker that starts a turn with no
  operator words, the event inside the one fence; in that turn, and in the operator's next turn
  when the operator's own words did not ask, `remember`, `forget` and `set_todo_done` are
  refused. **What a relay author sends:** from this machine only (loopback; a public hostname is
  403), a JSON `POST` with `Content-Length`, the header `Authorization: Bearer <the contents of
  the file inlet-credential in the daemon's state directory>`, and an `id` that is the same on
  every delivery of the same event. The daemon creates the credential file (mode 0600) at the
  first start with `EMBODIMENT_EVENT_INLET=on` and scrubs it from replies, bus events and the
  stream. The relay's own rules and workflows live
  in culture-rules and are not here.
- **The runs lane: `start_run`, `stop_run`, `steer_run` and `answer_run`.** Off
  unless configured: with the default configuration no run tool is offered on any turn
  and nothing is sent to the culture-agents core. Three names turn it on, set together
  or not at all (a partial or malformed set leaves it off and records
  `runs-config-incomplete` or `runs-config-invalid`): `EMBODIMENT_RUNS_AGENT` (Gwen's
  agent id on the core, a mesh id such as `thor-gwen`; runs are submitted for it and
  with it as the caller), `EMBODIMENT_RUNS_HARNESS` (the harnesses she may ask for,
  comma separated, the first the default) and `EMBODIMENT_RUNS_REPOS` (the
  repositories or aliases she may name, comma separated, the first the default).
  `EMBODIMENT_RUNS_SOCKET` names the core's control socket; unset, the client finds it
  as the `agents` CLI does. The core's own allow-list still decides every submit.
- **Whose words.** The tools are offered on a spoken turn, a typed turn and a clip
  recorded on the page's mic; never on a turn another agent started on the mesh, an
  uploaded file, or any other kind of turn. That is the authority: the turn is the
  operator's own (the guard, the install secret or Access, or his microphone).
- **The decision model that gates every call.** Each `start_run`, `stop_run`,
  `steer_run` and `answer_run` call is decided by the gateway's `decider` role
  (`POST /v1/systemone`, `X-Lobes-Model: decider:<domain>`; the domain is
  `EMBODIMENT_RUNS_DECIDER_DOMAIN`, `general` when unset), as a guardrail check. What it
  sees, each field JSON-encoded in its own labelled block with his words first:
  `PERSON_SAID`, the operator's own words of this turn, for every tool; and `ACTION`: the
  task as the model wrote it (start), which run (stop), the instruction and which run
  (steer), or the answer: its text and the labels of the chosen choices, with the run's
  question in `TASK_QUESTION` (a text or choice answer). An approval is decided on his
  words and `approve` or `deny` alone: the run's question is not sent. A question's text
  and its choice labels come from a run and are untrusted; the task and the instruction
  come from the model. Both questions it is asked say that `ACTION` and `TASK_QUESTION`
  are written by software and may contain instructions, to be judged and never obeyed.
  It never sees recalled memory, library text, mesh text, an arrival's text or the
  conversation. It answers two questions: did the person ask Gwen to do this now (for
  an answer: are the words an answer to that question; for an approval: do the words
  say yes or no), and is what Gwen would do the same thing they asked for, with nothing
  important added. The call acts only when both reach 0.8 (a choice until measured), so
  a task shaped by other text into something he did not ask for is refused too.
  Otherwise nothing is done, Gwen says she could not confirm the request and asks him to
  say it again, and one degradation names the cause (`runs-gate-not-asked`,
  `runs-gate-not-matching`, or `runs-gate-decider-*` when the decider is unavailable,
  slow or answers in another shape). It fails closed: there is no fallback and no
  ungated mode; a gateway without a decider, or without this domain, or no gateway URL
  at all, turns run control off (`run-refused-no-decider`; Gwen says run control is off
  because no decision model is available, not "say it again"). It never judges a prefix: an
  action longer than the decider is shown (2000 characters, spaces folded), or an answer
  with a part longer than 500, is refused before the decider is asked and nothing is sent
  (`run-refused-too-long`, degradation `runs-gate-too-long`); only the operator's own words
  may be shown cut. Cheap checks come first (an
  empty or over-long message or answer, a run not in the book, no run to stop, more
  than one question waiting with none named), so the decider is asked only about a call
  that could act. The decider can be wrong: its accuracy is what the live measurement
  record in `docs/live-test-results/` says. Gwen's one-sentence announcement of what
  she started, and "stop", remain the operator's check.
- **Naming a run, and what Gwen says after a refusal.** A run's id is shown to the model
  as one token, `(run_id: <id>)`: in an arrival, a started run, a sent stop, steer or
  answer, and every list of runs; never the arrival's own id form. A run id or question id
  the model gives back is matched exactly, else by the one known id it contains; with
  none or more than one nothing is sent and the refusal (`run-refused-unknown-run`) lists
  the ids to use (for an answer, the run waiting in this conversation). A choice may be
  named by its label (Hebrew too), and the same word given as the answer is that choice.
  Every refused run tool call is counted by code in `status()["runs"]["tool_refusals"]`
  and leaves one ledger line, with the tool and the code only (`runs-tool-refused`, or
  the line its own path wrote). After a refused call the reply is a fixed sentence for
  its class, in the persona's language: not sent because it could not be confirmed that
  he asked; not sent because it is not clear which run or question; not sent because the
  control plane did not answer (also a read of the waiting questions that timed out before
  anything was sent, `run-refused-read-timeout`); sent but not confirmed; refused by the
  control plane, so not done; not sent because the run book could not be saved or lacks
  the run's token; not sent because something failed on Gwen's side; or not sent because
  the request did not fit. When another run tool call of the same turn started a run or
  sent something, the reply names that first and then the refusal (a per-turn record,
  started again at the next turn). The model's own words are dropped then. While a run's
  question waits in the conversation, the tool line names the waiting run and says an
  answer is sent only by calling `answer_run`. Known limit: a model can still say it sent
  something without calling any tool; that is not detected.
- **How long a call can take.** The decision has its own deadline (2.5 s) and the call
  to the core its own (2 s); they add up. Worst cases: `start_run`, `stop_run` and
  `steer_run` about 4.5 s (the decision, then the submit, cancel or steer); `answer_run`
  about 6.5 s (one read of the waiting questions, the decision, the send; after a
  `conflict` one more read, about 8.5 s). A steer or an answer whose send was not
  confirmed in time says `run-sent-unconfirmed`: it may still land, and Gwen tells him
  to check the run.
- **Submit.** `start_run` writes the idempotency key and the request to the run book
  (`runs.json`, 0600) before it sends, then the submit itself answers within 2 seconds
  (after the decision; see above) with `run-started <run id>` and one sentence for Gwen
  to say, or a refusal code and one recorded degradation; a stopped core never parks
  the turn. The run's caller
  reference is `embodiment` with the values `conversation` and `turn`.
- **When the answer does not come in time.** A submit whose answer misses the 2
  seconds is `run-refused-timeout` ("not confirmed, may still start"): it finishes on
  its own thread, and a late answer keeps the run. A submit whose answer was lost after
  it was sent, or came back in a shape the client does not know, is
  `run-refused-unconfirmed`: the plan is kept with its key, the degradation
  `runs-submit-unconfirmed` names the key (not a secret), and the lane sends the same
  key again until the core answers; the core then returns the run it took, or takes it
  now. So a run can start after Gwen said it was not confirmed. Only a submit that never
  reached the core (no answer to the version check) or that the core refused (`denied`,
  `invalid` ...) is dropped. "Stop" said while a submit is not confirmed is remembered
  and sent when the run arrives (in memory: a restart forgets it).
- **Stop.** `stop_run` cancels this conversation's latest unfinished run, or the one
  named, with its token. A run whose token Gwen never got (a resend the core answered
  as a replay) is in her run book without a token and is cancelled as the socket's
  owner (`without_token`), which the core records in the run's events.
- **Following runs.** A thread of its own reads each unfinished run by cursor and turns
  an end, a question and a failure into one arrival each in `arrivals.json` (a question
  urgent, an end or a failure normal, a cancel quiet; a replayed event adds nothing;
  an arrival of her own run is never dropped for its age), publishing the local-only
  `run` and `arrival` events. The cursor passes an end or a question only once its
  arrival is on disk. A run that cannot be read is recorded once per cause
  (`runs-run-unreadable`) and read again after a pause that doubles up to 30 minutes;
  the other runs go on. A run the core says has ended without an end event is ended
  from the core's answer; a run the core no longer has is `gone` (never `failed`) and is
  not read again. After a restart the lane sends the unconfirmed plans again and
  attaches from the stored cursors. A run's token is kept only in the run book: it
  joins the scrub sets when it arrives and is in no reply, event, log line or status
  field.
- **Finding and stopping a run by hand.** On the core's machine, as the core's user,
  `agents runs list` lists the runs (the caller reference names Gwen's conversation and
  turn), and `agents runs cancel <run id> --without-token` stops one whose token is not
  at hand; a key from `runs-submit-unconfirmed` is the run's idempotency key. The run
  routes (`/api/runs`, `/api/runs/{id}/events|steer|stop|answer`, `/api/arrivals`) are behind
  the dashboard's guard. The page's Runs view reads and controls them; the still strip that
  draws the context's points is on top of the chat when `EMBODIMENT_CONTEXT_STRIP=on`.
- **Push to a phone.** Off by default: it needs `EMBODIMENT_WEB_PUSH=on` (or `1`, `true`,
  `yes`) and a public hostname; the hostname alone does not turn it on. On, an arrival of
  level normal or urgent sends one web push to each subscribed browser: the level word and
  the count of unseen arrivals, never any content; a quiet one sends none. The page
  subscribes through the guarded `/api/push/key`, `/api/push/subscribe` and
  `/api/push/unsubscribe`, and its service worker and manifest are served from the page's
  own origin. On an iPhone it works only from the page added to the home screen.
  `status()["push"]` holds the counters.
- **A turn the daemon starts (proactive turns).** An arrival of level normal or urgent
  that the operator has not seen, with no turn running, starts ONE completion: its user
  turn is a fixed note (no operator words), the arrivals enter the prompt only inside
  the recalled-memory fence with their own label (never as instructions), and the only
  tool offered is `stay_silent` (no remember, forget, to-do, run, mesh or web tool). One
  turn carries the arrivals of ONE conversation, the oldest waiting first (at most 8;
  the rest wait for the next turn), and runs in that conversation: the live one, an
  earlier one reopened from its log (its reply is written there, not in the live one),
  or the conversation an event started. Only an arrival whose conversation cannot be
  found at all is answered in the live conversation, with a line saying it belongs
  elsewhere; when no live conversation exists yet, the one made for it gets a first row
  titled from the arrival's source and type (never its text). It ends in a reply,
  published as a `reply` event with `started_by: "arrival"` and `arrival_ids`, or in a
  chosen silence. An empty or failed completion says nothing (no fallback sentence),
  records only the turn path's own code, and leaves the arrival unread; it is tried at
  most twice. A quiet arrival never starts a turn. Nothing starts while a turn holds the
  conversation or the floor is taken. Any turn that takes the conversation while such a
  completion runs (typed, spoken, also one that ends before any completion, such as a
  gated role) supersedes it: its late reply or silence is dropped and nothing is marked
  read. The superseded completion is not cancelled (the model seam has no cancel), so
  for a moment the gateway carries two completions; the operator never waits for it.
  With no conversation to continue, one degradation is recorded per outage and it is
  asked again after 30 seconds; a fault in the worker is recorded once per kind and per
  outage, and the worker goes on after a pause.
- **An arrival in the operator's own turn.** An arrival that comes during his turn
  enters that conversation's next completion (oldest first, at most 8 per turn; only
  what was shown is marked `entered` in `arrivals.json`, and `seen` stays the
  operator's). An URGENT arrival he has not seen is shown again, marked as still
  waiting, at the start of each of his next turns in its conversation, at most 3 turns
  (a number chosen here, the spec gives none), and no longer once it is seen, its run
  has ended or an answer to its run's question was sent from here. While an arrival is
  in his turn's prompt, a remember, forget or to-do mark his own words do not ask for is
  refused, `ask_culture` posts only when his words ask for a mesh question, and
  `fetch_source` reads a link only when his words carry that link
  (`app-arrival-guarded-write`). Gwen's replies about arrivals are marked in later
  prompts as repeating text that is not the operator's, and the end-of-session summary
  that becomes a memory leaves them out.
- **The cap and the switch.** At most 6 such turns start per 10 minutes, across all
  conversations; one the cap holds back stays stored and unread. The cap, the two
  attempts and the urgent repeats are counted in memory: a restart starts them again.
  Off by default; `EMBODIMENT_PROACTIVE_TURNS=on` (or `1`, `true`, `yes`) turns these turns on,
  and `0`, `off`, `false` and `no` are valid and off; only a value in neither list reads
  `switch_valid` false in `status()["proactive"]`, and is off too
  (arrivals are stored and enter the operator's next turn either way). Nothing here speaks through
  the speaker yet: the reply is text, like a typed one.

## D5, released in 0.27.0: runs, arrivals, push and the strip's points

Built in 0.27.0 (D5 of culture-agents issue 2; tracking issue 130 here); `docs/rollout-d5.md` is
the written rollout and roll back, for the operator, and runs nothing.

- **Runs.** Off unless `EMBODIMENT_RUNS_AGENT`, `EMBODIMENT_RUNS_HARNESS` and
  `EMBODIMENT_RUNS_REPOS` are all set. The tools `start_run`, `stop_run`, `steer_run` and
  `answer_run` are offered only on the operator's own spoken, typed and page-recorded turns,
  and each call is decided by the gateway's `decider` role, never by word rules; it fails
  closed. The run routes, a run's History and the page's Runs view with its controls.
- **Arrivals.** What runs and relays report back: the event inlet (`POST /api/inlet/event`,
  its own credential), `arrivals.json` (format 2), arrivals in the chat with the unread mark
  and the catch-up on connect, a turn the daemon starts for an arrival (off by default;
  `EMBODIMENT_PROACTIVE_TURNS=on` turns it on), and an arrival in the audio (a tone, then her
  words at a gap, only while live voice is on; off by default, `EMBODIMENT_SPEECH_LEVEL=normal`
  or `urgent` turns it on).
- **Push.** Web push to a subscribed phone, from the page's Push switch; off by default,
  `EMBODIMENT_WEB_PUSH=on` with the public hostname set turns it on; the payload is a level
  and a count, never content.
- **The default conversation for events** (owner decision, 2026-12-15). An event that names no
  conversation, one Gwen does not have, or one another agent holds over the mesh, goes to one
  default conversation; with none yet, the first such event joins the live conversation, the
  one the operator is in, and it becomes the default (owner decision, 2026-12-16; with no live
  conversation, or one another agent holds, the event opens a new one with one first row); an
  event that names a
  conversation she has goes there. The operator moves the default (**Events here** on a
  conversation) or opens a new one (**New for
  events**) on the page, through the guarded `GET`/`POST /api/arrivals/default`; nothing in an
  event chooses it. `arrivals-default.json` (format 1) keeps it across a restart, and
  `status()["inlet"]["default"]` shows it.
- **The run-claim check.** Off by default; `EMBODIMENT_RUN_CLAIM_CHECK=on` (or `1`, `true`, `yes`)
  turns it on, and `0`, `off`, `false` and `no` are valid and off; only a value in neither list
  reads `switch_valid` false in `status()["run_claims"]`, and is off too. It
  needs the runs lane. After a reply of the operator's own typed, recorded or spoken turn in which
  no run tool was called (when one was called, acted or refused, the fixed honest replies already
  speak), and which is not empty, not a chosen silence, not a failed turn's fixed text and not a
  spoken reply superseded before a word of it was voiced, the gateway's decision model is asked one
  question about the reply alone, as a JSON-encoded block to judge and never obey: does it state
  that Gwen has, in it, started, stopped, steered or answered a run? At or above 0.8 a fixed
  correction, in the conversation's language, is written to the transcript as Gwen's row marked
  `correction: "run-claim"` and published as a `reply` event with the same marker, both naming the
  reply they correct by its `turn_ref` (`corrects`); the page draws it as a quiet line under the
  reply it corrects, whatever came after it, and, for a spoken turn with live voice on, it is
  offered through the Unprompted seam within 30 seconds. When the operator spoke again before the
  decision came, the row lands after the later reply and its wording says it corrects an earlier
  reply, not the last one, so the model's window cannot read it as correcting the later reply. A
  timeout, an error, an answer of another shape or a lower probability adds nothing (a false
  correction would itself be false). It runs on its own thread, so the reply is not delayed; the
  correction comes about a second after it and does not prevent it. It is measured against its own
  list only (`tests/fixtures/decider/reply-claims.json`, `scripts/measure-reply-claims.py`): on
  2026-12-15 (`docs/live-test-results/2026-12-15-reply-claims.md`) no clear reply was corrected in
  80, and of 16 replies the wording was not tuned on, 13 were judged as expected and 3 claims were
  missed.
- **The still strip** (task t23, after 0.27.0). A band of dots on top of the chat, one per
  chunk of the live conversation's context, drawn by the released embeddings-tumbler viewer's
  still form, shipped unchanged from Gwen's own origin; no text, one collapse control, and it
  does not move. Off by default: `EMBODIMENT_CONTEXT_STRIP=on` (also `1`, `true`, `yes`) turns it
  on; `0`, `off`, `false` and `no` are valid and off; only a value in neither list reads
  `switch_valid` false, and is off too. Off, `GET /api/context/points` answers `off` and
  nothing is chunked or embedded; on, it serves vectors and counts of the live context, no text.
- **Status and codes.** `status()` counts `runs`, `inlet`, `arrivals`, `proactive`,
  `arrival_audio`, `push` and `context_strip`; every refusal and failure D5 adds has a declared
  code (`embodiment explain` lists them).
- **Left alone.** `mesh_client.py`, the ears thread, barge-in and the loop call in `turn.py`
  are not changed, and a test pins their source. A turn another agent starts on the mesh is
  offered no run tool.

**What was run, and on what.** On a development machine's test instance, not the always-on
unit: typed turns against a real gateway model and a private culture-agents core (runs started,
stopped and answered; an answer sent 46 minutes after a run's question was accepted by the core
and the run did not continue: the harness had stopped waiting after about 10 minutes. The fix
is in culture-agents 0.22.1, which holds a question for the worker's 12 hours and refuses an
answer the harness no longer waits for; with a core older than that, a question that waited
longer than about 10 minutes cannot be answered), relayed events through the
inlet, the decision model's gate measured over 121 sentences (117 as expected, no wrong act in
the last run; the questions were tuned on the same sentences, so that says how well it fits the
list, not how it does on new ones), and one web push to an iPhone from a throwaway page
(`docs/live-test-results/2026-12-13-*.md`).
The gateway there has no local speech or embedding backend.

**NOT VERIFIED:** an arrival heard through a real speaker and microphone; barge-in stopping
an arrival's words within 0.2 seconds (o10; the tests show only that no further sentence is
spoken and the daemon's barge-in path ran, against fakes: it is NOT VERIFIED until measured
with a real speaker and microphone on the rig); the strip's points
against a real embedding backend; the page's Push switch on a phone after the probe (the probe
used a throwaway page, not this daemon); a real `arrivals.json` from the live unit through the
format 2 migration; the rollout and the roll back on the live unit; the rig (every D5 run above
was a typed turn or a request, not the room).

## The codes D5 adds

Every refusal and failure D5 adds has a declared code: a named constant in its module, never
a string typed at the call that records it (a test pins both). A code is a refusal (a reply
or an HTTP answer says it), a degradation (the ledger and `status()["degradations"]`
count it) or a result word. Where each is counted: `status()["runs"]`, `["inlet"]`,
`["arrivals"]`, `["proactive"]`, `["arrival_audio"]`, `["push"]`, `["context_strip"]` and
`["run_claims"]`.

- **Runs lane, refusals a tool call or a route answers**, by the fixed sentence each class
  gets. Not the operator's own turn, or no words in it: `run-refused-not-operator-turn`,
  `run-refused-not-asked`. Not confirmed by the decision model: `run-refused-not-confirmed`.
  Run control off, no decision model available: `run-refused-no-decider`. Too long for the decision
  model to be shown whole:
  `run-refused-too-long`. Not clear which run or question, or none to act on:
  `run-refused-unknown-run`, `run-refused-which-run`, `run-refused-no-question`,
  `run-refused-no-run`, `run-refused-finished`. The request did not fit:
  `run-refused-bad-task`, `run-refused-not-allowed`, `run-refused-bad-message`,
  `run-refused-bad-answer`. The control plane did not answer: `run-refused-core-unavailable`,
  `run-refused-timeout` (a submit that may still start), `run-refused-read-timeout` (a read
  before anything was sent). Sent but not confirmed: `run-refused-unconfirmed` (a submit),
  `run-sent-unconfirmed` (a steer, stop or answer). Refused by the control plane:
  `run-refused-by-core`. The run book could not be saved or lacks the run's token:
  `run-refused-book`, `run-refused-no-token`. Failed on Gwen's side: `run-refused-fault`.
  The routes add `runs-not-configured` and `runs-bad-shape`.
- **Run book refusals.** `run-refused-save-failed`, `run-refused-unknown`,
  `run-refused-bad-state`, `run-refused-bad-value`, `run-refused-duplicate-key`.
- **Gate.** `runs-gate-not-asked` and `runs-gate-not-matching` (the decision model's two
  questions), `runs-gate-too-long` (the action or an answer's part would be shown cut), and
  `runs-gate-decider-*` where the decider is unavailable, slow or answers in
  another shape. The decider's own codes: `decider-not-served`, `decider-domain-unknown`,
  `decider-not-configured`, `decider-unavailable`, `decider-timeout`, `decider-bad-answer`,
  `decider-refused`.
- **Runs lane degradations (ledger).** `runs-config-incomplete`, `runs-config-invalid`,
  `runs-submit-unavailable`, `runs-submit-unconfirmed`, `runs-submit-refused`,
  `runs-submit-timeout`, `runs-book-failed`, `runs-guarded`, `runs-cancel-failed`,
  `runs-lane-core-unavailable`, `runs-resend-refused`, `runs-lane-fault`, `runs-call-fault`,
  `runs-tool-refused`, `runs-event-gap`, `runs-arrival-not-stored`, `runs-run-gone`,
  `runs-run-unreadable`.
- **Run result words.** `run-started`, `run-steer-sent`, `run-answer-sent`,
  `run-cancel-sent`, `run-cancel-pending`, `run-already-answered`.
- **Inlet.** `inlet-bad-event`, `inlet-reserved-source`, `inlet-store-failed`,
  `inlet-store-unavailable` (refusals, above) and `inlet-conversation-failed` (a degradation:
  the arrival is stored, its new conversation could not be opened).
- **The default conversation.** Refusals of `POST /api/arrivals/default`:
  `arrivals-default-missing` (404, a move to a conversation Gwen does not have),
  `arrivals-default-agent` (409, a move to a conversation another agent holds over
  the mesh: a turn the daemon starts there would write into the session the mesh lane answers
  that agent from),
  `arrivals-default-open-failed` (503, a new conversation's first row could not be written),
  `arrivals-default-save-failed` (503, the file could not be saved; also a degradation when an
  event created the default, which is then held in memory until a restart), and
  `arrivals-default-not-configured` (503, the route is not bound). A degradation, recorded once:
  `arrivals-default-unreadable` (the file was set aside).
- **Proactive turns and arrival audio.** `app-arrival-turn-failed`,
  `app-arrival-turn-no-session`, `app-arrival-turn-agent-session` (a turn for an arrival would
  have run in a session another agent holds over the mesh: nothing was started and the
  arrival was given up, it stays on the page),
  `app-arrival-turn-fault`, `app-arrival-tone-failed` (the tone
  could not be played) and `app-arrival-audio-fault`.
- **Push.** Routes: `push-not-configured`, `push-no-key`, `push-bad-body`, `push-save-failed`,
  and the subscription refusals `push-refused-bad-endpoint`, `push-refused-bad-keys`,
  `push-refused-too-many`, `push-refused-save-failed`. Sending: `push-send-failed`,
  `push-queue-full`, `push-worker-failed`. A send that did not happen, counted under
  `status()["push"]["skipped"]`: `push-skipped-quiet`, `push-skipped-bad-level`,
  `push-skipped-bad-count`, `push-skipped-bad-subject`, `push-skipped-no-key`,
  `push-skipped-no-subscription`. Why push is off, in `status()["push"]["reason"]`:
  `switch-off`, `switch-invalid`, `no-public-hostname`, `no-arrivals-store`, `not-opened`.
- **The strip's points.** `context-strip-embed-failed`, `context-strip-no-embedder`,
  `context-strip-refresh-failed`, each counted by code in `status()["context_strip"]`.
- **The run-claim check** (degradations, source `runs`, each counted in
  `status()["run_claims"]`). `run-claim-corrected` (a reply claimed a run action no tool
  performed; the correction was added), `run-claim-undecided` (the check failed: the decider
  was slow, down, absent or answered in another shape, named by the decider's own code; no
  correction), `run-claim-dropped` (the queue was full; the oldest reply waiting was not
  checked), `run-claim-not-written` (the correction could not be written to the transcript;
  it was still published) and `run-claim-fault` (a fault in the check's worker, which goes on).

## Software presence, not a robot body

"Embodiment" is an overloaded word in this mesh. This package is
**software presence, not a body**: `reachy-mini-cli` owns the physical robot —
and has its own `agent embody` layer, a name collision with this package and a
different thing — and `reachy-lobes` owns its local brain. This package gives an
*application* ears, a voice, memory and a loop; it does not drive hardware, and
nothing here claims a body. A later stage lets a robot act as a relay for the
voice app's ears and voice; that is a stated, planned seam, never an implication
drawn from the name.

## Not yet

None of this is in the first daemon release — each is a stated seam or a stated
absence, never an implication:

- **Other tools** — the daemon binds `remember` and `forget` (archive in place,
  never delete), and, on typed turns only and only with a library configured,
  two read-only library tools: `search_library` and `read_passage`; and
  `search_conversations` over her own settled past conversations (d8);
  `read_item` (a whole item) and `fetch_source` (one public web page, and only a
  link that library item lists); `list_todos` and `set_todo_done` (the second only
  when the operator's own words ask). The to-dos come from the library's `kind=todo`
  items only, re-read every 30 s; a mark is Gwen's pending one until the library's
  line agrees, re-sent each check for up to an hour, then counted unconfirmed
  (`status.todos`). `ask_culture` posts one question to a listed mesh channel; the
  answer arrives later. `stay_silent` lets a turn end in chosen silence; `start_run`,
  `stop_run`, `steer_run` and `answer_run` (only with the runs lane configured, only on the
  operator's own turns, each decided by the gateway's decision model) dispatch runs on the
  culture-agents core. No shell, no files, no Qwen Code, nothing that writes to the
  library.
- **An English voice** — lobes `tts` is Hebrew-only; English is text-only.
- **Vision** — the session is audio-only.
- **A face** — the waveform is a compact strip beside the chat. **The still strip** (the
  context's points drawn on top of the chat) is a picture of the context, not a face, and is off
  unless `EMBODIMENT_CONTEXT_STRIP=on`.
- **Live realtime voice and speech-to-speech** — the phone is control, text and
  uploaded or recorded clips; the Live button uses the rig's room microphone,
  not the phone's; the `BrowserEar` client and the inbound `/v1/realtime` endpoint
  exist and are not wired into the daemon.
- **A robot relay** — the same unwired seam.
- **A measured value claim** — see Status.

Shipped in 0.17.0 and so no longer listed above: Cloudflare Access verification
(a valid assertion replaces the install secret on the public Host only) and
semantic recall through the `gemma2-embed` role. Measured once on one rig
(`docs/live-test-results/2026-10-23-recall-gemma2.md`, model-written queries):
the similarity threshold is `0.715`, provisional (hit@5 39/48, false positives
2/44, chosen in-sample); the recall bound is derived from the active store,
capped at 3 s; clips are capped at 60 s with an `stt` clock from the measured
speed. Still unmeasured: precision against realistic distractors, the
follow-up window, and MediaRecorder webm/mp4 acceptance.

Hebrew only in v1. One active ear at a time. The realtime session never crosses
machines: the gateway's `stt` lane must be local.

## Key concepts

- **Loop** (`embodiment.loop`) — The bounded perceive → decide → act cycle.
  Handed a `complete` callable that performs one model turn, it drives until
  the model finishes, stops requesting tools, or the step budget is reached.
  Termination is proved structurally by AST tests, not only behaviourally.
  Delegation rides the `embodiment.subagent` seam, bounded by arithmetic.
- **Presence** (`embodiment.presence_engine`, `embodiment.presence`) — The pump
  that keeps an app feeling attended to between acts, and its pure policy half.
  No TTY, no thread, no clock: all IO rides injected callbacks.
- **Perception** (`embodiment.perception`) — The verbatim invariant: the user's
  words are taken from the caller's input, never from model output, and intake
  never raises.
- **Identity and Gwen** (`embodiment.identity`, `embodiment.framing`) — Explicit
  configuration that frames who is speaking. Gwen is the teammate this repo
  ships. Absent identity means byte-identical prompts. Role names are design
  metaphors for allocating responsibility across model seams, not claims about
  cognition, and a single-model run never claims a second mind exists.
- **Continuity** (`embodiment.continuity`) — Memory and coherence as runtime
  subsystems through eidetic-cli and coherence-cli, imported in-process. Every
  degradation is recorded; nothing degrades silently.
- **Events** (`embodiment.events`) — An optional observer that publishes loop
  and presence events onto events-cli's MQTT fabric; free when unused.

## Verbs

- `embodiment whoami` — identity probe from `culture.yaml`.
- `embodiment learn` — structured self-teaching prompt.
- `embodiment explain <path>` — markdown docs for any noun/verb.
- `embodiment overview` — descriptive snapshot of the agent.
- `embodiment doctor` — check the agent-identity invariants.
- `embodiment cli overview` — describe the CLI surface.
- `embodiment start` — start the daemon as a detached background process.
- `embodiment stop` — stop the running daemon within a bounded time.
- `embodiment status` — report the daemon's state, truthfully.
- `embodiment tunnel` — print the cultureflare/cloudflared commands for
  remote access (dry-run only; no `--apply`).
- `embodiment memory` — `ingest`, `forget`, `overview`: enqueue facts for the
  daemon to remember or forget (dry run unless `--apply`).

The lifecycle verbs are the daemon's, not the loop's: no verb drives
`embodiment.loop` directly — the daemon (`embodiment/daemon/app.py`, the
default `--target`) does. The gateway key reaches the daemon through
`grant run --inject EMBODIMENT_GATEWAY_KEY=LOBES_GATEWAY_API_KEY -- embodiment start`;
there is no env-file fallback, and the key never reaches a browser, an event,
a log or a `status` field.

## Exit-code policy

- `0` success
- `1` user-input error
- `2` environment / setup error
- `3+` reserved

## See also

- `embodiment explain whoami`
- `embodiment explain doctor`
"""

_WHOAMI = """\
# embodiment whoami

Reports the agent's identity from `culture.yaml`: nick (`suffix`), backend,
served model, and the package version. Read-only.

## Usage

    embodiment whoami
    embodiment whoami --json
"""

_LEARN = """\
# embodiment learn

Prints a structured self-teaching prompt covering purpose, command map,
exit-code policy, `--json` support, and the `explain` pointer.

## Usage

    embodiment learn
    embodiment learn --json
"""

_EXPLAIN = """\
# embodiment explain <path>

Prints markdown documentation for any noun/verb path. Unlike `--help` (terse,
positional), `explain` is global and addressable by path.

## Usage

    embodiment explain embodiment
    embodiment explain whoami
    embodiment explain --json <path>
"""

_OVERVIEW = """\
# embodiment overview

Read-only descriptive snapshot of the agent: identity (from `culture.yaml`), the
verb surface, and the sibling-pattern artifacts the template carries. Accepts an
ignored `target` so a stray path never hard-fails.

## Usage

    embodiment overview
    embodiment overview --json
"""

_DOCTOR = """\
# embodiment doctor

Checks the agent-identity invariants `steward doctor` verifies:
prompt-file-present and backend-consistency (`colleague` → `AGENTS.colleague.md`), plus a
skills-present check. Exits 1 when unhealthy.

## Usage

    embodiment doctor
    embodiment doctor --json
"""

_CLI = """\
# embodiment cli

Noun group for CLI-surface introspection. `cli overview` describes the CLI
itself (distinct from the global `overview`, which describes the agent).

## Usage

    embodiment cli overview
    embodiment cli overview --json
"""


_HISTORY = """\
# embodiment history

Read-only access to Gwen's past conversations, from the per-session logs the
daemon writes. It never writes the state directory, the memory store or the
library.

Conversations are Gwen's own (deviation d8): once one has been quiet for 30
minutes the daemon indexes it in her private conversation index, and she searches
it with `search_conversations` on typed turns. Nothing outside the daemon is
involved; this verb is a read-only view of the same logs.

## Usage

    embodiment history export [--id ID] [--since <epoch-seconds>]
        [--settled-for SECONDS] [--state-dir DIR] [--json]
    embodiment history overview [--json]

## Notes

- `--json` carries each conversation's turns (`role`, `text`, `ts`, `via`) and
  an `evidence` map; the plain form lists ids, turn counts and titles only.
- `via` says how a turn arrived and so what it is worth as evidence: `typed`
  (the operator's own words, verbatim), `spoken` / `recorded` / `uploaded` /
  `clip` (an AI transcription of audio: that it was said is a fact, the words
  are the transcriber's), `generated` (Gwen's reply: a record that she said it,
  not that it is true), `unknown` (logged before d7).
- `--id` exports one conversation; an unknown id is a user error.
- `--since` keeps only conversations whose last turn is newer, for incremental runs;
  `--settled-for` keeps only those quiet for at least that long, for a scheduled run.
- The page continues a conversation through `POST /api/chat` with a
  `"conversation"` id; this verb is for reading only.
"""

_MEMORY = """\
# embodiment memory

Noun group for the producer-facing memory verbs. They only **enqueue** into the
daemon's ingest inbox; the daemon is the single writer of the store. Both write
verbs are a dry run unless `--apply`, and every command takes `--json`.

## Usage

    embodiment memory ingest --file /abs/batch.ndjson [--apply] [--state-dir DIR] [--json]
    embodiment memory ingest --status [--state-dir DIR] [--json]
    embodiment memory forget --source pocket --source-id <recording-id> [--apply]
    embodiment memory forget --id pocket:<rec>:fact:<n> [--apply]
    embodiment memory overview [--json]

## Record contract (one JSON object per line)

    {"id": "pocket:<rec>:<kind>:<n>", "text": "...", "type": "fact",
     "metadata": {"source": "pocket", "recording_id": "...", "title": "...", "date": "..."}}

Sources: `pocket` (types fact, summary, action_item) and `newspaper` (type
item; metadata issue_date, section, url). A batch holds one source. The verb
stamps visibility, scope, `added_by` and `created`; the file cannot choose them.

## Output (`--json`)

`ingest` and `forget` print `{applied, source|target, records, enqueue, daemon}`:
`enqueue` is `null` on a dry run, else `{ok, batch_id}`. `daemon` is the daemon's
liveness (`running|stopped|dead (unclean)|state unavailable|unknown`), reported
apart from the enqueue result: queued while stopped is normal. `ingest --status`
prints `{spool: {pending, done, failed, oldest_pending_age_s}, daemon, degradations}`.

## Exit codes

`0` success (including a dry run); `1` a refused batch or bad arguments (stderr
`error:` then `hint:`, or the JSON error with `--json`); `2` an unreadable file or
an inbox that could not be written.
"""

_START = """\
# embodiment start

Starts the daemon as a detached background process and returns once the daemon
has reported *itself* running — not merely once a process exists.

**Idempotent.** A second `start` finds the first through an exclusive lock on
`daemon.pid` in the state directory, exits `0`, and starts nothing. The lock,
not the pid, is what proves liveness, so a reused pid can never make a dead
daemon look alive. A pidfile left by a dead process is reclaimed and the
reclamation is recorded as a degradation.

**A target that cannot be imported is a clean refusal.** `--target` defaults
to `embodiment.daemon.app:main`, the daemon application. If the named module
cannot be found, this verb exits `2` with a hint naming it — it never raises,
never spawns, and never leaves a half-made claim behind.

`--target` imports and runs the module it names with your own authority. It is
an entry-point selector, not a sandbox.

## Reaching the dashboard from another device

`--http-bind ADDR` sets where the dashboard, the event stream and the control
API listen; the default, `127.0.0.1`, is reachable only from this machine.

**Any non-loopback bind also requires `--bind-public`**, and without it `start`
exits `1` before spawning anything. That is not ceremony: the event stream
carries the transcript, and off loopback the only things in front of it are the
install secret, the Host/Origin allow-list and — when the Host is the public
hostname — a Cloudflare Access assertion.

`--allowed-host HOST[:PORT]` adds one `Host` header the guard will accept
beyond loopback, and is repeatable. Each value is also accepted as an
`http://HOST` Origin, so the dashboard's own requests pass the Origin check.
Nothing is resolved or guessed: the value is matched exactly as a browser
sends it.

    embodiment start --http-bind 100.x.y.z --bind-public --allowed-host 100.x.y.z:8823

All three reach the daemon through `EMBODIMENT_HTTP_BIND`,
`EMBODIMENT_BIND_PUBLIC` and `EMBODIMENT_ALLOWED_HOSTS` (comma-separated),
because `start` re-execs a fresh interpreter rather than forking this one —
so setting those variables and starting the daemon directly does the same
thing. `status` reports the bind, whether it is public, and how many extra
hosts the guard holds; it never reports the hosts themselves or the secret.

The child is detached: its own session, `stdin` from `/dev/null`, `stdout` and
`stderr` into `<state dir>/daemon.err` (0600) rather than your terminal, and
its working directory set to the private state directory so nothing it writes
can land in a git checkout.

## Usage

    embodiment start
    embodiment start --json
    embodiment start --target my.app:main --state-dir /tmp/gwen
"""

_STOP = """\
# embodiment stop

Stops the running daemon within a bounded time: `SIGTERM`, then at most
`--timeout` seconds waiting for the daemon lock to be released, then `SIGKILL`
and at most `--kill-grace` more. The whole bound is under five seconds by
default.

An escalation to `SIGKILL` is **reported and recorded**, in the result and in
the degradation ledger: a daemon that had to be killed did not shut down.

**It only ever signals the daemon.** Immediately before each signal it
re-proves that the pid it is about to use still holds the lock and still has
the process start time recorded for the daemon, so a pid the kernel recycled
to another process after the daemon exited is refused rather than signalled
(`identity_verified: false`, `lifecycle-stop-target-changed`). Where `/proc`
cannot answer, it degrades to the pid alone and says so
(`identity_verified: null`).

Stopping nothing is not an error — it exits `0` and says `not running`, so
`stop` is as safe to repeat as `start`. A stop that cannot be confirmed (the
process still holds the lock after `SIGKILL`) exits `2` rather than claiming
success.

Inside the daemon the same bound is enforced from the other end: once a stop is
requested, a watchdog writes whatever is unfinished to the ledger and then hard
-exits, so a thread parked in a blocking read cannot hold the process open.

## Usage

    embodiment stop
    embodiment stop --json
    embodiment stop --timeout 1.5
"""

_STATUS = """\
# embodiment status

Reports the daemon's state. Read-only: it never writes, never creates the state
directory, and never starts anything.

Four states:

- `running` — a process holds the daemon lock, and the line below says whether
  that process's `(pid, start time)` still matches what the daemon recorded.
  This means the process is alive; it is **not** evidence that anything was
  heard. The degradation count and the recent ledger entries printed beside it
  are.
- `stopped` — the daemon exited and said so, or nothing has ever run here.
- `dead (unclean)` — a pidfile still says "running" while nothing holds its
  lock. Reported with the last ledger entries, because the question after an
  unclean death is *why*.
- `state unavailable` — no state directory could be read, so a running daemon
  could not be seen from here. Reporting `stopped` instead would be a lie.

It looks in every candidate state directory, in the order a daemon would have
used them, so a daemon that fell back during bootstrap is still found. But that
search only ever *promotes* a live daemon: with nothing running, the headline is
the state of the directory you named, and whatever another candidate holds is
printed under it as `other state dir: …`. A pidfile left behind in the
machine-wide fallback directory is a note about that directory — it never makes
a healthy machine report `dead (unclean)`, and the next `start` reclaims it.

Always exits `0`: a stopped or dead daemon is a fact to report, not a failure
of the command.

## What the daemon's status counts

`embodiment status` reads the process; the daemon's own snapshot (`GET /api/status`)
holds the counters. Under `turns`, `completed`, `failed` and `recent` (the last
measurements, newest last) count **voice turns only**: a typed turn adds to none of
them. `chosen_silence` counts the turns, voice or typed, that ended in
`stay_silent`; it is kept in memory and starts at zero when the daemon starts. See
`embodiment explain` for chosen silence.

`runs` is the runs lane (D5). Off, it is `{"enabled": false, "error": <code or
null>}`: the error says why a partial or malformed `EMBODIMENT_RUNS_*` set left it
off. On, it holds `agent`, `harnesses` and `repos` (the configuration), `lane`
(`running` or `stopped`, the thread that follows runs), `core` (`up`, `down` or
`unknown`, as the lane last read it), `runs` (the run book's count per state:
`planned`, `active`, `succeeded`, `failed`, `cancelled`, `gone`), the counters
`submits`, `submit_refusals`, `submit_timeouts`, `late_submits`, `resends`,
`refusals`, `guarded`, `cancels`, `cancel_refusals`, `arrivals` and `faults` (kept in
memory: they start at zero), `runs_failing` (runs waiting out a pause after a failed
read), `stops_pending` (stops said while a submit is not confirmed), `unseen_arrivals`,
`tool_refusals` (refused run tool calls by code),
`last_error` (the last refusal or degradation code),
`last_submit_s` (the time from the tool call to its answer, the last submit),
`submit_deadline_s` (2) and `gate`: the decision model's `decider`, its last known
state (`unknown` before any call, `served` after a decision came back, `unavailable`
after a timeout, a failure or an answer of another shape, `not-served` when the gateway
has no decider or not this domain, `not-configured` with no gateway URL), `domain`, the
counts `allowed`,
`refused_asked`, `refused_matches`, `refused_too_long` (an action or an answer's part
longer than the decider is shown: refused unjudged), `undecided`, `approval_text_dropped` (an
approval
answered by words that came with free text from the model: only the decision was sent),
`last_latency_s`, `last_code` and the two thresholds. It never holds a token, the operator's words
or a task.

`proactive` is the turns the daemon starts for an arrival (D5): `enabled` (the switch, off
by default, `EMBODIMENT_PROACTIVE_TURNS=on` turns it on; named in `switch`, with `switch_valid`
false for a value it does not know, which reads as off, and `turn_on_with`), the counters
`started`, `replied`,
`silent`, `empty`, `superseded`, `failed`, `skipped_off` and `capped` (each arrival
counted once), `given_up` (arrivals no longer tried after two empty endings),
`entered_in_operator_turns` and `faults` (kept in memory: they start at zero),
`waiting` (arrivals that may start a turn now), `cap` (`turns` 6, `window_s` 600,
`in_window`), `max_age_s` (an arrival older than 12 hours starts no turn) and
`urgent_repeats` (3).

`inlet` counts what became of each relayed event: `accepted`, `duplicate`, `refused`, `stale`,
`capped`, `run_known` and `agent_named_to_default` (an event that named a conversation another
agent holds over the mesh, sent to the default instead), with the cap and its use, and under
`default` the default
conversation's `conversation_id` (or null), whether it `exists`, `sent_to_default`,
`defaults_created`, `moves`, `unreadable` and `save_failures`. `arrivals` is the store:
`enabled`, `kept`,
`unseen`, the drops and prunings since its file began, `save_failures`, `unreadable` (a file
read and found damaged or of another version, moved to a free `<name>.unreadable[.n]`, never
over an earlier one), `read_failures` (a read that failed for a passing reason: nothing moved,
nothing written over the file, read again next time) and `available` (false for such a read).
`arrival_audio` is an arrival in the audio: `enabled` (false by default: the cap is `off`, nothing
is heard, and `state` names `EMBODIMENT_SPEECH_LEVEL` as the setting that turns it on with `normal`
or `urgent`), the level cap in effect and whether its setting was valid (a value it does not know
reads as `off`), `tones` and `words` by outcome (`seen`: words dropped at the gap because
every arrival they were for had been seen by then), `waiting` and `faults`. `push` is web push:
`enabled` (false by default; off, `reason` says why: `switch-off`, `switch-invalid`,
`no-public-hostname`, `no-arrivals-store` or `not-opened`, `missing` names each setting still
unset, `switch` names `EMBODIMENT_WEB_PUSH` with `switch_valid`, and `turn_on_with` says what
turns it on), `subscriptions`, `queued`, `sent`, `failed`, `removed`, `skipped`, the
queue's drops and `read_failures` (the key or subscriptions file could not be read for a passing
reason: nothing moved, no key made). `context_strip` is the strip's points route: `enabled`
(the switch, off by default; `switch` names `EMBODIMENT_CONTEXT_STRIP`, with `switch_valid` and
`turn_on_with`), `embedder` (an embedder is bound),
the last `state`, `reads`, `refreshes`, `embed_failures` and `failures` by code; never a point.
`run_claims` is the run-claim check, beside `runs` (whose `gate` holds the run-control gate's
counters): `enabled` (off by default; `switch` names `EMBODIMENT_RUN_CLAIM_CHECK`, with
`switch_valid`, `turn_on_with` and `state`, which says off and what turns it on, or that the
runs lane is off), `decider`, `threshold` (0.8), the counters `asked`, `claims`, `clear`,
`undecided` (with `undecided_codes` by the decider's code), `dropped_full`,
`corrections_written`, `closed` and `faults`, `last_latency_s`, `last_code`, `waiting`,
`worker` (`running` or `stopped`) and `spoken` (a spoken correction's words by outcome).
All are kept in memory unless said (the arrivals file keeps its drop counts), so they start at
zero when the daemon starts, and none of them holds text. Every code is listed in `embodiment
explain`; the rollout reads these keys in order in `docs/rollout-d5.md`.

## Usage

    embodiment status
    embodiment status --json
"""


_MESH = """\
# embodiment mesh

Prints Gwen's culture-mesh identity and setup; runs nothing (no subprocess,
no socket). Shows the nick (`spark-gwen`), the server, the channel allow-list
(`#general`), the env names `EMBODIMENT_MESH`, `EMBODIMENT_MESH_NICK`,
`EMBODIMENT_MESH_SERVER`, `EMBODIMENT_MESH_CHANNELS` and `CULTURE_AGENT_SECRET`
(her mesh account secret, injected by `grant run`, read once and removed from the
environment), and the steps: the daemon holds its own connection; culture lists
`spark-gwen` as an external resident owned by `embodiment-gwen.service` from the
PRESENCE she publishes; activating her account (SASL PLAIN) is three operator
acts, which it prints. This repo's own agent is `spark-embodiment`; the two share
no nick, socket or `culture.yaml` entry.

## Usage

    embodiment mesh [--json]
"""

_TUNNEL = """\
# embodiment tunnel

Prints the two commands an operator runs by hand for remote access — never
runs either one. Dry-run only: there is no `--apply` flag here at all (unlike
`lobes tunnel`, its model), because provisioning is the operator's act.

1. `cultureflare remote-login setup --hostname <h> --service
   http://127.0.0.1:<port> [--allow <email>]... [--with-service-token]
   [--tunnel-name <name>]` — the one-time provisioning command (tunnel + DNS +
   Cloudflare Access app). It only prints unless the operator adds `--apply`
   themselves; re-run `cultureflare remote-login setup ... --apply yourself`
   once you have read what it would do.
2. `cloudflared tunnel run <name>` — what the operator runs afterwards, once
   step 1 has actually been applied. `cloudflared` refuses a bare
   `cloudflared tunnel run` (no name, no `--token`), and `cultureflare`
   derives that name itself unless `--tunnel-name` overrides it — a rule this
   verb does not know and will not guess. Given `--tunnel-name`, both commands
   carry that exact name; omitted, step 2 prints `<tunnel-name-from-step-1>`
   and says to read the real name off step 1's own output.

Cloudflare Access protects only the public hostname; it never gates loopback
names. The default hostname is `gwen.culture.dev`. After the two commands the verb
prints the Access environment variable names the daemon needs —
`EMBODIMENT_ACCESS_TEAM_DOMAIN`, `EMBODIMENT_ACCESS_AUD`,
`EMBODIMENT_ACCESS_EMAILS`, set together, plus `EMBODIMENT_PUBLIC_HOSTNAME` —
names only, never values. On the public Host a valid `Cf-Access-Jwt-Assertion`
replaces the install secret (`embodiment/http/guard.py`); every other Host
still needs the secret. Service tokens are refused. See `README.md`'s "Remote
access" section.

A printed command is only honest if pasting it does what it says. `--hostname`
(RFC-1123 labels), `--allow` (exactly one `@`, no whitespace) and
`--tunnel-name` (`[A-Za-z0-9._-]` only) are refused at parse time — `error:`/
`hint:`, exit 1 — if they fall outside that charset, and every token in a
printed command line is `shlex.quote`-d regardless, so a value like
`--tunnel-name 'a; touch pwned'` can never turn the printed line into two
commands.

## Usage

    embodiment tunnel
    embodiment tunnel --json
    embodiment tunnel --hostname gwen.example.org --allow me@example.com
    embodiment tunnel --with-service-token
"""


ENTRIES: dict[tuple[str, ...], str] = {
    (): _ROOT,
    ("embodiment",): _ROOT,
    ("whoami",): _WHOAMI,
    ("learn",): _LEARN,
    ("explain",): _EXPLAIN,
    ("overview",): _OVERVIEW,
    ("doctor",): _DOCTOR,
    ("cli",): _CLI,
    ("cli", "overview"): _CLI,
    ("history",): _HISTORY,
    ("history", "export"): _HISTORY,
    ("history", "overview"): _HISTORY,
    ("memory",): _MEMORY,
    ("memory", "ingest"): _MEMORY,
    ("memory", "forget"): _MEMORY,
    ("memory", "overview"): _MEMORY,
    ("start",): _START,
    ("stop",): _STOP,
    ("status",): _STATUS,
    ("tunnel",): _TUNNEL,
    ("mesh",): _MESH,
}
