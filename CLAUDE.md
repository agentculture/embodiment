# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this repo is

`embodiment` is the **loop + presence layer** of the AgentCulture stack, being
rebuilt into **Gwen: a background realtime voice app** on top of the `lobes`
gateway. It is a Python package with a small tested core, a CLI, a daemon, a
dashboard and a voice.

### Honest status — read this before you plan work

**The realtime app is built on the branch `realtime/phase-b` and runs.** Every
task of waves 1–4 is merged there, each after its own review and a probe on the
device or in a browser; the daemon (`daemon/app.py`, t15) has run live on the
rig from this tree — Hebrew turns with the operator through the reSpeaker,
memory stored and recalled across a restart, barge-in, the dashboard reviewed
on a phone over Tailscale — and `embodiment start` on this branch launches it.
What `main` holds is still the small core and the introspection verbs until
the PR lands. Not yet done: the wave review of the whole diff and `t21` (the
human acceptance run, latency published as measured, to land as
`docs/live-test-results/2026-09-22-t21-acceptance.md`). `t22` (these release
docs) is on the branch. The state table in `docs/plans/…-progress.md` is the
live truth; decisions live on embodiment#85.

**What v1 is, in one breath, so no doc here overclaims it:** software
presence, not a body (`reachy-mini-cli` owns the robot and its own `agent
embody` layer shares this package's name — say so wherever the name appears);
one rig; Hebrew only; one active ear; the session never crosses machines;
value unmeasured. **Not yet:** tools beyond memory and the read-only library (the daemon binds
`remember` and `forget`, plus `search_library` and `read_passage` on typed turns
when a library is configured, `read_item` and `fetch_source` (one public web page,
only a link a library item lists: Gwen's first reach outside the rig), and
`search_conversations` over Gwen's own settled conversations (d8), `list_todos` and
`set_todo_done` (d16); the registry is otherwise empty by design),
vision, a face, live realtime voice from the phone and speech-to-speech (the
phone is control, text, and uploaded or recorded clips; the speech-to-speech
button is present and disabled), a robot relay (t14's inbound endpoint and
t18's `BrowserEar` exist, unwired), and a measured value claim.

**Shipped on the `feat/gwen-remembers-recordings` branch (0.17.0), no longer
"not yet":** Cloudflare Access verification (`http/access.py`, stdlib RS256 —
on the public Host, the one configured with `--public-hostname` /
`EMBODIMENT_PUBLIC_HOSTNAME`, a valid assertion replaces the install secret;
unset, no Host is public; the three `EMBODIMENT_ACCESS_*` names are set
together or not at all) and semantic recall (`gemma2-embed` over a 0600 vector
cache; `EMBODIMENT_RECALL_MODE=keyword` is the rollback, and the d5
exact-substring fallback still serves Hebrew there). **Measured once, on this
rig** (`docs/live-test-results/2026-10-23-recall-gemma2.md`, aggregates only,
model-written queries) **and applied by t23:** the similarity threshold is
`0.715`, **provisional** (hit@5 39/48, false positives 2/44, chosen in-sample;
one held-out fold 2/22 = 9%; easy negatives, so a floor); the recall bound is
derived per recall from the active store (embed p90 161 ms + 0.13 ms/record +
0.15 s, capped at 3 s — `daemon/app_models.py:derive_recall_deadline`), while a spoken
turn still waits only the 0.25 s head start; status warns past ~400 and ~600
active records; clips are capped at 60 s with a 46.8 s `stt` clock from the
measured max 0.614 s per audio second (n = 28, synthetic, speed only); the 30 s
completion bound stays (measured `senses` max 5.1 s, n = 30, so it does not
censor). **Still unmeasured, and not claimed:** precision against a realistic
distractor pool; the follow-up window (off by default); whether `stt` accepts
MediaRecorder webm/mp4, and its duration cap; load on orin. `tests/test_release_docs.py` pins the boundary and the
not-yet list against the README and the `explain` root.

**Shipped on the `feat/gwen-is-pocketchat` branch (0.18.0):** the library read path
(`embodiment/library/`; culture-library, on 127.0.0.1:8796 since 2026-10-24 (d15; xteink's instance on 8780 before);
a GET-only catalog client plus, since 0.23.0, one retrieve POST; `search_library` and
`read_passage` on typed turns only), the
write guard (`library_guarded_writes`, `app-library-guarded-write`: no
`remember`/`forget` in a turn holding library text unless the operator's words name
it), the audio subprocess env scrub, `status.access` admitted/refused counters,
`/api/library*` and `/api/todos`, clip answers with sources, and the page: chat-first
inside the library's look (Ask = conversations from the session logs, a New
conversation button (`POST /api/conversation/new`) that ends the live one, via
`/api/conversations`, continued in place: chat's `"conversation"` / clip's
`X-Conversation` reopen one as a `Session` with `Session.restore` (d5) | conversation with a voice dock | library and the answers'
sources with the reader; side panes toggleable, drawers on a phone;
Library, To-dos (checkable since d16; since embodiment#105 (0.22.0) they come from
the library's `kind=todo` items only, re-read every 30 s: Gwen's mark is **pending**
until the library's line agrees to the second, re-sent each check for up to an hour,
dropped when the line leaves; `status.todos` counts confirmed / pending / unconfirmed;
`POST /api/todos/{id}` takes the checklist id, a `todo` bus event per change carries
it and the `recording_id`; the page answers 503 `library_unavailable` with the
library down. The first real flip is not yet on record: an open obligation the
operator files. `list_todos` / `set_todo_done`, the second only on the operator's own
words), Stats; Live = the rig's room mic, not the
phone's). It was
waveform-first with chat fourth. **Transcripts arrived** (33 on 2026-10-24) and
retrieval was **measured once** (t15, `docs/live-test-results/2026-10-24-library.md`:
hit@5 19/32 and 17/28, 0/10 false positives, search p90 0.21 s) — against a document
index (version 3, a 0.715 threshold, a 60-character floor) that **no longer exists**.

**Shipped on the `feat/gwen-queries-the-library` branch (0.23.0, embodiment#107):
the library is queried, not copied.** `library/sync.py` is deleted and the first start
without it deletes `<state>/library/index.json` once (`retire_library_index`,
`app-library-index-retired`); there is no switch back, the rollback is the previous
release. `search_library` and `read_passage` ask the library's `POST /api/rag/retrieve`
(`library/retrieve.py`, hybrid, the one POST this package makes, AST-pinned, no score
floor); the catalog is listed every 60 s and `/text` documents are fetched by one shared
provider (`library/document.py`, `LibraryClient.fetch_text`). Documents can be heard:
`daemon/reading.py` keeps one cursor per item in `reading-positions.json` (0600) behind
`GET /api/reading`, `/api/reading/{id}/next` (with `section`/`paragraph` a seek that
re-pins the cursor, deviation d1), `POST .../heard` and `.../clear`, and the page has the
Reader dock (Choose section since 0.23.2), Continue listening and a Read aloud card.
**Measured, and only by the 2026-10-26 probes on this rig:** n = 5 retrieve latencies
(hybrid 0.74-1.12 s), n = 2 TTS runs per language (warm 0.46-0.83 s, cold 6.59 s) and
the live catalog and `/text` shapes. The before-state it replaces: `read_item` returned
at most 40 passages and 16,000 characters (`library/reading.py:36-37`), so a long
document could be summarized and never heard whole, and `Voice.speak` caps one reply at
4,000 characters (`voice.py:333`), which is why a reading unit is at most that long
(`daemon/reading.py:MAX_PART_CHARS`). **The live acceptance (t9) ran on the phone**
(`docs/live-test-results/2026-10-26-library-queried-and-heard.md`; tap to first sound warm at
once, cold about 6 s, by ear, n = 1, so the 5 s bar holds warm only); hit rate on
the library's retrieval is unmeasured and its hybrid scores (0.011-0.033) do not compare
with memory's 0.715. **gwen.culture.dev
needs its own Cloudflare never-cache rule** (the culture.dev zone caches everything,
overriding `no-store`); it has one since 2026-10-24.

**D5 is built and is released as 0.27.0 (0.26.0 was its first part; culture-agents issue 2,
tracking issue 130 here; spec and plan in culture-agents,
`docs/specs/2026-12-12-d5-embodiment-integration.md`; the written rollout and roll back for the
live unit is `docs/rollout-d5.md`, the operator's steps, which run nothing).** Wired: the `stay_silent` tool (`silence.py`), so a turn may end in
chosen silence, its `silence` event local only; the runs lane (`runs/`): the cited control client,
the run book, the lane that submits and follows runs, the tools `start_run`, `stop_run`,
`steer_run` and `answer_run` on spoken, typed and page-recorded turns, each call gated by a
decision model (`runs/gate.py` over `decider.py`: the gateway's `decider` role reads the operator's
own words and the proposed action, each JSON-encoded in its own block, and for a text or choice
answer the run's question, which is untrusted; an approval is decided on his words alone, and by
words only the decision is sent (free text the model attached is dropped and counted); both of
its questions must reach 0.8, and it fails closed; accuracy is what the live record in
`docs/live-test-results/` says), and the arrivals
store it writes; the run routes and the arrivals read (`http/run_routes.py`, behind the
guard; the arrivals read and `POST /api/arrivals/seen` answer whenever the store exists, with the
lane off too); `status()["runs"]`. Off unless `EMBODIMENT_RUNS_AGENT`, `_HARNESS` and `_REPOS` are set.
Also wired: a turn the daemon starts for an arrival (`daemon/arrival_turns.py`, t17): a normal or
urgent arrival with no turn running starts one completion with no operator words, the arrival
inside the recalled-memory fence, `stay_silent` the only tool; it ends in a reply marked
`started_by: "arrival"` or a chosen silence, gives way to the operator, is capped at 6 per 10
minutes, and is OFF unless `EMBODIMENT_PROACTIVE_TURNS=on` (also `1`, `true`, `yes`; `0`, `off`, `false` and `no` are valid and off; only a value in neither list reads
`status()["proactive"]["switch_valid"]` false, and is off too; `status()["proactive"]`); an arrival
during the operator's turn enters that conversation's next completion once. One turn answers one
conversation's arrivals, in that conversation; any turn that takes the conversation supersedes it
(the superseded completion is not cancelled). An unseen urgent arrival is shown again in the
operator's next turns (at most 3, `daemon/arrival_fence.py`); while an arrival is in his turn,
remember, forget, to-do marks, `ask_culture` and `fetch_source` act only on his own words. Gwen's
replies about arrivals carry `started_by` in the window and are left out of the session summary.
Its reply is text; an arrival is also heard (below).
Also wired (t18): the event inlet. `POST /api/inlet/event` is opened by the inlet's own
credential (the file `inlet-credential` in the state directory, mode 0600, read or minted at a
start only when `EMBODIMENT_EVENT_INLET=on` (off by default, owner decision 2026-12-16; `0`, `off`, `false` and `no` are valid and off; only a value in neither list reads
`status()["inlet"]["switch_valid"]` false, and is off too; off, no file is read or written and the guard,
given no credential by `main()`, refuses every caller), sent from this machine's loopback as
`Authorization: Bearer <credential>`; the install secret does not open it and it opens nothing
else. `arrivals/inlet.py` (`EventInlet`) decides what became of a validated event, and the
arrival is on disk before the route answers: `accepted` (stored), `duplicate` (the id was seen:
nothing stored), `stale` (older than 24 h: dropped), `run-known` (about a run in Gwen's run book,
which she reads herself: dropped), `capped` (more than 60 stored in 10 minutes, or 20 from one
source: dropped); each answers 200 and is counted in `status()["inlet"]` with `refused` (400
`inlet-bad-event`, 400 `inlet-reserved-source` for a `source` that is the run reader's own `run`,
503 `inlet-store-failed` so the relay retries). A relayed event is kept under its own key,
`relay:<id>`, so no relayed id can take the arrival of a run Gwen started (`arrivals.json`
format 2; a format 1 file is migrated when read). A stored event wakes the arrival
worker. An event that names a conversation Gwen has goes there, unless another agent holds it
over the mesh (counted as `agent_named_to_default`, issue 134; a turn the daemon starts for an
arrival never runs in a mesh session, `app-arrival-turn-agent-session`); any other goes to the one
default conversation (owner decision, 2026-12-15). With no default (none yet, or it was deleted)
the event joins the live conversation, which becomes the default with no row written (owner
decision, 2026-12-16; `live_adopted` in status); with no live conversation, or one another
agent holds, it creates one, its first row the daemon's own note with `via: "event"`
(no operator words), written once;
the turn it starts refuses `remember`, `forget` and `set_todo_done`, as does the operator's next
turn when the operator's own words did not ask. The text limit is one number, `MAX_TEXT_CHARS`
(4000), in `arrivals/store.py`. The relay's own rules in culture-rules are not here.
The default conversation (`arrivals/default.py`, `arrivals-default.json` format 1 in the state
directory, set aside when unreadable): only the operator moves it or opens a new one, through
`GET`/`POST /api/arrivals/default` (`http/arrival_default_routes.py`, the page's guard, never
the inlet's credential; bodies `{"conversation_id"}`, `{"new": true}` or `{"live": true}`, the
live conversation as the daemon names it, which may have no turn yet; every answer carries `live`;
such a default has no log, so it is lost when that conversation is replaced, by "New conversation"
or a restart, and the next event makes the then-live conversation the default; the page re-reads the default with the
conversation list)
or the page's "Events here" and "New for events"; never a conversation another agent holds over
the mesh (409 `arrivals-default-agent`; no "Events here" on agent rows); nothing in an event
chooses it; `status()["inlet"]["default"]` shows it and its counts.
Seen once on a private core with typed turns
(`docs/live-test-results/2026-12-13-runs-from-typed-turns.md`).
Also wired (t19): an arrival in the audio (`daemon/arrival_voice.py`): a short tone, then her
words at a gap, only while live voice is on and nobody holds the floor; `EMBODIMENT_SPEECH_LEVEL`
is `off` (nothing is heard, the default: no tone and no words; any other value than the two below is also `off`,
with `cap_valid` false), `normal` (normal and urgent are heard) or `urgent`; quiet is never heard.
`status()["arrival_audio"]["state"]` says plainly that it is off and which setting turns it on.
Words whose arrivals were all seen before the gap are dropped (counted as `seen` under `words`). It
leaves the ears thread, barge-in and the recall head start as they are.
Also wired (t24): web push (`push/`, `daemon/push_relay.py`, `http/push_routes.py`, with pywebpush
and cryptography): OFF unless `EMBODIMENT_WEB_PUSH=on` (also `1`, `true`, `yes`; `0`, `off`, `false` and `no` are valid and off; only a value in neither list reads
`switch_valid` false, and is off too) AND `EMBODIMENT_PUBLIC_HOSTNAME` is set (the hostname alone, which
the live unit sets for the page, does not arm it; `status()["push"]` says why it is off and
names what is `missing`); on, a normal or urgent arrival sends one
content-free push (a level and a count) to each subscribed browser; the page has the manifest,
the service worker and the Push switch. Also wired (t20): the context's points for the strip
(`daemon/context_strip.py`, `context_chunks.py`, `GET /api/context/points`): vectors and counts,
off every turn's thread. The page (t21, t22): arrivals in the chat with the unread mark and the
catch-up on connect, and the Runs view with its controls and history. `status()` counts it all:
`runs`, `inlet`, `arrivals`, `proactive`, `arrival_audio`, `push`, `context_strip`, and every
code D5 adds is a named constant listed in `embodiment explain` (`tests/test_d5_release.py` pins
both). The state files carry format versions (`runs.json` 1, `arrivals.json` 2, the push key and
subscriptions 1); an older store module sets a format 2 arrivals file aside, so a roll back loses
nothing but starts with an empty arrivals list. **The still strip** (task t23, after 0.27.0,
`web/src/components/ContextStrip.tsx`, `web/src/strip/`): a band of dots on top of the chat,
drawn by the released `@culture.dev/embeddings-tumbler` 0.15.0 still form (exact pin; the build
copies its file unchanged into `web/dist/vendor/` and the no-external-origin check compares it
byte for byte), loaded only when the strip is on. OFF unless `EMBODIMENT_CONTEXT_STRIP=on` (also
`1`, `true`, `yes`; `0`, `off`, `false` and `no` are valid and off; only a value in neither list
reads `status()["context_strip"]["switch_valid"]` false, and is off too); off, the points route
answers `state: "off"` and nothing is chunked or embedded, and the page shows no strip.
`status()["context_strip"]["enabled"]` is the switch, `embedder` whether an embedding role is
bound. The page builds the viewer's set from vectors and order only: every label is `""`, model
and provenance are constants in `web/src/strip/stripSet.ts` (the contract requires them; a
proposed deviation from h51 awaiting the owner). Its live picture is NOT VERIFIED.
**What was run, and on what:** a development machine's test instance, not the always-on unit,
typed turns and requests only (`docs/live-test-results/2026-12-13-*.md`); its gateway has no
local speech or embedding backend; one web push to an iPhone from a throwaway page. **NOT
VERIFIED:** an arrival through a real speaker and microphone, barge-in stopping an arrival's words within 0.2 seconds (o10; the tests show only that no further sentence is spoken and the daemon's barge-in path ran, against fakes: it is NOT VERIFIED until measured with a real speaker and microphone on the rig), the points against a real embedding
backend, the page's Push switch on a phone after the probe, a real `arrivals.json` from the live
unit through the format 2 migration, the rollout and the roll back on the live unit, and the rig.
A long-waiting question (46 minutes) was answered through Gwen and the core's run did not
continue: the harness had stopped waiting after about 10 minutes; culture-agents 0.22.1 fixes
it (a core older than that cannot take an answer after about 10 minutes). Off by default (owner decision, 2026-12-15): proactive
turns (`EMBODIMENT_PROACTIVE_TURNS=on`), arrival audio (`EMBODIMENT_SPEECH_LEVEL=normal` or `urgent`)
the runs lane (its three names) web push (`EMBODIMENT_WEB_PUSH=on`) and the event inlet (`EMBODIMENT_EVENT_INLET=on`; its credential must then also be handed to a
relay by hand before anything arrives) and the still strip (`EMBODIMENT_CONTEXT_STRIP=on`) (see `docs/rollout-d5.md`).
Device voice (owner decision d8, 0.29.0; `daemon/device_voice.py`, `daemon/app/dx/device_ear.py`,
`http/server/ear.py`, `web/src/audio/deviceEar.ts`): OFF unless `EMBODIMENT_DEVICE_VOICE=on` (the
same words). On, `GET /api/ear` is a WebSocket upgrade behind the same guard as every route,
relayed to a `RemoteEndpoint` on loopback whose per-connection secret only the relay sends; the
daemon attaches it as the ear `device` with `attach_ear`, so replies, the arrival tone and the
warm-up go through that endpoint's `play`; the endpoint paces sends to at most 0.25 s ahead of an
estimated playout clock (`playing` true until it ends) and `stop_playback` sends the device one
`response.interrupted`, which flushes the page's player. Live off loopback uses the page's own device; on
loopback, or off, the room ear as before. Off, `/api/ear` is the unknown-route 404 and only
`status()["device_voice"]` is new. A real phone, Access on the upgrade and barge-in timing on a
phone are NOT VERIFIED.
The barge-in decider (owner decisions 2026-12-21, 0.29.1; `daemon/barge_decider.py`,
`daemon/app/dx/barge_hold.py`, `dx/barge_lane.py`, `audio/remote/pause.py`): OFF unless
`EMBODIMENT_BARGE_DECIDER=on` (the same words). On, a `speech_started` while Gwen speaks, or while
a reply is generated, through an endpoint with `pause_playback`/`resume_playback` (the device
ear's `RemoteEndpoint`; the room's `HostEndpoint` has none and keeps today's stop) does NOT pause
or supersede: the segment is tracked (keyed uniquely, so an empty `item_id` never collides). Its
transcript decides: empty, nothing; words go to the gateway's decider (`DeciderClient`, one
`addressed` question, threshold 0.5) with the reply being spoken; at or above is today's
`_barge_in` and the words are a turn; below, nothing, and the words are a `heard` row in the
transcript log (never a turn). No `speech_stopped` 2 s after the onset pauses her (the endpoint's
pause, and `_voice_speak` holds a reply's next sentence) until decided; then no stop within 8 s
more, or no transcript 1.5 s after the stop, is a barge-in. A bound and a transcript claim a
segment under one lock (only one owns it); decisions run in order on one lane thread; any failure
(decider, answer, queue, timer) is a barge-in. After one resume, a later sustained segment of the
same reply (a counter advanced wherever a new reply starts speaking) does not pause. The cost
the owner accepted: an interruption shorter than 2 s is heard over her until decided (about 1 to
2.6 s). Off, the only change is `status()["barge_decider"]` (and the device endpoint's own pause
counters). A real phone and a real decider are NOT VERIFIED.
Spoken stream and spoken thinking (0.30.0; `daemon/spoken_stream.py`, `daemon/app/dx/spoken.py`,
`voice/prefetch.py`): both OFF unless set; unset, request bodies and speech are unchanged and only
`status()["spoken_stream"]` and `status()["spoken_thinking"]` are new. `EMBODIMENT_SPOKEN_STREAM=on`
streams a spoken turn's first completion (not a translated one) and speaks each sentence as it
completes (`StreamedSpeech`, one thread), after the per-sentence clean (secrets, forged
`[done: ...]` lines; a sentence still holding the mark is never spoken). The first sentence is cut
at its first semicolon or colon (never a comma or a dash) when longer than 40 characters; the first two go alone; from the
third, waiting sentences go as one request (`Voice.speak_whole`, sized by `group_chars` from the
measured synthesis cost and the queued audio, cut by the library's `split_parts`); a breath
(`STREAM_BREATH_S`, 0.53 s) goes before each later request while audio is queued. The whole-reply
checks run when the completion ends and the row keeps the checked text plus `said`; what they add
is spoken after (moved from before speech to after it, recorded as `spoken_differs`, counted as
`differed`). Pre-tool text is spoken; an answer repeating it is not said twice. Sentences the
stream voiced count as spoken before the reply's loop looks for a memory
(`BackgroundRecall.already_said`), so a memory landing mid-stream never makes her repeat the
reply. The sink cleans the step's whole text first (any `[done:` line removed, open or closed;
secrets scrubbed before the reply bound) and leaves an unterminated tail to the loop; a group is
at most 408 characters (`GROUP_MAX_CHARS`); `said` means queued to the voice; a stalled speaker
gives up (`app-spoken-stream-failed`); a 400 to `chat_template_kwargs` is recorded
(`app-spoken-thinking-refused`) and asked again without it. The streamed
deadline bounds silence between chunks. `EMBODIMENT_SPOKEN_THINKING=off` sends
`chat_template_kwargs: {"enable_thinking": false}` on spoken-turn completions only (the owner's
choice for the live unit; a trade against answer quality). Streaming playback on a real phone is
NOT VERIFIED.
Spoken fillers and the think tool (0.31.0; `daemon/spoken_fillers.py`, `daemon/app/dx/fillers.py`,
`Voice.keep_phrase`/`speak_filler` in `voice/prefetch.py`): both OFF unless set; unset, request
bodies, tool lists and speech are unchanged and only `status()["spoken_fillers"]` and
`status()["spoken_think_tool"]` are new, except that with `EMBODIMENT_SPOKEN_STREAM=on` a silence
chosen after streamed words now writes its row (`silent_after_speech`; a fix needing neither switch). `EMBODIMENT_SPOKEN_FILLERS=on`: on a spoken turn's own
thread only, a fixed phrase (per language and kind, rotated, kept as audio per voice, played only
when kept) when a completion step returns tool calls (not `stay_silent`; not after her own words
were spoken), at `SLOW_START_S` (3.0 s, the slow tail of measured first audio) after end of speech with nothing of the answer ready, and
`still` every `STILL_EVERY_S` (6 s) of idle work (at most `MAX_STILL`, 2; `MAX_PER_TURN`, 4, in
all). An answer sentence marks the turn when ready and is handed to the voice under the turn's
gate, so a filler never interleaves with it; a filler never waits (a held gate or a held
barge-in floor drops it), the turn's end waits at most `END_WAIT_S` for one, and starting
fillers cannot fail a turn; phrases warm at ear attach, never during a spoken turn, retried
after `WARM_RETRY_S`; the row has `fillers`, never in the reply text (a silent turn with a
filler: ledger note `app-fillers-before-silence`, no row).
`EMBODIMENT_SPOKEN_THINK_TOOL=on` (effective only with spoken thinking off and the field not
refused by the gateway; `reason` says why not; `daemon/app/dx/think_tool.py`) adds `think_it_through`
to spoken turns' tools; when the model calls it, the rest of that completion chain is sent without
`chat_template_kwargs` and no longer offered the tool (no keyword rule decides; the model does;
one think filler a turn). A call after spoken words gets a
`rethink` filler once they are said (`words_before_think`, `think_after_words`); a thinking step is no
voice-latency sample. A real phone is NOT VERIFIED.
Also built (owner decision): the run-claim check (`runs/claims.py`), OFF unless
`EMBODIMENT_RUN_CLAIM_CHECK=on` (the proactive switch's words; `0`, `off`, `false` and `no` are valid and off; only a value in neither list reads
`switch_valid` false, and is off too) and only with the runs lane on. After a reply of the operator's own typed,
recorded or spoken turn (never a mesh or daemon-started turn) in which no run tool was called,
not empty, not a chosen silence, not a failed turn's fixed text and not a spoken reply superseded
before a word of it was voiced, its worker thread asks the gateway's decider one question
about the reply alone (a JSON-encoded `REPLY:` block, judge-never-obey, the gate's client and
deadline): does it claim Gwen started, stopped, steered or answered a run? At 0.8 or more a fixed
sentence (`replies.claim_correction`, Hebrew or English) is written as Gwen's row marked
`correction: "run-claim"`, published as a `reply` event with the same marker, both naming the
corrected reply's `turn_ref` (minted per operator turn, on the reply row, the typed reply's
event and chat result and the spoken turn's `transcript` event) as `corrects`; the page, the
history fold and the voice transcript attach it by that reference, never by position. When the
operator spoke again before the decision came, the row is written after the later reply in the
late wording (`late=True`: it corrects an earlier reply, not the last one). It is offered
through the Unprompted seam when the turn was spoken and live voice is on, and spoken through
`_speak_unpublished` (one `reply` event, the marked one). A timeout, error, other shape or
lower probability adds nothing. `status()["run_claims"]` counts it. It comes about a second after
the reply it corrects, does not prevent it, and is measured against its own list only
(`tests/fixtures/decider/reply-claims.json`, `scripts/measure-reply-claims.py`), run on
2026-12-15 (`docs/live-test-results/2026-12-15-reply-claims.md`): no clear reply corrected in
80; of 16 replies the wording was not tuned on, 13 as expected and 3 claims missed.

**Shipped in 0.24.0 (#117, merged to `main` 2026-10-31;
spec `docs/specs/2026-10-31-gwen-personas-model-choice-culture-residency.md`):
personas, a chosen model, a translator, and Gwen on the mesh.** The before-state,
quoted from the code at the spec's export commit (`8182fa8`): `turn.py` had one
`ROLE_SENSES = "senses"` and one Hebrew `SYSTEM_PROMPT` ("עני בעברית, במשפטים
קצרים וטבעיים לדיבור", every reply written to be spoken), and the daemon had no
mesh connection. Now: `personas.py` / `persona_prompt.py` (the Personas tab,
`/api/personas`, a private 0600 store; the built-in Gwen's spoken prompt is
byte-identical to that `SYSTEM_PROMPT`, her typed prompt drops the speech-only
lines, deviation d1), `capabilities.py` (`/api/models`, polled every 60 s; the
chosen role per conversation; `app-text-model-unavailable` is distinct from
gateway-down and never falls back; trace `chat_role`/`chat_model`/`chat_host`),
`voice_latency.py` (voice gated: `senses` exempt, any other role speaks only after
its latency is measured; since 0.28.1 `EMBODIMENT_SPEAKER_ROLE` names the configured
speaker, the exempt role and the default of a built-in Gwen conversation, `senses`
when unset or not a role name, `status()["models"]["speaker"]`), `translate.py` (the Gemma translator, read only from the
persona's `translate_via`; the chosen role sees English, search uses the operator's
words, `remember` stores the model's English with the operator's sentence beside it and
`forget` matches either, d6), and `mesh_client.py` / `mesh_tools.py` / `mesh_asks.py`
(`spark-gwen`, Gwen's daemon holding its own agentirc connection, no harness
and no second model speaking as her; `ask_culture` posts only the question as its
own thread; answers arrive later, also after expiry, marked, d2; `embodiment
mesh` prints the setup and runs nothing). **Any agent on the mesh may talk to
her and gets a normal turn, memory included** (operator q6/q9: "local agent is
allowed to know local memory", "this mesh is local or only trusted servers"), so
**a newly linked server is a new reader of her memory**, and agentirc does not
authenticate a nick. Since 0.25.0 she publishes culture's PRESENCE (`+A`, idle/thinking/
draining), so culture can list her as a resident (seen once on spark, from a test daemon); with
`CULTURE_AGENT_SECRET` injected by `grant run` (read once, removed from the environment) she logs in
with SASL PLAIN, and a refused login stops only the mesh lane. Activation is the operator's.
English is text-only: lobes `tts` is Hebrew-only. **Not measured, not claimed:**
Hebrew quality of the non-Gemma roles, the English `remember`/`forget` call rate,
voice latency per role and for the translator, mesh answer latency. Culture-rules
workflow management is later.

- **Spec:** `docs/specs/2026-09-21-realtime-embodiment-app.md` — 50 claims, 33
  honesty conditions, after a rigorous `/challenge` pass.
- **Plan:** `docs/plans/2026-09-21-realtime-embodiment-app.md` — 22 tasks in 7
  waves, 26 obligations, 9 risks. The approved implementation split sits beside
  it (`…-split.md`). `devague plan status` is the live state.
- **The archive:** the strategist tier, the configuration lane, the muse,
  drones, `examples/` and every live-test result were removed in one reviewed
  PR. The tag **`archive/pre-realtime-0.14.0`** is that commit's parent — the
  last tree that contains them. Restore a file with
  `git show archive/pre-realtime-0.14.0:<path>`; cite it, don't resurrect it
  wholesale. The earlier specs, plans and delivery records stay in `docs/` and
  `.devague/` as history.

**Why it was archived**, in the old package's own words rather than this
file's: three cycles running, the published verdict was *mechanism proven,
value not*. ScopeBench Stage 1 returned `INCONCLUSIVE`; the one matched live
control had the governed arm spend 189.6 s and 3663 strategist tokens to apply
**zero** directives for a materially identical answer; the configuration lane
shipped with its value unmeasured; the muse measured a 1.2% intervention rate
for 2.4–4.4× the token cost. Every tier shipped opt-in and off, nothing ran as
an app, and no sibling repo imported the package.

**The redesign makes no value claim either.** It is accepted on one rig, its
usefulness is unmeasured, and the plan's acceptance task (`t21`) publishes
latency as measured, including if it is bad. Known from the integration runs
and not yet measured: the gateway's segmenter can drop the first word after a
silence (3 of ~8 synthetic utterances; the operator's ~30 live turns did not
show it).

### Three lessons the archived cycles paid for

They outlive the code, so they stay here.

1. **A clock sized against the wrong quantity silently becomes the
   measurement.** A 300 s request timeout censored a completion-length
   distribution; a 600 s gateway read timeout — in a process no client value
   could reach — cost a live series two repetitions. Derive every clock from
   the quantity it bounds. This bears directly on a voice loop: a recall
   deadline, a TTS timeout and a barge-in bound are all clocks.
2. **A mechanism that holds on every structural check can still buy nothing.**
   Structural proof and measured value are different claims. Publish the second
   one when it comes back negative.
3. **A tier can be correctly wired, fully armed, and still do nothing — with
   every counter at zero and no error anywhere.** `armed == True` is not
   evidence that something is alive; a counter that increments is. For the
   daemon: a healthy-looking `status` is not evidence that Gwen heard anything.

## Where embodiment sits

| Layer | Package | Owns |
|-------|---------|------|
| Surface | `agentfront` | "Agent First Interface" — CLI / MCP / HTTP / TAUI fronts |
| Tools | `shell-cli` | The file-and-shell tool surface + approval policy |
| **Loop + presence** | **`embodiment`** | **Perceive → decide → act, and the presence between acts** |
| Models, ears, voice | `lobes-cli` | The gateway, role resolution, `/v1/realtime`, STT and TTS |
| Memory / trust | `eidetic-cli`, `coherence-cli` | Durable recall + provenance; consistency signals |
| Product | `colleague` | The coder-agent harness |

`lobes-cli` is reached **over the network only** — never imported. It ships no
Python client; embodiment writes its own against the documented wire
(`lobes/realtime/_wire.py`, `_session.py`, `docs/realtime-pipeline.md` in that
repo).

`colleague` was to be the first consumer of the extracted loop, proposed in
[colleague#358](https://github.com/agentculture/colleague/issues/358). That
proposal predates the redesign; whether it still stands is colleague's call and
the operator's, and any update goes through the `communicate` skill — never a
push.

## Identity — embodiment, and the Gwen it ships

Two distinct identities live in this repo. Do not conflate them.

### 1. This agent (the repo's own mesh identity)

```yaml
# culture.yaml
agents:
- suffix: embodiment
  backend: colleague
  model: sakamakismile/Qwen3.6-27B-Text-NVFP4-MTP
```

`backend: colleague` fixes the **resident prompt file** to
`AGENTS.colleague.md` — that is what the mesh runtime reads. This `CLAUDE.md`
is Claude Code's guidance file and is *not* the backend-consistency target.
`embodiment doctor` checks the same two invariants `steward doctor` does, plus
a skills-present warning.

### 2. Gwen — the teammate we ship

Gwen is one prompt-visible teammate. The name came from **G**emma + Q**wen**,
and it stays: the speaker is a Gemma, and a later stage gives Gwen a tool that
operates Qwen Code through the `worker` role.

The rig, **as the gateway reported it on 2026-10-31** (`GET /capabilities`,
probed through `grant run`; `ready`/`loaded`/`member` are the gateway's own
fields). Roles resolve **by name**, never by parsing model names, and this
table drifts — re-probe before relying on it:

| Role | Model | State | Gwen uses it for |
|------|-------|-------|------------------|
| `senses` | `nvidia/Gemma-4-26B-A4B-NVFP4` | ready, loaded, local (no `member`) | **the speaker** — generates every spoken reply; the default chat role |
| `stt` | `ivrit-ai/whisper-large-v3-turbo` | ready, loaded, local | ears (Hebrew); also clip transcription |
| `tts` | `notmax123/BlueTTS2.5-onnx` | ready, loaded, local | voice (Hebrew only; no English voice) |
| `worker` | `nvidia/NVIDIA-Nemotron-3.5-Bolt-74B-A9B-24GB` | ready, loaded, local | a choosable chat role (text; voice only once its latency is measured); later Qwen Code behind a tool |
| `cortex` | `unsloth/Qwen3.8-27B-NVFP4` | ready, not loaded, proxied (spark2) | a choosable chat role, same gate |
| `hand` | `LiquidAI/LFM2.5-1.2B-Instruct` | ready, not loaded, proxied (spark2) | a choosable chat role, same gate |
| `gemma2-embed` | `google/embeddinggemma-2` | ready, not loaded, proxied (thor) | **the embedder Gwen uses** — semantic recall, by role name |
| `embedder` | `Qwen/Qwen3-Embedding-0.6B` | ready, proxied (spark2) | not used |
| `reranker` | `Qwen/Qwen3-Reranker-0.6B` | ready, proxied (spark2) | not used |
| `stt-en`, `stt-he` | `ivrit-ai/whisper-large-v3-turbo`, `ivrit-ai/zipformer2-66m-streaming-he` | ready | not used (the daemon asks for `stt`) |
| `muse`, `associate`, `decider`, `innereye` | — | not ready | not used |

The 2026-10-23 table named `worker` as Qwen3.6-35B and `cortex` as not ready;
both have changed. Which roles the page offers is read live from the gateway,
not from this table.

Gwen **listens and speaks Hebrew** in v1, matching the deployed audio lane.
`senses` does not advertise image understanding on this rig, so a later vision
stage needs another role.

**Design rules for Gwen**, from
[colleague#352](https://github.com/agentculture/colleague/issues/352):

- Reuse the **resolved identity** (`identity.py` → `culture.yaml`
  `nick`/`suffix`, then `.colleague/identity.json`); no parallel persona system.
  The 0.24.0 personas (`personas.py`) do not break this rule. They are a **style layer**
  (language, length, the operator's own text, a default role), never an identity. They
  never set `TurnConfig.identity`, and they change no tool authority, routing or safety
  policy (claim c7).
- Configure Gwen **explicitly**. Never infer an identity from model names.
- **Absent identity ⇒ byte-identical prompts.** This is the acceptance
  criterion that keeps the feature honest.
- Identity framing **must not** modify tool authority, routing, or safety
  policy. It renames who is speaking, never what they may do.
- A single-model run must not claim another mind exists.
- Traces still expose the **actual** contributing role, model, and machine.
- Role names are design metaphors for allocating responsibility across model
  seams, not claims about cognition.

### The realtime interface (lobes) — what the redesign decided

The gateway serves a `/v1/realtime` WebSocket: server-VAD segmenter, pcm16 @
24 kHz, base64 JSON events, a conversational-floor model, a TTS lane. The
operator's decisions, recorded in the spec:

- **Ears-only, and the daemon runs the turn.** The client never sends
  `response.create`. lobes *can* now run the whole turn server-side; the
  redesign declined that so memory (and later vision and tools) can enter the
  prompt. The daemon takes the transcript, recalls, calls `senses`, and speaks
  through `POST /v1/audio/speech`.
- **The daemon owns barge-in.** An ears-only session never receives
  `response.interrupted`, and lobes accepts `aec_mode` without acting on it. On
  `speech_started` during playback the daemon stops its own speaker.
- **Hot mic on `start`** was the decision, always visible, always mutable, with
  mute enforced in the capture path before encode — not in the UI. **Superseded
  for the default by d6 (operator, 2026-10-24):** live voice is OFF until the
  page's Live button opts in (`/api/voice/start`), off again on `/api/voice/stop`,
  and re-enabled at will; `embodiment start --listen` (`EMBODIMENT_LISTEN_ON_START=1`)
  keeps the hot mic on start. Visibility and the capture-path mute still hold.
- **Hardware echo cancellation**, on the operator's word, so the session
  declares `aec_mode=aec`. It is unmeasured until `t21`, which checks that Gwen
  never transcribes her own voice.
- **One active ear at a time.** lobes says concurrent realtime sessions are not
  yet validated. Host devices, the browser, and later a robot relay implement
  one endpoint interface; the inbound side speaks the lobes wire so a Reachy
  Mini needs a URL and a secret, not a new protocol.
- **The session never crosses machines.** The gateway refuses to tunnel a
  WebSocket to a proxied peer, so the daemon needs a gateway whose `stt` lane
  is local. The session is audio-only; vision is a separate
  `/v1/chat/completions` call.
- **Degrade, never raise.** A missing extra, a dead gateway, no audio device, a
  mid-session drop: each is a recorded degradation and a running daemon.

## Constraints that are not yours to resolve by guessing

- **Dependencies are human-gated** (deviation `d2` of the first cycle,
  superseding the original zero-dependency rule). `tests/test_zero_deps.py`
  (the pinned sets are in `tests/_zero_deps_support.py`) pins the exact approved set — today `eidetic-cli`, `coherence-cli`,
  `events-cli` — and fails on any delta in either direction, naming what
  approval is being requested. Install footprint and import footprint are
  pinned **separately**: `neo4j`, `pymongo` and `paho` are installed and never
  imported at module scope, and that smaller set must not be "fixed" to match.
  Plan task `t3` is where the redesign's new dependencies get approved.
  Consequence recorded so it is not rediscovered: colleague's own zero-deps
  test fails if colleague ever depends on this package.
- **C2 — do not overclaim the name.** `reachy-mini-cli` owns the robot body and
  has its own `agent embody` layer; `reachy-lobes` its local brain. This package
  is **software presence**. State that in the README and in `explain` output
  rather than leaving it to inference.
- **C3 — degradation must be observable to the host.** Presence is a felt
  claim, and the worst outcome is an app that *appears* attentive and is not.
  Every degradation records a transition; nothing degrades silently. Known
  trap: eidetic falls back to lexical recall **silently** when the embedder is
  down, so the daemon must report the recall mode actually in effect (semantic,
  or keyword by rollback or by degradation) rather than the one it was asked for.
- **The verbatim invariant.** `ContextPacket.original` comes from the caller's
  input **verbatim, never from model output**, and intake **never raises**.
- **Privacy of the room.** `continuity.py` pins `DEFAULT_VISIBILITY = "public"`
  and this repo commits `.eidetic/memory/`. Anything the daemon writes must
  default to the **private** store under a pinned data dir. **Recordings are kept
  (d10, d11; operator, 2026-10-24: "a recording is truth"):** `daemon/recordings.py`
  is the ONE writer of audio — every page clip before transcription, and every
  room-mic utterance (speech_started to speech_stopped, cut from a bounded tap by
  stream time; silence between utterances is not written) — 0600 under
  `<state>/recordings/`, capped, refusing (never deleting) past the cap; S3 archive
  is #99. Transcripts go to a private, size-bounded per-session log, every turn
  tagged `via` (d7) and with typed timestamps (d12: created, recorded, witnessed,
  received, transcribed, generated; the page's times marked `by: client`).
- **Loopback is not authentication.** A Cloudflare tunnel delivers remote
  requests from `cloudflared` on 127.0.0.1. Every state-changing request — and
  the event stream, which carries the transcript — needs a Host and Origin
  allow-list **and** the install secret. The one exception is the public Host
  (the one configured with `--public-hostname` / `EMBODIMENT_PUBLIC_HOSTNAME`)
  with the Access env set: there a valid Cloudflare Access assertion for an
  allow-listed email replaces the secret. With the Access env unset, no Host
  is public.
- **Recalled memory is untrusted data.** The public eidetic pool is writable by
  every agent on this host. Recall enters the prompt at one point, quoted and
  attributed (`KNOWLEDGE_ATTRIBUTION`), never as instructions.
- **Provisioning and cross-repo posts are the operator's acts.** Nothing here
  runs `cultureflare … --apply`, and nothing is posted to a sibling repo
  without an explicit go-ahead. Draft, then ask. **One exception, by the
  operator's decision (q1, 2026-10-31): Gwen's own mesh posts are hers.** What
  `spark-gwen` says on a listed mesh channel (the `ask_culture` question) goes
  through her own turn path and needs no go-ahead. **Issue posts stay the
  operator's** — including the culture-side change to list her as a resident
  (agentculture/culture#506): draft it, then ask.

## Commands

```bash
uv sync                                            # create .venv, install dev deps (incl. teken)
uv run pytest -n auto                              # full suite, parallel
uv run pytest tests/test_cli.py::test_whoami_text  # a single test
uv run pytest --cov=embodiment --cov-report=term   # coverage (gate: fail_under=60)
uv run embodiment whoami                           # identity from culture.yaml
uv run embodiment learn --json                     # structured self-teaching prompt
uv run embodiment doctor                           # agent-identity invariants
uv run teken cli doctor . --strict                 # the agent-first rubric gate CI enforces
```

Lint stack — CI's `lint` job runs all of these; line length is **100** everywhere:

```bash
uv run black --check embodiment tests
uv run isort --check-only embodiment tests
uv run flake8 embodiment tests
uv run bandit -c pyproject.toml -r embodiment
markdownlint-cli2 "**/*.md" "#node_modules" "#.local" "#.claude/skills" "#.teken"
python3 scripts/check-file-length.py               # every tracked .py/.ts/.tsx at or under 400 lines
```

CI (`.github/workflows/tests.yml`) has three jobs: `test` (pytest + SonarCloud,
which self-skips when `SONAR_TOKEN` is empty — fork PRs stay green), `lint`
(the stack above plus the rubric gate), and `version-check` (PR-only; blocks
merge when `pyproject.toml`'s version matches `main`). `publish.yml` pushes to
TestPyPI on PRs from this repo and to PyPI on merge to `main`, both via Trusted
Publishing.

## Code map (what exists today)

A module that grew past the 400-line cap is a package: the folder carries the
module's name, its `__init__.py` re-exports the public names so every import
path still works, and the parts are files inside it. Examples: `daemon/app/`
(`DaemonApp` is assembled in `wiring.py` from the 33 mixins in `dx/`, `main` is
in `entry.py`), `memory/`, `loop/`, `mesh_client/`, `http/server/`,
`http/guard/`. Rules for this layout: a private name (leading underscore) is
imported only inside its own package; no part imports its own package back; a
test patches a name in the module that uses it. Tests are split by theme
(`tests/test_<module>_<theme>.py`, helpers in `tests/_*_support*.py`); a test
that reads source reads the whole package (`tests/_package_sources.py`).

```text
embodiment/
  loop.py               the bounded tool loop; termination proved by AST tests
  subagent.py           delegation as an injected seam, bounded by arithmetic
  context.py media.py   context windowing; media handling   (both needed by loop)
  contract.py           the shared data contract
  presence_engine.py    the pump - no TTY, no thread, no clock
  presence.py           the pure policy half (cadence + clarify)
  perception.py         verbatim-invariant intake + never-raise
  identity.py           resolved identity
  framing.py            pure prompt framing; absent identity => identical prompts
  personas.py           operator-authored personas: private 0600 store, language he/en/none,
                        length; built-in Gwen is the default
  persona_prompt.py     composes the persona's prompt; spoken Gwen byte-identical, typed drops
                        the speech-only lines (d1)
  capabilities.py       lobes /capabilities poll (60 s), the roles the page offers, chosen
                        role per conversation, app-text-model-unavailable
  voice_latency.py      background voice-latency probe; the gate on non-senses voices
  translate.py          the Gemma translator (persona translate_via); original text kept
  mesh_client.py        spark-gwen: Gwen's own agentirc connection (stdlib), degrade-never-raise (facade; the parts are mesh_values, mesh_wire, mesh_presence, mesh_client_{state,api}, mesh_session, mesh_sasl, mesh_receive)
                        + PRESENCE (MODE +A, PresenceGauge driven by the chat seam; #121)
  mesh_tools.py         ask_culture + the mesh write guard; mesh answers fenced as untrusted
  mesh_asks.py          open asks, late answers (d2; mesh_asks_match, mesh_asks_book hold the parts); cli/_commands/mesh.py prints the setup
  mesh_judge.py         "was it for me?": a small senses call picks which ask a line answers (d7)
  senses_text.py        SENSES_GROUNDING + KNOWLEDGE_ATTRIBUTION (measured text)
  continuity.py         the eidetic/coherence seam, in-process
  decider.py            the gateway's decider role (POST /v1/systemone): typed questions,
                        a probability each, 2.5 s deadline, errors as codes, key never shown
  events.py             optional observer onto events-cli (MQTT)
  turn.py               ONE spoken turn, driven through loop.run; never silent unless the
                        model calls stay_silent; never raises
  tools.py              ToolRegistry (empty by default; the daemon binds remember + forget
                        + stay_silent) + bind_tools; the additive tool seam
  silence.py            stay_silent(reason) (issue 90): the one way a turn may end silent;
                        no fallback, no degradation, its own counter and `silence` event
  runs/                 the D5 run path, wired; off unless EMBODIMENT_RUNS_* are set:
    config.py           RunsConfig.from_env: agent, harnesses, repos (set together), socket
    book.py             the run book (runs.json, 0600): key and request on disk before a
                        submit; run id, token, cursor, conversation, state (incl. `gone`)
    lane.py             RunsLane: submit and stop within 2 s (o2), keep a plan the core may
                        have taken and resend it by key, the lane thread, status
    follow.py           RunReader: each unfinished run by cursor; one run's failure is its own
                        (paused, never dropped); an arrival on disk before the cursor passes
    tool.py             start_run / stop_run / steer_run / answer_run specs
    gate.py             the run-control gate: the decider reads the operator's own words and
                        the proposed action (and a text answer's question, untrusted), each
                        JSON-encoded; asked and matches must reach 0.8; fails closed;
                        a guardrail check, not authentication
    control.py          RunControl: list, show, steer, stop, answer for routes and tools
    words.py            ByWords: steer and answer from the operator's words; never guesses
                        which question an answer is for
    claims.py           the run-claim check: the decider reads a reply with no run tool call;
                        a claim gets a fixed correction naming the reply it corrects;
                        own worker; off by default
    client.py           the control client, CITED from culture-agents' reference client
                        (`reference/python-client/control_client.py`, commit 28495b2): stdlib
                        only, Unix socket only, routes AST-pinned; the cited part is hash-pinned
                        (`tests/test_runs_client_cited.py`), change it upstream first
    client_events.py    the event follow and resume, cited with it (`control_events.py`); the
                        two files do not import each other
  library/              the optional library read path (gwen-is-pocketchat, 0.18.0):
    client.py           GET-only by construction (AST-pinned), `gets` counter, deadline,
                        redirects refused; EMBODIMENT_LIBRARY_URL / _KEY from the env only
    epub.py             stdlib EPUB text extraction under member/size/char caps
    markdown.py         Markdown items read (headings/paragraphs/links; tags stripped,
                        entities decoded, capped); `clean_text`
    extract.py          `extract_item`: a zip is an EPUB, anything else Markdown;
                        todo items are never indexed (no caller since the sync
                        went; not yet deleted)
    retrieve.py         RetrieveClient: the ONE POST (/api/rag/retrieve, hybrid), AST-pinned,
                        four declared codes, no score floor, todo/discord kinds dropped
    document.py         an item's /text as sections and paragraphs (LibraryClient.fetch_text)
    checklist.py        checklist lines with their ids (`pocket.<uuid>.<n>`), recording_id_of
    todo_source.py      TodoSource: lists kind=todo items, re-reads the changed ones
    index.py            DocumentIndex: now used only by conversations.py; its library-only
                        code (reconcile, versions, the title vector) is unused since
                        0.23.0 and not yet deleted
                        (sync.py is gone: Gwen keeps no copy of the library)
    reading.py          read_item (a whole item) + fetch_source (only a link the item lists)
    web.py              the fetch: http(s), public addresses only (pinned connect, redirects
                        re-checked), GET, 2 MB / 15 s; no other module reaches the web
    conversations.py    Gwen's own past conversations (d8): settled ones indexed in a
                        separate 0600 index, labelled by `via`; search_conversations
    tools.py            search_library + read_passage over retrieve and /text, built per
                        turn with a CitationCollector; results fenced as untrusted
  memory.py             RoomMemory over continuity: private, pinned, deadline-bounded;
                        render_recalled is the ONE place recall enters a prompt
  session.py            the conversation: explicit-ask detector (Hebrew/English), the
                        turn queue, supersede on barge-in, summary on close
  safe_reason.py        degradation reasons that never carry speech, a secret or a raw id
  bus.py                in-process event bus + optional MQTT publish; redact at publish (facade; bus_{common,schema,subscription,state,lifecycle,broker} hold the parts)
  audio/features.py     FeatureExtractor: streaming min/max envelope + level, no IO
  audio/endpoint.py     AudioEndpoint protocol (+ NullEndpoint): start_capture, play,
                        stop_playback, playing, sample_rate, close -> EndpointCloseReport
  audio/host.py         the reSpeaker through pw-record/pw-play (arecord/aplay fallback,
                        d4): targets by pipewire node name, link verified, own stream by
                        client pid, mute in the capture path; imported only inside
                        daemon/app_main.py:main() (AST test)
  audio/remote.py       the inbound /v1/realtime endpoint (browser ear / robot relay):
                        first-message auth, one peer, bounded handshake reclaim
  realtime/wire.py      the lobes /v1/realtime wire, typed
  realtime/client.py    RealtimeEars: ears-only client (never response.create), bounded
  http/guard.py         install secret + Host/Origin allow-list + Access assertion seam
                        (refusing unless the Access env is set, then Access replaces the
                        secret on the public Host only); the secret file, 0600, race-free
  http/server.py        loopback (or --bind-public) HTTP: static dashboard, SSE
                        projection with a last-ditch redact, control API under a deadline
  http/run_routes.py    /api/runs (list, show, steer, stop, answer) and /api/arrivals, guarded;
                        no response holds a token
  arrivals/store.py     arrivals.json (0600, format 2): deduplicated by id, a relayed event
                        under `relay:<id>`; relayed events dropped by age or a known run;
                        the run reader's own never dropped for age; past 500, seen and
                        relayed pruned first, an unfinished run's never; a pruned relayed
                        id stays a duplicate for 24 h; `seen` (the operator's) and
                        `entered` (read by a completion) kept apart
  arrivals/default.py   the default conversation for events (arrivals-default.json, 0600, format 1)
  http/arrival_default_routes.py  GET/POST /api/arrivals/default: read, move, new, live; guarded
  daemon/arrival_turns.py  a turn the daemon starts for an arrival (t17): one completion, no
                        operator words, one conversation's arrivals in the one fence,
                        stay_silent only; gives way to the operator; capped;
                        EMBODIMENT_PROACTIVE_TURNS (off by default)
  daemon/arrival_fence.py  the fence: what an operator turn's completions take (oldest first,
                        8 at most, only what was shown marked read) and the urgent repeats
  daemon/arrival_voice.py  an arrival in the audio (t19): a tone, then her words at a gap
  daemon/context_strip.py  the strip's points (t20): vectors and counts, chunked off the turn
                        thread; `status()["context_strip"]`; EMBODIMENT_CONTEXT_STRIP (t23,
                        off by default)
  daemon/push_relay.py  the push worker on an arrival; http/push_routes.py the guarded routes
  push/                 web push (t24): keys.py (VAPID, 0600), subscriptions.py
                        (endpoints on an allow-list of push services), service.py (level and
                        count only; never raises), sender.py (pywebpush, the one outbound POST)
  daemon/state.py       state dir (0700), bounded log, crash-durable degradation ledger,
                        per-session transcript logs (0600)
  daemon/lifecycle.py   start/status/stop by (pid, starttime) identity; never raises
  cli/__init__.py       parser + dispatch; _CliArgumentParser routes argparse
                        errors through the structured format; _json_hint is
                        pre-set from raw argv so parse-time errors honour --json
  cli/_errors.py        CliError{code,message,remediation} + exit-code policy
  cli/_output.py        emit_result / emit_error / emit_diagnostic
  cli/_commands/        whoami, learn, explain, overview, doctor, cli, start, status, stop, tunnel, memory,
                        history
  daemon/app.py         the daemon: one ear, the ears session, session + memory + voice, the
                        HTTP surface, close(deadline) with derived shares; degrade, never raise
  voice.py              Voice.speak: sentences -> /v1/audio/speech -> endpoint, paced features
  voice/prefetch.py     synthesis ahead of speech and the short first piece; only with
                        EMBODIMENT_SPOKEN_STREAM (off by default)
  daemon/spoken_stream.py  the spoken stream and spoken thinking switches and the stream's
                        sentence sink; daemon/app/dx/spoken.py the turn's side of both
  daemon/spoken_fillers.py  the spoken fillers and think tool switches and timing (phrases in
                        spoken_fillers_text.py); daemon/app/dx/fillers.py and think_tool.py
                        the turn's side of both
  daemon/history.py     the history pane: reads the session logs, bounded; the `via` tags and
                        what each is worth (d7); when a conversation has settled
  daemon/recordings.py  the ONE writer of audio: page clips kept as they arrived (d10)
  daemon/reading.py     read-aloud cursor: reading-positions.json (0600), next/heard/seek/clear
  daemon/todos.py       Gwen's to-do marks (0600), pending until the library line agrees,
                        reconciled against the library's checklists + list_todos / set_todo_done
  cli/_commands/tunnel  prints the cultureflare/cloudflared commands (default host
                        gwen.culture.dev) and the Access env names; never runs them
  cli/_commands/history `history export`: past conversations as JSON, read-only, each turn
                        tagged `via` (d7); no culture-rules consumer: conversations are
                        Gwen's own and indexed in-process (d8)
  cli/_commands/memory  ingest | forget | overview: validate and ENQUEUE only; dry run
                        unless --apply; the daemon is the single writer
  ingest/contract.py    source registry, whole-batch validation, charset-safe stored ids
  ingest/spool.py       atomic enqueue, ordered inbox, receipts-only done/, failed/ keeps
                        reasons and receipt fields never records
  http/access.py        stdlib RS256 Cloudflare Access verifier + operator email allow-list;
                        EMBODIMENT_ACCESS_{TEAM_DOMAIN,AUD,EMAILS} all-or-nothing
  vectors.py            0600 vector cache + the gemma2-embed client
  daemon/drain.py       the single writer for the spool; newspaper issues archived 30 days on
  daemon/recall_events.py  background recall arrival events; follow-up off by default
  daemon/text_turns.py  typed turns, speak-a-message, clip transcription
  explain/              catalog.py: markdown keyed by command-path tuples
web/                    the dashboard (Vite/React/TS): live waveform, transcript,
                        degradations; fetch-streamed SSE with the secret in the
                        Authorization header; web/dist is built, gitignored, shipped in
                        the wheel (t19)
scripts/dual-review.sh  the local review harness: 35B worker drafts, 27B cortex
                        verifies cited lines; one review at a time (kept deliverable)
tests/                  about 6500 tests
.claude/skills/         19 skills, all vendored (cite-don't-import)
docs/skill-sources.md   provenance ledger + re-sync procedure
docs/live-test-results/ only senses-grounding{.md,-probe.py}: the measured
                        evidence tests/test_senses_text.py pins against
docs/plans/…-progress.md the redesign's running state: what merged, what each round found
```

Also merged: `voice.py` (t12: sentence-by-sentence TTS, barge-in owned by the
daemon, a bounded body read, redirects refused), `cli/_commands/tunnel.py`
(t20: prints the provisioning commands, runs nothing), the packaging hook
(t19), the oscilloscope and BrowserEar (t18), and **`daemon/app.py` — the
daemon (t15)**. The gwen-remembers-recordings branch (0.17.0) adds, under the
same rules: `ingest/` (contract + spool), `cli/_commands/memory.py`,
`http/access.py`, `vectors.py`, `daemon/drain.py`, `daemon/recall_events.py`,
`daemon/text_turns.py`, the guard's Access path, the `/api/chat`, `/api/speak`
and `/api/clip` routes, and the dashboard chat view. `turn.py`'s truncation proxy and `is_speakable` stay
unmeasured against the real synthesiser until plan task `t21`.

`start`, `status` and `stop` are the only verbs that touch a process; nothing
under `cli/_commands/` reaches `embodiment.loop` directly — the daemon does.
`framing.py` keeps `frame_muse` and `ROLE_MUSE` (pure text) but no longer has
`muse_system_message` — that needed the archived muse module's `MUSE_AUTHORITY`.

Contracts worth knowing before you add a verb:

- **Every failure raises `CliError`.** `_dispatch` catches it, routes through
  `_output`, and wraps anything else so **no Python traceback ever reaches
  stderr**. Exit codes: `0` success, `1` user error, `2` environment error,
  `3+` reserved.
- **Results to stdout, errors and diagnostics to stderr — never mixed**, in
  both text and JSON mode. Agents parse on this invariant.
- **Every command takes `--json`.** Text errors render as `error: …` then
  `hint: …`; the `hint:` prefix is required by the agent-first rubric.
- **Register a verb** by adding a `_commands/<verb>.py` with a `register(sub)`
  function, wiring it in `_build_parser()`, and adding a matching
  `explain/catalog.py` entry — `tests/test_cli_introspection.py` and the rubric
  gate both check the catalog covers the surface.
- **`culture.yaml` is parsed with a stdlib line-scan**, not PyYAML
  (`whoami.py:read_agent_fields`) — that is what keeps runtime deps empty.
  `find_culture_yaml()` walks up from `__file__`, *not* the CWD, so identity is
  always the agent's own; a wheel install with no `culture.yaml` alongside it
  falls back to literals and `doctor` reports a single info check.

## Conventions

- **Every tracked Python and TypeScript file stays at or under 400 lines**
  (`python3 scripts/check-file-length.py`, run in CI's `lint` job; the web page
  and `tests/` count too). Split into sibling modules by prefix and keep the
  original as the re-exporting facade. The one exclusion is the cited
  `embodiment/runs/client.py` (from its "cited: begin" marker on), which is text
  copied byte for byte from another repository and pinned by
  `tests/test_runs_client_cited.py`; a cited file is never edited here. The
  vendored `.claude/skills/` are exempt for the same reason.
- **Every PR bumps the version** — even docs/config/CI-only PRs. Use the
  `version-bump` skill; the `version-check` job blocks merge otherwise.
- **PRs go through the `cicd` skill** (`devex pr` + SonarCloud gating; `status`
  and `await` are this repo's extensions). Sign online posts as
  `- embodiment (Claude)`; the `cicd` / `communicate` scripts resolve the nick
  from `culture.yaml`, so don't hand-sign inside a body those scripts author.
- **Reach for `ask-colleague` reflexively** — it is the teammate at the next
  desk, and its value is a *second, independent mind* (a different
  backend/model), not a stronger one. Before presenting or opening a PR on a
  non-trivial committed diff, run `review`; for a fresh read of an unfamiliar
  area, run `explore`. Both are read-only in a throwaway worktree, so the
  reflex is always safe. `write --apply` / `write --pr` still needs the user's
  go-ahead. Its output is a second opinion to verify and own, never authority.
- **Frame-first for cross-repo work.** This lane abuts colleague, shell-cli,
  agentfront, eidetic, coherence, lobes and the reachy family. Use
  `/scope` → `/think` → `/challenge` → `/spec-to-plan` before writing code that
  crosses a sibling's boundary — that is exactly the case those skills exist for.
- **Propose to siblings; don't push to them.** Cross-repo asks go through the
  `communicate` skill (`agtag`-backed issue posts).
- **Vendored skills are cited verbatim** — never reformat or edit their
  scripts. Re-sync from guildmaster (or the tracked-divergence origin) per
  `docs/skill-sources.md`.

### Worktrees

Every worktree you create by hand lives in **`../.worktrees.embodiment/<name>/`**
— one repo-named directory beside the checkout, one subfolder per worktree:

```bash
git worktree add ../.worktrees.embodiment/<name> -b <branch>
```

Never a shared `../worktrees/`: this workspace holds ~150 sibling projects, and
a generic folder accumulates orphaned trees from several repos with nothing
indicating ownership — a stale-tree sweep can't tell a live lane from junk.
Scope the branch prefix to the work (`extract/t2`, not `agent/t2`); plain
`agent/*` collides with leftovers from earlier fan-outs and `git worktree add
-b` fails on an existing branch. The vendored `assign-to-workforce` skill now
mandates this same `.worktrees.<repo-name>` root (re-synced 2026-09-21), but its
fan-out example still uses `agent/<task-id>` — it is cited verbatim and must not
be edited, so override the branch prefix when following it. Tear down
with `git worktree remove <path>` (`prune` only clears metadata for directories
that are already gone). Tool-managed throwaways are out of scope:
`ask-colleague`'s read-only verbs create a detached worktree under
`${TMPDIR:-/tmp}` and reap it on an EXIT trap.

### Memory discipline — recall before, remember after

`/recall` before you start a non-trivial task (prior decisions, gotchas, "have
we done this before?"), `/remember` when something worth keeping surfaces (a
non-obvious decision *and its rationale*, a constraint, a fix and why it was
needed). Capture it as it happens, not at the end when it has faded.

**A plain `/remember` here is PUBLIC and COMMITTED.** This repo's vendored
wrappers inject `--scope embodiment --visibility public` — the memory
scope+visibility convention v1 (eidetic `docs/contract.md`, eidetic-cli#28).
That public default is eidetic's *own* contract, not a downstream override: it
matches the plain `eidetic remember` CLI's default and colleague's
`memory.py` hardcode, so a no-flag remember here and a no-flag `eidetic
remember` elsewhere land mutually-visible records. A public record inside a git
repo routes to `<repo-root>/.eidetic/memory` — committed, shared with the team
and mesh peers. The scope is resolved at runtime from `culture.yaml`'s
`suffix`, so the Claude and colleague backends share one store. Pass
**`--visibility private`** to keep a record in `$HOME/.eidetic/memory` instead
(never committed); `/recall` reads both stores and merges. An explicit
`--scope` or `--visibility` on the command line always wins. With no resolvable
suffix (a wheel install with no `culture.yaml`) the wrapper leaves both flags
unset so the plain CLI defaults apply — `default`/public: the same visibility,
just grouped under the `default` scope name. There is no stderr warning on that
path and no privacy downgrade either way.

Don't store what the repo already records (code structure, git history,
`CHANGELOG.md`) — store what you would otherwise re-derive.

## Known doc drift (fix when you touch these)

- `docs/skill-sources.md` still describes this repo through the template's
  lens in places; consumer-identifying prose was adapted, upstream citations
  intentionally were not.

Resolved 2026-07-25 (kept as a caution about how this list is read):

- ~~`docs/skill-sources.md` has 16 rows but `.claude/skills/` holds 18.~~
  `remember` / `recall` now carry provenance entries (origin:
  `agentculture/eidetic-cli`).
- ~~**Vendored-script drift (upstream bug).**~~ **It was not an upstream bug.**
  The vendored `remember`/`recall` copies were a mid-flight snapshot of
  eidetic-cli#28: they had the flipped code line but not the documentation pass
  that followed, so the scripts *and both `SKILL.md`s* still claimed a private
  default while injecting `--visibility public`. eidetic-cli 0.12.1 was already
  correct on every surface, so there was nothing to file — the defect was local
  staleness, fixed by re-syncing all four files verbatim. Details and the
  re-sync path are in `docs/skill-sources.md`.

  The lesson worth keeping: this section asserted an upstream bug that did not
  exist. Verify a drift entry against the current upstream before acting on it
  — filing it as written would have opened an issue on a sibling repo for
  something they had already closed.
