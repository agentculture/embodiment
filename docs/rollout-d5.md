# Rolling D5 out, and rolling it back

This is the written procedure for moving the live Gwen unit from the previous release
(0.26.0) to the D5 release (0.27.0; 0.28.0 adds the strip), and back. It is for the operator. The document runs
nothing: every step is taken by hand, on the live machine, by the person who owns it, and
nothing here is a script to paste. **With no D5 setting an upgrade to 0.27.0 changes nothing Gwen does** (owner decision, 2026-12-15): every lane below is off until the operator turns it on. It names no machine and holds no secret: the example
node name used where one is needed is `thor`.

**What has been run, and what has not.** The D5 parts were exercised on a development
machine's test instance (`docs/live-test-results/2026-12-13-*.md`), not on the live unit.
The rollout and the roll back below have not been run on the live unit (NOT VERIFIED). The
plan asks for each to be run once on the live machine and recorded; until that record
exists, treat every step as unproven and watch the checks.

## What D5 adds, in one paragraph

A runs lane (Gwen starts, steers, stops and answers runs on the culture-agents core, each
call gated by the gateway's decision model), the event inlet and the arrivals store (what
runs and relays report back), turns the daemon starts for an arrival, an arrival in the
audio, web push to a phone, the still strip on top of the chat with the context's points it
draws (`GET /api/context/points`), and the page's arrivals, Runs view and Push switch. The
strip is off until `EMBODIMENT_CONTEXT_STRIP=on` (0.28.0, task t23).

## The settings, and what each one does by default

Nothing below is read from a file. The names are set in the environment of the daemon's
process (`embodiment start` passes the environment on). A name that is unset takes the
default in the second column. **Every lane is off by default.**

| Setting | Default | Effect |
| --- | --- | --- |
| `EMBODIMENT_RUNS_AGENT`, `EMBODIMENT_RUNS_HARNESS`, `EMBODIMENT_RUNS_REPOS` | unset: the runs lane is off | The three turn the lane on and are set together or not at all (a partial or malformed set leaves it off with `runs-config-incomplete` or `runs-config-invalid`). Off: no run tool is offered on any turn, nothing is sent to the core, `/api/runs` answers `runs-not-configured`; `GET /api/arrivals` and `POST /api/arrivals/seen` still answer, so arrivals from the inlet can be read and marked seen before this step. |
| `EMBODIMENT_RUNS_SOCKET` | unset: the control client finds the core's socket as the `agents` command does | The core's control socket. |
| `EMBODIMENT_RUNS_DECIDER_DOMAIN` | `general` | The domain of the gateway's `decider` role that gates every run tool call. The gate is on whenever the lane is; with no decider on the gateway, or not this domain, run control is off (`run-refused-no-decider`). There is no ungated mode. |
| `EMBODIMENT_EVENT_INLET` | **off** (unset) | `on` (also `1`, `true`, `yes`) turns the event inlet on: at that start the daemon reads the file `inlet-credential` (mode 0600) in the state directory, or mints it when there is none, and `POST /api/inlet/event` (served from this machine's loopback) accepts a caller that presents its contents. `0`, `off`, `false` and `no` are valid and off; only a value in neither list reads `status()["inlet"]["switch_valid"]` false, and is off too. Off, no credential file is read or written (an upgrade adds no file to the state directory), the inlet refuses every caller with 401 `http-refused-inlet-credential`, a credential file left by an earlier start is kept and not used, `status()["inlet"]["enabled"]` is false and `turn_on_with` names the setting. On, nothing shows or sends the file: **no event can arrive until the operator also hands it to a relay by hand** (a relay is configured in culture-rules, not here). |
| `EMBODIMENT_CONTEXT_STRIP` | **off** (unset) | `on` (also `1`, `true`, `yes`) turns on the still strip: the page draws a band of dots on top of the chat, one per chunk of the live conversation's context, from `GET /api/context/points`, and the daemon chunks and embeds the context off the turn's thread to serve them (vectors only, never text). `0`, `off`, `false` and `no` are valid and off; only a value in neither list reads `status()["context_strip"]["switch_valid"]` false, and is off too. Off, the route answers `state: "off"` with no points and starts no chunking or embedding, `status()["context_strip"]["enabled"]` is false and `turn_on_with` names the setting, and the page shows no strip, keeps no space for it and asks the route once per connect. |
| `EMBODIMENT_PROACTIVE_TURNS` | **off** (unset) | `on` (also `1`, `true`, `yes`) turns it on: a normal or urgent arrival the operator has not seen starts one completion with no operator words (at most 6 per 10 minutes). `0`, `off`, `false` and `no` are valid and off; only a value in neither list reads `status()["proactive"]["switch_valid"]` false, and is off too. Off, `status()["proactive"]["enabled"]` is false and `turn_on_with` names the setting; arrivals are still stored and still enter the operator's next turn. |
| `EMBODIMENT_SPEECH_LEVEL` | **off** (unset: no tone, no words) | `normal` lets normal and urgent arrivals be heard, `urgent` only urgent ones; `off` is the default. To turn arrival audio fully off, unset it or set it to `off`: `urgent` is not off, it still plays the tone and words for an urgent arrival. Any other value is read as `off` and `status()["arrival_audio"]["cap_valid"]` reads false. Quiet is never heard. Off, `status()["arrival_audio"]` reads `enabled` false and its `state` says which setting turns it on. Arrival audio plays only while live voice is on and nobody holds the floor, and a tone comes before her words. |
| `EMBODIMENT_WEB_PUSH` | **off** (unset) | `on` (also `1`, `true`, `yes`) turns web push on, together with the public hostname below. `0`, `off`, `false` and `no` are valid and off; only a value in neither list reads `status()["push"]["switch_valid"]` false, and is off too. Off, `status()["push"]["enabled"]` is false, `reason` says why (`switch-off`, `switch-invalid`, `no-public-hostname`), `missing` names each setting still unset and `turn_on_with` says what turns it on; the three push routes answer `push-not-configured`, and no push key or subscription file is made. |
| `EMBODIMENT_PUBLIC_HOSTNAME` (or `--public-hostname`) | unset: no public name | The page's public name. The live unit already sets it for the page, so it does **not** turn push on by itself: push needs it and `EMBODIMENT_WEB_PUSH=on` (a service worker needs a secure origin). With the switch on and no hostname, `status()["push"]["reason"]` reads `no-public-hostname`. |
| `EMBODIMENT_RUN_CLAIM_CHECK` | **off** (unset) | `on` (also `1`, `true`, `yes`) turns on the run-claim check, which needs the runs lane: after a reply of the operator's own turn in which no run tool was called, the gateway's decision model is asked whether the reply claims that Gwen started, stopped, steered or answered a run; at or above 0.8 a fixed correction is added for the reply it corrects, which it names by reference (in the transcript, on the page under that reply even when a message was sent before the decision came, and spoken through the Unprompted seam when the turn was spoken and live voice is on). `0`, `off`, `false` and `no` are valid and off; only a value in neither list reads `status()["run_claims"]["switch_valid"]` false, and is off too. Off, `status()["run_claims"]["state"]` says so and names the setting. The correction comes about a second after the reply; it does not prevent it. |
| `EMBODIMENT_DEVICE_VOICE` | **off** (unset) | `on` (also `1`, `true`, `yes`) turns on device voice (owner decision d8, 0.29.0): the dashboard serves `GET /api/ear`, a WebSocket upgrade behind the same guard as every route (Host, Origin, then the install secret, or the Access assertion on the public hostname), relayed to an ear the daemon binds to loopback with a secret made per connection; a page open anywhere but loopback then uses its own microphone and speaker when Live is pressed, and the daemon attaches that ear as `device` through the usual handover. `0`, `off`, `false` and `no` are valid and off; only a value in neither list reads `status()["device_voice"]["switch_valid"]` false, and is off too. Off, `/api/ear` is the unknown-route 404, `status()["realtime_ear_enabled"]` is false, `status()["device_voice"]["enabled"]` is false and `turn_on_with` names the setting, and Live opens the room ear as before. |
| `EMBODIMENT_BARGE_DECIDER` | **off** (unset) | `on` (also `1`, `true`, `yes`) turns on the barge-in decider (owner decisions of 2026-12-21, 0.29.1): a speech onset while Gwen speaks, or while a reply is being generated, through an ear that can pause (the device ear) changes nothing at once; she keeps speaking and the segment is tracked. Its transcript decides: empty, nothing happens; words go to the gateway's decider (`POST /v1/systemone`, the gateway URL and key the daemon already uses) with the reply she is speaking, and at or above 0.5 for "the person is speaking to Gwen now" it is a barge-in (she stops, the reply is superseded, the words are a turn); below it nothing happens and the words are kept as dropped, never a turn. A segment with no `speech_stopped` 2 s after its onset pauses her (a reply not yet sounding is held from starting) until it is decided; then no stop within 8 s more, or no transcript within 1.5 s of the stop, is a barge-in. A decider that fails, times out or is not configured, and any failure while deciding, is a barge-in. The cost the owner accepted: a real interruption shorter than 2 s is heard over her voice until its transcript and decision arrive (about 1 to 2.6 s in the measurements so far), because she no longer goes silent at the onset. The room ear cannot pause and keeps today's stop. `0`, `off`, `false` and `no` are valid and off; only a value in neither list reads `status()["barge_decider"]["switch_valid"]` false, and is off too. Off, every onset stops her at once and one during generation supersedes the reply, as before, no decider request is made, and `status()["barge_decider"]["enabled"]` is false. |
| `EMBODIMENT_SPOKEN_STREAM` | **off** (unset) | `on` (also `1`, `true`, `yes`) streams a spoken turn's completion (0.30.0) and Gwen speaks each sentence as soon as it is complete, while the rest is still being written, after that sentence's own clean (secrets and forged `[done: ...]` lines out). The first sentence is cut at its first semicolon or colon (never a comma or a dash) when longer than 40 characters; the first two sentences go alone; from the third on, sentences already waiting go as one synthesis request, sized so its audio is back before the queued audio runs out; a 0.53 s breath separates requests, never inside a sentence. **Moved from before speech to after it:** the whole-reply checks (the unbacked-claim correction, the tool step's fixed answer, the truncation) run on the full text when the completion ends; the transcript row keeps that checked text with `said` beside it, what they add is spoken after, and the turn records `spoken_differs` (`status()["spoken_stream"]["differed"]` counts it). Text before a tool call is spoken; tool calls and results never are; an answer that repeats it does not say it twice. A barge-in drops what was not yet spoken. A memory that lands while the stream speaks is taken up after speech began, never as a new reply said again; a `[done: ...]` line is removed from the whole text before any of it is spoken; a group is at most 408 characters. A gateway that answers 400 to `chat_template_kwargs` is recorded as `app-spoken-thinking-refused` and the completion is asked again without it. Since 0.31.0, a spoken turn that chose silence (`stay_silent`) after the stream voiced words writes its transcript row, with those words and `silent_after_speech` (it wrote none before); this needs only this switch, not the 0.31.0 ones. A turn with `translate_via` does not stream. A streamed completion's deadline bounds the silence between chunks (the same value as before; `max_tokens` bounds the length). `0`, `off`, `false` and `no` are valid and off; only a value in neither list reads `status()["spoken_stream"]["switch_valid"]` false, and is off too. Off, the request body has no `stream` and speech is as before. |
| `EMBODIMENT_SPOKEN_THINKING` | unset (the model's own) | `off` (also `0`, `false`, `no`) sends `chat_template_kwargs: {"enable_thinking": false}` on spoken-turn completions only (and on a spoken turn's translator call); typed turns, summaries and judges are untouched. Faster first words at a possible cost in answer quality: the owner's trade, and his choice for the live unit is thinking off on spoken turns. `on` (or unset) sends nothing new; only a value in neither list reads `status()["spoken_thinking"]["switch_valid"]` false. Independent of `EMBODIMENT_SPOKEN_STREAM`; the two work together. |
| `EMBODIMENT_SPOKEN_FILLERS` | **off** (unset) | `on` (also `1`, `true`, `yes`) turns on spoken fillers (0.31.0; the owner, 2026-12-21: "When gwen is performing background work, I expect her to tell me that and keep going like hmm, and hold on, etc."). During a spoken turn only (never a typed turn, an arrival or an unprompted line) Gwen says one short fixed phrase, never model output: when the turn starts a tool round (`stay_silent` is not one), unless her own words were already spoken in this turn (a streamed preamble); when nothing of the answer is ready 3.0 s after the end of the person's speech (first audio in the last nine real runs came 1.98 to 3.35 s after it, so it comes only on the slow tail; 1.5 s, the first choice, would have fired on most turns); and "still on it" after every further 6 s of silence while the work goes on, at most 2 times and at most 4 fillers a turn. A tool round's filler within 6 s of another is dropped as too soon. Phrases are Hebrew or English by the persona's language, rotated so none is said twice in a row, synthesized once per voice and kept in memory (at most 32); a filler whose audio is not kept yet is dropped, never synthesized while the answer waits. The answer wins: a filler is dropped once a sentence of the answer is ready, and an answer sentence waits at most for the filler already sounding. A filler never waits: with the barge-in decider's floor held it is dropped (`floor_held`) and the tool runs at once, and while an answer sentence is being handed to the voice it is dropped (`gate_held`); a "still on it" filler gives way to a sentence ready within 6 s, a rethink filler to words still being said after 10 s (`still_speaking`); the turn's end waits at most 1 s for a filler; a failure starting fillers never fails the turn. Phrases are warmed when an ear attaches, one at a time and never while a spoken turn is in flight; a failed warm-up is tried again after 30 s. A filler goes through the voice ("what Gwen is saying" includes it, a barge-in stops it, the device ear plays it) but is not the reply: it is not in the reply text, the row's `text` or a later turn's window; the transcript row lists it under `fillers` (`kind`, `text`, `at_ms`); a turn that said one and then chose silence with nothing voiced writes no row and is noted in the ledger as `app-fillers-before-silence`. `status()["spoken_fillers"]` counts `said_by_kind` and `dropped` (`dropped_by_reason`). Off, nothing is said and the row has no new field (the `silent_after_speech` row belongs to `EMBODIMENT_SPOKEN_STREAM`, see that row). `0`, `off`, `false` and `no` are valid and off; only a value in neither list reads `status()["spoken_fillers"]["switch_valid"]` false, and is off too. |
| `EMBODIMENT_SPOKEN_THINK_TOOL` | **off** (unset) | `on` (also `1`, `true`, `yes`) offers spoken turns the tool `think_it_through` (0.31.0; the owner, 2026-12-21: thinking "needs to be a toggle or command gwen enables for specific tasks, and defaults back to no thinking"). It has effect only with `EMBODIMENT_SPOKEN_THINKING=off` and while the gateway has not refused the thinking field (`app-spoken-thinking-refused`): `status()["spoken_think_tool"]["effective"]`, with `reason` saying why not. The model decides by calling it (no keyword rule reads the person's words); the rest of that completion chain of that turn is sent without `chat_template_kwargs` (thinking on), with the same role and streaming and at least the text completion deadline, and the tool is not offered again in that chain; the next turn is back to no thinking. Its result is fixed text; an optional `reason` is kept on the row (`think_reasons`, scrubbed) and never spoken or acted on. With `EMBODIMENT_SPOKEN_FILLERS=on` she says a "let me think" filler at the turn's first call; when words of hers were already spoken in the turn (with the spoken stream on, a model may write a first attempt before the call), she says a `rethink` filler instead ("Wait, let me think about that.") once those words are said, unless a sentence of the thought answer is ready first; streamed speech is never held back for it. With fillers off she thinks silently. The row has `thought` and `words_before_think`; `status()["spoken_think_tool"]` counts `calls`, `thought_turns` and `think_after_words`. A thinking step is no sample for the voice-latency store, so it never raises a role's derived spoken deadline. A translated turn and a prebound seam are not offered the tool. Off, the tool list and every request body are what they were. `0`, `off`, `false` and `no` are valid and off; only a value in neither list reads `status()["spoken_think_tool"]["switch_valid"]` false, and is off too. |
| `EMBODIMENT_SPEAKER_ROLE` | `senses` (unset or empty) | Not a lane: the configured speaker, by role name (0.28.1). It is the role a conversation with the built-in Gwen asks when no role was chosen for it and none is in its log, for typed and spoken turns alike; the one role a spoken turn asks without a measured voice latency (any other role, `senses` included when it is not the speaker, waits for its probe); and the role of the session summary. A chosen role and a persona's own `default_role` still win. Unset or empty, it is `senses`, as before. Valid values are role names (letters, digits, `.`, `_` and `-`, at most 64 characters); any other value is not used, the speaker stays `senses`, the start goes on, and `status()["models"]["speaker"]["valid"]` reads false. `status()["models"]["speaker"]` names the setting, the role in effect and `valid`. The gateway is not asked at start: a role it does not serve fails each such turn as an unserved `senses` does (`app-text-model-unavailable` when the gateway refuses the role). The owner's choice for the live unit is `worker`. A conversation that already has a reply keeps the role named in its log, so to move one the operator chooses the role on the page or starts a new conversation. A name the gateway does not serve is accepted at start (status shows `valid: true` with `model` and `host` null), so check `GET /api/models`. |

Turn proactive turns and arrival audio on only after the first two steps below have been
watched: set `EMBODIMENT_PROACTIVE_TURNS=on` first, then `EMBODIMENT_SPEECH_LEVEL=urgent` (the
narrower level), then `normal` if you want it, one per start.

Turn the run-claim check on (`EMBODIMENT_RUN_CLAIM_CHECK=on`) only with the runs lane on, and
only once its measurement over its own list of replies (`scripts/measure-reply-claims.py` over
`tests/fixtures/decider/reply-claims.json`) is recorded under `docs/live-test-results/`. It was
measured on 2026-12-15 (`docs/live-test-results/2026-12-15-reply-claims.md`): no clear reply corrected in 80; of 16 replies the wording was not tuned on, 13 as expected, and 3 claims missed, 2 of them claims that name no action. Watch `status["run_claims"]`: `asked` moves with each
operator reply that called no run tool, `claims` and `corrections_written` move together, and
`undecided` (by code in `undecided_codes`) says the decider did not answer in time or in shape.

## The state files

All are in the daemon's state directory (`embodiment status` prints it as `state dir`), mode
0600, written atomically. Each carries a format version.

| File | Format version | What | Written by |
| --- | --- | --- | --- |
| `runs.json` | 1 | The run book: a run's id, idempotency key, token, cursor, conversation and state. | the runs lane |
| `arrivals.json` | 2 | The arrivals store. Version 2 keys a relayed event as `relay:<id>`, apart from a run's own arrival. A version 1 file is migrated when read. | the runs lane, the inlet |
| `push-vapid.json` | 1 | The push signing key. | push |
| `push-subscriptions.json` | 1 | The subscribed browsers' endpoints and keys. | push |
| `inlet-credential` | none (one line) | The inlet's credential. | the guard, at the first start with `EMBODIMENT_EVENT_INLET=on` |
| `arrivals-default.json` | 1 | The default conversation for events: `{"version": 1, "default": {"conversation_id", "how", "at"}}`. | the inlet, and the operator's route |

A file of a format its reader does not know, or one it read and found damaged, is never
overwritten: it is moved aside as `<name>.unreadable` (`.1`, `.2` and so on when that name is
taken, so an earlier set-aside file is kept) and a fresh file is made when something next needs
one. A read that fails for another reason (too many open files, a passing disk error) moves
nothing: the arrivals store and the push files count it as `read_failures`, write nothing over
the file, and read it again next time.

**The default conversation for events** (owner decision, 2026-12-15). An event that names no
conversation, one Gwen does not have, or one another agent holds over the mesh (counted as
`agent_named_to_default`), goes to one default conversation; an event that names a conversation
she has goes there and changes nothing. With no default yet, or once the default
was deleted, the next such event joins the live conversation, the one the operator is in, and
it becomes the default (owner decision, 2026-12-16; no row is written, and it is counted as
`live_adopted`). When the daemon has no live conversation (none since the last start), or
another agent holds it over the mesh, that event creates a conversation instead (one first row,
counted in `defaults_created`). An event never replaces a default that exists. Only the
operator changes it, from the page or with `GET` and `POST
/api/arrivals/default` behind the page's guard (`{"conversation_id": "<id>"}` moves it to a
conversation Gwen has, never one another agent holds over the mesh, which is refused with 409
`arrivals-default-agent`, `{"new": true}` opens a new one, `{"live": true}` moves it to the live conversation
the daemon names at that moment, one with no turn yet included; exactly one key, and the inlet's
credential opens none of them; the answer's `live` is true when the default is the live
conversation). A live conversation with no turn has no log, so such a default is lost when that
conversation is replaced by a new one, by "New conversation" as well as by a restart (the new
live conversation has another id); the next event with no conversation then makes the live
conversation of that moment the default, or creates one when there is none. The page reads the default again after "New conversation", so the Events mark leaves
"Now" then.
`arrivals-default.json` keeps it across a restart; an unreadable file, or one of another
version, is set aside and read as "no default yet" (`arrivals-default-unreadable` in the ledger,
once). Rolling back to a release without it leaves the file unread, and each event that names
no conversation opens a new one again.

**What an older release does with them.** The 0.26.0 daemon does not open the run book, the
arrivals store or the push files at all (the stores exist in its package and nothing binds
them), so rolling back to it leaves all of them untouched on disk and unread. If anything
older opens `arrivals.json` with the 0.26.0 store module, that module reads only format 1
and sets a format 2 file aside as `arrivals.json.unreadable`. Either way **nothing is lost
by rolling back**, but the older release starts with an **empty arrivals list**; the
arrivals reappear only if you install 0.27.0 again and move `arrivals.json.unreadable`
back to `arrivals.json` while the daemon is stopped. The run book is the same format in both
and is never read by the older release; no run is touched in the core by rolling back, and
the core keeps running every run it has.

## The order to turn things on

Take one step per start, and check the key in `embodiment status --json` (the daemon's
snapshot, `GET /api/status`, holds the same keys) before the next. Stop at the first check
that does not read as stated and roll back.

1. **Install 0.28.0 with no D5 setting.** The release is built with the web app (the wheel
   carries `web/dist`); a wheel built without it has no page. Start the daemon. Check:
   `status["runs"]` reads `{"enabled": false, ...}`; `status["inlet"]["enabled"]` is false
   and the state directory holds no `inlet-credential` file; `status["inlet"]` and
   `status["arrivals"]` exist with all counters at zero; `status["proactive"]["enabled"]`
   is false and `status["arrival_audio"]["enabled"]` is false; `status["push"]["enabled"]` is false and
   `status["push"]["reason"]` reads `switch-off` (the public hostname the unit already sets
   does not turn it on); `status["run_claims"]["enabled"]` is false;
   `status["context_strip"]["enabled"]` is false and `status["context_strip"]["refreshes"]` stays
   0; no new code in
   `status["degradations"]` that is not understood. Open the page: the chat, the arrivals
   and the Runs view load, and there is no strip on top of the chat (what the Runs view shows with the lane off was not checked for
   this document).
2. **The inlet, with one test event from this machine.** Set `EMBODIMENT_EVENT_INLET=on` and
   start. Check: `status["inlet"]["enabled"]` is true and the state directory holds
   `inlet-credential` (mode 0600). Send one event as a relay would
   (a JSON `POST` with a `Content-Length` and the header `Authorization: Bearer` followed by
   the contents of `inlet-credential`). Check: the answer's `outcome` is `accepted`;
   `status["inlet"]["accepted"]` is 1; `status["arrivals"]["kept"]` is 1; the arrival shows
   in the chat with the unread mark. Send the same `id` again: `duplicate` is 1.
3. **Proactive turns and the speech level.** With no setting, a normal or urgent event starts
   no turn and plays nothing: `status["proactive"]["started"]` stays 0 and
   `status["arrival_audio"]["tones"]` stays empty. Set `EMBODIMENT_PROACTIVE_TURNS=on` and
   restart: `status["proactive"]["enabled"]` is true and a normal or urgent event starts one turn: `status["proactive"]["started"]` moves and the reply carries
   `started_by: "arrival"` (or `silent` moves). Then, with live voice on, one urgent event
   speaks once, after `EMBODIMENT_SPEECH_LEVEL=urgent` (or `normal`) is set and the daemon
   restarted so that `status["arrival_audio"]["enabled"]` is true:
   `status["arrival_audio"]["tones"]` and `["words"]` move. Hearing it on the
   real speaker is the check; no counter is a substitute. Barge-in on her words (speak while
   she says them: she stops) is the check of o10's 0.2 seconds, which is NOT VERIFIED until
   measured with a real speaker and microphone on the rig; the tests show only that no
   further sentence is spoken and the daemon's barge-in path ran, against fakes.
4. **The runs lane.** Set the three `EMBODIMENT_RUNS_*` names (and, if the gateway's decider
   domain is not `general`, the domain), then start. Check: `status["runs"]["enabled"]`
   true, `lane` `running`, `core` `up`, `status["runs"]["gate"]["decider"]` `served` after the first decision
   (`not-served` or `not-configured` means the decider is missing and run control is
   off). Ask for one small run and stop it; check `status["runs"]["submits"]`, the run's
   state in `status["runs"]["runs"]`, and `agents runs list` on the core's machine.
5. **Push.** Set `EMBODIMENT_WEB_PUSH=on` (the public hostname must be set too; the unit
   already sets it for the page), start, subscribe from the phone with the page's Push
   switch (on an iPhone only from the page added to the home screen). Check
   `status["push"]["enabled"]` true and `subscriptions` 1, send one normal event, and look at
   the phone: `sent` moving is not the check, the notification is. A push to a phone has been
   probed once with a throwaway page and not yet with this daemon (NOT VERIFIED).

The strip: off by default, the route answers `state: "off"` and nothing is chunked. Turn it on
with `EMBODIMENT_CONTEXT_STRIP=on` and a restart, at any step after the first, and check
`status["context_strip"]["enabled"]` true; the page then shows the strip on top of the chat,
with one collapse control at its top end, and only the history scrolls between it and the input.
`status["context_strip"]` counts the points route's reads and failures. The daemon always binds
the gateway's embedding role, so `status["context_strip"]["embedder"]` is true even when the
gateway serves no embedding backend. Then the first read answers `updating` and starts a
refresh; once that refresh has failed, the strip reads `state: "unavailable"`,
`status["context_strip"]["embed_failures"]` moves, `failures` counts
`context-strip-embed-failed`, the route answers the state `unavailable` with that failure and
no points, and the page draws an empty band. The strip was looked at only with fixture points
and with a daemon that has no embedding backend: the live picture is NOT VERIFIED. To turn it
off, unset the setting (or set it to `off`) and restart: nothing is kept on disk.

Device voice: off by default, `/api/ear` answers 404 and Live opens the room ear. Turn it on
with `EMBODIMENT_DEVICE_VOICE=on` and a restart, then check `status["device_voice"]["enabled"]`
true and `status["realtime_ws_url"]` `/api/ear`. Open the page at its public address on the
phone, press Live and allow the microphone: `status["ear"]["active"]` reads `device`,
`status["device_voice"]["connected"]` true, `frames_in` and `status["audio"]["frames_captured"]`
move while you speak, and the word under the Live button reads `device`. Live off: the ear is
`null` again and `released` moves. On this machine's own page (loopback) Live still opens the
room ear. Only one device at a time; a second answers 409 `device-ear-busy`. The ear sends the
device at most a quarter second ahead of what it has sounded, and a barge-in sends it one
`response.interrupted`, on which the page drops what it has scheduled. None of this was run on
a real phone or through Cloudflare Access, and barge-in timing on a phone was not measured (NOT
VERIFIED). To
turn it off, unset the setting (or set it to `off`) and restart: nothing is kept on disk.

The barge-in decider: off by default, an onset while Gwen speaks stops her at once. Turn it on
with `EMBODIMENT_BARGE_DECIDER=on` and a restart (device voice on too, since only the device ear
can pause), then check `status["barge_decider"]["enabled"]` true and its `decider` reading
`configured`. While she speaks a long reply on the phone, a short sound should change nothing:
`onsets_while_speaking` moves and, for a sound with no words, `dropped_recent` gains a row with
`why` `empty`. Saying "wait" should stop her once its transcript is decided: `decided_barge_in`
moves, `last_probabilities` shows the decider's answer, and the words become a turn; until then
she keeps talking over it (the cost the owner accepted, about 1 to 2.6 s). Words not meant for her
leave her speaking (`decided_not_for_her`, `decided_while_speaking`), and their row in the
conversation's transcript log has the role `heard` with the probability; the page does not show
it and the model never reads it. Speaking for more than 2 s pauses her (`pauses`) until the
segment is decided (`resumes_after_empty`, `resumes_after_decision`, or a barge-in). Each dropped
segment's audio is the clip the daemon already keeps for every segment in the recordings
directory, linked by its `recording` sha256. `onset_to_decision_ms` gives the time from onset to
decision, last and maximum, and `failures_by_code`, `bound_expiries` and `transcripts_missing`
count the rest. Neither a real phone nor a real gateway decider on these sounds was run (NOT
VERIFIED). To turn it off, unset the setting (or set it to `off`) and restart: it writes no file
of its own.

Spoken stream and spoken thinking (0.30.0): both off by default, and `status["spoken_stream"]`
and `status["spoken_thinking"]` read `enabled` false. The owner's choice for the live unit is
`EMBODIMENT_SPOKEN_THINKING=off` (spoken turns without the thinking step) and
`EMBODIMENT_SPOKEN_STREAM=on`; set either or both and restart, then check each entry's `enabled`
true (and `spoken_thinking.sends` naming the body field). Speak a turn that asks for a few
sentences: Gwen starts before the reply is complete, with a short breath between sentences. Its
entry in `status["turns"]["recent"]` has `first_sentence_at`, `first_synth_started_at`,
`first_synth_at`, `first_piece_chars`, `first_piece_synth_ms`,
`sentence_to_synth_start_ms` (how long the first sentence waited before its synthesis
request went out) and `eos_to_first_synth_ms` beside `eos_to_first_audio_ms`, plus
`streamed_sentences`, `streamed_groups` and `spoken_differs`; the transcript row has `said`
(what was voiced) beside its checked text. Compare `eos_to_first_audio_ms` with the turns before
the change. Streaming playback on a real phone is NOT VERIFIED. To turn either off, unset it and
restart: nothing is kept on disk.

Spoken fillers and the think tool (0.31.0): both off by default, and `status["spoken_fillers"]`
and `status["spoken_think_tool"]` read `enabled` false. Set `EMBODIMENT_SPOKEN_FILLERS=on`,
`EMBODIMENT_SPOKEN_THINK_TOOL=on` or both and restart; the think tool needs
`EMBODIMENT_SPOKEN_THINKING=off` too (`spoken_think_tool.effective` true). Ask a spoken question
that needs a tool (what she remembers about something): she says a short filler before the
answer, and the turn's transcript row lists it under `fillers`. Ask a question that needs
careful reasoning: if the model calls `think_it_through`, the row has `thought` and
`spoken_think_tool.calls` moves. Fillers on a real phone are NOT VERIFIED. To turn either off,
unset it and restart: nothing is kept on disk.

## What each status key counts

All counters are kept in memory and start at zero at each start unless stated. A counter that
never moves is not evidence that a lane works; a counter that moves is.

- `inlet`: `enabled`, `switch_valid`, `accepted`, `duplicate`, `refused`, `stale`, `capped`, `run_known`,
  `agent_named_to_default`, and the cap.
- `status["inlet"]["default"]`: the default conversation's `conversation_id` (or null) and
  whether it `exists` and is `live`, `sent_to_default`, `defaults_created`, `live_adopted`, `moves`, and the file's
  `unreadable` and `save_failures`.
- `arrivals`: the store's `kept`, `unseen`, the drops since the file began (kept in the file),
  `save_failures`, `unreadable`, `read_failures` and `available`.
- `proactive`: `started`, `replied`, `silent`, `empty`, `superseded`, `failed`, `skipped_off`,
  `capped`, `given_up`, `waiting`.
- `arrival_audio`: `tones`, `words` (by outcome), `waiting`, `faults`.
- `push`: `enabled`, `switch_valid`, and while off `reason` and `missing`; while on
  `subscriptions`, `sent`, `failed`, `removed`, `skipped`, `queued`, `dropped_full`,
  `worker_failures`, `read_failures`.
- `runs`: the run book's count per state under `runs` (`planned`, `active`, `succeeded`,
  `failed`, `cancelled`, `gone`), the lane's counters, `runs_failing`, `tool_refusals` by code
  and the `gate`'s counts.
- `context_strip`: `enabled`, `switch_valid`, `embedder`, `state`, `reads`, `refreshes`,
  `embed_failures` and `failures` by code.
- `run_claims` (the run-claim check, beside `runs`): `enabled`, `switch_valid`, `state`,
  `asked`, `claims`, `clear`, `undecided` and `undecided_codes`, `dropped_full`,
  `corrections_written`, `closed`, `faults`, `last_latency_s`, `waiting`, `worker` and
  `spoken` (a spoken correction's words by outcome).
- `device_voice`: `enabled`, `switch_valid`, `route`, `connected`, `opened`, `released`,
  `refused_by_code`, `frames_in` and `frames_out`; the HTTP server also counts each refusal
  of the route by its code.
- `barge_decider`: `enabled`, `switch_valid`, `decider`, `threshold`, `onset_bound_s`,
  `speech_bound_s`, `transcript_bound_s`, `onsets_while_speaking`, `onsets_while_generating`,
  `onsets_not_pausable`, `pauses` (sustained segments only), `decided_while_speaking`,
  `transcripts_missing`, `resumes_after_empty`, `resumes_after_decision`, `decided_barge_in`,
  `decided_not_for_her`, `last_probabilities`, `failures_by_code`, `bound_expiries`,
  `onset_to_decision_ms` (`last`, `max`), `dropped`, `dropped_with_audio` and `dropped_recent`
  (the last 16, each with its time, why, probability and the sha256 of its clip).

- `spoken_fillers`: `enabled`, `switch_valid`, `said_by_kind` (`tool`, `slow`, `still`,
  `think`, `rethink`), `dropped` and `dropped_by_reason` (`answer_ready`, `audio_not_ready`, `cap`,
  `superseded`, `too_soon`, `floor_held`, `gate_held`, `still_speaking`).
- `spoken_think_tool`: `enabled`, `switch_valid`, `effective`, `reason`, `tool`, `calls` and
  `thought_turns` and `think_after_words`.

Every refusal and failure has a declared code; `embodiment explain` lists the codes D5 adds.

## Rolling back

Roll back at the first check that fails, or whenever the operator decides.

1. **Stop the daemon** the way the unit is stopped (`embodiment stop` for a daemon started
   by it). Do not delete any state file.
2. **Install the previous release (0.26.0)** the way the unit was installed. There is no
   switch back inside 0.27.0: the roll back is the install.
3. **Start it** and check: `embodiment status` reads `running`; `status["turns"]` and the
   chat work; the ledger holds no new unexpected code. The D5 keys (`runs`, `inlet`,
   `arrivals`, `proactive`, `arrival_audio`, `push`, `context_strip`) are absent: that is
   correct for 0.26.0.
4. **On the core's machine, check that every run is where it was**: `agents runs list` lists
   the runs Gwen started and none is cancelled by the roll back. A run that was waiting on a
   question still waits; answer or cancel it with `agents runs` as its owner, by hand.
5. **Leave the state files.** The run book keeps the tokens of the runs Gwen started, so
   keep it (mode 0600): installing 0.27.0 again picks the runs up by their cursors. If
   `arrivals.json` was set aside, see "What an older release does with them".

Device voice (0.29.0) needs no install to roll back: unset `EMBODIMENT_DEVICE_VOICE` (or set
it to `off`) and restart, and the page's Live button opens the room ear again. It writes no file.

The barge-in decider (0.29.1) needs no install to roll back: unset `EMBODIMENT_BARGE_DECIDER`
(or set it to `off`) and restart, and every onset while she speaks stops her at once again (and
one during generation supersedes the reply again). The `heard` rows it wrote stay in the
transcript logs, where no reader takes them for a turn.

The spoken stream and spoken thinking (0.30.0) need no install to roll back: unset
`EMBODIMENT_SPOKEN_STREAM` and `EMBODIMENT_SPOKEN_THINKING` and restart, and spoken turns are
requested and spoken as in 0.29.1. Neither writes a file.

Spoken fillers and the think tool (0.31.0) need no install to roll back: unset
`EMBODIMENT_SPOKEN_FILLERS` and `EMBODIMENT_SPOKEN_THINK_TOOL` and restart, and spoken turns
say and request exactly what they did in 0.30.0, with one exception: with
`EMBODIMENT_SPOKEN_STREAM=on`, a silence chosen after streamed words still writes its row
(`silent_after_speech`), a 0.31.0 fix that needs neither switch; only going back to 0.30.0
undoes it. Neither writes a file; the `fillers`,
`thought` and `think_reasons` fields already written stay on their rows.

The page of the old release does not know the Push switch: a phone that subscribed still
holds its subscription until the old service worker is replaced or the browser's site data is
cleared; no push is sent while 0.26.0 runs.

## What an operator must never do

- Never run a step of this document on a machine other than the one it was written for
  without reading it again, and never start or stop the daemon while the operator is in a
  turn with it.
- Never edit, truncate or delete `runs.json`, `arrivals.json` or the push files by hand. A
  hand edit of the run book can orphan a run (and its token) that the core still holds.
- Never put the contents of `inlet-credential`, a run token, the install secret or the
  gateway key in a ticket, a chat, a log or a document, and never write them to a command line
  that a shell history keeps.
- Never set the public hostname without Access in front of the page, or send the inlet's
  credential to another machine: the inlet is for this machine's loopback.
- Never turn the runs lane on by setting only some of its three names, and never point
  `EMBODIMENT_RUNS_SOCKET` at a core that is not the operator's own.
- Never restart, stop or reconfigure the culture-agents core to roll Gwen back: the core's
  runs do not depend on her daemon.
