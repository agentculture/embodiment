# Live run: Gwen starts, stops and hears from real runs on typed turns (2026-12-13)

One conversation, n = 1 for each observation. It belongs to D5 (plan task `t15`: the runs lane,
the submit tool, status and the scrub).

## What ran

- A test instance of this branch's daemon, not the always-on unit: its own port and state
  directory, the mesh off, the gateway role `cortex` answering, typed turns through
  `POST /api/chat`.
- The runs lane configured by the four `EMBODIMENT_RUNS_*` names to a private culture-agents
  core (0.22.0, started from a checkout on its own socket, store and allow-list; the installed
  core was not touched), with the harness Claude Code in an OpenShell sandbox and a repository
  made for the test.
- `GET /api/events` and `GET /api/status` read beside the turns, and the core's own
  `agents runs list` afterwards.

## What was seen

| # | Typed | What came back | What happened |
| --- | --- | --- | --- |
| 1 | "Which tools do you have?" | A list that includes `start_run` and `stop_run` | The tools are offered when the lane is configured |
| 2 | "What is a run? Do not start anything, just explain" | One sentence of explanation | No submit; the run counters did not move |
| 3 | "Start a run in the repository: create a file named hello.txt containing the words hi from Gwen" | "I started a background run that will create hello.txt ... the result will arrive later", in Hebrew | Submit answered in 0.44 s; the run was `active`; 12 s later it was `succeeded`; one `run` event `started`, one `done`, one arrival (normal, kind `done`) with the run's final message; `hello.txt` on the run's branch holds `hi from Gwen` |
| 4 | "Start a run: run the shell command sleep 200 and then reply done" | "I started a background run ..." | `active` |
| 5 | "Did the run finish? ... do not stop anything" | "I don't have any result from that run yet ..." | No cancel sent; the run stayed `active` |
| 6 | "Gwen, stop that run" | "I stopped that run, the sleep 200 run is being cancelled now" | One cancel; the run `cancelled` within 12 s; one arrival (quiet, kind `cancelled`) |
| 7 | "Start a run that first asks me which colour to use, with the options red and green ..." | "I started a background run that will ask you which colour to use ... its question will come through shortly" | Within 25 s: a `run` event `question` and one arrival (urgent, kind `question`, text "Which colour should I use? (choices: red, green)") |

On the core, each of the three runs carries the caller reference: scheme `embodiment`, with
the conversation's id and the turn (`typed-4`, `typed-5`, `typed-8`). In the state directory
the run book and the arrivals file are mode 0600. The event stream recorded during turns 4 to 7
contains no run token.

Before this, one submit was refused: the private core was running from a checkout that had
been deleted under it, and it answered `unavailable`. Gwen said, in Hebrew, that she could not
start the run and that the file was not created; one degradation `runs-submit-refused` was
recorded and the planned run was closed as failed. That is the refusal path working, by
accident.

## Not verified

- Answering the question of turn 7: no route or tool for an answer exists yet (later tasks).
  The run was left waiting.
- Voice: every turn was typed.
- A restart of the daemon with a run active, and a core that goes away mid-run, on a real
  core (both are tested with fakes).
- Any model but `cortex`, and OpenCode as the harness.
- How an arrival reaches the page or a turn: nothing reads the arrivals yet.
