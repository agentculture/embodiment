"""The explain entries: the end of the root entry, and the basic commands."""

from __future__ import annotations

_ROOT_4 = """\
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
