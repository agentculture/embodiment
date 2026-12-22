"""The root explain entry, chunks 1 and 3 of 4 (split to keep each file short)."""

from __future__ import annotations

_ROOT_1 = """\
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
  `status()["models"]["speaker"]` names the setting, the role and `valid`. A
  conversation that already has a reply keeps the role named in its log, so to
  move one choose the role on the page or start a new conversation.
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

"""


_ROOT_3 = """\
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
- **Device voice** (owner decision d8). Off by default; `EMBODIMENT_DEVICE_VOICE=on` (or `1`,
  `true`, `yes`) turns it on, and `0`, `off`, `false` and `no` are valid and off; only a value in
  neither list reads `switch_valid` false in `status()["device_voice"]`, and is off too. On,
  Live on a page open anywhere but loopback uses that device's microphone and speaker through
  `GET /api/ear`, a
  WebSocket behind the same guard as every route, relayed to an ear on loopback that the daemon
  attaches as `device`; on loopback, or off, Live opens the room ear as before. One device at a
  time (`device-ear-busy`). A real phone and Access on the upgrade are NOT VERIFIED.
- **The barge-in decider** (owner decisions, 2026-12-21). Off by default;
  `EMBODIMENT_BARGE_DECIDER=on` (or `1`, `true`, `yes`) turns it on, and `0`, `off`, `false`
  and `no` are valid and off; only a value in neither list reads `switch_valid` false in
  `status()["barge_decider"]`, and is off too. On, an onset while Gwen speaks (or a reply is
  generated) through the device ear changes nothing at once; the transcript decides: empty,
  nothing; words go to the gateway's decider (at or above 0.5: she stops and the words are a
  turn; below: nothing, and the words are a `heard` row in the transcript log). Still speaking
  2 s after the onset pauses her until decided; no stop within 8 s more, no transcript within
  1.5 s, or a failed or missing decider, stops her. An interruption shorter than 2 s is heard
  over her until decided (the cost the owner accepted). The room ear keeps today's stop. A real
  phone is NOT VERIFIED.
- **Spoken stream and spoken thinking** (0.30.0). Both off by default. `EMBODIMENT_SPOKEN_STREAM=on`
  (or `1`, `true`, `yes`) streams a spoken turn's completion and speaks each sentence as soon as
  it is complete, after its own clean (secrets, forged `[done: ...]` lines); the first sentence
  is cut at its first semicolon or colon when longer than 40 characters, the first two go alone,
  later waiting sentences go as one synthesis request, and a 0.53 s breath separates requests.
  The whole-reply checks run when the completion ends; what they change is spoken after and
  recorded as `spoken_differs`. Text before a tool call is spoken; tool calls never are. A
  translated turn does not stream; the streamed deadline bounds silence between chunks.
  `EMBODIMENT_SPOKEN_THINKING=off` sends `chat_template_kwargs: {"enable_thinking": false}` on
  spoken turns only, a trade of answer quality for speed (the owner's choice for the live
  unit). Only a value in neither word list reads `switch_valid` false. A real phone is NOT
  VERIFIED.
- **Spoken fillers and the think tool** (0.31.0). Both off by default.
  `EMBODIMENT_SPOKEN_FILLERS=on` (or `1`, `true`, `yes`): on spoken turns only, a short fixed
  phrase when a tool round starts before any of her own words, when nothing of the answer is
  ready 3.0 s after end of speech, and "still on it" every further 6 s of silent work (at most
  twice); kept as audio, never synthesized while the answer waits, never part of the reply (the
  row's `fillers`). `EMBODIMENT_SPOKEN_THINK_TOOL=on`, with `EMBODIMENT_SPOKEN_THINKING=off`,
  offers spoken turns `think_it_through`: the model calls it when a question needs careful
  reasoning, and the rest of that turn's completion chain thinks. A real phone is NOT VERIFIED.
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

"""
