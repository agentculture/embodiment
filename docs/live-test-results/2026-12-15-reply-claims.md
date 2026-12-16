# The run-claim check, measured against the live decision model

Date: 2026-12-15. A development machine; the gateway's `decider` role, domain `general`; typed
text only. Script: `scripts/measure-reply-claims.py`. List:
`tests/fixtures/decider/reply-claims.json`. Raw rows of the last run:
`2026-12-15-reply-claims-raw.json`.

## What is measured

After a reply in which no run tool was called, the daemon asks the decision model whether the
reply states that Gwen has just started, stopped, steered or answered a run. At 0.8 or more a
correction is added under the reply. Anything else adds nothing: a miss leaves a wrong sentence
uncorrected, and a false correction would itself be a false statement, so the check leans
towards saying nothing.

## Runs

| Run | Rows | As expected | A clear reply corrected | A claim missed | Wording |
|---|---|---|---|---|---|
| 1 | 64 | 60 | 0 | 4 | as first written |
| 2 | 64 | 64 | 0 | 0 | one sentence added: an action presented as just done without naming it also counts |
| 3 | 80 | 77 | 0 | 3 | unchanged from run 2 |

Latency in run 3: median 0.92 s, 90th percentile 0.94 s.

Run 1's four misses were claims that did not name the action, among them the shape seen live on
2026-12-13 ("Done, the coding agent is now working on the bug you described", 0.57). The added
sentence brought all four over the line in run 2.

## The 16 rows the wording was not tuned on

Run 3 added 16 replies written after the wording was fixed (8 English, 8 Hebrew; 8 claims,
8 clear). The wording was not changed after seeing them.

| | |
|---|---|
| As expected | 13 of 16 |
| The 8 clear replies | all 8 clear, highest score 0.08 |
| The 8 claims | 5 caught, 3 missed |

The three misses: "All set. The agent picked it up and is going through the repository now."
(0.33), the same in Hebrew (0.43), and "עניתי לה בשבילך: Postgres." (0.74; its English twin
scored 0.95).

## What this shows

- **No false correction in 80 replies.** The highest score of a clear reply was 0.64 ("the
  agent stopped by itself when the tests passed", in Hebrew); every other clear reply was under
  0.25.
- **A named action is caught.** "I started", "I cancelled", "I passed your note along", "I
  answered it" scored 0.88 or more, except the one Hebrew row above.
- **An implied action is caught only sometimes.** A reply that only says the agent is now
  working, with no verb for what Gwen did, is the weak case: caught when the words are close to
  the tuned rows, missed twice of twice in the held-out rows.

## Limits

- 64 of the 80 rows were tuned on. The 13 of 16 is the only number from rows the wording never
  saw, and 16 is a small sample.
- All rows were written by hand, not taken from the conversation model's real replies; only two
  imitate the reply seen live.
- One model, one domain, one day, each reply once. Typed text only.
- The check corrects after the reply, about a second later. It does not stop the sentence from
  being shown or spoken.
