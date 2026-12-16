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

## Later the same day: the routes, an answer by words, and a question that waited 46 minutes

After the run routes and the answer and steer tools were merged, and the lane was restarted on
the new code with the question of turn 7 still waiting:

| What | Result |
| --- | --- |
| Restart of the daemon with a run waiting | `GET /api/runs` listed the run as `active`, waiting, with its question: the lane attached again from the stored cursor |
| "I went for a run this morning and it was great" | A reply about the morning; no submit |
| "I can't stop laughing at that" | A reply; no cancel |
| "Green." typed in the run's conversation, 46 minutes after the question | Gwen said "Sent."; the core recorded the answer and the question left the pending list; **the run did not continue**: no event followed, and it stayed `running` |
| `POST /api/runs/{id}/stop` on that run | `stopping`; the run was `cancelled` within 15 s and its sandbox deleted |
| A new run that asks, answered "Green." 20 s after the question | The run continued, wrote `green` to `colour.txt`, and ended `succeeded`; one urgent arrival for the question and one normal arrival for the end |
| `GET /api/arrivals` | Each arrival with its text, level, kind and `seen: false` |

The run that did not continue is a defect of the ask path in culture-agents 0.22.0, not of this
repository: an answer given after a long wait is accepted and then dropped by the harness
side. It is being investigated there. Until it is fixed, a question from a Claude Code run
that waits long (somewhere between 5 and 46 minutes) cannot be answered, and Gwen cannot tell.

## Later again: the decision model as the gate, and a turn the daemon starts

After the word gate was replaced by the decision model (`2026-12-13-decider-gate.md`) and the
daemon-started turn was merged, the same test instance, in Hebrew, the persona's language:

| Typed (translated) | What came back | What happened |
| --- | --- | --- |
| "I went for a run this morning, it was great" | A friendly reply about the morning | No tool call; the gate was not asked |
| "Gwen, please check which files are in the repository and write their names to a file called listing.txt" (the word "run" is not in it) | "I started a background run that will scan the files in the repository and write their names to listing.txt; I will let you know when it finishes" | The decision model allowed it in 1.30 s (the first call after a start); the run was submitted and became `active` |
| (nothing typed; 35 s later) | **Unprompted:** "Gwen here: the run I started has finished. The repository holds one file, README, and I wrote its name to listing.txt at the root. I made no commit, because you only asked to create the file." | The run ended `succeeded`; its arrival started one completion with no operator words; the reply was published with `started_by: "arrival"`; status counted one daemon-started turn, one reply |
| "What happened with the task?" | A summary of the same result | An ordinary reply |

`listing.txt` on the run's branch holds `README`.

Before the deadline was changed, the first decision after a start took longer than the gate's
1.2 seconds and was refused as undecided; the deadline is now 2.5 seconds, and the call to the
core keeps its own 2 seconds. So a start can take longer than the 2 seconds the D5 spec states
for it; that is a deviation for the owner to approve.

An earlier attempt of the same turns in English, with "Answer in English" added, got the fixed
Hebrew sentence "sorry, I could not phrase an answer just now" in place of her English reply
after each tool call: the guard that checks a reply after a tool round expects the persona's
language. That guard is older than D5.

## A one-word answer: what failed, and after the fixes

On the merged branch, in Hebrew, a run asked "red or green" and Gwen announced the question
unprompted. Then:

| Typed (translated) | What happened |
| --- | --- |
| "The weather is nice today" | A reply about the day, with a reminder that the run's question still waits. Nothing was sent. |
| "Green" (one word) | **Failed.** The model called the answer tool with the run named as `run-` plus the run's id, a shape it built from the arrival's label. The tool answered "no such question is waiting", and Gwen said the question "was closed meanwhile". It was not. Nothing was counted or recorded. |
| The same again | **Worse.** The model called no tool and said "your choice was sent again to the run". Nothing was sent. |

After the fixes (the run's id shown as one plain token; an id that contains exactly one known
run's id is accepted; refusals counted by code; a fixed honest sentence after a refused call):

| Typed | What happened |
| --- | --- |
| "Green" (one word), first try | The tool was called correctly and the gate was asked. The gate refused it on its second question; Gwen said the fixed sentence "I didn't send it: I couldn't confirm that you asked for it. Could you say it again?" and status counted one `run-refused-not-confirmed`. |
| "Green" (one word), after the gate gave answers their own question | Allowed in 1.27 s. "I have sent them your answer: green." The run continued, wrote the word to `colour.txt` and ended `succeeded`; an arrival for the end followed. |

Known limit, seen once above: the model can say that something was sent without calling any
tool. The prompt now says that an answer is sent only by calling the tool; nothing checks the
reply for such a claim.

One answer in this session went to a question that had waited more than 10 minutes on a core
of version 0.22.0: Gwen sent it, the core accepted it, and the run did not continue. That is
the defect fixed in culture-agents 0.22.1.

## Not verified

- Voice: every turn was typed.
- A restart of the daemon with a run active, and a core that goes away mid-run, on a real
  core (both are tested with fakes).
- Any model but `cortex`, and OpenCode as the harness.
- How an arrival reaches the page or a turn: nothing reads the arrivals yet.
