# Changelog

All notable changes to this project will be documented in this file.

Format follows [Keep a Changelog](https://keepachangelog.com/). This project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.31.1] - 2026-12-26

### Fixed

- mesh-judge: the swallowed completion exception now records a safe_reason note on the Verdict and the APP_MESH_JUDGE_FAILED detail ("complete-failed: the rules decided [note]"), so the 98+ judge degradations since 2026-11-09 become diagnosable. Diagnosability only — the underlying completion fault is not fixed.

## [0.31.0] - 2026-12-21

### Added

- Spoken fillers (the owner, 2026-12-21: "When gwen is performing background work, I expect her to tell me that and keep going like hmm, and hold on, etc."): `EMBODIMENT_SPOKEN_FILLERS`, off by default (`on`, `1`, `true`, `yes` turn it on; `0`, `off`, `false` and `no` are valid and off; only a value in neither list reads `switch_valid` false, and is off too). With both unset, every request body, tool list and spoken sentence is what it was and the only new status keys are `spoken_fillers` and `spoken_think_tool`, with one exception that does not depend on either switch: with `EMBODIMENT_SPOKEN_STREAM=on`, a spoken turn that chose silence (`stay_silent`) after the stream had voiced words now writes a transcript row with those words and `silent_after_speech` (it wrote none before); with the stream off nothing changes. See Fixed.
- On, during a spoken turn only (never a typed turn, an arrival or an unprompted line), Gwen says one short fixed phrase, never model output: when a completion step returns tool calls (a tool round; `stay_silent` is not one), unless her own words were already spoken in this turn (a streamed preamble); when nothing of the answer is ready `SLOW_START_S` (3.0 s) after the end of the person's speech (first audio in the last nine real runs came 1.98 to 3.35 s after it, so it comes only on the slow tail; 1.5 s, the first choice, would have fired on most turns); and a "still on it" phrase after every further `STILL_EVERY_S` (6 s) of silence while the turn's first completion has not returned, at most `MAX_STILL` (2) times, and at most `MAX_PER_TURN` (4) fillers a turn. A tool round's filler within 6 s of another filler is dropped as too soon.
- The phrases (`daemon/spoken_fillers.py`, `PHRASES`) are short, in Hebrew (feminine first person where a verb needs it) and English by the persona's language, in five kinds (`tool`, `slow`, `still`, `think`, `rethink`), rotated so the same phrase is never said twice in a row. Each is synthesized once per voice on a thread of its own, from when an ear attaches (the built-in persona's language) or a spoken turn first needs its language, one phrase at a time and never while a spoken turn is in flight, so a warm-up never competes with an answer's synthesis; a warm-up that failed is tried again no sooner than `WARM_RETRY_S` (30 s) later, at the next attach or spoken turn. Phrases are kept in memory (`Voice.keep_phrase`, at most 32); `Voice.speak_filler` plays a kept phrase at once (no synthesis, no reply event, no breath, the turn's first-sentence cut left armed), and a filler whose audio is not kept yet is dropped.
- The answer wins: every sentence of the model's own words marks the turn when it is ready (offered to the spoken stream, or handed to the voice) and is handed to the voice under the turn's gate, the lock a filler is played under, so a filler not yet played when a sentence is ready is dropped (a "still on it" one too when a sentence became ready within 6 s) and an answer sentence waits at most for a filler's kept audio to be handed to the endpoint. A filler never waits: it takes the gate without waiting and is dropped when the gate is held (`gate_held`: a sentence, or another filler, is being handed over), and with the barge-in decider on and the floor held by a sustained segment it is dropped at once (`floor_held`) and the tool runs without delay. The turn's end waits at most `END_WAIT_S` (1 s) for a filler that passed its check before the end, so a stalled speaker cannot hold it, and no filler passes its check after the end. A rethink filler whose earlier words are still being said after 10 s is dropped (`still_speaking`), never said between two of them. Starting a turn's fillers cannot fail the turn: a failure is recorded and the turn runs as with both switches off. The barge-in decider's record of what Gwen is saying includes a filler, a barge-in stops it (and every later filler of that turn), and the device ear plays it.
- A filler is not the reply: it is not in the reply text, the transcript row's `text`, `said` or a later turn's window. The row lists the fillers said under `fillers` (`kind`, `text`, `at_ms` from the end of speech, or from the turn's start when none was heard). `status()["spoken_fillers"]` counts `said_by_kind` and `dropped` with `dropped_by_reason` (`answer_ready`, `audio_not_ready`, `cap`, `superseded`, `too_soon`, `floor_held`, `gate_held`, `still_speaking`). A turn that said a filler and then chose silence with nothing voiced writes no row (a row would enter the window a later turn reads as Gwen's reply); it is noted in the ledger as `app-fillers-before-silence` instead.
- Thinking for one task (the owner, 2026-12-21: thinking "needs to be a toggle or command gwen enables for specific tasks, and defaults back to no thinking"): `EMBODIMENT_SPOKEN_THINK_TOOL`, off by default (the same words). It has effect only with `EMBODIMENT_SPOKEN_THINKING=off` and while the gateway has not refused the thinking field (`app-spoken-thinking-refused`, after which every step already thinks): `status()["spoken_think_tool"]["effective"]`, with `reason` (`switch_off`, `spoken_thinking_not_off`, `gateway_refused_thinking_field`, or null) saying why not. On, spoken turns offer the model `think_it_through`, whose description says when to call it (careful reasoning, several steps, or the person asks her to think) and when not (ordinary conversation). The model decides; no keyword rule reads the person's words. When it is called, the rest of that completion chain of that turn is sent without `chat_template_kwargs` (thinking on), with the same role and streaming, bounded by at least the text completion deadline; nothing persists past the chain, so the next turn is back to no thinking. Once the chain thinks, the tool is no longer offered in its later steps (every other tool is sent as it was). Its result is fixed text; an optional `reason` is kept, scrubbed, on the row (`think_reasons`) and never spoken or acted on. With fillers on she says a `think` filler at the turn's first call only. When words of hers were already spoken in the turn before the call (the spoken stream speaks what a model writes first; measured live: a rushed sum, once an English sentence about the question), she says a `rethink` filler ("רגע, אני חושבת על זה שוב." / "Wait, let me think about that.") once those words are said, so the listener hears the answer is being reconsidered, unless a sentence of the thought answer is ready first; streamed speech is not held back for it. With fillers off she thinks silently. The row has `thought` and `words_before_think`; `status()["spoken_think_tool"]` counts `calls`, `thought_turns` and `think_after_words`. A thinking step is no sample for the voice-latency store (it would raise a role's derived spoken deadline). A translated turn and a prebound seam (recorded) are not offered the tool.

### Fixed

- A spoken turn that chose silence (`stay_silent`) after the spoken stream had voiced words wrote no transcript row (the live train turn below). It now writes one with the words that were voiced and `silent_after_speech`; a silence with nothing voiced still writes none. This is the one change with both new switches off: it needs only `EMBODIMENT_SPOKEN_STREAM=on` (with the stream off nothing is voiced before a silence). Unsetting the two new switches does not undo it; going back to 0.30.0 does.
- Review of PR 144: a filler waited for the barge-in decider's floor (up to the floor wait) and for an answer sentence's synthesis before the tool ran; a "still on it" filler could come after an answer sentence was ready; a slow filler on a turn that then chose silence left no trace; the warm-up synthesized 15 phrases beside the first turn's answer and, failed once, was never tried again; a second think call said a second think filler; a failure starting a turn's fillers failed the turn; the think tool stayed offered after the gateway refused the thinking field. Each is fixed as described above and has its test (`tests/test_daemon_spoken_fillers_review.py`). The typed and daemon-started checks now run a real typed turn and a real arrival turn.

### Measured

- On a spare port against the real gateway (worker role, spoken stream on, spoken thinking off, both new switches on), with spoken turns driven by `run_turn` from a test driver and a real voice (real synthesis) on an endpoint that discards audio at real-time pace (no microphone, no phone): a request to remember something (a tool round) said the tool filler 1.40 s after the turn started and the answer's first audio followed at 2.20 s. Of 5 easy questions (greeting, a translation, a capital, "tell me something nice", days in a week) none called the think tool and none had a filler (first audio 0.94 to 1.67 s). Of 5 hard ones (two arithmetic word problems, a mortgage comparison prefixed "think carefully", a two-day trip plan, quicksort against merge sort) 4 called it; the trip plan did not. Slow-start fillers were said on the 3 turns whose first audio came after 1.5 s (the bound then; now 3.0 s).
- Found there: with the spoken stream on, the model often wrote a first attempt, or a sentence about the question in English ("This is asking for a thoughtful answer..."), BEFORE calling the think tool, and those words were spoken (and its think filler dropped as `answer_ready`). The tool's description now says to call it first, before writing any words. Re-run on 3 of the hard questions: the mortgage question called it first (think filler at 1.14 s, no preamble spoken); one arithmetic problem did not call it and spoke a wrong sum; the train problem called it, and that turn wrote no transcript row with a `tool-unknown` record beside it (not diagnosed). 14 turns in all.
- Re-run after the review follow-up (same port and settings, the same 10 questions, 10 turns): the 5 easy questions called no tool but one (the capital of France called a tool, said the tool filler at 0.80 s, and then answered wrongly: the worker model's answer, not a filler's); none thought. All 5 hard questions called `think_it_through` first, with no words before it (`words_before_think` 0, `think_after_words` 0, so the rethink filler was not exercised live); the think filler came 1.17 to 1.77 s after the turn started and the first audio of the thought answer 2.99 to 3.28 s (the trip plan 9.77 s). No slow-start filler was said (no first audio was later than 3.0 s without an earlier filler), and no "still on it" either, the trip plan included (whether a sentence of its answer was ready within 6 s of its think filler was not recorded). Every turn wrote its row.

### Not verified

- A real phone, the device ear and the room ear with fillers, and the barge-in decider with a filler sounding, were not run. The 3.0 s and 6 s bounds and the phrases are choices until heard by the owner. The tool filler "רגע, אני בודקת." ("one moment, I'm checking") was said for a request to remember: the tool kind's phrases do not know which tool runs.

## [0.30.0] - 2026-12-21

### Added

- Spoken stream (the owner, 2026-12-21, after his first voice session from the phone: "Speech is very slow - should be streaming as it streams replies"; Gwen started speaking 2.3 to 6.2 s after he stopped): `EMBODIMENT_SPOKEN_STREAM`, off by default (`on`, `1`, `true`, `yes` turn it on; `0`, `off`, `false` and `no` are valid and off; only a value in neither list reads `switch_valid` false, and is off too). Unset, every request body and every spoken sentence is what it was; the new status keys are `spoken_stream` and `spoken_thinking`.
- On, a spoken turn's first completion streams (`"stream": true`) and Gwen speaks each sentence as soon as it is complete, while the rest is still being written (the owner, after the first build only synthesized ahead and he heard almost no difference: measured on a spare port, first audio 3.39 and 3.75 s after end of speech against 3.56 and 4.10 s with the switch off). Each sentence is cleaned first (secrets and forged `[done: ...]` lines out; a sentence still holding the record mark, a record line cut across sentences, is never spoken) and spoken on one thread in order (`StreamedSpeech`). Text a model step writes before a tool call is spoken ("let me check"); tool-call arguments and tool results never reach speech; an answer that repeats a sentence already said does not say it twice. A barge-in drops every sentence not yet spoken. A turn with `translate_via` does not stream. A streamed completion's deadline bounds the silence between chunks, with the value the turn already had; `max_tokens` bounds its length.
- Moved from before speech to after it: the whole-reply checks (the unbacked-claim correction, the tool step's fixed answer, the truncation) run on the full text when the completion ends, and the transcript row records that checked text, with a new `said` field holding what was voiced. What the checked reply has that was not said (a correction) is spoken after by the turn's own sentence loop, where the non-streamed reply would have spoken it; what was said that it lacks (a preamble) goes through the claim check, whose correction is spoken too. The turn records `spoken_differs`; `status()["spoken_stream"]` counts `streamed_turns`, `differed` and `dropped_on_barge_in`.
- On, the first sentence is cut at its first semicolon or colon followed by a space (never at a comma or a dash: the owner, 2026-12-22) when it is longer than 40 characters, never inside a word, a number (`1,000`) or a time (`12:30`), and sent whole when it has none; the first two sentences are prepared ahead (`Voice.prepare`). From the third sentence on, sentences already waiting go as one synthesis request (`Voice.speak_whole`), so the speech model breathes and intones across them; the group is cut by the library read-aloud's own chunker (`split_parts`) and sized by `group_chars`: a cost line through the slowest measured gateway points (0.10 s plus 0.012 s a character: 29 characters 0.45 s, 108 characters 1.40 s) must finish before the audio already queued runs out, so a group never opens a gap.
- On, a breath of 0.53 s (`STREAM_BREATH_S`, the full stop's pause the operator tuned for d7) goes before each later synthesis request's audio while audio is still queued, never inside a sentence and never between the cut head and the rest. The owner heard none before because the turn speaks one sentence per `Voice.speak` call and a call's last sentence gets no pause; with the switch off that is unchanged.
- Spoken thinking: `EMBODIMENT_SPOKEN_THINKING=off` (also `0`, `false`, `no`) sends `chat_template_kwargs: {"enable_thinking": false}` on spoken-turn completions only (and a spoken turn's translator call); typed turns, summaries and judges are untouched; unset or `on` sends nothing new. Measured before this change on the worker role with a bare prompt: first content 0.5 to 0.8 s with thinking, 0.12 s without. It may change answer quality; the owner's choice for the live unit is thinking off on spoken turns. The two switches are independent and work together.
- With the stream on, each turn's record (`status()["turns"]["recent"]`, the transcript row) adds `spoken_stream`, `first_sentence_at`, `first_synth_started_at`, `first_synth_at` (when the first played piece's synthesis returned), `synth_pieces`, `first_piece_chars`, `first_piece_synth_ms`, `eos_to_first_sentence_ms`, `sentence_to_synth_start_ms` (how long the first sentence waited before its request went out), `eos_to_first_synth_ms`, `streamed_sentences`, `streamed_groups`, `streamed_dropped` and `spoken_differs`. New codes: `app-spoken-stream-failed` (the sink failed; the reply is spoken as before) and `voice-prefetch-failed`.
- Measured once against the real gateway on a spare port (the coordinator, a headless browser speaking a recorded Hebrew question): first audio 2.33 to 2.39 s after end of speech with the stream and thinking off, against 3.56 to 4.10 s with the switches unset.
- Review of the spoken stream (PR 142), all with the stream on:
  - A memory that landed while the stream spoke made Gwen say the whole reply twice: the reply's loop looked for the memory before its first sentence, when the stream had already voiced everything, and asked for a new reply. Now the sentences the stream voiced count as spoken before the loop looks (`BackgroundRecall.already_said`), so such a memory lands during or after the reply (the remainder, follow-up or dropped path), nothing voiced is said again, and the stream's claim check runs once per turn.
  - A forged `[done: ...]` line with a full stop inside it reached speech in part: the stream split sentences before it cleaned. The step's whole text is now cleaned first; any line begun with the record mark is removed, closed or not, and an open one holds what follows it until its line ends; a secret is scrubbed before the reply bound cuts the text.
  - A group of sentences could reach 1000 characters, past what one synthesis request finishes inside its 10 s deadline. A group is now at most 408 characters (`GROUP_MAX_CHARS`: half the deadline on the cost line).
  - A reply's unterminated last fragment (a truncated reply) was spoken by the stream and again with the truncation suffix. The stream now leaves an unterminated tail to the turn's own loop.
  - A streamed speaker that could not start, or stalled, held the turn for ever. It now gives up after one synthesis call's bound plus the decider's floor wait without progress, recorded as `app-spoken-stream-failed`, and the turn's loop says the rest.
  - `said` counted sentences that never reached the voice (superseded, interrupted, synthesis failed). It now means queued to the voice: a sentence whose synthesis failed is said once by the turn's loop, and a barge-in after a cut head records the head alone. The row carries `said` whenever the stream is on.
  - The head cut, the breath and a whole-group call are scoped to the turn's own `speak` calls (`Voice.turn_speech()`): another thread speaking meanwhile takes none of them.
  - The stream's sentence bounds (`MAX_SENTENCES`, `MAX_REPLY_CHARS`, the same the reply's loop uses) now count across the completion's steps, not per step.
  - A gateway that answers 400 to `chat_template_kwargs` is recorded as `app-spoken-thinking-refused`, naming `EMBODIMENT_SPOKEN_THINKING`, and the completion is asked again without the field.
- NOT VERIFIED: the review's fixes against the real gateway and on a real phone; the gateway's streamed tool calls; a 400 to `chat_template_kwargs` from a real role.

### Changed

- The gateway seam now also tells a streamed completion's sink when the call returned (`STREAM_END`, with `tools` when it called one); the typed live text ignores it.

## [0.29.1] - 2026-12-21

### Added

- The barge-in decider (owner decisions of 2026-12-21: "For barge in, we should have a decider model", then "Gwen shouldn't pause or in a noisy area she would be impossible to speak" [to]): `EMBODIMENT_BARGE_DECIDER`, off by default (`on`, `1`, `true`, `yes` turn it on; `0`, `off`, `false` and `no` are valid and off; only a value in neither list reads `switch_valid` false, and is off too). Unset, an onset while Gwen speaks stops her at once and one while a reply is generated supersedes it, exactly as before, and no decider request is made. What does change with it unset: `status()` gains `barge_decider`, and the device ear's endpoint (`RemoteEndpoint`) has the pause described below, so its `status()` gains `paused`, `pauses`, `resumes` and `pause_requeued_samples`, and its sender keeps the last sent slices (at most 64 of 20 ms) to replay after a pause.
- On, a `speech_started` while Gwen speaks, or while a reply is being generated, through an ear that can pause (the device ear) changes nothing at once: she keeps speaking, the reply keeps being generated, and the segment is tracked. Its transcript decides: empty, nothing happens; words, the gateway's decider (`POST /v1/systemone`, one question: is the person speaking to Gwen now) reads the reply she is speaking and what was heard, and at or above 0.5 it is today's stop and supersede and the words are a turn; below, nothing happens to her speech and the words are written to the transcript log as a `heard` row with the probability (never a turn, never in the window or on the page). A decider that fails, times out or is not configured, an answer that cannot be read, a decision that cannot be queued and a bound that cannot be armed are each a barge-in.
- Sustained speech: a segment with no `speech_stopped` 2 s after its onset pauses her (the endpoint's pause, nothing discarded; a reply not yet sounding is held before its next sentence) until it is decided as above, which resumes or stops her. While paused, no `speech_stopped` within 8 s more (a segment up to 10 s from its onset is waited for: 19 of the 20 spoken utterances kept on the live unit fit, p90 5.2 s), or no transcript within 1.5 s of the stop (the maximum of 30 measured live turns was 1.14 s), is a barge-in. After one resume in a reply, a later sustained segment of the same reply does not pause her again; it is still decided.
- The cost the owner accepted: a real interruption shorter than 2 s is heard over her voice until its transcript and decision arrive (about 1 to 2.6 s in the measurements so far), because she no longer goes silent at the onset.
- The device ear's endpoint (`RemoteEndpoint`) can pause and resume: a pause sends the page the existing `response.interrupted` and puts back in front of its queue the audio the page was told to drop (the sent slices whose estimated playout had not ended, and the one taken but not sent), and a resume sends on from there; at most one 20 ms slice is heard twice. `play()` still queues while paused and `playing` reads true while audio is held; a stop ends a pause; a peer that goes takes the remembered slices with it, and a slice a pause already requeued is not requeued again while no peer is connected. The page needs no new event (a vitest pins the sequence). The room ear (`HostEndpoint`) cannot pause and keeps today's stop.
- The segments that did not become a turn are kept for the owner to hear: their audio is the clip the daemon already cuts for every segment at `speech_stopped` (the recordings store, 0600 files, its 2 GiB cap), linked by sha256 from a record of the time, why (`empty` or `not-for-her`) and the probability; the last 16 are in `status()["barge_decider"]["dropped_recent"]`. Words not for her are also written to the transcript log; empty segments are counted, never written.
- `status()["barge_decider"]`: `enabled`, `switch`, `switch_valid`, `default`, `turn_on_with`, `decider`, `threshold`, `onset_bound_s`, `speech_bound_s`, `transcript_bound_s`, `onsets_while_speaking`, `onsets_while_generating`, `onsets_not_pausable`, `pauses` (sustained segments only), `decided_while_speaking`, `transcripts_missing`, `resumes_after_empty`, `resumes_after_decision`, `decided_barge_in`, `decided_not_for_her`, `last_probabilities`, `failures_by_code`, `bound_expiries`, `onset_to_decision_ms` (`last`, `max`), `dropped`, `dropped_with_audio`, `dropped_recent`.
- Found in review and fixed before release: a bound and a transcript can no longer both act on one segment (each claims it under one lock); two segments of one interruption decided as barge-ins keep both turns, in the order heard (one decision thread, and a take-over of a hold that has ended only submits the words); the reply "being spoken" is counted wherever a reply starts speaking (an arrival or a follow-up is its own reply); each segment carries its own end of speech to its turn; segments with no `item_id` no longer collide; a second transcript for a segment being decided is no turn; after close, bounds and decisions do nothing. The source pins of `_on_event` and `submit_transcript` are updated with the reason.

### Not verified

- A real phone, and the gateway's decider on the sounds that caused the cut-offs measured on 2026-12-21, were not run; the threshold 0.5 and the 2 s and 8 s bounds are choices until measured. What made those onsets is not known.
- GWEN_SAYING is the reply's sentences handed to the voice so far (up to 4000 characters), not windowed to what was sounding at the onset.

## [0.29.0] - 2026-12-21

### Added

- Device voice (owner decision d8): `EMBODIMENT_DEVICE_VOICE`, off by default (`on`, `1`, `true`, `yes` turn it on; `0`, `off`, `false` and `no` are valid and off; only a value in neither list reads `switch_valid` false, and is off too). Unset, nothing changes: `GET /api/ear` is the unknown-route 404, `realtime_ear_enabled` is false, `realtime_ws_url` is null and the page is as before; the one new status key is `device_voice`.
- On, the dashboard serves `GET /api/ear`, a WebSocket upgrade on the page's own origin (no tunnel change), behind the same guard as every route: Host, Origin, then the install secret, or the Cloudflare Access assertion on the public hostname. It relays to a `RemoteEndpoint` the daemon binds to loopback on a free port, with a random secret made per connection that only the relay sends and that is never in a URL, a response, a log or status; the browser sends no secret, and an `auth` message it sends is dropped. The daemon attaches it as the ear `device` through the existing `attach_ear` handover, so the replies, the arrival tone and the warm-up play on that device while it is attached. One device at a time (409 `device-ear-busy`); a refused handover is 409 `device-ear-refused`; every refusal of the route is counted in the server's `refusals_by_code`. When the browser's socket ends, the ear is detached if it is still that one.
- The Live button chooses the device: with the setting on and the page not on a loopback origin, Live starts the page's own microphone (`echoCancellation` and `noiseSuppression` on; the audio context is made and resumed inside the tap) and speaker; on loopback, or with the setting off, it opens the room ear as before. A refused permission, a dropped socket, the page hidden or left, and no `session.created` within 10 seconds each end the session cleanly. Under the button, one word and a dot name the ear (`room`, `device`, `off`) or how the last session ended (`denied`, `dropped`, `away`, `failed`).
- The browser ear's endpoint (`RemoteEndpoint`) paces what it sends to the device's playout: it keeps at most 0.25 s ahead of an estimated playout clock (which starts 0.15 s after a chunk reaches an idle device, the page player's jitter buffer), and `playing` stays true until that clock says the device has finished. Found in a real spoken turn through `/api/ear`: 4.6 s of a reply went out in about 2 s, `playing` read false while the device still sounded it, and the voice recorded `voice-pace-stalled`; a test now reproduces that and a normal reply records no stall. Measured against a local peer: a 4.6 s reply's last frame left at 4.48 s, at most 0.12 s ahead of the wall clock, and `playing` ended at 4.75 s. The room ear (`HostEndpoint`) and the voice's pacer are unchanged.
- A barge-in now silences the device: `stop_playback` sends the device one `response.interrupted` (the name the page's cited player already documents) when something was queued or still sounding, never when nothing was, and the page's player stops and drops everything scheduled at once; audio played after the stop plays normally. The endpoint's own `status()` counts `playback_clears_sent`. Measured locally: a stop 1 s into a 4.6 s reply sent no further audio and one clear.
- The page's browser ear reads the endpoint's audio payload field `delta` (it read only `audio`, so a reply sent to the device was received but not played); `audio` is still read.
- The relay cannot hold the device ear for ever: the browser's side has a 20 s / 20 s keepalive and a 10 s bound on each send, so a phone gone without a FIN, or a browser that stops reading, ends the relay and frees the ear, and closing it or shutting the server down stays bounded; a relay set up while the server stops is closed at once; two upgrades at once get one lease (the slot is reserved before attaching, the other is `device-ear-busy`); a microphone granted after the page ended the session is released; and a stop during a send no longer moves the endpoint's playout clock or counts a clear that was not queued.
- `status()["device_voice"]`: `enabled`, `switch`, `switch_valid`, `default`, `turn_on_with`, `route`, `connected`, `opened`, `released`, `refused_by_code`, `frames_in`, `frames_out`.

### Not verified

- A real phone, iPhone Safari, Cloudflare Access on the upgrade request and barge-in timing on a phone were not run. A real gateway turn through `/api/ear` was run once by the coordinator with headless Chromium (it found the two defects above); it has not been re-run on a real device since the fix. A headless Chromium page on a non-loopback name, with a fake microphone and the secret as a cookie, reached the daemon (frames counted) and Live off detached the ear; a refused permission showed `denied`.

## [0.28.3] - 2026-12-21

### Fixed

- An explicit mesh request no longer "routes" a turn to the role it is already on: with `EMBODIMENT_SPEAKER_ROLE=worker` and `cortex` not ready, the turn stays on `worker`, `routed_turns` does not rise, the turn is not marked routed, and `app-mesh-route-unavailable` is not recorded. With `cortex` ready it still routes to `cortex`; with the default speaker `senses` nothing changes.
- The documents now say that a conversation that already has a reply keeps the role named in its log over `EMBODIMENT_SPEAKER_ROLE` (choose the role on the page or start a new conversation to move it), and that a name the gateway does not serve is accepted at start with `valid: true` and `model` and `host` null (check `GET /api/models`); tests pin both.

## [0.28.2] - 2026-12-21

### Changed

- Every tracked Python and TypeScript file is now at or under 400 lines (`python3 scripts/check-file-length.py`, run in CI's `lint` job; the one exclusion is the cited `embodiment/runs/client.py`, which is pinned byte for byte and never edited here). The check has 10 tests.
- 116 files were split by moving code, with every import path kept. A module that was over the cap is now a package of the same name: its `__init__.py` re-exports the public names and the parts are files inside (`embodiment/daemon/app/` with the 30 `DaemonApp` mixins in `dx/`, `embodiment/memory/`, `embodiment/loop/`, `embodiment/mesh_client/`, `embodiment/http/server/` and 37 more). Test files are split by theme into `tests/test_<module>_<theme>.py` with helpers in `tests/_*_support*.py`. No test was removed.
- Behaviour notes on the split: private names are imported only inside their own package, as before the split, and no part imports its own package back, so a test patches a name in the module that uses it; `python -m embodiment.daemon.lifecycle` (the daemon child) now starts through the package's `__main__.py`; public names that were never in a module's `__all__` are no longer importable from `daemon.app`, `http.server`, `http.guard`, `session`, `memory` and `continuity` unless the repository reads them; the `mesh_client` source pin in the D5 release test hashes every file of the package in sorted order (it no longer proves identity with the 0.26.0 file); the `loop.py` archive test compares syntax trees per definition instead of bytes; tests that read source read the whole package.

## [0.28.1] - 2026-12-21

### Added

- `EMBODIMENT_SPEAKER_ROLE`, the configured speaker by role name (owner decision: the live unit's rig serves no `senses`). It sets the role a conversation with the built-in Gwen asks when no role was chosen for it and none is in its log, for typed and spoken turns alike; the one role a spoken turn asks without a measured voice latency (any other role, `senses` included when it is not the speaker, waits for its probe); and the session summary's role. A chosen role and a persona's own `default_role` still win. Unset or empty it is `senses`, byte for byte as before. A value that is not a role name (the rule a chosen role meets) is not used: the speaker stays `senses`, the start goes on, and `status()["models"]["speaker"]["valid"]` reads false. The gateway is not asked at start: a role it does not serve fails each such turn as an unserved `senses` does.
- `status()["models"]["speaker"]`: `{"setting": "EMBODIMENT_SPEAKER_ROLE", "role": <the role in effect>, "valid": <bool>}`.

## [0.28.0] - 2026-12-16

### Added

- The still strip on top of the chat (D5 task t23; `web/src/components/ContextStrip.tsx`): a band of dots, one per chunk of the live conversation's context, coloured old to new by order, drawn by the still form of the released `@culture.dev/embeddings-tumbler` 0.15.0 (exact pin). The build copies the package's `embeddings-tumbler.js` unchanged into `web/dist/vendor/`, the page loads it from Gwen's own origin only when the strip is on, and the no-external-origin check compares the copy byte for byte with the package's file and scans it. The strip shows no text, no provenance and no control but one collapse button, which the keyboard reaches; the collapse is remembered in the browser's local storage; it takes no focus or pointer from the chat and does not move. The bar and the strip stay at the top and the input at the bottom, and only the history scrolls between them, at desktop and phone width.
- `EMBODIMENT_CONTEXT_STRIP`, the strip's switch, off by default (the owner's rule: an upgrade changes nothing Gwen does). `on` (also `1`, `true`, `yes`) turns it on; `0`, `off`, `false` and `no` are valid and off; only a value in neither list reads `status()["context_strip"]["switch_valid"]` false, and is off too. Off, `GET /api/context/points` answers `state: "off"` with no points and starts no chunking or embedding, and the page shows no strip, keeps no space for it and asks the route once per connect.

### Changed

- `status()["context_strip"]["enabled"]` is now the switch; whether an embedding role is bound moved to `status()["context_strip"]["embedder"]`, beside `switch`, `switch_valid` and `turn_on_with`.

### Proposed deviation (awaits the owner's confirmation)

- h51 says the data handed to the viewer holds no label or text field, but the released data contract requires a `label` on every point and a model and provenance on the set. The page builds the set itself from vectors and order only: every label is the empty string, ids are the order, `text_included` is false, and the model (`gemma2-embed`) and provenance are fixed constants in `web/src/strip/stripSet.ts`; no string from the daemon's answer reaches the viewer. h51 is read as "no text of the conversation reaches the viewer".

### Not verified

- The live picture: the strip was looked at in a browser only with a daemon that has no embedding backend and with fixture points.

## [0.27.0] - 2026-12-15

### Added

- D5, the rest (culture-agents issue 2, gate D5; tracking issue 130 here): Gwen starts, steers, stops and answers runs on the culture-agents core. The runs lane (`embodiment/runs/`, the control client cited from culture-agents) is off unless `EMBODIMENT_RUNS_AGENT`, `EMBODIMENT_RUNS_HARNESS` and `EMBODIMENT_RUNS_REPOS` are all set; the tools `start_run`, `stop_run`, `steer_run` and `answer_run` are offered on the operator's own spoken, typed and page-recorded turns only (never on a turn another agent starts on the mesh), and each call is decided by the gateway's `decider` role (`embodiment/decider.py`, `embodiment/runs/gate.py`), never by word rules, failing closed. Run routes, a run's History (`GET /api/runs/{id}/events`) and the arrivals read are behind the page's guard.
- The event inlet is wired to the arrivals store (`arrivals.json` format 2: a relayed event is kept as `relay:<id>`, a format 1 file is migrated when read) and to the turns the daemon starts: a normal or urgent arrival with no turn running starts one completion with no operator words, `stay_silent` the only tool, at most 6 per 10 minutes, off unless `EMBODIMENT_PROACTIVE_TURNS=on` (also `1`, `true`, `yes`; `0`, `off`, `false` and `no` are valid and off; only a value in neither list reads `status()["proactive"]["switch_valid"]` false, and is off too).
- An arrival in the audio (`embodiment/daemon/arrival_voice.py`): a tone, then her words at a gap, only while live voice is on; `EMBODIMENT_SPEECH_LEVEL` is `off` (default: no tone and no words; an unknown value is also `off`, with `cap_valid` false), `normal` or `urgent`, and `status()["arrival_audio"]` says it is off and which setting turns it on.
- Web push (`embodiment/push/`, `daemon/push_relay.py`, `http/push_routes.py`, the manifest and service worker; new dependencies `pywebpush` and `cryptography`, approved by the owner on 2026-12-12): off unless `EMBODIMENT_WEB_PUSH=on` (also `1`, `true`, `yes`; `0`, `off`, `false` and `no` are valid and off; only a value in neither list reads `status()["push"]["switch_valid"]` false, and is off too) and `EMBODIMENT_PUBLIC_HOSTNAME` are both set (the hostname alone, which the live unit already sets for the page, does not arm it; `status()["push"]` says why push is off and which setting is `missing`); on, one content-free push (a level and a count) per subscribed browser for each normal or urgent arrival.
- The context's points for the strip (`GET /api/context/points`, `daemon/context_strip.py`): vectors and counts, no text, chunked off every turn's thread. The still strip that draws them is not built yet.
- The page: arrivals in the chat with the unread mark and the catch-up on connect, the Runs view with its controls and history, the Push switch.
- `status()` gains `arrivals` (the store's kept, unseen and drop counts) and `context_strip` (reads, refreshes, embed failures and failures by code) beside the D5 blocks already there (`runs`, `inlet`, `proactive`, `arrival_audio`, `push`). Every refusal and failure code D5 adds is a named constant and is listed in `embodiment explain`.
- One default conversation for relayed events (owner decision, 2026-12-15: "1 default conversation by default, but side conversations allowed. Default conversation can change (Move to another one or create a new one)"). An event that names no conversation, or one Gwen does not have, goes to the default. With no default yet, or one that no longer exists, the first such event joins the live conversation, the one the operator is in, and it becomes the default (owner decision, 2026-12-16: no new conversation and no row; `live_adopted` in `status()["inlet"]["default"]`); with no live conversation, or one another agent holds over the mesh, the event creates a conversation (one first row, written once). An event never replaces a default that exists; an event that names a conversation she has goes there and changes nothing. The operator moves the default or opens a new one through `GET`/`POST /api/arrivals/default` (the page's guard, never the inlet's credential) and on the page ("Events here" on a conversation, "New for events" in the list, the default marked "Events"); `arrivals-default.json` (format 1) keeps it across a restart, `status()["inlet"]["default"]` shows it, and its codes are listed in `embodiment explain`. This replaces one new conversation per event (up to 360 an hour). `POST /api/arrivals/default` also takes `{"live": true}` (exactly one of the three keys), which moves the default to the live conversation as the daemon names it at that moment, so "Events here" works on a fresh "Now" that has no turn and is not listed; with no live conversation it is refused (404 `arrivals-default-missing`); every answer, and `status()["inlet"]["default"]`, carries a boolean `live`. Limit: a live conversation with no turn has no log, so that default is lost when that conversation is replaced by a new one, by "New conversation" as well as by a daemon restart, and the next event with no conversation makes the live conversation of that moment the default; the page reads the default again whenever it reads the conversation list again, "New conversation" included, so the Events mark does not stay on "Now" (independent review, 2026-12-15).
- The run-claim check (`embodiment/runs/claims.py`; owner decision after a live reply claimed a run it had not started): off unless `EMBODIMENT_RUN_CLAIM_CHECK=on` (also `1`, `true`, `yes`; `0`, `off`, `false` and `no` are valid and off; only a value in neither list reads `status()["run_claims"]["switch_valid"]` false, and is off too), and only with the runs lane on. After a reply of the operator's own turn in which no run tool was called (not a failed turn's fixed text and not a spoken reply superseded before a word of it was voiced, independent review 2026-12-15), the gateway's decider is asked whether the reply claims that Gwen started, stopped, steered or answered a run (the reply alone, in a JSON-encoded block, to judge and never obey); at 0.8 or more a fixed correction in the conversation's language is written as Gwen's row marked `correction: "run-claim"`, published as a `reply` event with the same marker (the page draws a quiet line under the reply) and, for a spoken turn with live voice on, offered through the Unprompted seam and spoken through `DaemonApp._speak_unpublished`, so a spoken correction is one `reply` event, the marked one (independent review, 2026-12-15: the voice had published each sentence again, unmarked). Each operator turn gets a reference, `turn_ref` (unique across restarts; on Gwen's reply row, the typed reply's event and chat and clip results, and a spoken turn's `transcript` event); the correction's row and event name the reply they correct by it (`corrects`), and the page's chat, the history fold and the voice transcript attach it by that reference, never by position (independent review, 2026-12-15: with another message sent before the decision came, the correction had attached to the later reply). When Gwen's last row is no longer that reply, the row is still written (the model's window learns the claim was false) in a wording that says it corrects an earlier reply, not the last one (`replies.CLAIM_CORRECTION_LATE`). The chat remembers which corrections it drew by their envelopes, not by sequence numbers, which begin again when the daemon restarts (review finding 3: a new correction with a number used before the restart was not drawn, and one could attach to a new reply that had the old reply's serial). A timeout, an error, an answer of another shape or a lower probability adds nothing. It runs on its own worker thread, so the reply is not delayed; the correction comes about a second after the reply and does not prevent it. Measured against its own list only (`tests/fixtures/decider/reply-claims.json`, 64 replies, `scripts/measure-reply-claims.py`), measured on 2026-12-15: no clear reply corrected in 80; of 16 replies the wording was not tuned on, 13 as expected and 3 claims missed (`docs/live-test-results/2026-12-15-reply-claims.md`).
- `docs/rollout-d5.md`: the written rollout and roll back for the live unit (the settings and their defaults, the state files and their format versions, the order to turn things on, what to check, how to roll back to the previous release, what an operator must never do). It is the operator's, it runs nothing, and neither step has been run on the live unit yet (NOT VERIFIED). `tests/test_d5_release.py` pins the counters, the declared codes, the format versions, the document, and the source of the ears thread, barge-in, the loop call in `turn.py` and `mesh_client.py`, none of which D5 changed.

### Changed

- `tests/test_d5_release.py` also pins `EMBODIMENT_RUN_CLAIM_CHECK` (named in the rollout, its stated default and its on words the code's, read off by a released daemon and named in step one of the rollout, which now says so) and the format version of `arrivals-default.json` (independent review, 2026-12-15).
- A conversation another agent holds over the mesh can no longer be made the default for events: a move to it is refused with 409 `arrivals-default-agent` (listed in `embodiment explain`) and the page shows no "Events here" on agent rows (independent review, 2026-12-15: a turn the daemon starts for an arrival there would write into the session the mesh lane answers that agent from, so the event's words would reach the agent's next reply).
- The push worker stops when its queue is full: the stop marker had no room, so the join always ran out and the close reported the worker as not stopped; a stopped worker now ends once what it holds is sent, and the stop no longer counts a dropped arrival. The page's events default stays busy until every overlapping change has answered, not only the first (independent review, 2026-12-15).
- The run-claim check waits up to 120 seconds (was 30) for the conversation before it gives up writing a correction's row (`claims.WRITE_WAIT_S`, above the chat route's own bound on a typed turn): on a test instance a next turn of 38 seconds lost the row, so the saved conversation and the model's window never had the correction (live test, 2026-12-15). The page's line comes with the row; a stopping daemon still ends the wait at once.
- On a phone, the bar of an earlier conversation ("Continuing a conversation from ...", "Back to now") starts below the floating pane buttons; it sat under them (seen in a browser at 390 pixels, 2026-12-15; the same overlap is in 0.26.0).
- SonarCloud's 25 findings on the pull request are fixed with no change in behaviour: five functions split below the complexity limit (`_run_voice_turn`, `_turn_tools`, the server's `_api_route` and `_answer_text`, the arrivals store's `add`), `_resend` annotated with the count it returns, a stop's answer read through a helper, two loops that copied a dictionary to delete from it, a redundant exception class, a repeated refusal text named, ten fixture decorators and one bidirectional character in a test written as an escape.
- The documents say the run-claim check was measured on 2026-12-15 (`CLAUDE.md` still said not yet run) and that a correction is attached to the reply it corrects by reference, not to the reply it follows (independent review, 2026-12-15).
- Off by default (owner decision, 2026-12-15): an upgrade to 0.27.0 changes nothing Gwen does until the operator turns a lane on. Turns the daemon starts for an arrival and the arrival's tone and words are off unless `EMBODIMENT_PROACTIVE_TURNS=on` and `EMBODIMENT_SPEECH_LEVEL=normal` or `urgent` are set (an unknown value never turns either on). The event inlet is off unless `EMBODIMENT_EVENT_INLET=on` (owner decision, 2026-12-16; review of PR 133, S2): `0`, `off`, `false` and `no` are valid and off; only a value in neither list reads `status()["inlet"]["switch_valid"]` false, and is off too. With it off a start reads and writes no `inlet-credential` file, so an upgrade adds no file to the state directory, and the inlet refuses every caller (401 `http-refused-inlet-credential`); a credential file left by an earlier start is kept and not used. With it on the credential is read, or minted at that start, and nothing arrives until the operator also hands it to a relay. `status()["inlet"]` gains `enabled`, `switch`, `switch_valid` and `turn_on_with`.
- The README, the explain root, `CLAUDE.md` and the pinned tool list say what D5 ships. NOT VERIFIED: an arrival through a real speaker and microphone, the points against a real embedding backend, the Push switch on a phone after the probe (the probe used a throwaway page), a real `arrivals.json` from the live unit through the format 2 migration, and the rig. D5 was run on a development machine's test instance (typed turns and requests, a gateway with no local speech or embedding backend), not on the live unit.
- `docs/rollout-d5.md` corrected against the code (independent review, 2026-12-15): the push switch `EMBODIMENT_WEB_PUSH`; the strip with no embedding backend reads `state: "unavailable"` with `embed_failures` moving (the daemon always binds the embedding role, so `enabled` is true), not `enabled: false`; arrival audio is fully off only with `EMBODIMENT_SPEECH_LEVEL` unset or `off` (the default), never with `urgent`. `tests/test_d5_release.py` now reads each default, each switch's "on" words, the speech levels and the proactive cap in the document's settings table against the code's values, and checks every `status[...]` path the document names (nested keys included) and every counter it lists under a status key.
- The realtime pin in `tests/test_d5_release.py` also pins the helpers the pinned paths call: `DaemonApp._supersede_turn_in_flight`, `DaemonApp.submit_transcript`, `DaemonApp._bounded`, `Voice.on_speech_started` and `HostEndpoint.stop_playback`, each checked unchanged since 0.26.0. Its docstring records that D5 added a caller to the shared playback path: the arrival tone calls `HostEndpoint.play`.
- An arrival reply that Gwen speaks is published once: the daemon publishes it whole and marked `started_by` when it keeps it, and the words are spoken through `DaemonApp._speak_unpublished`, which keeps the voice's own per-sentence `reply` events off the bus on the arrival worker's thread only (`arrival_voice.QuietReplies`); the Live transcript no longer shows it twice. `voice.py` and the barge-in path are unchanged.
- Arrival words are no longer spoken for arrivals the operator has already seen: `ArrivalVoice.say` passes the Unprompted seam's `still_relevant`, read at the gap against the arrivals store, and words whose arrivals were all marked seen by then are dropped and counted under `status()["arrival_audio"]["words"]["seen"]`; one arrival of several still unseen keeps them.
- The two arrival barge-in tests are renamed for what they show (after a speech onset no further sentence is spoken, and the daemon's barge-in path ran, against fakes); they do not measure real audio. `CLAUDE.md`, the README, the explain root and `docs/rollout-d5.md` say o10's 0.2 seconds for an arrival's words is NOT VERIFIED until measured with a real speaker and microphone on the rig.
- The push worker is stopped in the daemon's ordered shutdown beside the arrival voice worker, bounded by the step's share of the deadline (a send that hangs does not hang the stop), and no push worker starts after it (`status()["push"]["dropped_closed"]` counts what came after). A run's History says `truncated` when the read started after the run's cursor, so older events fell outside the window, however few came back.
- The page's chat shows a late reply after a daemon restart: it remembers which reply envelopes were on the page when the operator asked and which it has shown, not a highest sequence number (the daemon's sequence begins again at 1 when it restarts). The mesh cards' keys stay unique when a restart repeats a sequence number.
- `HostEndpoint.play` opens its player under a lock of its own: with the arrival tone on its worker thread beside the voice's sentences, two threads that both found no player could each spawn one, leaving the first orphaned (seen with two threads in a test). `stop_playback`, the barge-in path, does not take the lock and is unchanged.
- Rolling back to the previous release loses nothing: the older store module sets a format 2 `arrivals.json` aside as `arrivals.json.unreadable`, so the older release starts with an empty arrivals list, and the run book is not read by it; no run is touched in the core.
- An approval answered by words sends the decision only (review of PR 133, M1): the decision model never sees the run's question for an approval (owner decision, 2026-12-15), so free text the model attached beside `approve` or `deny` would have reached the harness unjudged. `answer_run` now drops it before the gate is asked or anything is sent, counts it in `status()["runs"]["gate"]["approval_text_dropped"]`, and its result says the decision was sent; text alone on an approval sends nothing. The page's own answer (`POST /api/runs/{id}/answer`), the operator's own typing, is unchanged.
- The run-control gate never judges a prefix (review of PR 133, M2): an action longer than the decider is shown (`gate.MAX_TEXT_CHARS`, 2000 characters with spaces folded) or an answer with a part longer than 500 (`words.SHOWN_PART_CHARS`) was cut for the decider and sent whole; such a call is now refused before the decider is asked, nothing is sent, the result is `run-refused-too-long` with its own fixed reply in Hebrew and English (`replies.TOO_LONG`), the degradation `runs-gate-too-long`, and `status()["runs"]["gate"]["refused_too_long"]` counts it. The operator's own words may still be shown cut (that only removes evidence). The gate's questions and the wording of an action that fits are unchanged, and none of the 121 measured rows comes near the limit (the longest action is 202 characters).
- A relayed event that names a conversation another agent holds over the mesh goes to the default conversation (review of PR 133, M3; embodiment issue 134): it had been stored in that agent's conversation, and with proactive turns on the turn the daemon started wrote Gwen's words about the event into the session the mesh lane answers that agent from. It is routed as an event naming a conversation Gwen does not have, counted in `status()["inlet"]["agent_named_to_default"]`, and the inlet asks before its lock is taken, as a move of the default does. In depth, a turn the daemon starts for an arrival never runs in a session the mesh lane holds: it starts nothing and records `app-arrival-turn-agent-session` (listed in `embodiment explain`). Such an arrival, stored by an older release, is given up at once (counted in `status()["proactive"]["given_up"]`, recorded once) and stays on the page; it does not stand ahead of the other arrivals.
- `GET /api/arrivals` and `POST /api/arrivals/seen` answer whenever the arrivals store exists, with the runs lane off too (review of PR 133, S1): the rollout turns on the inlet and proactive turns before the runs lane, and in between the two answered 503 `runs-not-configured`, so nothing could be marked seen, the push count only grew and urgent arrivals were repeated to their cap. With the lane on they behave as before (`runs/control.py` `ArrivalsControl`, which the run control now delegates to).
- A state file is set aside only when it was read and is damaged or of another version (review of PR 133, S3): the arrivals store (`arrivals/store.py`) and the push files (`push/_files.py`) had moved a good file aside on any read error, too many open files included, and a second set-aside overwrote the first. Any other read error now moves nothing and writes nothing over the file for that read: the store answers it as empty and unavailable (`status()["arrivals"]["available"]` false; an event is refused with 503 `inlet-store-failed`, so the relay sends it again), the push key is not made again (a new key would have cut off every subscription) and no subscription is saved; each is counted as `read_failures` (`status()["arrivals"]`, `status()["push"]`) and the file is read again next time. A set-aside file takes the first free name of `<name>.unreadable`, `.unreadable.1`, `.unreadable.2` and so on (`embodiment/set_aside.py`, by a hard link that fails rather than replace one).
- `run-refused-no-decider` has its own fixed reply in Hebrew and English (review of PR 133, S5; `replies.NO_DECIDER`): Gwen says run control is off because no decision model is available; it had said she could not confirm the request and asked him to say it again, which cannot succeed.
- A run tool that raises is still recorded as called in its turn (review of PR 133, S6; `runs/tool.py` `counted`, in a `finally`): a raise after the core took the run would otherwise have let the run-claim check read that turn's reply as one with no run tool call and correct it after a real action. No raise that reaches it is known; the tools return their refusals as values.
- The run-claim check writes no correction while the daemon is closing (review of PR 133, S7): `DaemonApp._run_claim_write` read `_stopping` only while it waited for the conversation's lock, so a lock that was free when the close began still let the row be written; it now reads it again once it holds the lock.
- The page: a successful answer keeps its key (review of PR 133, S8; `web/src/components/RunControls.tsx`): the buttons come back before the answered question leaves the list, and a second press of the same answer sent a second answer under a new key; it now replays the first. A different answer still gets its own key; the steer field is unchanged.
- The page: a read of arrivals never un-sets `seen` (review of PR 133, S9; `web/src/api/arrivals.ts` `mergeArrivals`, used by `useArrivals`): an older read that answered after a newer "seen" showed the arrival unread again until the next read, about 1.2 seconds later. The daemon's copy still wins for every other field.
- The page: the Runs view's time labels follow the clock (review of PR 133, S10; `web/src/components/RunsView.tsx`): the view kept the time it was mounted at, so a run updated later read "now" until a remount; it reads the time on each render and re-renders every 15 seconds.
- The documents say what the code does with a switch's off words (review of PR 133, S11): `0`, `off`, `false` and `no` are valid and off; only a value in neither list reads `switch_valid` false (`EMBODIMENT_PROACTIVE_TURNS`, `EMBODIMENT_WEB_PUSH`, `EMBODIMENT_RUN_CLAIM_CHECK`). `docs/rollout-d5.md`, this changelog, `CLAUDE.md` and the explain catalog had said every other value read `switch_valid` false; the README now says it too. `tests/test_d5_release.py` reads the off words in the rollout's settings table against each switch's code and fails on the old sentence in any of the documents.

## [0.26.0] - 2026-12-13

The first part of D5 (culture-agents issue 2, gate D5; tracking issue 130 here): parts that later
changes wire together. Except for `stay_silent`, nothing here is reached by the daemon yet.

### Added

- `stay_silent(reason)` (issue 90, first half): a turn that calls it ends with no speech, no reply, no fallback sentence and no degradation; it adds one to `status()["turns"]["chosen_silence"]` and publishes a `silence` event with the reason, which stays on this machine. Every other empty ending keeps the never-silent rule. The tool and its prompt rule reach spoken, typed and mesh turns.
- `embodiment/runs/book.py`: the run book (a run's id, idempotency key, token, cursor, conversation and state; mode 0600, written atomically, versioned). The key is on disk before a submit is sent; the token is never in a repr, a view or a refusal.
- `embodiment/arrivals/store.py`: the arrivals store. An arrival is on disk before it is acknowledged; events are deduplicated by id; an old event and a relayed event about a run the run book knows are dropped and counted; arrivals are pruned by age and count.
- `embodiment/context_chunks.py`: cuts a context into chunks by the similarity of neighbouring sentences, with a cap on embedding calls per minute that yields to recall. No text leaves with a vector.
- Bus kinds `run` and `arrival`, local only and without text, on both sides of the event contract.
- `POST /api/inlet/event`: an inlet for relayed events with a credential of its own, kept in its own 0600 file. The credential opens no other route, the install secret does not open the inlet, and the public hostname is refused there. The route answers 503 until the daemon binds its control (not in this release).
- A typed turn that ended in chosen silence is told in the answer: `POST /api/chat` answers `"silent": true` with an empty reply (the key is absent otherwise, and the reason stays in the local `silence` event), and the page shows a quiet mark, a dot and the word Silent, where the reply would be. `embodiment explain` now covers chosen silence, what `status()["turns"]` counts (voice turns only, except `chosen_silence`) and the event inlet.
- `docs/live-test-results/2026-12-13-web-push-probe.md`: a web push reached the operator's phone from a page on the home screen, and a changed service worker replaced the old one (one run, a throwaway page, not this daemon).

## [0.25.3] - 2026-11-01

### Changed

- The operator confirmed `e51`–`e53`. In the 0.24.0 delivery record, c33 (the live mesh ask) and c35 (the external resident) are now medium, n = 1 each. c8 stays low: `hand` has never answered live, and the no-tools final step is unproven. devague no longer reports c33's obligation `o26` as untested.

## [0.25.2] - 2026-11-01

### Changed

- The 0.24.0 cycle's delivery record is brought up to date with the 2026-11-01 live runs.
  - New evidence, filed `--origin llm`, so proposed until the operator confirms it:
    - `e51`: the first live mesh ask (c33). It was answered in 39.6 s, n = 1, and the answer was wrong.
    - `e52`: worker answered live (c8). The no-tools final step did not fire.
    - `e53`: Gwen is a registered external resident with an active account (c35).
  - Their claims are capped at low until then.
  - t19 and the reload and hand-off follow-ups are marked done with dates. The 2026-10-31 rows keep their original verdicts.

## [0.25.1] - 2026-11-01

### Fixed

- The "was it for me?" judge no longer takes a status line for an answer. Live on 2026-11-01, spark-associate's "I've responded to `spark-gwen`'s question … I will continue to monitor `#general`" was attached to Gwen's ask as a second answer. Two layers:
  - A line that is **only** self-report is never an answer: every sentence must be one, anchored at its start. That covers "I've responded/replied/answered to …" with no colon (a colon introduces an answer), "I'll/I will (keep/continue to) monitor …", "I am continuing to monitor … for (any/further) tasks", and "I see that X has (re)joined", in English or Hebrew, with either apostrophe. It is caught by a fixed pattern before the judge, the rules or the continuation join see it, costs no model call, and is counted in `status.mesh.status_lines_skipped`. It is also left out of the recent lines the judge reads. If it is addressed to Gwen, it still starts a normal agent turn. A line with any other sentence goes to the judge as before: "The version is 9.14.0. I'll keep monitoring the rollout." keeps its answer. So does anything that can be a whole answer, such as "no new tasks have arrived" or "I'm monitoring X" (narrowed after the review of #123). In the live ask book the old code had accepted three such lines, one of them by the fallback rule with no judge involved. All three, and the review's counter-examples, are regression tests.
  - The judge's prompt says a report is not an answer and that an answered question is answered again only by new information. Each answered question now shows its first answer, who sent it and what it said, and how many came later (a later one may itself be misattached).

## [0.25.0] - 2026-11-01

### Added

- Gwen speaks culture's presence contract (embodiment#121, part 1): after `001` her mesh client sets user mode `+A` and publishes `PRESENCE` (`idle`, `thinking` while any completion through the chat seam is in flight, `draining` on a graceful close), with a 25 s heartbeat while busy; the end-of-session summary counts as thinking too. Seen once on spark (2026-11-01, from a test daemon, not the always-on unit): `culture agents status` listed `spark-gwen idle` and `/residents.json` `backend: external`, where it had shown `offline`. `status.mesh.presence` shows the state, its `since` and the lines sent; a server without PRESENCE (`421`) or the mode (`501`) is recorded once, and after a `421` that connection publishes no more.
- Gwen can log in to her mesh account (embodiment#121, part 2; agentirc 9.14's SASL PLAIN). The daemon takes `CULTURE_AGENT_SECRET` out of its environment once, at the top of `main()`, before any child process starts. It never appears in a `repr`, status, record or log. With the secret set, the client sends `CAP LS 302`, NICK and USER, then `CAP REQ :sasl message-tags`, `AUTHENTICATE PLAIN` and the payload in 400-byte chunks, and `CAP END` on `903`. `904`, `905`, `908` and `902` stop the mesh lane until restart (`mesh-sasl-refused`). Culture's own agents exit 78 instead; Gwen keeps her voice and page. `906` is retried. A server without SASL is joined as before (`mesh-sasl-unavailable`). A `904` on a reserved nick with no secret also stops the lane once it is read. The server closes with the client's `CAP END` unread, so a TCP reset can drop that `904`, and those attempts retry with the usual backoff. Without a secret, the wire is byte-identical. `status.mesh.sasl` reports `off`, `pending`, `authenticated`, `unavailable` or `refused`. `embodiment mesh` prints the three operator steps. I probed it against a throwaway agentirc 9.14 (its own port, data dir and test account; not the mesh). The right secret registered, a wrong one, no secret on a reserved nick, and a secret for a nick without an account were each refused after one attempt, and a nick without an account and no secret registered as before: 5/5. Gwen's real account is not activated, so it has not run on the mesh. Known limit: `/proc/<pid>/environ` keeps the secret's initial value (env delivery, culture's contract).
- `/api/models` reports the live conversation's persona and the model and language chosen for it, and the page restores them after a reload instead of resetting the dock to the defaults.
- `docs/live-test-results/2026-11-01-mesh-ask-and-presence.md`: the first live mesh ask (c33). Gwen posted, spark-associate answered in 39.6 s (n = 1) with a wrong answer, and the judge also accepted a status line. A second ask was claimed but never posted. Bolt answered (80.5 s) without needing the final step. Presence and the dock restore held.
- Outside this repo: the [mockup artifact](https://claude.ai/artifact/PEUzLDEqvbEEc7DWN3LpuG) has a "Live reasoning" state (d5).

### Fixed

- **Gwen no longer gets away with claiming a mesh ask she never made** (found in the live run, operator: "fix, but don't trust senses - try cortex if not bolt"). None of the three parts relies on the model:
  - A reply that claims it asked, sent or posted to the mesh, in a turn that posted no ask, keeps its words and gets a fixed correction. The claim is detected by a Hebrew and English pattern. It is recorded as `app-mesh-claim-unbacked` and counted in `status.mesh.claims_unbacked`.
  - Lines in the daemon's own `[done: ...]` record format are removed from every reply (`app-action-record-forged`). Live, senses copied that format to back up its false claim. The claim pattern also covers the passive ("השאלה נשלחה", "was sent"), which both senses and cortex wrote in the live run.
  - What a turn actually did (`actions`: "asked Culture chat on #general", "used search_library", the uncorrected claim) is written beside it in the transcript and shown under it in the window as `[done: ...]`. A later turn sees the deed, not only the words. The prompt is byte-identical when a turn did nothing.
  - When the operator explicitly asks Gwen to put a question to the mesh, the turn runs on cortex, else worker, instead of the default speaker, and is traced as `chat_routed: mesh-request` and counted in `status.mesh.routed_turns`. This applies only when no model was chosen for the conversation and the mesh is on. A spoken turn needs a measured voice for the routed role. With neither role ready, the turn stays on senses and `app-mesh-route-unavailable` is recorded once. An agent's words never route a turn.
- Review of #122:
  - The once-only mesh records (`mesh-sasl-unavailable`, `mesh-presence-unsupported`, `mesh-mode-refused`) stay once across reconnects.
  - A whole typed or spoken turn holds `thinking`, so the row no longer reads `idle` while tools run between model steps.
  - The `draining` line is counted.
  - `/api/models` reports a persona only when one was chosen. The page restores a model only if lobes lists it as ready, and drops what a reload restored on "New conversation".
  - A probe found that lobes' senses, cortex and worker each accept a tool-bearing history with no tools list, so the final no-tools step does not fail there.
- Mesh ask and answer cards are no longer hidden on a typed-only page: they sat inside the voice-transcript section, which CSS hides while it is empty (found in the live run).

### Changed

- Every turn with tools, typed or spoken, sends its last step without tools and with nothing appended (`turn-final-step-without-tools` when it fires), so a model that calls tools at every step has to answer from what they returned. Measured only against scripted models; the live Bolt run is pending. Found live with worker (Nemotron Bolt, t12/c8). The loop and `max_steps` are unchanged; `tools_withheld()` is a context variable `bind_tools` honours, so the daemon's own wrappers still run on that call.
- `POST /api/chat` with a `request_id` that runs past the route's clock answers `202 {"state": "pending"}` and counts `chats_handed_off`, instead of recording `http-control-timeout` for a turn that runs on and is kept by its id (d4). Without a `request_id`, or on a host with no result store to fetch it from, the timeout is unchanged.

## [0.24.2] - 2026-10-31

### Changed

- The operator confirmed the 0.24.0 cycle's validation records (o1-o27, e1-e50, b1-b7) and lapses l1-l5; deviation d8 records that posting agentculture/culture#506 (t8) was the operator's go-ahead. The delivery summary says so.

## [0.24.1] - 2026-10-31

### Added

- The delivery record for the 0.24.0 cycle (#117): `docs/deliveries/2026-10-31-gwen-personas-model-choice-culture-residency.md`, and the /validate-delivery records (obligations o1-o27, evidence e1-e27, deltas b1-b7, lapses l4-l5), all proposed for the operator's adjudication. The run is partial: t19's live mesh ask (c33) and the published acceptance are still open, and worker (Bolt) fails live (e26).

### Fixed

- tests/test_mesh_client.py waits for the client's sent and delivered counters instead of reading them once: both are counted after the write or the callback, so a loaded runner saw 0 (CI on PR #119).
- mesh_client: a message line whose write fails or is cancelled while draining is counted as a dropped send; before, it reached neither `sent` nor `dropped_sends` (review of #119).
- README, the explain root and CLAUDE.md say 0.24.0 is released (#117), not on a branch.
- The delivery record: t12 is partial and c8 is not claimed done (worker/Bolt fails live); node-level evidence e28-e50 names the tests behind each obligation (review of #119).

## [0.24.0] - 2026-10-31

### Added

- Personas: operator-authored, private (0600) personas.json with language (he/en/none), length, formatting, translator, mesh and default model; built-in Gwen stays the default; /api/personas; the Personas tab.
- Model choice per conversation from lobes /capabilities (polled every 60 s): /api/models, the Persona/Language/Model row under the dock, chat_role/chat_model/chat_host on every reply.
- A distinct model-unavailable error (app-text-model-unavailable) with no fallback to another model, and a one-tap switch.
- Voice gated by measured latency: senses is exempt; any other role speaks only after a background probe measures it (voice-latency.json).
- The Gemma translator (translate_via): the chosen model sees English, the operator hears the persona's language, and searches keep the operator's own words; remember stores the model's English fact with the operator's sentence kept beside it (metadata.original), and forget by text matches either (d6).
- A typed answer outlives its request: the page names each chat with a request_id; the daemon keeps the result (pending, then done; 128 kept, in memory) at GET /api/chat/{request_id} and tags the reply event with it. On http-control-timeout the page shows 'Still working on this' and fetches the answer when the turn ends; a question asked before the page was left is recovered on the next visit (localStorage keeps only the id, question and conversation).
- Typed turns stream (deviation d5): completions ask lobes for server-sent chunks, so the 60 s per-call clock bounds silence between tokens, not the answer's length (cortex calls had been cut off mid-reasoning). The page shows the reasoning and the answer as they arrive (`stream` events, cumulative, scrubbed, throttled to 4 a second) and keeps the reasoning folded under the finished answer. Spoken turns are unchanged: their deadline stays a total bound.
- spark-gwen on the Culture mesh: Gwen's daemon holds its own agentirc connection (EMBODIMENT_MESH on by default); ask_culture posts only the question, as its own thread; answers arrive later (also after expiry, marked); agents that contact her get a normal turn; mesh events, cards and status counters; embodiment mesh prints the setup.

### Changed

- Built-in Gwen's typed prompt drops the speech-only lines ('short sentences', no lists/formatting); her spoken prompt is byte-identical (deviation d1).
- Spoken replies cut by the voice caps now record app-reply-truncated instead of being cut silently.

### Fixed

- A failing capabilities degrade hook is counted instead of silently swallowed.
- Saving a persona no longer reports 'Could not save (unparseable-response)': the page reads the daemon's {persona: ...} reply.
- An agent conversation's row in the history pane lays out nick, title and time instead of overlapping.
- Review of #117, operator decisions: which ask a mesh message answers is decided by a small senses call, "was it for me?" (embodiment/mesh_judge.py, rule "judged"), reading the open asks, the channel's last 12 lines and the new message, for thread and plain lines alike; the deterministic rules decide only when it cannot be asked (60 calls per 10 min, a 10 s bound) or read, recorded as app-mesh-judge-failed; status counts judge_calls / judge_answers / judge_not_answers / judge_failed / judge_over_budget (d7). A translated remember keeps the operator's sentence beside the model's fact, and forget finds it by either (d6). A spoken turn through the translator is gated on the chosen role's own measured latency only; the combination is not measured (operator: open an issue if it is slow).
- Review of #117, first pass: create_thread sizes its lines for the longer THREAD CREATE head (the first line could be 8193 bytes); `embodiment mesh` reads the env through MeshConfig.from_env, as the daemon does ('0'/'false'/'no' are off, invalid channels dropped, a bad server reported); a translated fenced line that lost its quote is quoted again unless it is one of the block's own header lines; mesh answers a turn took but never used (failed, superseded, refused, gated) go back to its conversation's queue; a plain line from the same sender within 5 s of an answer is that answer's next line (answer_lines_continued).
- Review of #117 (/code-review medium): a named chat whose turn raised is stored as failed, never left pending; a translated turn shows only the chosen model's reasoning live (the translator's text and the English draft are not her answer); a server (system-) notice never answers an ask; an unreadable personas.json is set aside (personas.json.unreadable) before a save would replace it; the mesh nick-retry is available again after she is back up; translations are cached per conversation (no text translated twice, her earlier replies reach the model as their English drafts); live spoken turns on a measured role add voice-latency samples, a deadline cut-off kept as a censored sample at the deadline; a failing ask-refusal recorder is reported in the tool result; an unmatched mesh message no longer rewrites mesh-asks.json.

## [0.23.5] - 2026-10-31

### Fixed

- tests/test_acceptance_ingest.py ran its real `Drain` on the host clock, and the drain archives a newspaper issue 30 days after its date (daemon/drain.py), so from 2026-10-31 the fixture issue (2026-10-01) expired and six acceptance tests failed with "the backfill never cached the vectors". The drain now gets a clock anchored at 2026-10-02T12:00Z running at real speed, so the fixture stays fixed and replayable.

## [0.23.4] - 2026-10-26

### Changed

- Evidence `e23` (Choose section on the operator's phone) confirmed by the operator; no embodiment#107 record is left proposed.
- `t9` closed by deviation `d8` (the operator): its tap-to-sound is accepted on the by-ear figures, warm immediate and cold about 6 s; a timed measurement is optional, not owed.

## [0.23.3] - 2026-10-26

### Changed

- embodiment#107's records adjudicated by the operator (lapses `l1`-`l3`, obligations `o1`-`o11`, evidence `e1`-`e22`, deltas `b1`-`b11` confirmed), and Choose section confirmed on the operator's phone against production 0.23.2 (evidence `e23`, proposed); the delivery summary and live results say so.

## [0.23.2] - 2026-10-26

### Added

- Choose section in the listening dock (embodiment#107 t4, the approved mockup's control): with two or more sections the dock lists them in order, each by its first heading or else its number, the one playing marked and focused; choosing one reads it from its first paragraph through `/api/reading/{id}/next?section=&paragraph=0`, a seek that re-pins the cursor (d1), reported heard only on ended. Escape closes the list and not the reader; the list scrolls within the dock on a phone. t4 is delivered.

## [0.23.1] - 2026-10-26

### Changed

- The live acceptance of embodiment#107 (t9) is recorded as done: the operator's retests on the merged 0.23.0 passed the refresh (d5) and the 0.53 s full-stop pause, and tap to first sound was warm "immediate" and cold about 6 s, over c22's 5 s bar; both are estimates by ear (n = 1), not timed. `docs/live-test-results/2026-10-26-library-queried-and-heard.md`, the delivery summary, the README, CLAUDE.md and the `explain` root say so; evidence `e19`, `e20` filed (proposed)

## [0.23.0] - 2026-10-26

### Added

- Gwen reads library documents aloud (embodiment#107): `daemon/reading.py` keeps one cursor per item in `reading-positions.json` (0600) behind `GET /api/reading`, `GET /api/reading/{id}/next` (with `section`/`paragraph` it is a seek that re-pins the cursor, deviation d1), `POST /api/reading/{id}/heard` and `POST /api/reading/{id}/clear`; `status.reading` counts reads started, units served and heard, refused reports, continues and seeks. The page has the Reader dock, Continue listening and a Read aloud card in chat (no Choose section control yet)
- Read aloud from the phone test (deviation d3): tap a paragraph (or Enter on it) to hear the item from there, a seek; on a phone the listening dock is fixed to the bottom of the screen, so pause is reachable mid-article; a finished paragraph's bar stays full while the next loads, and past the end every paragraph and bar reads as heard; while a paragraph loads (a jump, a continue, between paragraphs) the play button turns a partial ring, with no loading words, shown only once a load lasts 300 ms so a cached replay stays still (deviation d4); the reader keeps the audio of the current, previous and next paragraphs (a 6-unit, 12 MB cache), so pause and play, Previous and Next play what was already made, and while one plays the next and then the previous are made ahead (deviation d6)
- `library/retrieve.py`: the one POST this package makes, `/api/rag/retrieve` in hybrid mode, AST-pinned, four declared codes, no score floor; `library/document.py` and `LibraryClient.fetch_text` read an item's `/text` as sections and paragraphs

### Fixed

- English is spoken as English (deviation d2): lobes' BlueTTS runs with `TTS_LANGUAGE=he` and passed a span with no Hebrew letters to the model as raw letters, so an English newspaper read aloud was garbled. `voice.mark_language` wraps Latin-script text in `<en>…</en>` (a whole sentence with no Hebrew, or each Latin run inside a Hebrew one) before every speech request, spoken replies included, and strips any language tags already in the text. Found on the phone, not by a probe (lapse l2)
- Sentences no longer run together with a click at each seam (deviation d7): measured, each synthesised sentence came back with 0-10 ms of silence and started at full amplitude. `voice.shape_sentence` fades each sentence's edges over 8 ms and `voice.pause_after` adds 0.53 s after a full stop (0.28 s at first, then 0.43 s, each step on the operator's ear), 0.30 s after a colon (a colon and a space now end a piece of speech; a time or a link is never split) and 0.12 s after a clause break, in `/api/speak` and the room voice; measured after, 0.27 s quiet at each join and every clip starts and ends at 0. A long paragraph not yet made starts from its first sentence's audio while the rest is made, plays the rest on at the pause, and is kept joined (`web/src/audio/wav.ts`) for replays
- A long sentence is spoken whole: every sentence's audio was capped at 10 s (`MAX_SENTENCE_AUDIO_BYTES`, a judgement call sized for replies), so a library paragraph that is one long sentence stopped mid-word and the reader went on (the operator's phone); and a sentence past 500 characters lost its tail. `voice.sentence_audio_cap` derives the cap from the sentence (0.12 s per character, twice the slowest rate measured, over the 10 s floor) and `split_sentences` breaks a long sentence at a clause mark or a space, keeping every word. The same paragraph measured 10.00 s cut, then 13.93 s whole
- A refresh on a phone no longer leaves the header scrolled away and the dock above empty space (deviation d5): `hooks/useVisualViewport.ts` reads the visual viewport again after load, on pageshow, orientation change and resize and in the first second, keeps the app's top on the screen, and keeps the document (which never scrolls) at the top unless a field has focus

### Changed

- The library is queried, not copied: `search_library`, `read_passage`, `read_item` and the `/api/library*` routes answer through retrieve and `/text`; the catalog is listed every 60 s. Measured only by the 2026-10-26 probes on this rig: n = 5 retrieve latencies (hybrid 0.74-1.12 s, against the old warm p90 of 0.21 s) and n = 2 text-to-speech runs per language (warm 0.46-0.83 s, cold 6.59 s)
- This release removes the local library index and its sync (`library/sync.py` is deleted; `DocumentIndex` stays for `search_conversations` only, its library-only code unused and not yet deleted). The first start deletes its file once (`<state>/library/index.json`) and records `app-library-index-retired`. There is no switch back: the rollback is installing the previous release, whose sync rebuilds the index
- The 0.715 library threshold and the 60-character floor went with the index; retrieval applies no similarity floor (hybrid scores are 0.011-0.033). The 2026-10-24 measurement (hit@5 19 of 32) describes the retired index. Memory's 0.715 is unchanged
- README, CLAUDE.md (status and code map), the `explain` catalog and `tests/test_release_docs.py` describe this (the catalog client is GET-only; the retrieve client makes one retrieve POST). Not yet done: the live acceptance (t9); hit rate against the library's own retrieval and the read-aloud flow on the rig are unmeasured

## [0.22.0] - 2026-10-25

### Added

- Gwen reads Markdown library items (culture-rules' transcripts and to-do lists): `extract_item` sends a zip to the EPUB reader and anything else to the new Markdown reader, so they are no longer refused as `bad_epub`; `kind=todo` items are never indexed.
- To-dos come from the library: a `TodoSource` lists the `kind=todo` items and re-reads the changed ones every 30 s, and each checklist line carries its id (`pocket.<uuid>.<n>`).
- `status.todos` counts confirmed, pending, unconfirmed and dropped marks; `/api/todos` answers 503 `library_unavailable` with the library down and `library-not-configured` with none.

### Changed

- Gwen's to-do mark is pending until the library's own line agrees, compared to the second; it is re-sent at each 30 s check for up to an hour, dropped when the line leaves, and old keys are pruned. The `todo` event's `id` is the checklist id and it carries `recording_id`.
- The memory `action_item` path for to-dos is gone (the ingest contract still accepts `action_item`).
- README, CLAUDE.md, the `explain` catalog, the todo event fixture and schema, and the `TODOS_READ_BOUND_S` comment describe the library source. The first real flip against the live library is not yet on record.

## [0.21.1] - 2026-10-24

### Fixed

- Gwen searches culture-library's documents (d15): culture-library files every item that is not a book or a newspaper issue as `document`, transcripts included, and search only covered `transcript`, `article` and `newspaper`, so after the repoint 36 documents were indexed but never found. `document` joins the default and the allowed search kinds; a dated `article` or `document` (`YYYY-MM-DD <topic>`) counts as a transcript for the `kind` filter, and the page shows it as one.

## [0.21.0] - 2026-10-24

### Added

- Checkable to-dos (deviation d16): culture-rules keeps writing each recording's action items into Gwen's memory; the done state is Gwen's (`daemon/todos.py`, 0600, open/done, when, by the operator or by Gwen). The To-dos view has checkboxes (`POST /api/todos/{id}` with `{done}`, guarded; a refused mark is undone and said). Every change publishes a `todo` bus event carrying the whole to-do (text, recording, title, day, done, by, timestamps) so culture-rules can file the list in the library
- `list_todos` (open/done, a recording day, words) and `set_todo_done` on typed turns; the second runs only when the operator's own words in that turn ask to mark (the write guard's rule, c31), and to-do text reaches the prompt fenced as untrusted

## [0.20.0] - 2026-10-24

### Added

- Gwen can summarize a whole library item: `read_item` returns its passages in order, each a citation, bounded (40 passages, 16,000 characters), saying what it left out
- Gwen can read an article's source: `fetch_source(item_id, url)` reads one web page, and only a link that library item lists (operator, 2026-10-24: only links in the library). `embodiment/library/web.py`: http(s) only, no credentials, public addresses only (every resolved address checked, the connection pinned to the checked one, every redirect re-checked, at most 3), GET only, 2 MB and 15 s, HTML to text with the stdlib; the text is fenced like library text and arms the write guard
- EPUB extraction keeps each passage's http(s) links (newspaper bullets link their sources); the document index stores them (version 4, so existing items re-index) and search results show them
- The page links a fetched source out, in a new tab, never into the reader

## [0.19.0] - 2026-10-24

### Added

- New conversation: `POST /api/conversation/new` (guarded) and a button in the history pane. The live session is swapped out under the conversation lock, its summary written in the background, and it is settled at once, so search_conversations finds it without waiting 30 minutes (operator, 2026-10-24: there was no new conversation); a refusal shows under the button, not only in the Status drawer
- Gwen knows how long ago the conversation last spoke: a second prompt line beside the clock, `ההודעה הקודמת בשיחה הזו: <date time> (<how long ago>)`, for the live conversation and for one being continued (from its log)
- `search_library` takes `date` (YYYY-MM-DD) and `kind` (newspaper, transcript, article, book); a named day answers with its best passages even under the similarity threshold, and the typed-turn prompt line tells Gwen to work the date out from the clock

### Fixed

- xteink's native `newspaper` kind is searched: the index searched only `transcript` and `article` by default, so a newspaper filed under the new kind was indexed and never found

## [0.18.1] - 2026-10-24

### Added

- docs/deliveries/2026-10-23-gwen-is-pocketchat-transcripts-as-knowledge.md: the gwen-is-pocketchat delivery summary (run partial: t15 public-page checks not made; claims capped by lapses l1-l12, approved)
- The validation records for PR #98: obligations o1-o20, evidence e1-e50 and deltas b1-b12, all approved by the operator; lapses l1-l12 approved

## [0.18.0] - 2026-10-24

**Gwen is pocketchat: the library as knowledge.** Gwen's page is the library with
the chat inside it, and she can read a library and cite it. Accepted on **one
rig**; its value is **unmeasured**. Library retrieval was measured once (t15,
`docs/live-test-results/2026-10-24-library.md`, aggregates only): hit@5 19 of 32
and 17 of 28 on two model-written question sets, 0 of 10 off-topic false
positives, search p90 0.21 s at 50 items. Transcripts reach the library through
culture-rules (decision c21): 33 were there on 2026-10-24.

### Added

- `embodiment/library/`: a GET-only library client with a `gets` counter
  (culture-library; xteink's instance on 127.0.0.1:8780 today), stdlib EPUB
  extraction under member/size/character caps, a 0600 document index
  reconciled by (item id, sha256), a sync that yields to live turns, and two
  read tools, `search_library` and `read_passage`, bound on typed turns only.
  Configured by `EMBODIMENT_LIBRARY_URL` and `EMBODIMENT_LIBRARY_KEY`
  (`grant run --inject EMBODIMENT_LIBRARY_KEY=XTEINK_GWEN_API_KEY`); unset
  means no library tool and "library not configured".
- The write guard: in a turn whose context holds library text, `remember` and
  `forget` are refused unless the operator's own words name the write; counted
  (`library_guarded_writes`) and recorded (`app-library-guarded-write`).
- Routes `GET /api/library`, `/api/library/{id}`, `/api/library/search`,
  `/api/todos`; clip answers carry their cited sources.
- `status.access` admitted and refused-by-code counters in one block.
- The library similarity threshold reuses `0.715`, provisional and not
  calibrated on library text.
- **Conversation history:** `GET /api/conversations` and
  `/api/conversations/{id}` (guarded, read-only) list and read Gwen's session
  logs; on the page they are the left pane, newest first. An earlier
  conversation is **continued as if it never stopped** (d5): `POST /api/chat`
  takes an optional `"conversation"` and the clip route an `X-Conversation`
  header; the daemon reopens it as a `Session` on its own log
  (`Session.restore`), so its turns are the window, "remember that" asks still
  work, and new turns go to its log. Citations in its old answers show as
  numbers (the logs keep text, not sources).
- `embodiment history export [--since] [--json]`: past conversations with their
  turns, read-only, for culture-rules to push into the library as private items
  (d5; Gwen still never writes to the library). The library list and the sources moved to the
  right pane, as two tabs.
- The page's **Stats** view: library tiles, status rows (each an icon and a
  label) and three charts with a Table view, from `GET /api/library` and
  `GET /api/status`. Usage counts start when Gwen starts; no history is kept.
- The next typed turn is told the previous answer's sources by the numbers the
  page showed, so "item 1" means source 1 (live, 2026-10-24: it got "what do you
  mean by item one?").

### Changed

- **Live voice is opt-in** (deviation d6, operator): the daemon starts with no
  ear attached and says so (`mic` with `ear: null`); the page's Live button opens
  the room mic, pressing it again closes it, and it can be reopened any time.
  `embodiment start --listen` (`EMBODIMENT_LISTEN_ON_START=1`) keeps the hot mic
  on start.

- **Gwen searches her own past conversations** (deviations d7 and d8, operator):
  30 minutes after a conversation's last message the daemon announces it in-process
  (a `conversation` event: id, last, turns; never text; remembered across restarts
  in `conversations-settled.json`) and indexes it in Gwen's private conversation
  index (`conversations-index.json`, separate from the library's), one chunk per
  exchange, every turn labelled with who said it and how it arrived. On typed turns
  `search_conversations` finds them, fenced like library text, arming the write
  guard, and never searching the conversation the turn is in. A cited past
  conversation opens in the middle, ready to continue. A continued conversation
  leaves the index until it settles again. Nothing goes through culture-rules: the
  conversations are Gwen's own. `history export` stays a read-only view, with
  `--id` and `--settled-for`.
- **Clips are kept** (deviation d10, operator: "a recording is truth"): every clip
  the page sends is saved as it arrived, before transcription, under
  `<state>/recordings/` (0600, named by sha256, capped at 2 GiB, refusing past the
  cap and never deleting), and its turn links it. S3 archiving is #99.
- **Room speech is kept too** (deviation d11, operator: "we keep that as well as if
  sent as recording"): each utterance the room ear hears is cut from a bounded tap
  of the audio the server received, by the wire's own stream time (onset to stop,
  with a short pre- and post-roll), saved as a WAV in the same store, and linked
  from its spoken turn. The silence between utterances is not written.
- **Everything carries typed timestamps** (deviation d12): each session-log turn
  and each kept recording lists `{type, at, by?}`, with `type` one of `created`,
  `recorded`, `witnessed`, `received`, `transcribed`, `generated` (the vocabulary
  asked of events-cli in events-cli#15). The page sends `X-Clip-At`, the time a
  clip was recorded or an uploaded file's own date, stamped `by: client`.
- **Content marks asked upstream:** events-cli#15 (visibility, origin, fidelity
  and typed timestamps on the envelope) and culture-rules#90 (store, test and
  propagate them).
- **Every turn says how it arrived** (d7): the session log keeps `via` on the
  operator's turns (`typed`, `spoken`, `recorded`, `uploaded`, `clip`; the page
  sends `X-Clip-Origin` for a clip) and the export adds `generated` for Gwen's
  and an `evidence` map of what each tag is worth.
- **Gwen's `conversation` event never leaves the process** (d8/d9): the bus keeps
  it off the broker (`LOCAL_ONLY_KINDS`). Transcripts, replies and audio levels still
  reach the broker; the operator's word is that it is all internal, and what is
  needed is a way to mark content crossing processes, not to withhold it.
- **Bus envelope ids no longer repeat across runs**: they were the source and the
  event's `seq`, which restarts at 1 every run, so a consumer keying events by id
  (culture-rules keeps one envelope per id) would have dropped a new run's events
  as duplicates. Each run now adds a random token. Found live while checking d7.

- **Before:** the page was waveform-first with chat the fourth panel, and the
  daemon bound two tools (`remember`, `forget`). **After:** the page is
  chat-first inside culture-library's look: Ask is the library list, the
  conversation with a voice dock (the mic in the box; Live and Upload beside
  it) and the answers' sources with the reader, both side panes toggleable and
  drawers on a phone; then Library, To-dos and Stats. Typed turns can also use
  `search_library` and `read_passage`.
- Citations: `[2, 3]`, `[2][3]` and `[2-3]` each become separate links, and
  Speak sends the answer without its markers (operator feedback 2026-10-24).
- Hebrew answers lay out right to left: a hidden "assistant: " label inside the
  `dir="auto"` element had made them left to right.
- The room log shows spoken turns only; typed turns (`typed: true`) were shown
  twice.
- The disabled speech-to-speech button is gone: Live (the room microphone) is
  the speech path, and an advertised speech-to-speech role is reported on it.
- **Document index version 3** (re-indexes once on start): each chunk carries a
  content vector and a vector in its item's context (title + heading + text)
  and scores the better; fragments under 60 characters (newspaper mastheads)
  are not searched. Live, the mastheads out-ranked every article for a
  question naming the paper. A title-only version 2 was measured worse (hit@5
  16 of 32 and 11 of 28) and never shipped.
- While a sync tick leaves items behind, the next tick runs after 5 s instead
  of 300 s (a re-index of 50 items: about 15 minutes before, about 15 s now).
- The reader retries a failed open (Try again, or opening the item again), and
  says an item still being indexed is not ready yet.
- On a phone (checked at the iPhone 13 mini's 375 px): the app follows the
  visual viewport, so the dock stays above the keyboard and the page no longer
  slides away; the header is one row; the pane toggles float over the thread;
  the dock is compact, with a one-line placeholder; Stats tiles go two by two.
- The audio subprocesses are spawned with a scrubbed environment that drops
  the gateway and library keys.
- README, the `explain` root and `CLAUDE.md` describe the above;
  `tests/test_release_docs.py` pins the four tools and the transcripts-assumed
  boundary.

## [0.17.1] - 2026-10-23

### Changed

- Tests: every composite assertion (`assert a and b`, SonarCloud
  `python:S9073`) is split into one assertion per condition, so a failure
  names the condition that failed. 174 statements across 15 test files: 173
  rewritten mechanically from the AST (operands and messages copied verbatim),
  one by hand. Behaviour unchanged.

## [0.17.0] - 2026-10-23

**Gwen remembers recordings.** The operator can talk with Gwen by text at a
Cloudflare-Access-protected hostname as well as by voice on the rig, and she
can remember facts a producer (Pocket recordings, culture-rules' daily
newspaper) enqueues through an embodiment-owned verb. Accepted on **one rig**;
its value is **unmeasured**. Recall was measured once on this rig by t18
(`docs/live-test-results/2026-10-23-recall-gemma2.md`, aggregates only,
model-written queries) and t23 applied it (see Changed). Still unmeasured,
stated with the same weight as what shipped: precision against a realistic
distractor pool; the follow-up window (off by default); whether the `stt` lane
accepts the browser's MediaRecorder webm/mp4 output, and the duration cap for
those containers; and the load on the `gemma2-embed` host (orin). The rig was re-probed on 2026-10-23 (roles resolve by name; re-probe
before relying): `senses` and `worker` ready but proxied, `gemma2-embed`
(`google/embeddinggemma-2`) ready and proxied, `stt` and `tts` ready and local,
`cortex` not ready.

### Added

- **Memory ingest** (`embodiment memory ingest | forget | overview`): a
  validated, charset-safe contract, an atomic spool, and a daemon-side single
  writer (`daemon/drain.py`). Dry run unless `--apply`; the verbs only enqueue.
  Newspaper issues are archived together 30 days after the issue date.
- **Cloudflare Access verification** (`http/access.py`, stdlib RS256 via `pow`,
  no new dependency): on the public Host a valid `Cf-Access-Jwt-Assertion`
  replaces the install secret, gated by an operator email allow-list, with a
  CSRF rule and a 503 when the JWKS is unreachable. Service tokens are
  refused. Configured by `EMBODIMENT_ACCESS_TEAM_DOMAIN`, `EMBODIMENT_ACCESS_AUD`
  and `EMBODIMENT_ACCESS_EMAILS`, all three or none.
- **Semantic recall** through the `gemma2-embed` role over a 0600 vector cache,
  with a similarity threshold (`0.715`, provisional — see Changed), a backfill, and a
  one-flag rollback to keyword recall (`EMBODIMENT_RECALL_MODE=keyword`).
  Every recalled fact is cited by its source; background recall arrives as
  events, with a follow-up that is off by default.
- **Text turns and clips**: `/api/chat`, `/api/speak` and `/api/clip`, and a
  dashboard chat view with cited sources, a speak button, record/upload, and a
  speech-to-speech control that is present and disabled.

### Changed

- `embodiment tunnel` defaults to `gwen.culture.dev`, prints the Access env
  names (`EMBODIMENT_ACCESS_*`, and `EMBODIMENT_PUBLIC_HOSTNAME`) and no values,
  and still runs nothing.
- The not-yet list drops Cloudflare Access and semantic recall (both shipped)
  and narrows "phone voice" to live realtime voice and speech-to-speech.
  Recall is semantic by default; the keyword mode and Hebrew exact-substring
  fallback remain the rollback.
- `CLAUDE.md`'s rig table and code map describe the shipped state.
- **t23 (deviation d5, operator-approved), acting on t18's measurement**
  (`docs/live-test-results/2026-10-23-recall-gemma2.md`):
  - The similarity threshold drops from `0.78` to `0.715`: hit@5 39/48
    (reworded 15/24) with 2/44 false positives, against 27/48 (reworded 3/24)
    and 0/44. **Provisional** (`SIMILARITY_THRESHOLD_CALIBRATED` stays False):
    small n, chosen in-sample, one held-out fold at 2/22 (9%), easy negatives.
  - Background recall (voice and typed) gets its own bound, derived per recall
    from the active store the last semantic recall scored:
    `derive_recall_deadline` = embed p90 0.1611 s + 0.13 ms per record + 0.15 s
    slack, floored at 0.25 s and capped at 3 s (unknown store: the cap). The
    0.25 s is now only the head start a spoken turn waits; keyword recall keeps
    0.25 s. `status()["recall"]` reports `deadline_s`, `deadline_derived`,
    `deadline_cap_s`, `active_records` and `store_warning`, and
    `app-recall-store-large` is recorded once per crossing of ~400 and ~600
    active records.
  - Clips are capped at 60 s (was 300 s); the `stt` clock is
    10 + 60 × 0.614 = 46.84 s from the measured max transcription speed (was an
    assumed 10× real time, lapse l3); the byte cap is one minute of 48 kHz
    16-bit stereo WAV plus 64 KiB (11 585 536 B, was 16 MiB); the clip read
    deadline follows it (~82.8 s at the 140 KB/s uplink floor, was 120 s). The
    dashboard recorder stops itself at 59 s.
  - The 30 s completion bound stays: `senses` measured max 5.1 s (n = 30).

### Fixed

- Documentation that said the Access verifier always refuses and that the
  embedder is down.
- **Review round (deviation d6, operator-approved)** from a `/code-review` of
  this PR and SonarCloud's critical findings:
  - Chat, speak and clip run on their own bounded pool, so a slow typed turn
    can no longer queue the mute or voice-stop behind it.
  - A typed turn holds the conversation with a bound from before its user turn
    to after its reply; a busy conversation answers a retryable 503
    `app-text-turn-busy` and writes nothing (was a 500 and a dangling user turn).
  - The clip upload's total read deadline is enforced per read (`read1()` under
    the time left), so a slow-drip client is cut off at the deadline.
  - `/api/speak` applies `MAX_TEXT_CHARS`; the clip reply carries its
    `turn_serial`, and the chat page sends the install secret whenever it holds
    one (the hostname-shape guess is gone).
  - The embedder refuses redirects and caps its response body (voice's
    hardened opener); the vector cache saves once per backfill tick, not once
    per vector.
  - `forget_source` honours one total deadline and reports the rest as not
    attempted, which the drain retries; each drain pass parses only the
    batches it applies.
  - Every function SonarCloud rated above cognitive complexity 15 is split
    under it, behaviour unchanged; Sonar's four new-code reliability findings
    are cleared.
  - `CLAUDE.md`'s loopback rule states the q1 boundary the guard enforces.
  - SonarCloud's remaining new-code smells are cleared (union type hints,
    named constants for repeated literals, one call per `pytest.raises`), and
    `RoomMemory` takes its test seams as one `MemorySeams` and its
    semantic-recall settings as one `SemanticRecall` (20 parameters -> 11).

## [0.16.0] - 2026-09-22

**The first daemon release.** Gwen listens, answers in Hebrew, remembers what
she is explicitly asked to, and shows what she is doing. Accepted on **one rig
only** and its usefulness is **unmeasured**: the human acceptance run (plan
task `t21`) publishes latency as measured, including if it is bad, in
`docs/live-test-results/2026-09-22-t21-acceptance.md`. This entry lists what
shipped and, with the same weight, what did not.

### Added

- **The daemon** (`daemon/app.py`, `daemon/lifecycle.py`; `embodiment start`
  / `status` / `stop`). Hot mic on `start` through the reSpeaker XVF3800
  (`pw-record`/`pw-play` over PipeWire, `arecord`/`aplay` as fallback —
  deviation `d4`; mute enforced in the capture path before encode). An
  ears-only session on lobes' `/v1/realtime` at the array's native 16 kHz
  (`realtime/wire.py`, `realtime/client.py`): the daemon runs the turn and
  never sends `response.create`. Every reply is generated by the `senses`
  role and spoken through `POST /v1/audio/speech` (`voice.py`, sentence by
  sentence, a bounded body read, redirects refused). Barge-in is the daemon's:
  speech during playback stops its own speaker. Hardware echo cancellation is
  declared (`aec_mode=aec`) and unmeasured until `t21`. `start` returns once
  the daemon reports itself running; `stop` is bounded and records an
  escalation to `SIGKILL`; `status` never starts anything and says that a
  live process is not evidence that anything was heard.
- **One spoken turn on the loop** (`turn.py`, `tools.py`, `session.py`):
  `loop.run` with an **empty** tool registry, never silent, never raises; an
  explicit-ask detector (Hebrew/English), a turn queue, supersede on barge-in,
  a summary on close.
- **Memory that is private by default** (`memory.py`): `RoomMemory` over
  continuity, pinned to a private store under the state directory,
  deadline-bounded. Two things are remembered — an explicit spoken ask and one
  session-end summary. Recalled memory enters the prompt at exactly one place,
  quoted, attributed and fenced. Deviation `d5`: eidetic's keyword tokeniser is
  ASCII-only, so a Hebrew recall the index cannot tokenise records
  `app-recall-lexical-blind` and retries in exact mode within the recall
  deadline; the recall mode actually in effect is reported in `status` and on
  the dashboard.
- **The HTTP surface** (`http/guard.py`, `http/server.py`): loopback by
  default, or a tailnet bind with `--http-bind` + `--bind-public` +
  `--allowed-host`; the install secret (`<state dir>/install-secret`, 0600)
  on every guarded request and on the SSE stream, because the stream carries
  the transcript; a Host/Origin allow-list; the Cloudflare Access assertion
  seam. `status` reports `http.secure_context_required` when a plain-http
  non-localhost bind cannot vouch for the cookie.
- **The dashboard** (`web/`, React/Vite/TS, shipped inside the wheel by a
  build hook — `tests/test_wheel_ships_the_dashboard.py`): a live waveform of
  what is being played (min/max envelope, hi-DPI), the transcript, every
  degradation, the remote-viewer count and the recall mode. It streams events
  with `fetch` and sends the secret in the `Authorization` header (the cookie
  path fails on plain http off localhost). `BrowserEar` is built and tested
  and **not wired** in v1.
- **The inbound realtime endpoint** (`audio/remote.py`): the lobes wire
  inbound, first-message auth in constant time, one peer, a bounded handshake
  reclaim. A seam for a browser ear or a robot relay; **not composed by the
  daemon in v1**.
- **`embodiment tunnel`**: prints the `cultureflare remote-login setup` and
  `cloudflared tunnel run` commands and runs neither; no `--apply` exists.
  Arguments are charset-checked at parse time and every printed token is
  `shlex.quote`-d.
- **State, safety and observability** (`daemon/state.py`, `safe_reason.py`,
  `bus.py`, `audio/features.py`): a 0700 state dir, bounded logs, a
  crash-durable degradation ledger, private per-session transcript logs
  (0600); degradation reasons that never carry speech, a secret or a raw id;
  an in-process bus with redaction at publish and optional MQTT; a streaming
  feature extractor with no IO. Raw audio is never written to disk.
- **The gateway key comes from `grant`**:
  `grant run --inject EMBODIMENT_GATEWAY_KEY=LOBES_GATEWAY_API_KEY -- embodiment start`.
  No env-file fallback; the key never reaches a browser, an asset, an event, a
  log or a `status` field.
- `websockets>=15` joins the approved dependency set (deviation `d2`;
  `tests/test_zero_deps.py`). `sounddevice` was approved and then withdrawn
  (`d4`).
- `tests/test_release_docs.py`: the software-presence boundary, the
  `reachy-mini-cli` `agent embody` name collision and the not-yet list are
  pinned against the README and the `explain` root; the README's status must
  say unmeasured, one rig, and cite `t21`'s result file.

### Not in this release

- **Tools.** The registry is empty by design; Gwen cannot act on anything.
- **Vision.** The session is audio-only; `senses` does not advertise image
  understanding on this rig.
- **A face.** The waveform is the centrepiece.
- **Phone voice.** The phone is control and text.
- **A robot relay.** `reachy-mini-cli` owns the body and its own
  `agent embody` layer; this package is software presence, not a body.
- **Cloudflare Access verification.** The guard requires the assertion on a
  public Host and refuses every one (`http-access-verifier-missing`) until an
  RS256 dependency is approved. The dashboard is not reachable
  through a public hostname today.
- **Semantic recall.** The embedder is down on the rig; recall is lexical.
- **Reconnection.** A dropped realtime session leaves the daemon running
  deaf, recorded, until it is restarted.
- **A second language, a second ear, a second machine.** Hebrew only; one
  active ear; the session never crosses machines (the gateway's `stt` lane
  must be local).
- **A measured value claim.** None is made.

### Known, not yet measured

- The gateway's segmenter can drop the first word after a silence (3 of ~8
  synthetic utterances in the integration runs; the operator's ~30 live turns
  did not show it). Pause, then speak. `t21` measures it.
- Whether the rig's seam reports `completion_tokens` (without it every turn
  carries `turn-truncation-undetectable`), whether `is_speakable` matches what
  the synthesiser voices, and whether Gwen ever transcribes her own voice —
  all `t21`'s.

### Changed

- `README.md`, `CLAUDE.md` and the `explain` root rewritten for the daemon
  release: status (built, one rig, unmeasured, `t21`'s result file), how to
  run, the boundary, the not-yet list. `CLAUDE.md` keeps the three lessons
  and the archive pointer.

### Fixed

- `.markdownlint-cli2.yaml` now ignores `web/node_modules/**`. The config's
  `node_modules/**` matches only the repo root, and the t19 build hook runs
  `npm ci` on any install where `web/dist` is missing — a fresh CI checkout
  after `uv sync` — so the lint job would have failed on 4144 errors in
  third-party READMEs before it ever reached ours.
- A `## [Unreleased]` heading that had sat inside the 0.7.0 entry since #13 is
  re-headed as that release's continuation; two `[Unreleased]` headings are a
  markdownlint duplicate.

## [0.15.0] - 2026-09-21

**Breaking.** The experiments are archived in git history and the package
shrinks to a small core. The tag `archive/pre-realtime-0.14.0` is the last tree
that contains what this release removes. No daemon code is in this release —
the archive and the first daemon PR are deliberately separate, so the repo is
never in a state where the old package is gone and nothing runs.

### Removed

- The strategist tier (`scope.py`, `scoped_run.py`, `strategist_runner.py`,
  `scope_events.py`), the configuration lane (`config_*.py`, `capability.py`,
  `knowledge.py`), the muse (`muse.py`, `muse_runner.py`, `muse_pad.py`,
  `workspace.py`, `recall_bundle.py`), drones (`drone.py`, the `drone` CLI noun
  group and the first-party `drone` skill), and `ledger.py`, `lifecycle.py`,
  `scratchpad.py`. With them: all of `examples/`, `docs/live-test-results/`
  (except the senses-grounding evidence, below) and the tests that exercised
  them — `test_governance.py`, the announcement checklist, and the muse and
  scope AST guards among them, none of which has anything left to guard.
- `framing.muse_system_message`, `Framing.muse_system` and the `MUSE_AUTHORITY`
  re-export — `framing.py`'s one dependency on the archived muse module.
  `frame_muse` and `ROLE_MUSE` are pure text and stay.
- The `headspace-cli` dependency, and with it the docker SDK, removed together
  with its only consumer. `pyproject.toml` and the approved set in
  `tests/test_zero_deps.py` change in the same diff.
- `docs/announcement-checklist.md`, `docs/challenge-problems.md`,
  `docs/relationships.md`, `docs/session-contract-2026-08-01.md`,
  `docs/sonar-dispositions.md` — each described only archived work.

### Kept

- The import closure of the core: `loop.py` (byte-identical, with its AST
  termination tests) and what it needs — `context.py`, `contract.py`,
  `media.py`, `subagent.py`; `perception.py`; `presence_engine.py` and
  `presence.py`; `identity.py`, `framing.py`, `senses_text.py`;
  `continuity.py`; `events.py`; the CLI scaffold. 1271 tests, 97% coverage.
- `docs/live-test-results/senses-grounding.md` and its probe: the measured
  evidence `tests/test_senses_text.py` pins `SENSES_GROUNDING` against.
- The earlier specs, plans, delivery records and `.devague/` state, as history.

### Changed

- `README.md`, `CLAUDE.md` and the `explain` root entry rewritten to describe
  only what exists, to state plainly that the realtime app is planned and not
  built, and to quote the archived tiers' own published verdicts as the reason
  for the archive. `CLAUDE.md`'s rig table now records what the gateway
  reported on 2026-09-21 (`senses` is Gemma 4 26B A4B; the audio lane is
  Hebrew; the embedder is not ready).
- CI no longer names `examples/` in black, isort, flake8 or bandit.

### Added

- `docs/archive/2026-09-21-external-pointers.md` — **drafts, none posted**: a
  comment for colleague#358 and a proposed disposition for the 65 open issues
  (keep 11, look at 4, close 50 as moot).

## [0.14.1] - 2026-09-21

No package code changes. This release records a change of direction and
brings the planning toolchain up to date; the archive and the daemon land in
later releases.

### Added

- **The spec and plan for the realtime redesign**
  (`docs/specs/2026-09-21-realtime-embodiment-app.md`,
  `docs/plans/2026-09-21-realtime-embodiment-app.md`, and the approved
  implementation split beside it). embodiment becomes a background realtime
  app: Gwen on the lobes `/v1/realtime` API with the daemon running the turn,
  host audio with the browser (and later a robot) as interchangeable ears,
  eidetic memory that is private by default, a dashboard with a live waveform,
  and remote access behind Cloudflare Access. The loop, strategist, config-lane
  and muse experiments are to be archived in git history. 50 claims, 33 honesty
  conditions, a rigorous challenge pass, 22 tasks, 26 obligations.
- The `validate-delivery` skill — the execution→evidence leg of the devague
  method, which `devague learn` names and this repo did not carry.

### Changed

- All eight devague operator skills re-synced verbatim from
  `agentculture/devague` `main` at `ec15362`; the seven already here had
  drifted 28–693 lines behind. `think`, `spec-to-plan` and
  `assign-to-workforce` are now cited from devague directly rather than from
  guildmaster's re-broadcast. Provenance in `docs/skill-sources.md`.
- `CLAUDE.md`: skill count, and the worktree note now that upstream
  `assign-to-workforce` mandates the `.worktrees.<repo-name>` root itself.

## [0.14.0] - 2026-08-05

### Changed

- `counts["boundaries_projected"]` is now at least 1 for any drive that ran with both a reviewer and a projector wired, and one higher per drive than before for tool-using drives. It remains the honest liveness check. Note the precondition: `ConfigGovernor.armed` is `lifecycle is not None or reviewer is not None` and never requires a projector, so an armed lane without one legitimately projects nothing.
- T1 and T2 are both retired from `examples/three_tier.py`'s `SEAM_TRAPS`, which now holds six entries, none of which carries `incapable_tier=True`. `tests/test_three_tier.py` asserts that emptiness so a new propose-nothing trap must be recorded as one.

### Fixed

- Seam trap T1: the config lane's review boundary was a TOOL-STEP boundary only, so a drive whose actor answered in one turn without calling a tool projected nothing, reviewed nothing and proposed nothing — with `governor.armed` reading True, every counter at zero and no degradation recorded. `config_run.finish` now takes the drive's END as a boundary, so a purely conversational host is configured (measured: five tool-less turns, four changes applied).
- T1's documentation half: `run_configured` and `ConfigGovernor.projector` now name the unit of a boundary — one completed tool step, or the end of the drive — instead of leaving it to inference.

## [0.13.0] - 2026-08-04

### Added

- The configuration lane, opt-in and off by default: the strategist changes configuration rather than minds. `config_change.py` (seven typed change targets, three origins, the authority lattice as data, refuse-whole on any unknown or extra key), `capability.py` (a host-declared catalog — capability changes SELECT among ids the host named and can never MINT one; there is deliberately no `from_executor` constructor), `config_lifecycle.py` (propose → verify → apply with per-seat quiescence, so configuration identity is constant within any single drive), `config_ledger.py` + `config_events.py` (the applied-change ledger, five event kinds, and a schema-versioned payload that fails closed against advisory-era persisted state), `config_revert.py` (revert-to-baseline as an ordinary change plus `RatchetGuard` re-checking cumulative drift against a FIXED baseline), `config_report.py` (effective-config introspection derived from the ledger alone; a state the ledger cannot explain is itself a recorded degradation), `knowledge.py` (the knowledge block riding eidetic — no second store, attribution on eidetic's own `added_by`), and `config_review.py` / `config_runner.py` / `config_run.py` (reasoning, thread and composition, cited out of the advisory lane rather than imported from it)
- `senses_text.py` — `SENSES_GROUNDING` (the measured clause, verbatim: 16/16 abstention with it, 16/16 fabrication without) and `KNOWLEDGE_ATTRIBUTION`, as composable host text rather than a `frame_senses()` that would cross the colleague boundary
- `examples/three_tier.py` — the three-tier example host (senses relays, the acting seat acts, the cortex configures) with a matched ungoverned control, and its EIGHT seam traps recorded as data and reproduced behaviourally (#79)
- ScopeBench cycle 2 — a second pre-registration committed before any dial, with eight conditions, the ratchet arithmetic, a per-change-type three-way verdict ladder, declared protocol floors, an admission pilot, and the config arms as data
- `tests/test_governance.py::TestStrategistShipsOptInAndOff` — the strategist's opt-in-and-off rule is now held by a guard rather than by memory, with a `TestTheseGuardsCanFail` case proving it can go red
- Two measurements: the acting seat drives `embodiment.loop.run` (36 runs across 3 pre-registered rungs, 12/12 on every bar, 0 malformed arguments, 0 truncated turns — and all three rungs AT CEILING, so the claim is bounded to acting protocol, not acting quality), and the senses seat sees (image 4/4, motion 4/4, text-only control refuses 0/4, n=4 per cell)

### Changed

- `SCOPE_AUTHORITY` now states all four admission rules — the `scope_id`-must-be-new rule it is graded on was never stated (#58), which refused 47 of 93 proposals in one ScopeBench arm. A test maps each admission refusal code to the phrase stating it, so a rule added to the register without a prompt update fails the suite
- README, CLAUDE.md and `explain` carry the configuration lane with its value stated as unmeasured, the no-determinism wording (the change is deterministic, the effect is not), the C2 discipline on 'a diverse mind entity', and both #62-class traps documented at the seam

### Fixed

- Documentation drift: CLAUDE.md claimed `tests/test_governance.py` enforced the strategist's opt-in rule when the word 'strategist' appeared nowhere in that file; README and CLAUDE.md described #58 as an open trap after it was fixed; `examples/three_tier.py`'s docstring said six seam traps while its data held eight, with no test checking the number (one now exists, proved red first)
- `embodiment/knowledge.py` never-raise defect found while writing its tests: a non-Mapping record from a hostile store reached `dict(record)` and raised `ValueError` out of the seam into a host's read path; it is now dropped with a recorded degradation

## [0.12.0] - 2026-08-03

### Added

- The strategic scope layer, opt-in and off by default: `scope.py` (typed, versioned, supersedable directives with a bounded ScopeLoop and a role-scoped strategist bench), `strategist_runner.py` (the background lane), `scoped_run.py` (`run_scoped()` composing `loop.run()` with a zero-line diff), `scope_events.py` (the ten `scope.*` kinds, host-wired observer only)
- Directive persistence lanes: durable across drives and session-scoped within one process, structurally distinct, every record naming its lane; sessions are the future per-subagent scoping seam
- ScopeBench under `examples/scope/`: machine-gradable episodes, an exact enumerating oracle with a brute-force test-of-the-test, arms A0-A3 as data, committed seeds and a preregistration carrying the seven-condition verdict rule
- `examples/scopebench_live.py` (task `t11`): the pre-registered ScopeBench series, dialled. A live strategist is a `PlannerFn`, so `subordinate.execute` grades it through byte-identical machinery to the scripted controls; the system message is `embodiment.scope.SCOPE_AUTHORITY` verbatim; roles resolve by name from `/capabilities` through `examples/scope/seats.py`. It introduces no clock — every dial rides `worker_seam`'s already-derived constants, and `t11` added the two `(role, budget)` pairs it fronts to `tests/test_timeout_bounds.py::CLOCKS`. Kept out of `examples/scope/` so the pre-registration's hermetic-folder claim stays true
- Stage-1 live results (`docs/live-test-results/scopebench.md`): **`INCONCLUSIVE` under the committed rule, and every condition Stage 1 could evaluate HELD.** 216 live calls, 36 committed episodes per arm. Condition 2 — the one proving the upper-level *decision* contributed — held on **6 of 6** families at sign margins +3/+5/+4/+4/+3/+5; the verified trap was taken **1 of 36** against the baseline stand-in's 36; **0 authority violations**; non-intervention came in **28.7 points better** than the baseline, not merely inside tolerance. Conditions 1 and 5 are `ABSENT` (both read from Stage 2), which is what makes the verdict inconclusive. Two negatives published with the same prominence: `A3` is still behind the scripted `revising` control on **4 of 6** families, and the layer control `A2` was **not measured** — 32 of 36 cells `void-protocol`. Four pre-registration amendments recorded in §15
- Seat wiring resolving strictly by lobes role name — strategist on `cortex`, actor on `worker` — with a behavioural proof that swapping model fields does not move a seat
- A non-colleague demo (`examples/scope/greenhouse_scope.py`) showing versioned directives, supersession, degradation and the received-vs-issued distinction
- The Stage 0 authority suite: seizure sentinel, surrender tests, and the snapshot-to-directive-to-actor injection chain covered at both hops
- `SOURCE_SCOPE` ledger lane, added by exactly one `_MODULES` row plus a `from_scope` reader
- Per-role `calling_patterns` in the rate config, where the loader refuses any pattern whose chosen divisor is the faster of two readings

### Changed

- The muse is ARCHIVED (issue #53, deviations d2/d3, superseding confirmed claims c12/c32): `muse.py` and `muse_runner.py` leave the curated surface and `__all__` but stay importable by name, because `strategist_runner.py` cites them verbatim. Archival costs advertisement, not reach
- `embodiment.scope`, `embodiment.scoped_run` and `embodiment.strategist_runner` join the curated public surface, retiring three independent workarounds in `examples/scope/`
- The timeout guard now walks `examples/` recursively and covers `embodiment/` module-level clocks, each derived or exempt with a stated reason

### Fixed

- `SCOPE_AUTHORITY` is **not** patched here and the gap is filed instead: `ScopeRegister` refuses a directive whose `scope_id` is already in the chain, and the shipped system message never says the id must be new. `t11` measured the cost — 47 of the worker seat's 93 offered directives and 9 of the cortex's 87 refused as duplicates — and left the text alone, because changing the protocol mid-series would have measured the fix rather than the architecture
- The repo-wide timeout guard walked `examples/*.py` non-recursively, so every file under a per-architecture subfolder escaped it silently
- `38.9 tok/s` — the worker mean two shipped strategist constants divide by — was published in no committed file; it now is, with a test that fails any rate the config does not publish
- The SonarCloud backlog is triaged to zero untriaged (task `t16`): 45 `python:S9073` composite assertions split across 13 test files so a failing test names *which* conjunct failed — 44 the server reported plus one it could not yet see, because a branch push produces no analysis — and 4 `python:S9083` empty-parenthesis decorators fixed. The three that remain are accepted with rationale on the issue and in `docs/sonar-dispositions.md`: `python:S107` on `loop.run` (17 params, the package's headline public entry, ~90 call sites) and on `continuity.recall` (14 params, a documented one-for-one mirror of `eidetic recall`'s flags and the literal `RecallFn` seam), and `python:S1172` on `_PullSeam.drain`'s `step_count` (unread, but named by keyword at the only call site and mandated by the `MuseSeam` protocol). Zero production behaviour changed; the suite is 6469 passed either side
- A test that was **not** testing what it claimed, found by the first real SonarCloud analysis of the scope lane (PR #76, `python:S5863`, the only `BUG` in the batch and the sole cause of `new_reliability_rating: 3`). `test_solving_is_deterministic` asserted `solve(e).to_dict() == solve(e).to_dict()`, but `oracle._solver_for` caches `_Solver` instances in a module-level dict keyed by the episode's content hash — so the second call reused a solver whose memo tables were already full and re-derived nothing. The test measured a populated cache read twice. A public `oracle.reset_solver_cache()` makes the cache visible rather than a private trap, the test now clears it between two independent solves, and the `_Solver` docstring's false claim *"Constructed per solve, never shared"* is corrected. The rewrite was verified to *strengthen*, not silence: non-determinism injected into the memoised search is **passed** by the old assertion shape and **failed** by the new one
- The other nine PR #76 findings: 4 `python:S5778` exception tests where a second call inside the `raises` block could satisfy it (most consequentially `test_an_unknown_keyword_is_refused_by_runs_own_signature`, where a `TypeError` from a fixture would have left it green while `run_scoped` accepted the bogus keyword), 1 `python:S5958` `pytest.raises(Exception)` narrowed to `FrozenInstanceError`, 1 `python:S3415` assertion whose local named `actual` held the *reference* value, and 1 of the 2 `python:S3776` — `scope._forbidden_key` split into a shape dispatch plus two named traversals, proved behaviour-preserving by differentially fuzzing the pre-refactor implementation over 60,008 payloads (0 mismatches). Two accepted with rationale: `python:S8495` on `_as_tuple` (a variable-length sequence coercion, not a fixed-arity record — its `list`-returning twin in `contract.py` has never raised it) and `python:S3776` on `_first_object` (a lexer whose only available extraction cannot be trusted from its name, and whose `raw_decode` alternative merges two distinct `DEGRADED_MALFORMED` reasons with the suite staying green)

## [0.11.0] - 2026-08-01

### Added

- `tests/test_timeout_bounds.py` — the rule of [#42](https://github.com/agentculture/embodiment/issues/42) enforced in CI rather than remembered. Bound = the max over **every (model, budget) pair a constant fronts** of `max_tokens / rate + queue allowance`, times the granted turn budget; every figure recomputed from committed records, and a test-of-the-test mutating each constant below its floor and requiring red. Three constants were raised to reach their bound — `worker_seam` 300 → 1300, `league_commander` 900 → 1600, the fan-out deadline 60 → 14860 — and four that already passed are now pinned (t2)
- `docs/live-test-results/timeout-rate-measurements.json` + `tests/rate_config.py` — the dated, cited rate every bound derives from, carrying **rate, date, n, model and concurrency condition**. No rate literal survives in test code: an AST walk over the loader, its tests *and* `test_timeout_bounds.py` fails on any float constant equal to a recorded rate, so a re-measurement means editing one file and nothing else. Absence fails loudly — proved by deleting the config and watching 25 of 34 tests go red with a message naming the missing measurement (t1)
- `examples/arch_hive.py` — **arm B**, the Bee-Hive's worker-as-a-tool: no loop, no turn, no goal. `B0` and `B1` differ in **exactly one substantive field** (`answerer`: code vs worker) with a byte-identical cortex surface, which is what makes B0 a control for B1 rather than a second experiment. `HIVE_WORKER_TOOLS = ()` is simultaneously the declaration and the dispatch condition. Scope size is a config **grain**, not a prompt, so the knee [#44](https://github.com/agentculture/embodiment/issues/44) predicts can be located without touching code (t6)
- `examples/arch_policy.py` — **arm P**, the compiled policy, with its three mandatory controls (random, hand-written baseline, no-op) dialable as arms. The four differ in exactly one field and everything else is *derived* from it, so a control cannot drift into a different experiment. `is_decidable()` makes escalation **gradeable** — precision and recall are real numbers, the precedent grader arm H's routing question never had. Verified in a real docker jail: baseline 11/12 with escalation precision and recall 1.0, random 4/12, no-op 0/12, decision cost ~1.2e-05 s (t7)
- `embodiment/drone.py` + `embodiment drone create|evoke|list` + `.claude/skills/drone/` — named, committed, legible units that mix code with scoped worker intelligence. `create` stages outside `.drones/`, smoke-runs the **staged copy**, and moves it in only on a pass; `list` renders name/description/age/status with a default of `unchecked`, deliberately not `ok`. Ships **opt-in and off**: the design it implements is unvalidated, and the standing rule's mirror is that an *unmeasured* failure mode does not ship as default either (t11, t12)
- `docs/live-test-results/worker-scoped-overhead.md` — what a scoped call actually costs, measured in a **script-guarded** idle window (7 of 7 checks idle, verified before *and* after every dial). Answers the question the B1 economics rest on (t8)
- `docs/live-test-results/streaming-probe.md` + `examples/stream_probe.py` — whether streaming retires the timeout class, measured rather than argued (see **Changed**)
- `docs/live-test-results/bee-hive-width-preregistration.md` + its 75-test pin — the width rung registered before the first dial, with the outcome metric proved mandatory in three legs and six rejected candidates named with their defects (t9)
- `tests/prove_governance_guards.py` — the governance guards mutation-proved against the **real committed files**, 9 of 9 held. The drones-default-off guard **fails closed** on an unrecognised value, pins exactly one standing bypass by AST, and forbids any shipped module from writing the enabling variable into the environment — a path every existing drone test would have missed (t13)

### Changed

- **Streaming is the default transport for cortex/worker dials** (`d3`), landing *before* the measured series rather than after it. Measured on the rig: the gateway's read timeout is **per-read**, so under streaming it becomes an inter-chunk bound; chunks flow at a **max gap of 0.124 s through a 43.45 s think**, while the first *content* delta does not arrive until 43.2 s. Both bounds are derived — `STREAM_FIRST_CHUNK_TIMEOUT` 2958.6 s from the **queue model**, `STREAM_IDLE_TIMEOUT` 60.0 s from cadence cross-checked two ways — and walked by the CI test. Metering survives verbatim, and a died stream records `stream_died: true` with `finish_reason: "stream-died"`, keeps its partial content, and is **never retried** (t5)
- **The scoped worker lane deliberately does not stream.** `d3` and spec decision `c42` disagreed; resolved on measurement, because that lane's clock **is** the width rung's outcome metric and every baseline it is sized against was measured non-streaming. Pinned two ways, including a test requiring the *reason* to stay adjacent to the code

### Fixed

- **`worker-throughput.md` reported zero transport retries against records holding nine** — all at width 14, 32% of that width's calls. The retry path was not unexercised: it fired nine times and rescued nine calls, and `ok: true` is set *after* a retry succeeds, so the flag the stability section read cannot tell a clean call from a rescued one. The headline (saturation near width 8) **strengthens** — the efficiency curve is steeper, 77% against 52% not 64% — while one conclusion **reverses**: "width 14 is not unsafe on this rig" does not survive when every transport failure in the series happened there (`corrections.md` §10)
- **`league_commander`'s figures were re-examined and stand.** 384 calls, zero retries, slowest call 193.6 s against a 900 s clock; the 2.4–4.4× hierarchy figures recomputed from the raw ledger and now pinned. But its constant fronts **two** models, and at Gemma's measured rate 900 s was **0.68× — below bound** (`corrections.md` §9)
- **A deviation id written in prose is not a deviation record.** `CHANGELOG.md` 0.10.0 and the orchestrator pre-registration §18 both claimed amendment 1 was recorded as deviation `d4`; **no such record existed**. The ledger held `d1`–`d3` on both branches. Amendment 1's record now exists, late and marked as such
- `drone create --force` destroyed a working drone **before** the copy that can fail: the staged copy lives in system temp, so the move is a cross-filesystem copytree that can fail partway. The fallible copy now happens first, and the destructive part is two same-filesystem renames that either both happen or leave the original standing
- `embodiment/drone.py`'s `invoke` compiled a **stale** module: `importlib` validates cached bytecode on *(mtime, size)*, so re-authoring within the same second to a same-length body ran the old code — the exact confidently-out-of-date failure the feature exists to prevent
- `examples/stream_probe.py` carried the defect its own results document describes, reading `delta.reasoning_content` where this deployment emits `delta.reasoning`. The committed JSON reports `reasoning_deltas: 0` on both runs, so anyone following its Reproduce block would have re-derived the false zero. It now counts either name and reports every key seen, so a rename surfaces as a **new key** rather than a silent zero; the committed artifact stands as measured with the cause named

## [0.10.0] - 2026-08-01

### Added

- `examples/orchestrator_tools.py` — the two delegation tools the manager and hybrid architectures are built from, riding the existing subagent seam rather than a new one. `delegate` spawns one worker turn through a `SpawnRequest(role='worker')`; `fanout` dispatches N workers from a single tool call under a **partitioned grant** — `partition(grant, width)` splits the parent's remaining budget so the children's total charge cannot exceed it, with `MIN_UNIT_GRANT` as the floor below which a unit is refused rather than starved. `WORKER_TOOLS = ('report',)` is simultaneously the pre-registration of what the worker may call and the dispatch condition that enforces it, so the two cannot drift. `MAX_FANOUT_WIDTH = 14` is the advertised ceiling, deliberately *not* the measured one — t3 falsified the advert and the pre-registration sizes real fan-outs at 8 (t1, t4)
- `examples/worker_seam.py` — explicit worker dial configuration (`resolve_worker_config()` returning a sealed `WorkerConfigResolution`) plus per-call metering, so every worker turn lands a record carrying role, model, latency, retry count, all four token counts and `finish_reason`. Never inferred from model names: the endpoint and model id are stated per run and recorded into the run's preamble, because the sampling table pins the cortex model `null` on purpose (t2)
- `docs/live-test-results/worker-throughput.md` — the worker's saturation measured before anything was built on it, at widths 1/2/8/14. **Throughput saturates near width 8**: going 8 -> 14 buys +5.5% aggregate for +75% concurrent load, a 28% per-stream drop and a 79% p95 latency rise. The rig's stated *50 tok/s x 14* **did not reproduce** — per-stream at width 14 is 29.8 tok/s. Zero errors, timeouts or retries across 52 calls. lobes-cli has since relabelled every such figure repo-wide as a **KV-pool ceiling** (it was KV pool / `max_model_len`, never a measured concurrency) and adopted a playbook rule — *quote the ceiling and the measured saturation together, or quote neither* (t3)
- `examples/arch_arms.py` — the architecture arms harness. Four arms held **as data** (`top_level_role`, `delegates`, `keeps_work`) rather than as branches, so a reader can see what distinguishes them without tracing control flow, and sampling is config-only (`docs/live-test-results/arch-arms-sampling.json`). `analyse()` **refuses to emit a verdict** for any rung missing a gradeable cell for either flat control — an under-powered control is a missing control, not a weak one (t5)
- `examples/arch_league.py` — the league lane driven by all four architectures from one seat, one drive per decision **round**, with `FINAL_AUTHORITY_TOOLS = ('order',)` keeping the deciding verb on the top-level actor whatever the architecture. A per-decision routing log records `basis` (`architecture` / `arm-mandate` / `orchestrator`), which is what makes the hybrid arm falsifiable: a hybrid that routes everything one way is visible as such rather than reported as a hybrid (t6)
- The coding rung — three problems with brute-force-verified answers (`docs/challenge-problems.md` section 5, `examples/challenge_coding.py`): `parity_subsets`, `preimage_count` and `register_recover`, graded by **running** submitted source against 9 / 14 / 7 committed cases inside a network-less workspace. Carries the M2 grader kit: adversarial fixtures, a paraphrase case, a vacuity assertion, and committed raw responses (t7)
- `examples/arch_vision.py` — the perception-routing screen: three routes (`native` image parts at the cortex, Gemma `described` read as text, and `both`), with a **post-hoc pick made structurally impossible**. `select_route` seals its choice before results are visible and `PostHocError` is raised on any attempt to choose after the fact, so the screen cannot become a search for the flattering route (t8)
- `examples/map_render.py` — a team-scoped fog map renderer producing an indexed PNG from the **fogged briefing alone**, using only `zlib` and `struct` (no image dependency). The board starts unobserved and `fog_snapshot()` carries a `snapshot_hash`, so a render that leaked information a team cannot see is detectable rather than trusted; adversarial fog-leak fixtures pin it (t9)
- `examples/arch_league_maps.py` — map-image league cells with a **structurally enforced** text/image twin rule: `TwinLedger.commit/check` requires each image cell to have a byte-identical-briefing text twin, so any difference in outcome is attributable to the modality rather than to the scenario (t10)
- `docs/live-test-results/orchestrator-worker-preregistration.md` — the series pre-registration, committed **before the first measured dial** and provable from git history. Ceiling is a **verdict**, not a tie: a rung where the control sits close enough to the top that the required margin cannot fit above it is reported `CEILING` and the climb escalates past it, which is the direct answer to four prior arm-comparisons in this repo that died tied at the top of their range. Every constant is **recomputed by the pin test from a committed input** rather than asserted — fan-out width from the measured saturation, `ATTEMPTS_PER_CELL` from measured latency against both caps, `MIN_ATTEMPTS_GRADEABLE` as the smallest `a` where `a >= margin_required(a)` — so a changed input breaks the test rather than silently invalidating the document (t11)
- `embodiment/media.py` gains an opt-in video content part: `validate_attachment(path, as_video=True)` produces a `video_url` part for `.mp4` / `.webm` / `.mov`, so a rendered league replay reaches a vision-capable mind as motion. **Default behaviour is byte-identical** — `validate_attachment(path)` returns exactly what it always did, and `gif` stays `image/gif`. This is the cycle's only change to the `embodiment/` package (t17)
- `docs/live-test-results/video-perception-probe.md` — the delivery-path measurement behind t17, including its own wrong first conclusion. An animated GIF sent as an `image_url` part is **flattened to one frame** by both minds; **the same bytes sent as a `video_url` part carry motion**, at 86 prompt tokens — cheaper than a single still image (132) or a 3-frame sequence (289). The part *type* selects the decoder; the declared MIME does not. Kept with the wrong conclusion visible because the lesson is the transferable part: **a capability probe must vary the delivery path before reporting a capability absent** (t17)
- `examples/perception_media.py` — `Perception.parts` actually reach the wire. A silent-measurement defect found by grep after t10 merged and before any live cell: rendered PNGs had **zero consumers**, so every image cell would have rendered, hashed, twin-checked and committed its maps, then dialled the model with **text only**, with every guard passing and an image result reported. Wired under deviation `d3` with a **provoked vacuity assertion** — a test that fails if the parts stop reaching the payload, so the wiring cannot rot back to inert (t18)
- `tests/test_governance.py` — hermetic governance guards: the muse modules stay untouched by this cycle, and the worker role enters no reference-rig table without a supporting verdict (`_WORKER_ROLE_HAS_SUPPORTING_VERDICT = False` until one exists). `d15`'s muse-off reference rig stays the shipped default while the series runs (t15)

### Changed

- `examples/worker_seam.py`'s `REQUEST_TIMEOUT` raised **300.0 -> 1200.0 s**, derived rather than chosen: `max_tokens` 16000 / 21.5 tok/s (the slowest measured generation rate) = 744 s, so the **token budget** is the binding constraint instead of the clock. The budget reports itself as `finish_reason == 'length'`; the clock reports nothing. Pre-registration section 14 pre-committed exactly this response, and it is recorded as **amendment 1** — appended and dated, never edited into the sections above it — with deviation `d4`. See #41 (t12)
- Sibling proposals filed with measured evidence rather than opinion, and all three landed changes: lobes-cli#166 (the `worker` role contract and modality in the advert) and colleague#361 (rig facts a consumer cannot get from `/capabilities`) both produced fixes — `cortex.responsibilities` now carries `image_understanding`/`video_understanding` — and surfaced a latent defect neither report was looking for: `worker`'s peer-proxy was **silently inert from lobes-cli 0.54.6 to 0.54.8**, wired into the config's peer dicts but missing from the server's served-name table, so `WORKER_PEER_PROXY=true` did nothing and no existing test could see it. league-of-agents#43 (fog-scoped image render and per-unit visibility) is open (t13)

### Fixed

- `docs/live-test-results/corrections.md` gains the **contention misdiagnosis**: #41 originally claimed the cortex was contended by a four-day-old `reachy behavior engine run` process. It is not — reachy dials `coolthor/gemma-4-12B-it-NVFP4A16` (senses), pinned in `$XDG_CONFIG_HOME/environment.d/10-reachy-llm.conf`, and the `Running: 2 reqs` read as a second tenant is the cortex server's own `--max-num-seqs=2`. Corrected for retry overhead the generation rate is **constant at 21.5-25.4 tok/s** across wall clocks spanning 147-1260 s, and both exhausted calls match the retry arithmetic (`4x300 + 3x20 = 1260.0 s`) to a few tenths of a second. Three errors named, including relaying a subagent's work without reading it — its own results document had already recorded the reachy process correctly. The transferable half: **an environmental explanation blames nothing you own, which is exactly why it needs the same evidentiary bar as any other claim**
- The 300 s timeout was **censoring the cortex's completion-length distribution**, not merely inflating cost. At ~23 tok/s it cut every generation past ~6,975 tokens, re-ran it whole, and after four attempts discarded it — while recording `truncated: false` throughout. Two repetitions of cell `C1-E` were lost that way and scored as `NO ANSWER`, which corrupted the **correctness** axis in the direction of understating whichever arm thinks longest. The largest completion ever recorded through this seam before the fix was 6,372 tokens; the first three calls after it were 6,751, 11,458 and 14,265

## [0.9.1] - 2026-07-31

### Added

- Spec and plan for the orchestrator-worker-architectures cycle (devague /scope -> /think -> /challenge -> /spec-to-plan): the Qwen 27B cortex delegates to the Thor-hosted Qwen 3.6 35B A3B worker role in manager and hybrid architectures, measured against both flat controls up an escalating ladder (math/logic, league with fog-scoped map images, a new coding rung, a vision rung), 15 tasks in 5 waves with 4 recorded risks

## [0.9.0] - 2026-07-30

### Added

- Background compilation as a muse work class: `ThreadedMuseRunner.compile()` offers tools-off compilation of the host's recalled material, admitted behind boundary counsel on the runner's single slot. This gives the two long-dead degradation codes real producing paths — `DROPPED_COMPILATION_STARVED` when a compilation item never reaches the thread, `DROPPED_COUNSEL_DISPLACED` when compilation evicts boundary counsel from a full drain buffer (a priority inversion, and a directional refinement of `DROPPED_OVERFLOW` rather than a separate mechanism). Closes the emitter half of #18 (t2)
- A terminal drain at drive end: `PresenceEngine.on_terminal_boundary()` drains without calling `consider()`, so the last beat no longer starts the session that used to strand, and `loop._presence_terminal()` fires it exactly once per drive on every exit reason — finish, stopped and budget. Placed before the completion boundary and summary resolution, so counsel delivered there still reaches a forced synthesis turn's messages. The aborted path deliberately fires none. Addresses #17 (t4, t25)
- A delivery record stream separate from the degradation ledger: `ThreadedMuseRunner.drain_terminal()` records the terminal beat's delivered count and insight ids — zero included, so "delivered nothing" and "never ran" stay distinguishable. `DELIVERY_POINTS` answers "did the last beat arrive?" while `RUNNER_CODES` keeps answering "what went wrong?"; recording a healthy delivery as a degradation would make every successful run cry wolf (t5)
- `examples/proof.py` wires `append_guidance`, buffering counsel and flushing it at the top of the next completion rather than mid-turn, and reports guidance arrival separately from handover so undelivered counsel stays visible (t25)
- The muse's tool bench reaches a live drive: `ThreadedMuseRunner(complete, tools=bench, depth=0)` hands both straight to its `MuseLoop`, so the t10 tool seam, the t12 pad and the t13 workspace are reachable from a running drive instead of only from a harness that built a `MuseLoop` by hand. Found by t16, which tried to measure in-drive tool behaviour and found none to measure (#30, t26). Three things the wire deliberately does not do: it adds **no second depth gate** — `muse._bench_for` still decides, the runner compares `depth` to nothing and mints no code, so a bench below the top level is withheld and `muse-tools-withheld` reaches a host's ledger the way every other session-level code does; it **owns nothing** — no attribute here holds a bench, so `close()` cannot tear down host state whose lifetime belongs to whoever wired it, and could not do so safely anyway, since the teardown join is bounded by design and a parked session may still be using it; and it **inspects nothing** — no schema, tool name or result is read here. With no bench wired the constructed loop and every prompt it sends are unchanged, held by a differential test against a `MuseLoop` built with the pre-t26 argument list. `counts["tool_rounds"]` is the new measurement, so "the muse used its tools in this drive" is a number a host can read (t26)
- A pre-registration for the devague-legs experiment (#20), committed before any dial: the leg split across both minds, a mandatory same-mind control arm, dependent variables read off `devague plan converge/waves` rather than a grader we wrote, literal thresholds asserted by value, an explicit INCONCLUSIVE condition, devague 0.22.0 pinned as the graded instrument, and the new `devague lapse` protocol wired into the run rules (t6)
- A baseline snapshot of the three numbers this cycle moves — the close-time late-drop rate, the confidently-wrong rate and the dead-code count — each cited to its measurement doc with its n and caveats carried forward (t1)
- `embodiment/workspace.py` — the muse's second thinking tool: `MuseWorkspace` offers exactly one verb, `workspace_run(command)`, executing an argv in a bounded, disposable headspace workspace and folding the compact result back as text. The reach is the point and is held by construction, not by intent: no `policy` is ever built or passed (so headspace's closed default — network disabled, no host paths, 512 MiB / 1 CPU / 128 pids / 300 s — is the only posture reachable from here), the two host-path verbs `put`/`export` are never called, and the schema's single parameter is an argv. Under `EMBODIMENT_LIVE_RIG=1` a real workspace is opened and the reach is *attempted*: only `lo` exists inside it, and connects to the docker-bridge and default gateways on 8001/7687/27017 fail with `[Errno 101] Network is unreachable`. Missing Docker degrades with an install hint and a recorded transition, never a raise (t13)
- **`headspace-cli>=0.11` is a base dependency** — the fourth, and the operator decision of 2026-07-29 exercising d2's human gate. It lands in the same commit as the first `headspace` import, never ahead of it (honesty condition h2): `pyproject.toml`, `_APPROVED_DEPENDENCIES`, `_REQUIRED_RUNTIME_IMPORTS` and this entry moved together, and the gate is red if any piece is dropped. Transitive cost, measured: `docker>=7.1` -> `requests`, `urllib3`, `certifi`, `charset-normalizer`, `idna`. Import cost, also measured: `import headspace.api` pulls **stdlib only**, so `headspace` is the single new entry in the runtime-import set and `docker`/`requests` stay install-only like `neo4j`/`pymongo`/`paho` — `test_install_footprint_is_wider_than_import_footprint` now names them. `import embodiment` still costs nothing. Only `headspace.api` is imported: it is the sole supported surface, declaring create/run/put/export/destroy under headspace's own semver, and `headspace.core` is private (headspace-cli#18, answered by 0.11.0) (t13)
- Workspace lifecycle, bounded: `MuseWorkspace.close()` — and `destroy()`, and the `with` block — tears the workspace down on a daemon thread joined under a bound, mirroring `muse_runner._bounded_join`'s discipline rather than importing it. The whole default close budget for a host wiring both lanes is stated rather than implied: `DEFAULT_JOIN_TIMEOUT` (1.0s) plus `DEFAULT_DESTROY_TIMEOUT` (2.0s) = **3.0s**, paid once at drive end and never on the actor's hot path (`d1`). The teardown bound is deliberately the larger of the two — the join covers a local thread hand-off, this covers a round trip to a container engine sharing a box with a 27B cortex (t15)
- `ThreadedMuseRunner(complete, closers=(...))` — host-owned teardowns tied to the muse lane's close, run once, after the bounded join and after the late-drop accounting. Each entry is an opaque zero-argument callable: the runner never learns what it closed and imports nothing to support it, so **ownership stays with whoever constructed the thing and only the *timing* is delegated**. The host owns the destroy call because the host is the only party that constructs a workspace and wires its bench; the runner has no tool surface at all. The default `()` leaves every existing host byte-identical (t15)
- Four degradation codes, each with a production emit site and a provoker driving the public seam: `workspace-destroy-timeout` (teardown outran its bound — distinct from a refusal, which is an answer rather than the absence of one), `workspace-left-live` (the lane closed and a workspace survived; the record carries the id, the provider and the two commands that reap it, remedy written before explanation so a truncation cannot eat the actionable half), `workspace-lane-closed` (a tool call reached a closed lane) and `muse-closer-failed` (a host-wired teardown raised at close) (t15)
- A closed lane provisions nothing. The muse's thread is joined with a *bound*, so a thinking session can outlive the close that tore its workspace down; without the latch every such session would mint a second container after the drive ended — a leak created by the teardown meant to prevent one. The same latch resolves the `create`-in-flight race: a workspace that arrives into a closed lane is torn down again instead of being abandoned (t15)
- The workspace lane's codes are deliberately **not** folded into `embodiment.ledger` — the deferred decision t13 left open, now made. The ledger gathers the lanes embodiment drives; a workspace is constructed and closed by the host, so it is read off the object the host owns, as `MusePadCounts` and `BundleDegradation` already are (t15)
- `docs/live-test-results/arena-budget.md` — arena series C, the token cap as an independent variable: a 2×2 of arm × cortex `max_tokens`, n=3, 12 matches, 12 completed, 0 aborted, 0 degraded. Truncation at the shipped 2048 default is **real but intermittent** — 5 of 83 completions, in 3 of 6 matches, against 0 of 58 at 16000 — which is a worse property than always-truncating, because most turns look fine and a few are silently empty. Every truncated turn arrived with 0 content characters and 0 tool calls, and **series-wide degradations were 0**: `ModelResponse` carries no `finish_reason` (#37), so the loop is never told. One of them cost blue an entire opening league turn that `turns_played` scored as played — which is the metric series B graded its muse factor on, so that instrument was structurally incapable of registering the failure its own budget produced. Two predictions were FALSIFIED and published as such, one of them with the lapse recorded: `league-h2h.md` had already answered it four rows up the same index and the pre-registration was written without reading it. Also lands the 4 `EMBODIMENT_LIVE_ARENA` tests t23 reported ABSENT (**4 of 4 PASSED**) and a post-series check that `--muse` on `league_seat.py` is not the challenge harnesses' dead flag: 4 Gemma completions on the wire, 4/4 insights delivered, **0 late drops** with the terminal drain firing, and `tool_rounds: 0` replicating the unwired bench (t24)
- `docs/deliveries/2026-07-31-muse-cycle-pad-headspace-devague-legs.md` — the cycle's accountability artifact: **27 of 27** planned tasks delivered — written as 26 of 27 with `t24` blocked and reported ABSENT, then amended in place when `t24` landed hours later, each corrected row quoting its original text so the correction is auditable rather than silent — every `d1`–`d16` deviation and `l1`–`l24` lapse quoted by id, and every delivery claim resolved to an openable artifact path or marked `unverified`. It records three things the headline numbers do not say on their own — late drops went to zero while **5 of 13 counsel lines still never reach the cortex** (#29), the muse tool seam shipped with `tool_rounds: 0` in every checked-in host (#30 closed, nothing uses it), and a C3 violation in embodiment's own contract was found and **not** fixed (#37). Five verdicts came back `INCONCLUSIVE` and are presented as what the pre-registration discipline is for, three at a genuine ceiling and two at an instrument limit (t22)

### Changed

- The `PROVOKERS` exhaustiveness guard no longer accepts a provoker that reaches a private attribute of the object it constructs. An audit found five such shortcuts, not the two #18 named. The guard's own gap is now reproduced as a test: with the old self-recording provoker reinstated, `TestEveryCodeIsCovered` stays green and only the new structural check fails (t3)
- `TestUnproducedCodes` became `TestEveryRunnerCodeHasAProducer`: an AST walk over *call arguments* to `_record`/`_degrade`, generalised from the two known offenders to every code in `RUNNER_CODES`, so a declaration, an `__all__` entry or the vocabulary tuple can never again be mistaken for a producer (t2)
- Three tests in `TestWorkClassPriority` that asserted only vocabulary membership while their docstrings promised a recorded drop now drive real paths and read the record back, including the step index that locates the loss in the run (t3)
- `devague` is approved as a base dependency but deliberately not imported — the experiment harness subprocesses its CLI so the externally-authored grader stays external and every run can pin the version it was graded by. Recorded in `pyproject.toml` and here so it is not quietly reversed (t7)
- **The reference rig consolidates on Qwen as the only actor** (`d15`, operator decision 2026-07-31): cortex Qwen 3.6 27B, senses Gemma 4 12B for intake and speak-back, and the Gemma 4 31B muse **not dialled**. This changes no code — the muse was already opt-in and off by default — and does not retire the seam: `muse.py`, `muse_runner.py` and the tool bench ship unchanged for any host that wants counsel. The support is named explicitly in `CLAUDE.md` because the obvious citation is the wrong one: the head-to-head ranking rested on one optional team-message field and measured **interface compliance, not play**, and muse-off was not one of its three arms. What supports it is the muse-side evidence — t18 `INCONCLUSIVE` with measured harm (#32, #33), 5 of 13 counsel lines never reaching the cortex (#29), and t28's **1.2%** intervention rate at 2.4–4.4× the token cost
- **Every checked-in cortex token budget raised to 16000** (`d16`), from 700 (`echo_probe.py`), 2048 (`greenhouse.py`, `league_seat.py`) and 6000 (`proof.py`, the three `challenge_*.py`, `association_work.py`). t23 audited these as below one turn of this model's reasoning; t24 then measured what that costs and found it invisible at the seam. With `d15` making the cortex the only mind that can lose a turn this way, the operator's standing rule applies directly: the measured failure mode does not ship as default behaviour. **No published result was re-run or re-graded** — each affected doc names the `--max-tokens` value that reproduces its run, and `arena-budget.md` keeps the value its own series was measured at

### Fixed

- Three committed docs asserted the two runner codes had no emitter, which stopped being true when t2 wired them. Each carries a superseded note rather than a rewrite; `muse-cycle-baseline.md` records that its own prediction — that a structural test would force the correction rather than let it drift — is what happened
- A latent false-STALE in `tests/announcement_checklist.py`: a caveat probe asked whether `to_dict` appeared anywhere in `snapshot()`, so an unrelated new key would have retired a caveat that still stands. Scoped to the value it is actually about (t5)
- **A TOCTOU window between `MuseWorkspace.execute()`'s closed-check and its run**, found by review on PR #38. `execute` read the lane, then provisioned, then ran — three statements on the muse's thread with the host's `close` free to land between any two of them — and `_ensure_workspace` documented its missing closed-check as safe *because* the caller made one. It was not: a check on one thread and a run on another are not one act, and the window between them spans a whole provisioning round trip. Long enough for a close to tear the workspace down and for the run to be handed its id and land on it anyway, which is the ordinary wiring (`ThreadedMuseRunner(..., closers=(workspace.close,))`), not an exotic one. `_ensure_workspace` now reads `_closed` and `_workspace_id` under **one** acquisition, so a closed lane hands out neither a surviving id nor a freshly minted second container; `execute` reads the lane again on the near side of the engine call. Every refusal a close causes now answers in `CLOSED_TEXT` and records exactly one `workspace-lane-closed` — whichever side refused writes it — rather than falling into the "no workspace is available" message, which names a missing engine for something the drive ending caused. The window is **narrowed to a single statement, not closed**, and that is deliberate: closing it would mean holding the lock across `run`, which is the one thing `close` must never wait on. So `close` still returns on its own bound with a command on the wire (pinned by a new two-thread test), and what still slips through meets a destroyed workspace and comes back as an ordinary `workspace-run-failed` — readable text and a record, never a silent success. The `create`-in-flight handling is untouched, and the five new tests are written against the seam rather than the scheduler: the window holds no engine call, so an event has nothing to gate on and two real threads would only be hoping for the interleaving

- `examples/muse_arms.py`'s `_ran()` counted a closed-lane refusal as a call that ran. It decides "did this workspace call execute something" by matching the refusal texts `embodiment/workspace.py` documents, and `CLOSED_TEXT` was missing from the list — so a call the lane refused because the drive had ended inflated the very number arm C is graded on. The constant is now **imported rather than retyped**, so the list cannot part from its source again in silence, and the new test was proved to fail with it removed. **No published result changes**: the committed series contains zero closed-lane refusals, so this corrects the instrument for future runs rather than re-grading a past one — the same line `d16` drew when it raised the token defaults. Surfaced while fixing the TOCTOU window above, which widened the set of paths that answer in `CLOSED_TEXT`

### Known limitations

- **A drive that ends mid-command leaves a workspace behind, and this release reports that rather than fixing it.** Measured on headspace 0.11.0: `destroy` refuses a workspace whose job is still running (`illegal lifecycle transition: 'running' -> 'destroyed'`), and the `stop` that clears it is deliberately outside `headspace.api`'s supported surface (headspace-cli#18) because it must run in a different process from the `run` it interrupts. Since the actor never waits on the muse (`d1`), a drive ending mid-command is the *ordinary* case, not an edge one. Two alternatives were weighed and rejected: waiting for the job (headspace's default wall clock is 300s, so a bounded wait mostly expires — and one long enough to succeed would stall every drive end) and subprocessing the CLI's `stop` (mixing an import and a subprocess for one lifecycle, having taken the dependency under `d2` specifically to stop subprocessing). What ships instead is a `workspace-left-live` record naming the id and the exact commands that reap it, and an `EMBODIMENT_LIVE_RIG`-gated test that *runs that recorded remedy* against a real leaked container and asserts it works — a remedy nobody has executed is a guess. Running it is what caught two things a help page does not tell you: `headspace stop --apply` **exits 5 on success** (so the first draft's `stop && destroy` stopped dead at the successful first command and never reaped anything), and `stop` returns once the job is *signalled* rather than ended, so the following `destroy` can still be refused and needs repeating. Both are now in the record the operator reads. The relaxation is asked for in headspace-cli#22; this is built for today's surface (t15)
- **Muse tools stay opt-in — the validation pass that could have flipped the default returned `INCONCLUSIVE`, not a green light.** Task `t18`'s pre-registered three-arm series (`docs/live-test-results/muse-arms.md`, contract in `muse-arms-preregistration.md`; n=8 per arm, real Docker, 0 transport failures, 0 retries) compared tools-off (arm A: 8 correct, 0 wrong, 0 no-answer) against +pad (arm B: 2 correct, 1 wrong, 5 no-answer) and +pad+workspace (arm C: 4 correct, 0 wrong, 4 no-answer). The verdict is `INCONCLUSIVE` because the decision rule's first gate fires: arm A's confidently-wrong rate is 0 of 8 — all eight reach 76 by an explicit two-parity recurrence cross-checked against 144 — so there is no headroom for a tool lane to improve. The 5-of-6 confidently-wrong figure that motivated the experiment was measured on a different setup entirely (the acting loop, different problems) and is not this series' control. Alongside the inconclusive headline, the series measured harm the operator's standing rule (decision `q6`: the measured failure mode never ships as default behaviour) will not let ship: 9 `NO_ANSWER` outcomes across the 16 tool-arm runs against 0 for tools-off, and 74% of arm C's workspace calls refused because the muse sent `command` as a string rather than an array (17 of 23, issue #33) — both traced to a single mechanism (issue #32): asked to stop and commit to an answer on a request carrying no `tools`, the muse emits a pad tool call in its native token syntax instead of prose, which the gateway's tool parser silently discards. Arm C's answers were never *wrong* (4 correct, 0 wrong, 4 no-answer) and arm B's pad protocol adherence was clean (0 open intents in 8 of 8 runs, 22 intends paired with 22 observes) — so this is not a finding that tools are harmful, only that the case for a default flip was not made. Tools-off remains the default it always was, not a rollback: `embodiment.muse_pad.MusePad` and `embodiment.workspace.MuseWorkspace` are tools a host wires onto `muse.MuseToolBench` explicitly, and revisiting the default needs #32 and #33 fixed first (t18, t20)

## [0.8.0] - 2026-07-29

### Added

- The muse ships as reflective counsel: a five-verb charter in MUSE_AUTHORITY, counsel self-labelled by kind, and kind-aware delivery so durable counsel survives loop distance (t1, t2, t3)
- Recall bundles: runtime-side fetch over flat eidetic recall with per-record ids and source labels, its own context budget, and truncation recorded as a degradation (t4, t5)
- Compiled memory reaches the cortex as durable counsel, and a drive it informed carries the compiled-from record ids as links (t6)
- Subagents as an injected seam: SubagentFn, a strictly-decrementing tree-wide spawn allowance with no upward override, parent-drawn turn budgets, and child degradations attributed in the parent ledger (t9, t10, t11)
- The scratchpad is promoted into the package with a combined pad+ledger resume report a successor resumes from (t8)
- examples/league_seat.py — an embodiment team plays league-of-agents through the arena's public CLI only, in both residency arms, with pad+eidetic continuity across matches (t14)
- examples/echo_probe.py and examples/arena_series.py — the memory echo-chamber probe and the pre-registered arena series runner (t7, t19)
- docs/live-test-results/corrections.md — every belief this lane held that the work contradicted, recorded as first-class (t20)
- docs/deliveries/ — the plan-vs-actual delivery record with per-audience artifact checklist (t20)

### Changed

- Perception meets a real model: the gateway 12B is wired into perceive(interpret=...) behind an opt-in flag, with the verbatim invariant and never-raise asserted live (t13)
- docs/relationships.md gains the function map with its design-metaphor caveat. The map was NOT promoted into README or CLAUDE.md: the pre-registered experiment returned INCONCLUSIVE (all four cells tied, interaction 0.00), and the promotion gate was honoured (t15, t18)

### Fixed

- embodiment#15: perception reads fenced JSON, and degrades rather than claiming health on an interpretation it cannot read (t21)
- A newline inside a stored record stripped its source label, placing unlabelled store-sourced text into the model's context (t7)
- `examples/league_seat.py` reported the command arm's degradations as zero: `_play_command` returned nothing, so ten muse-insight-late entries published as [] — a C3 violation inside the harness built to measure C3 (t19)
- `examples/league_seat.py`'s `read_objective` could not see the mind's own paraphrase, which made the t19 continuity prediction grade FAIL on six matches whose stores held the objective (t19)

## [0.7.1] - 2026-07-25

### Added

- Spec + build plan for the function-first loops + muse redesign (frame function-first-loops-muse-redesign): reflective/associative muse with five-verb charter and counsel-kind delivery, muse-compiled memory over a fetch-only eidetic bundle (eidetic-cli#37 proposed), scratchpad promotion, attenuating subagent seam, committed challenge harnesses, and a league-of-agents seat host with two residency arms

## [0.7.0] - 2026-07-25

### Added

- The bounded tool loop, extracted from colleague (4463 lines -> 1615) and driven only by an injected `complete` callable and an injected tool-executor protocol. Termination is proved structurally: AST tests assert every return in `_work_loop` is one of three exit constants and that it raises nothing of its own.
- The presence pump, redesigned around cortex + muse. No TTY, no thread, no clock; all IO rides injected `PresenceIO` callbacks and cadence is step/phase-based.
- `muse.py` and `muse_runner.py` — the muse as a bounded, tools-off thinking loop on one daemon thread with a `threading.Event` stop signal and a bounded join (deviation d1). Advisory only: nothing muse-sourced can reach a tool decision, proved by an adversarial sentinel test.
- `perception.py` — verbatim intake. `ContextPacket.original` comes from the caller's input and never from model output, enforced structurally by an allowlist rather than by convention.
- `continuity.py` and `lifecycle.py` — eidetic/coherence composed behind three named checkpoints (before-action, before-completion, before-memory), with provenance threaded from perception to durable record.
- `framing.py` — Gwen role-framed prompt composition per colleague#352. Absent identity yields byte-identical prompts, proved by goldens against the real seams plus an AST guard.
- `ledger.py` — one host-visible degradation stream folding six record shapes across seven lanes, with an enumeration test that is exhaustive by construction.
- `events.py` — optional event emission through events-cli, satisfying the loop's existing `ObserverFn` seam.
- A curated, lazily-resolved public API (PEP 562): `import embodiment` loads no submodule and costs 9.1ms, down from 19.8ms.
- `examples/` — a greenhouse demo proving continuity across two real processes, a live self-test (two instances conversing; recognising own memories), long-running proof tasks, thinking telemetry, and a reset-survivable scratchpad.

### Changed

- BREAKING: `[project].dependencies` is no longer empty. eidetic-cli, coherence-cli and events-cli are now base dependencies imported in-process (deviation d2), which transitively installs neo4j, pymongo, numpy, httpx and paho-mqtt. What survives of the old zero-dependency rule is the discipline: `tests/test_zero_deps.py` is now a human gate that pins the approved set and fails on any change in either direction.
- BREAKING for colleague specifically: importing embodiment introduces third-party top-level modules, so colleague cannot adopt it until it relaxes its own zero-deps assertions. Tracked as the C1b decision in colleague#358.
- `run()` returns a `LoopOutcome` (result, exit reason, hook firings, degradations) rather than a bare `TaskResult`, because those ledgers are the loop's record of its own conduct.
- `run()` accepts `continued_from`, making the `supersedes` provenance edge reachable through the public API — the before-memory boundary fires inside `run()`, so setting it on the returned result is always too late.

### Fixed

- An aborted drive reported `exit_reason="budget"`. `outcome` defaulted to EXIT_BUDGET before the try, so a seam raising three steps into a twenty-step drive claimed to have exhausted a budget it had barely touched. Now EXIT_ABORTED, which is not a loop exit and cannot become one. Found by an independent review.
- The continuity store anchor checked only `data_dir is None`. An empty string passed, and an empty EIDETIC_DATA_DIR reads as unset — dropping eidetic back to the git-toplevel probe, the exact leak the anchor exists to prevent. Found by the same review.
- The forced synthesis turn could exceed `max_steps`, inherited from colleague where `synthesis_reserve` defaults to 0. It is now reserved out of the budget. Reported upstream as colleague#357.
- The markdownlint CI job had been red since dependencies landed, because `.venv` was never in the ignore list and numpy ships LICENSE.md files that fail six rules.
- Vendored remember/recall skills were a mid-flight snapshot of eidetic-cli#28 whose prose still claimed a private default while the code injected public — including in the SKILL.md files loaded into an agent's context.

## [0.7.0] - 2026-07-25 (continued)

This block shipped in 0.7.0 (#13, the same commit as the heading above) and
carried the heading `[Unreleased]` until the first daemon release, when a
second `[Unreleased]` made the stale one a lint error.

### Changed

- **BREAKING (install footprint) — deviation d2: `eidetic-cli` and
  `coherence-cli` are now base dependencies, imported directly at module
  scope.** The t13 subprocess adapter in `embodiment/continuity.py` is gone;
  the seam calls the sibling libraries as ordinary Python. `events-cli` is
  declared alongside them for a sibling task (no events module ships yet).
  `pip install embodiment` therefore now pulls **neo4j + pymongo** (via
  `eidetic-cli` → `data-refinery-cli[store]`), **numpy + httpx** (via
  `coherence-cli`) and **paho-mqtt** (via `events-cli`). This deliberately
  reverses constraint C1 (pure-stdlib core); the deviation was recorded and
  approved with the cost stated up front.
  - **Consequence for colleague, stated rather than discovered later:**
    importing embodiment now transitively imports third-party modules, so
    colleague's own `tests/test_zero_deps.py` — which asserts its dependencies
    are *exactly* `["agentfront>=…"]` and that importing colleague adds no
    third-party top-level import — **will fail if colleague adds embodiment**.
    C1b (whether colleague relaxes its one-base-dependency rule) is now a hard
    prerequisite for the seam proposal, not an open question.
  - `import embodiment` on its own still costs nothing: the package root stays
    lazy (PEP 562), so only a host that actually reaches
    `embodiment.continuity` pays. Pinned by a test.
- **Both silent-corruption traps re-solved for in-process, not inherited
  blindly.** *Trap #1* — eidetic resolves an unpinned public write against
  `os.getcwd()`, which in-process is the **host's** cwd, so a host started
  inside a git checkout would commit its memories into that repo. With no
  subprocess `cwd` left to pin, `data_dir` becomes the **sole, mandatory**
  anchor, applied through a `_pinned_store` context manager that sets
  eidetic's `EIDETIC_DATA_DIR` override (which short-circuits the git-toplevel
  probe entirely) and restores the host's environment in a `finally` —
  including `DR_DATA_DIR`, which eidetic itself writes and never restores, a
  leak that only becomes visible once the call is in-process. Supplying no
  anchor still degrades *before* any work. *Trap #2* — `coherence.assess` now
  reports partial availability by **returning normally** with a non-empty
  `unavailable` map rather than by exiting 0 with one; `assess()` reads the
  returned structure and records a degradation regardless, so success is never
  inferred from "it didn't raise".
- **`tests/test_zero_deps.py` is now a human gate, not a zero-deps assertion.**
  It pins the approved dependency set *and* the exact set of third-party
  top-level modules an import introduces, and fails on any delta **in either
  direction** — a removal is as reviewable as an addition. Its failure message
  names what changed, what it costs, and that updating the pin *is* the
  approval. Module discovery stays dynamic, so future modules are covered
  automatically.

### Removed

- **`continuity.repo_path`, `Degradation.exit_code`, and the call timeout.**
  All three were subprocess artefacts with no honest in-process meaning:
  `repo_path` set a child `cwd`; `exit_code` reported a process result;
  `timeout` bounded a hung child. `Degradation.exception` (the exception class
  name) replaces `exit_code`. There is deliberately **no** replacement timeout
  — an in-process call cannot be bounded without a watchdog thread, and the
  module will not pretend otherwise; a host needing a hard bound imposes it at
  its own boundary.
- **The `CODE_*` tokens the subprocess model implied.** `cli-not-found` →
  `import-failed`; `nonzero-exit`/`launch-error` → `subsystem-error`;
  `malformed-json` → `malformed-result`; `timeout` removed. Added
  `artifact-unreadable` (coherence's engine lets file I/O errors propagate —
  in-process embodiment is the boundary that converts them) and
  `reinforce-failed` (a recall whose passive write-back failed still returns
  its records).

### Added

- **`embodiment/perception.py` — the verbatim-invariant perception intake
  (task t8).** ``perceive(original, interpret=...)`` is the ONE entry point:
  it builds every returned ``ContextPacket`` from a single
  ``ContextPacket(original=text, **fields)`` call, where ``fields`` comes from
  an allowlist (``_extract_fields``) that reads exactly the five
  non-``original`` packet fields and never a ``data.get("original")`` —
  structural enforcement of colleague ``senses.py``'s core invariant
  (``ContextPacket.original`` is set from the caller's input verbatim, never
  from model output), proven with hostile-completion tests (a spoofed
  ``"original"`` key, a prompt-injection payload, a near-miss paraphrase,
  empty output, non-JSON garbage, multiline unicode, a JSON list instead of an
  object) asserting byte-identity, not equivalence. Never raises: the four
  fault classes named in the build brief (C3) — a dead port, a request error,
  an overflow, and lossy/malformed JSON — all fold through one blanket
  ``except Exception`` into a degraded ``(ContextPacket, SensesRecord)``
  return, never an exception, so the caller's verbatim text is never lost.
  With no ``interpret`` seam configured, ``perceive`` still returns a clean,
  non-degraded packet at zero model calls — the same "museless is the primary
  path, not a fault" stance ``presence_engine.py`` (t7) already takes.
- **`embodiment/loop.py` — the bounded tool loop, extracted (task t4).** The
  pump itself: handed a `complete` callable that performs *one* model turn, it
  drives that until the model finishes, stops asking for tools, or exhausts
  `max_steps`. Extracted from colleague `1.52.1`'s 4463-line `loop.py`, whose
  seams were already injection-shaped, so this is decoupling work rather than
  redesign. Public API: `run()` → `LoopOutcome`, plus the `ToolExecutor` /
  `PresenceSink` protocols, the `HookFn` / `ObserverFn` / `ProgressFn` /
  `ContinuityFn` / `OperatorInboxFn` seams, and `LoopControls`.
- **Termination is an honesty condition, and now provable.** `_work_loop` has
  exactly three exits — `EXIT_FINISHED`, `EXIT_STOPPED`, `EXIT_BUDGET` — proved
  both behaviourally and *structurally*: `tests/test_loop.py` parses the module
  and asserts the function returns nothing but those three constants and
  contains no `raise` of its own, so the only other way out is the injected
  seam's own exception (preserved as a partial and re-raised as `LoopAborted`).
  colleague's two extra exits are gone with the features that justified them:
  the pilot stop left with flight control, and the unknown-tool streak guard's
  `tool_protocol` exit left because a broken tool channel is now one
  self-correcting step bounded by the ordinary budget.
- **Nothing extends the budget.** Not a hook, not a finish nudge, and — unlike
  upstream — not the forced synthesis turn, which is now *reserved out of*
  `max_steps` rather than added to it, so the number of `complete` calls a drive
  makes never exceeds the budget it was given.
- **The four-event hook lifecycle** (`task_start` / `pre_tool` / `post_tool` /
  `finish`) with only `pre_tool` control-bearing (`deny` skips execution and
  feeds the reason back; `rewrite` swaps the arguments; the first decisive
  verdict wins and short-circuits the chain). Hook *discovery* is injected as a
  single `HookFn`, which is what keeps process spawning, config-directory
  resolution and command quoting out of the package entirely — nothing in
  `embodiment` may assume a shell (C6), because not every host that wants a
  presence has one. A hook that raises fails closed to a `deny` firing plus a
  recorded degradation; it can never abort the work item.
- **An optional `PresenceSink` binding** conforming to the protocol t7 defined:
  `acknowledge` once before the first step, `on_progress_boundary` once per
  step, and any operator message routed through `on_operator_message`. The
  protocol is deliberately re-declared rather than imported, so presence
  consumes the loop and never the reverse; with no sink — or an inactive one —
  the drive is byte-identical to a loop with no presence at all.
- **C3 throughout:** every `contextlib.suppress(Exception)` upstream became an
  explicit handler recording a `LoopDegradation` on a host-visible ledger — the
  context-overflow shrink-and-retry ladder and its exhaustion, the
  media-rejection flatten, an unreadable attachment, and every raising hook,
  progress sink, observer, presence sink or continuity seam. A raising observer
  is recorded once and then disabled rather than re-provoked. `hook_firings` and
  `degradations` ride `LoopOutcome`, not `TaskResult`: they are the loop's record
  of its own conduct, which is why task t1's contract carve deliberately left
  `HookFiring` behind.
- **Clean injection points for task t14** — `ContinuityFn` and the three
  `Boundary` points issue #2 names (`before-action`, `before-completion`,
  `before-memory`). The loop owns *when*; it owns no checkpoint policy, ignores
  whatever the seam returns (coherence asks whether an action makes sense; the
  capability layer decides whether it is permitted), and degrades rather than
  letting a downed memory subsystem take the work item with it.
- **`embodiment/presence_engine.py` — the presence pump, redesigned around
  cortex + muse (task t7).** This is a **redesign, not an extraction**, and the
  spec (claim c43) names it as such. colleague `1.52.1`'s `presence_engine.py`
  hands every boundary to a `SensesLoopDriver` — the senses *coordination* loop,
  a second agentic loop answering each boundary with a tools-off JSON "move".
  embodiment ships exactly ONE loop (decision c30: the bounded tool loop;
  `senses_loop.py` stays in colleague), so the driver seam is rebuilt around the
  pair embodiment actually ships: the **cortex** loop, reached only through the
  acting callbacks on `PresenceExecutor` and calling back into the pump at each
  progress boundary (`PresenceSink`), and an **optional muse** that comments on a
  boundary and *proposes, never decides* — its narration is rendered, its
  guidance rides the same advisory `append_guidance` channel an operator relay
  does, and no muse-sourced value can reach a tool-call decision because the
  acting surface has no `deny`/`rewrite` field to bind (c41, held by the
  mechanism rather than the prose).
- The **museless run is the primary path**, not a degraded exception (c42): with
  no muse configured the pump still acknowledges (from the intake packet's own
  `ContextPacket.ack`) and still narrates progress (from the loop's own reported
  state), spending zero model calls. Three lanes, one ladder — `muse` →
  `cortex-only` → `off` — where only a *transition* into `cortex-only` is a
  degradation; starting there is normal. A muse that fails records the failed
  invocation, the transition, its reason and a rendered notice, then unbinds so a
  dead endpoint is not re-dialled every step (C3: nothing degrades silently).
- `PresenceIO` carries the same **eight plain callables, all defaulted to no-ops**
  (c21), with `narrate` the ONE whose exceptions are swallowed so a voice hook
  can never disturb the text path; every other callback's failure stays visible
  to the host. Recorded lines carry the **contributing role** (`packet` /
  `operator` / `muse` / `cortex`), so a single-model run never looks like two
  minds.

### Fixed

- **Fault-injection hardening across every public presence entry point**
  (task t8). ``PresenceEngine.acknowledge`` / ``on_operator_message`` /
  ``on_progress_boundary`` are now proven, per the four C3 fault classes (dead
  port, request error, overflow, lossy JSON), to degrade visibly and never
  raise — reusing t7's existing ``_degrade_muse`` mechanism (the
  ``muse:<boundary>`` / ``muse:degraded-off`` record pair, the rendered
  notice, the permanent transition to cortex-only) rather than a second one,
  so a later degradation-ledger task has one consistent shape to build over.
- **The clock the "no TTY, no thread, no clock" contract denied.** Upstream's
  `presence_engine.py` imports `time` and stamps `time.time()` onto its
  capped-update record, contradicting its own docstring. embodiment resolves it
  by injection: an optional `clock` callable is the only source of a timestamp,
  and its default (`None`) **omits the `at` key entirely** rather than fabricating
  a zero — a fabricated timestamp is exactly the silent dishonesty C3 forbids. An
  AST test pins that `time` / `threading` / `datetime` / `subprocess` are never
  imported by the engine, alongside the ported no-front-import graph guard and a
  test that the engine exposes **no presence event stream** (non-goal c33 —
  presence stays loop-internal; `snapshot()` is a pull-only artifact fold).

## [0.6.2] - 2026-07-24

### Added

- **Known doc drift** section in `CLAUDE.md` recording that `docs/skill-sources.md` carries 16 provenance rows while `.claude/skills/` holds 18 — the eidetic-origin `remember` / `recall` skills have no ledger entry, to be added (origin: `agentculture/eidetic-cli`) on the next skills PR.

### Changed

- **`CLAUDE.md` re-initialized** from the self-init seed into a full runtime prompt (the `/init` deliverable). It records what is actually on disk today — the renamed `culture-agent-template` scaffold, with the loop and presence pump still in `colleague 1.52.1` awaiting extraction — so a future session does not go hunting for code that does not exist yet. Adds: the layer map (agentfront / shell-cli / **embodiment** / eidetic + coherence / colleague); the two identities this repo holds (its own mesh identity, where `culture.yaml`'s `backend: colleague` is authoritative over the seed's `claude` claim per issue #1 §6.2, and **Gwen**, the shipped embodiment); the extraction source table with per-module guarantees from `colleague/loop.py`, `presence_engine.py`, `presence.py`, `senses_loop.py`, `senses.py` and `realtime.py`; the four hard constraints (pure-stdlib core against colleague's `test_zero_deps.py` guard, the open third-base-dependency question, the software-presence-not-a-body name boundary, observable degradation) plus the verbatim and never-raise invariants; both open issues' agendas including issue #1's five parked questions; the CLI contracts (`CliError` and the exit-code policy, the stdout/stderr split, how to register a verb, why `culture.yaml` is line-scanned rather than parsed with PyYAML); and the conventions the template documented before `guild create` reset the seed — worktrees at `../.worktrees.embodiment/<name>/`, version-bump-every-PR, the `cicd` lane, the `ask-colleague` reflex, and memory discipline as this repo's vendored wrappers actually behave (a plain `/remember` is **public and committed** to `<repo-root>/.eidetic/memory`; `--visibility private` is what keeps a record in `$HOME`).
- **`README.md` rewritten** around the real project rather than the template it was cloned from. Adds the software-presence-not-a-robot-body boundary callout that issue #1's constraint C2 explicitly requires be stated rather than left to inference; a Status section marking scaffold stage; the layer table; a **Gwen** section naming the reference rig (Qwen 3.6 27B cortex / Gemma 4 31B muse / Gemma 4 12B senses, model ids as catalogued in `lobes/catalog.py`, roles resolved by name from the lobes `/capabilities` contract) and the four honesty rules from [colleague#352](https://github.com/agentculture/colleague/issues/352); the ears-only `/v1/realtime` lane over the lobes gateway; a roadmap describing the three colleague seams; and an open-issues table summarizing issues #1 and #2 (both currently without replies, stated as such).
- Corrected the README's vendored-skill count from 11 to **18** (the number actually under `.claude/skills/`).

### Fixed

- **Memory-visibility default documented backwards** (PR #3 review). `CLAUDE.md` claimed the vendored `/remember` / `/recall` wrappers default to `--visibility private` (`$HOME/.eidetic/memory`, uncommitted); the wrappers actually inject `--visibility public`, so a plain `/remember` lands in `<repo-root>/.eidetic/memory` — **committed** and shared with the team and mesh peers. The section now leads with that, names `--visibility private` as the opt-out, and records the underlying **upstream bug** under Known doc drift: `remember.sh` / `recall.sh` still document a private default in their header comments and `--help` text, contradicting their own flag-injection blocks (`remember.sh:148`, `recall.sh:144`). The scripts are cited verbatim (cite-don't-import), so the fix belongs upstream in `agentculture/eidetic-cli`, not in this repo.

## [0.6.1] - 2026-07-20

### Added

- **Worktree location convention** in `CLAUDE.md` — every worktree you create
  by hand (workforce fan-out lanes, scratch checkouts) lives in
  `../.worktrees.embodiment/<name>/`, one
  repo-named directory beside the checkout, replacing a shared `../worktrees/`
  folder. This workspace holds many sibling projects, so a generic shared
  folder accumulates orphaned trees from several repos at once with nothing
  indicating ownership — a stale-tree sweep can't tell a live lane from junk.
  Matches the convention already documented in sibling repo `reachy-mini-cli`.
  Adds branch-prefix guidance (scope the prefix to the work; plain `agent/*`
  collides with leftovers from earlier fan-outs and fails `git worktree add
  -b`), and notes that the vendored `assign-to-workforce` skill uses both the
  shared path *and* `agent/<task-id>` branches in its fan-out example — it is
  cited verbatim and must not be edited, so both are overridden when following
  it. Teardown guidance names `git worktree remove <path>` as the verb that
  actually deletes a worktree; `git worktree prune` only clears metadata for
  directories that are already gone. Tool-managed throwaways are explicitly
  out of scope: `ask-colleague`'s read-only verbs create a detached worktree
  under `${TMPDIR:-/tmp}` and reap it on an EXIT trap, so they never persist
  to need an owner.

## [0.6.0] - 2026-07-18

### Added

- **Four devague-origin skills re-vendored into `.claude/skills/`**
  (cite-don't-import), synced to the fixed devague source
  (devague#74/#75/#76):
  - `challenge` — a risk-scaled blind-spot discovery pass that runs between
    `/think` and `/spec-to-plan`, routing findings back through the existing
    deterministic moves as human-adjudicated proposals.
  - `scope` — the idea→scope leg that surveys the surfaces an idea touches
    before framing, seeding the Announcement Frame with provenance-backed
    boundary/non-goal/assumption claims.
  - `deviate` — stops an in-flight `assign-to-workforce` run when execution
    must diverge from the confirmed plan and records the divergence as a
    first-class, append-only deviation record.
  - `summarize-delivery` — closes the loop after an `assign-to-workforce`
    run with a planned-vs-actual accountability artifact.

  These four originate in `devague` and are re-broadcast via guildmaster; see
  `docs/skill-sources.md` for provenance.

## [0.5.0] - 2026-06-24

### Added

- **Memory-discipline "Conventions and workflow" section in `CLAUDE.md`** — a
  per-task *recall-before / remember-after* convention (scope localized to this
  repo's nick) so the vendored `remember` / `recall` skills are actually used,
  not just present: `/recall` before non-trivial work to build on prior
  decisions instead of re-deriving them, and `/remember` when a non-obvious
  decision, constraint, fix-and-why, or hard-won gotcha surfaces. The section
  documents this repo's memory as **in-repo and public** — records resolve to
  `<repo-root>/.eidetic/memory` (committed, team- and mesh-shared). Inserted
  idempotently (skipped if already present), slotted under an existing
  "Conventions and workflow" heading when one exists, else appended.

### Changed

- **Refreshed the `remember` + `recall` wrappers from eidetic-cli 0.10.0**
  (cite-don't-import) — picks up eidetic's **project-local store default**: the
  files backend now resolves per record by visibility — PUBLIC records inside a
  git repo go to `<repo-root>/.eidetic/memory` (committed, team-shared), PRIVATE
  records (or any record outside a repo) go to `$HOME/.eidetic/memory` (never
  committed), an explicit `EIDETIC_DATA_DIR` still wins, and recall reads both
  stores and merges. Also carries the 0.9.3 hardening (interactive-stdin guard,
  `help` as a search term, SIGPIPE-safe suffix parsing). **Recipe policy
  override (the wrappers here are NOT byte-verbatim):** the injected default
  visibility is flipped from eidetic's `private` to **`public`**, so a plain
  `/remember` lands the note in `./.eidetic/memory` in this repo, kept as part
  of the repo — pass `--visibility private` to route a record to `$HOME`
  instead. `remember` drives `eidetic remember` (idempotent upsert of one JSON
  record or an NDJSON batch on stdin); `recall` drives `eidetic recall` with
  four search modes (exact / approximate / keyword / hybrid). Each `SKILL.md` is
  localized only in the illustrative `--scope <nick>` examples (Provenance keeps
  "First-party to eidetic-cli"). Runtime dep: the `eidetic` CLI on PATH (else a
  local eidetic-cli checkout with `uv`) — **`eidetic >= 0.10.0`** for the
  in-repo routing; on an older CLI the public records still work but are stored
  in `$HOME/.eidetic/memory` instead of in-repo. Propagated by rollout-cli's
  `eidetic-memory` recipe.

## [0.4.0] - 2026-06-23

### Added

- **Vendored the `remember` + `recall` memory skills from eidetic-cli**
  (cite-don't-import) — the write/read halves of eidetic's shared
  `$HOME/.eidetic/memory` surface, so this agent (Claude and its colleague
  backend) can persist facts across sessions and recall them later, sharing
  one store.
  `remember` drives `eidetic remember` (idempotent upsert of one JSON record or
  an NDJSON batch on stdin, dedup by id + content hash); `recall` drives
  `eidetic recall` with four search modes — exact / approximate / keyword /
  hybrid — each hit carrying text, full provenance metadata, a relevance score,
  and a freshness signal. The `.sh` wrappers are byte-verbatim from eidetic-cli
  (their first-party origin); each `SKILL.md` is localized only in the
  illustrative `--scope <nick>` examples (Provenance keeps "First-party to
  eidetic-cli"). Both default to this agent's PRIVATE scope, reading the suffix
  from `culture.yaml`. Runtime dep: the `eidetic` CLI on PATH (else a local
  eidetic-cli checkout with `uv`). Propagated by rollout-cli's `eidetic-memory`
  recipe.

## [0.3.4] - 2026-06-20

### Fixed

- Identity docs and self-description strings still claimed `backend: claude`
  (prompt file `CLAUDE.md`), but this template was promoted to a colleague
  resident in #14/#15: `culture.yaml` declares `backend: colleague` (Qwen) with
  `AGENTS.colleague.md` as the resident prompt. Corrected the stale claim in
  `CLAUDE.md` (Identity section), `README.md`, `docs/skill-sources.md`, and the
  two CLI description strings (`overview` artifacts and `explain doctor`). The
  `doctor` backend→prompt-file mapping and the tests were already on
  `colleague`; this aligns the prose and self-description with them.

## [0.3.3] - 2026-06-20

### Fixed

- pyproject.toml: correct the `license` field and PyPI classifier from MIT to
  Apache-2.0 to match the `LICENSE` file. The README License section was already
  corrected in 0.3.2, but the package metadata was missed; the built wheel now
  reports `License-Expression: Apache-2.0`.

## [0.3.2] - 2026-06-18

### Added

- ask-colleague skill: `monitor`/`guide`/`stop` pilot verbs plus a `--watch`
  flag to dispatch, watch the live feed of, send mid-flight guidance to, and
  cooperatively stop a running colleague flight (re-vendored from colleague).

### Changed

- README: correct the License section from MIT to Apache 2.0 to match the
  `LICENSE` file.

## [0.3.1] - 2026-06-13

### Changed

- CLAUDE.md: add a convention to reach for the `ask-colleague` skill reflexively
  for explore/review/write/grade — read-only `review`/`explore` are always safe;
  side-effecting `write` needs the user's go-ahead.

## [0.3.0] - 2026-06-13

### Added

- AGENTS.colleague.md resident prompt file (backend colleague <-> AGENTS.colleague.md)

### Changed

- Promote agent identity to a colleague resident: culture.yaml backend
  claude -> colleague with a pinned model. The `doctor` backend-consistency
  map gains `colleague` -> AGENTS.colleague.md.

## [0.2.1] - 2026-06-12

### Changed

- **Re-vendored the `ask-colleague` skill from colleague (now 1.7.0, up from the
  0.39.2 sync)** — the wrapper had drifted multiple releases behind origin. Picks
  up the `clean` verb (reap stale/corrupt `colleague/*` branches + orphaned
  `.colleague/` artifacts a crashed run left behind), the `--json` flag on every
  verb (result JSON on stdout, diagnostics/digest on stderr), the
  `_colleague_via_uv` local-dev resolution that honors `--repo`, and the
  tri-state (0/1/2) exit-code contract. `scripts/ask-colleague.sh` + `prompts/`
  are byte-identical to the origin; `SKILL.md` diverges only in the one
  consumer-identifying Provenance clause (`embodiment vendors from
  guildmaster`). `docs/skill-sources.md` sync row updated to
  `2026-06-12 (colleague 1.7.0, direct)`. Refs: colleague#183, #186.

## [0.2.0] - 2026-06-06

### Added

- **`ask-colleague` skill** (`.claude/skills/ask-colleague/`) — the first-party front door to the `colleague` CLI (the renamed `convertible`). On top of `explore` / `review` / `write` it adds a `feedback` verb (grade a finished work item — the ROI loop), and `write` now **previews by default** in a throwaway worktree (no side effects) unless `--apply` / `--pr` is given. Reach for it reflexively — `review` for a diverse second opinion on a committed diff before opening a PR, `explore` for a fresh read of an unfamiliar area.

### Changed

- **Replaced the `outsource` skill with `ask-colleague`.** `outsource` was renamed to `ask-colleague` upstream ([colleague#148](https://github.com/agentculture/colleague/pull/148)). Because guildmaster has not re-broadcast the rename yet (its kit still ships the old `outsource`), `ask-colleague` is vendored **directly from the sibling `colleague` checkout** rather than from guildmaster — a tracked local divergence recorded in `docs/skill-sources.md`, parallel to the `agex` → `devex` one. Vendored verbatim except one consumer-identifying clause in the Provenance paragraph.
- **Ledger + CLAUDE.md + `.gitignore`:** point `docs/skill-sources.md` and the CLAUDE.md Skills section at `colleague` / `ask-colleague`, swap the *optional* runtime prerequisite `convertible` → `colleague` (env prefix `CONVERTIBLE_*` → `COLLEAGUE_*`, with the legacy names kept as a deprecated fallback), and gitignore the `.colleague/` run-artifact dir the skill writes (plus the stale `.agex/`).

## [0.1.4] - 2026-05-31

### Added

- **Vendor the `outsource` skill** (`.claude/skills/outsource/`) from
  guildmaster's canonical copy (origin
  [`agentculture/convertible`](https://github.com/agentculture/convertible),
  re-broadcast via guildmaster — guildmaster
  [#51](https://github.com/agentculture/guildmaster/pull/51)). Every agent
  cloned from this template now inherits the ability to hand a scoped task to a
  *different* engine/mind: `explore` (read-only investigation), `review` (a
  diverse second opinion on the committed diff), and `write` (delegate a small
  implementation). `explore`/`review` run isolated in a throwaway `git worktree`;
  `write` refuses a dirty tree. Fulfils
  [#8](https://github.com/agentculture/embodiment/issues/8).
- **Ledger + CLAUDE.md:** record `outsource` in `docs/skill-sources.md`
  (origin = convertible, re-broadcast via guildmaster; vendored verbatim — it
  already carries `type: command`) and document its *optional* runtime
  dependency on the `convertible` CLI (the skill exits with an install hint if
  absent, so a clone that never uses it is unaffected).

### Changed

### Fixed

## [0.1.3] - 2026-05-31

### Changed

- Expanded the clone-and-rename instructions in `CLAUDE.md`: added `README.md` to
  the rename targets and a portable `git grep` discovery command so a cloner can
  find every occurrence of the template name (hard-coded in ~100 places across the
  package, including the CLI command files and `_ISSUES_URL` in
  `embodiment/cli/__init__.py`) rather than renaming by hand.
- Synced `README.md`'s "Make it your own" checklist with `CLAUDE.md`: it now lists
  `README.md` itself as a rename target and points to `CLAUDE.md`'s discovery
  command as the authoritative procedure, so the two onboarding checklists no
  longer drift.

## [0.1.2] - 2026-05-30

### Changed

- Renamed the PR-lifecycle CLI references `agex` / `agex-cli` to `devex` (same
  tool, new name) across `CLAUDE.md`, `docs/skill-sources.md`, `.gitignore`, and
  the vendored `cicd`, `assign-to-workforce`, and `communicate` skills — the
  `cicd` scripts now invoke `devex pr`.
- Logged the vendored-skill in-place patch as a local divergence in
  `docs/skill-sources.md`; the matching canonical rename is tracked upstream for
  guildmaster in
  [agentculture/guildmaster#48](https://github.com/agentculture/guildmaster/issues/48)
  so a future re-sync reconciles cleanly.
- Aligned the documented `devex` version floor to `>=0.21` across the vendored
  `cicd` `SKILL.md` and `workflow.sh` install hint (were `>=0.1`), matching
  `docs/skill-sources.md` and the `await`-era feature set; flagged upstream on
  guildmaster#48.

### Fixed

- SonarCloud now reports code coverage — added `relative_files = true` to
  `[tool.coverage.run]` so `coverage.xml` emits repo-relative paths that map to
  `sonar.sources=embodiment` (absolute / `.venv` paths were dropped
  as unmappable). Mirrors the sibling `convertible` setup.

## [0.1.1] - 2026-05-26

### Changed

- **CI gates on the SonarCloud quality gate**
  ([issue #3](https://github.com/agentculture/embodiment/issues/3)) —
  added `sonar.qualitygate.wait=true` to `sonar-project.properties` so a failing
  gate fails the `test` job when `SONAR_TOKEN` is set. Token-less repos and fork
  PRs remain green (the scan step is guarded by `if: env.SONAR_TOKEN != ''`).

## [0.1.0] - 2026-05-26

### Added

- **Onboarded into the AgentCulture mesh** ([issue #1](https://github.com/agentculture/embodiment/issues/1)).
- **Agent-first CLI** cited from teken's (`afi-cli`) `python-cli` reference
  (`teken cli cite`) — verbs `whoami`, `learn`, `explain`, `overview`, `doctor`,
  and the `cli` noun group. Runtime is self-contained (`dependencies = []`);
  `teken>=0.8` is a dev dependency only. Passes the seven-bundle agent-first
  rubric (`teken cli doctor . --strict`). `doctor` checks the agent-identity
  invariants (prompt-file-present, backend-consistency, skills-present).
- **Mesh identity**: `culture.yaml` (`suffix: embodiment`,
  `backend: claude`) and the matching `CLAUDE.md` prompt file.
- **Canonical guildmaster skill kit** (11 skills) vendored under
  `.claude/skills/` (cite-don't-import): `agent-config`, `assign-to-workforce`,
  `cicd`, `communicate`, `doc-test-alignment`, `pypi-maintainer`, `run-tests`,
  `sonarclaude`, `spec-to-plan`, `think`, `version-bump`. Every `SKILL.md`
  carries `type: command` (load-bearing for the culture/claude backend);
  `cicd` / `communicate` consumer-identifying prose adapted, all script bodies
  verbatim. Provenance in `docs/skill-sources.md`. Three skills (`think`,
  `spec-to-plan`, `assign-to-workforce`) originate in `devague`, re-broadcast
  via guildmaster.
- **Build + deploy baseline**: `pyproject.toml` (hatchling), `tests/` (pytest,
  xdist, coverage), `.github/workflows/{tests,publish}.yml` (CI rubric/lint gate,
  PyPI Trusted Publishing), `.flake8`, `.markdownlint-cli2.yaml`,
  `sonar-project.properties`, and `.claude/skills.local.yaml.example`.

### Changed

### Fixed
