"""The explain entries of the daemon commands: start, stop, status, mesh, tunnel."""

from __future__ import annotations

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
`device_voice` is device voice (d8): `enabled` (off by default; `switch` names
`EMBODIMENT_DEVICE_VOICE`, with `switch_valid` and `turn_on_with`), `route` (`/api/ear` while on),
`connected`, `opened`, `released`, `refused_by_code`, `frames_in` and `frames_out`.
`barge_decider` is the barge-in decider: `enabled` (off by default; `switch` names
`EMBODIMENT_BARGE_DECIDER`, with `switch_valid` and `turn_on_with`), `decider`, `threshold`
(0.5), `onset_bound_s` (2.0), `speech_bound_s` (8.0), `transcript_bound_s` (1.5), the counters
`onsets_while_speaking`, `onsets_while_generating`, `onsets_not_pausable`, `pauses` (sustained
segments only), `decided_while_speaking`, `transcripts_missing`, `resumes_after_empty`,
`resumes_after_decision`, `decided_barge_in`, `decided_not_for_her`, `bound_expiries` and
`failures_by_code` (by the decider's code, or `app-barge-decision-failed`),
`last_probabilities`, `onset_to_decision_ms` (`last`, `max`), and the dropped segments:
`dropped`, `dropped_with_audio` and `dropped_recent` (time, why, probability and the sha256 of
the kept clip; never words).
`spoken_stream` is the spoken stream (0.30.0): `enabled` (off by default; `switch` names
`EMBODIMENT_SPOKEN_STREAM`, with `switch_valid`, `default` and `turn_on_with`), `prefetch`
(`null` until a sentence was prepared, then `offered`, `hits`, `misses`, `failed`, `cleared`,
`held`), `streamed_turns`, `differed` (turns whose spoken text differed from the checked reply)
and `dropped_on_barge_in`. `spoken_thinking`: `enabled` when `EMBODIMENT_SPOKEN_THINKING=off`
takes the thinking step off spoken turns, with `switch`, `switch_valid`, `default`,
`turn_on_with` and `sends` (the body field, or `null`). With the stream on, each entry of
`turns.recent` also has `spoken_stream`, `first_sentence_at`, `first_synth_started_at`,
`first_synth_at`, `synth_pieces`, `first_piece_chars`, `first_piece_synth_ms`,
`eos_to_first_sentence_ms`, `sentence_to_synth_start_ms`, `eos_to_first_synth_ms`,
`streamed_sentences`, `streamed_groups`, `streamed_dropped` and `spoken_differs`.
`spoken_fillers` (0.31.0): `enabled` (off by default; `switch` names `EMBODIMENT_SPOKEN_FILLERS`,
with `switch_valid`, `default` and `turn_on_with`), `said_by_kind` (`tool`, `slow`, `still`,
`think`, `rethink`), `dropped` and `dropped_by_reason` (`answer_ready`, `audio_not_ready`, `cap`,
`superseded`, `too_soon`, `floor_held`, `gate_held`, `still_speaking`). `spoken_think_tool`:
`enabled` (`EMBODIMENT_SPOKEN_THINK_TOOL`), `effective` (only with spoken thinking off and the
field not refused by the gateway) and `reason` (why not), `tool` (`think_it_through`), `calls` and
`thought_turns`, `think_after_words`. The transcript row of a spoken turn has `fillers`
(`kind`, `text`, `at_ms`) and,
when it thought, `thought`, `think_reasons` and `words_before_think`.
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
replaces the install secret (`embodiment/http/guard/`); every other Host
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
