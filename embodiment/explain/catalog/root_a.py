"""The root explain entry, chunk 2 of 4 (split to keep each file short)."""

from __future__ import annotations

_ROOT_2 = """\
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

"""
