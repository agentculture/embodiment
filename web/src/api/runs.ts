// api/runs.ts
//
// The runs routes of `embodiment/http/run_routes.py` (D5 t22), as the page uses them:
//
//   GET  /api/runs                 -> {"ok", "core": "ok"|"unavailable", "runs": [row...]}
//   GET  /api/runs/{id}/events     -> {"ok", "core", "run_id", "events": [{"cursor", "at", "kind",
//                                      "text", "state"}], "truncated"}   (the run's History)
//   POST /api/runs/{id}/steer      {"message", "idempotency_key"?}
//   POST /api/runs/{id}/stop       {}
//   POST /api/runs/{id}/answer     {"question_id", "answer"?, "choice_ids"?, "decision"?,
//                                   "idempotency_key"?}
//
// A control is the operator's own click: it goes through these guarded routes, never through
// Gwen's tools. A refusal is `{"ok": false, "code", "error": {"code"}}` with the control's code
// (`run-refused-*`). A run's task, question, choices and labels come from a run: UNTRUSTED data,
// shown as text only (components/RunControls.tsx, RunsView.tsx).
import { STATE_WORDS, type StateId } from "./arrivals";

export interface RunChoice {
  id: string;
  label: string;
}

export interface RunQuestion {
  id: string;
  /** "approval" takes approve or deny; "question" takes choices and/or text. */
  kind: "approval" | "question";
  text: string;
  choices: RunChoice[];
  freeText: boolean;
  multiple: boolean;
  answerBy: string;
}

export interface Run {
  runId: string;
  /** The run book's state: planned, active, succeeded, failed, cancelled or gone. */
  state: string;
  /** The core's own state when it answered (queued, running, cancelling, ...). */
  coreState: string | null;
  harness: string | null;
  task: string | null;
  conversationId: string | null;
  createdAt: number;
  updatedAt: number;
  questions: RunQuestion[];
}

export interface RunsRead {
  runs: Run[];
  /** "unavailable" when the control plane did not answer: states may be old. */
  core: "ok" | "unavailable";
}

export type RunsOutcome<T> = { ok: true; value: T } | { ok: false; status: number; code: string };

export interface RunsClientOptions {
  basePath?: string;
  fetchFn?: typeof fetch;
}

/** The daemon says runs are not set up here (the lane is off). */
export const RUNS_NOT_CONFIGURED = "runs-not-configured";

const FAILED_CODE = "unparseable-response";
const str = (v: unknown): string | null => (typeof v === "string" ? v : null);
const num = (v: unknown): number => (typeof v === "number" && Number.isFinite(v) ? v : 0);
const rec = (v: unknown): Record<string, unknown> | null =>
  v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;

function parseQuestion(raw: unknown): RunQuestion | null {
  const o = rec(raw);
  const id = str(o?.id);
  if (!o || !id) return null;
  const choices = (Array.isArray(o.choices) ? o.choices : [])
    .map((c) => ({ id: str(rec(c)?.id) ?? "", label: str(rec(c)?.label) ?? "" }))
    .filter((c) => c.id !== "");
  return {
    id,
    kind: o.kind === "approval" ? "approval" : "question",
    text: str(o.text) ?? "",
    choices,
    freeText: o.free_text === true,
    multiple: o.multiple === true,
    answerBy: str(o.answer_by) ?? "",
  };
}

/** One run row as the daemon sends it, or null when it is not one. */
export function parseRun(raw: unknown): Run | null {
  const o = rec(raw);
  const runId = str(o?.run_id);
  if (!o || !runId) return null;
  const questions = (Array.isArray(o.pending_questions) ? o.pending_questions : [])
    .map(parseQuestion)
    .filter((q): q is RunQuestion => q !== null);
  return {
    runId,
    state: str(o.state) ?? "active",
    coreState: str(o.core_state),
    harness: str(o.harness),
    task: str(o.task),
    conversationId: str(o.conversation_id),
    createdAt: num(o.created_at),
    updatedAt: num(o.updated_at),
    questions,
  };
}

function codeOf(body: unknown): string {
  const o = rec(body);
  return str(o?.code) ?? str(rec(o?.error)?.code) ?? FAILED_CODE;
}

async function call(
  method: "GET" | "POST",
  path: string,
  secret: string,
  options: RunsClientOptions,
  body?: unknown,
): Promise<RunsOutcome<Record<string, unknown>>> {
  const headers: Record<string, string> = {};
  if (secret) headers.Authorization = `Bearer ${secret}`;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let response: Response;
  try {
    response = await (options.fetchFn ?? fetch)(`${options.basePath ?? "/api"}${path}`, {
      method,
      headers,
      ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
    });
  } catch {
    return { ok: false, status: 0, code: "network-error" };
  }
  let parsed: unknown;
  try {
    parsed = await response.json();
  } catch {
    parsed = undefined;
  }
  const o = rec(parsed);
  if (!response.ok) return { ok: false, status: response.status, code: codeOf(o) };
  return o && o.ok === true
    ? { ok: true, value: o }
    : { ok: false, status: response.status, code: FAILED_CODE };
}

/** `GET /api/runs`. Never throws. */
export async function fetchRuns(secret: string, options: RunsClientOptions = {}): Promise<RunsOutcome<RunsRead>> {
  const out = await call("GET", "/runs", secret, options);
  if (!out.ok) return out;
  const list = out.value.runs;
  if (!Array.isArray(list)) return { ok: false, status: 200, code: FAILED_CODE };
  return {
    ok: true,
    value: {
      runs: list.map(parseRun).filter((r): r is Run => r !== null),
      core: out.value.core === "ok" ? "ok" : "unavailable",
    },
  };
}

const runPath = (runId: string, verb: string) => `/runs/${encodeURIComponent(runId)}/${verb}`;
const done = (out: RunsOutcome<Record<string, unknown>>): RunsOutcome<null> =>
  out.ok ? { ok: true, value: null } : out;

/** `GET /api/runs/{id}/events`: the raw body of a run's History (parsed by runHistory.ts). */
export async function fetchRunEvents(
  runId: string,
  secret: string,
  options: RunsClientOptions = {},
): Promise<RunsOutcome<Record<string, unknown>>> {
  return call("GET", runPath(runId, "events"), secret, options);
}

/** `POST /api/runs/{id}/steer`: an instruction that lands in the running turn (not preemption). */
export async function steerRun(
  runId: string,
  message: string,
  key: string,
  secret: string,
  options: RunsClientOptions = {},
): Promise<RunsOutcome<null>> {
  return done(await call("POST", runPath(runId, "steer"), secret, options, { message, idempotency_key: key }));
}

/** `POST /api/runs/{id}/stop`: cancel the run. */
export async function stopRun(runId: string, secret: string, options: RunsClientOptions = {}): Promise<RunsOutcome<null>> {
  return done(await call("POST", runPath(runId, "stop"), secret, options, {}));
}

/** What the operator said to a question: text, choice ids or an approval, one of them at least. */
export interface RunAnswer {
  answer?: string;
  choiceIds?: string[];
  decision?: "approve" | "deny";
}

/** `POST /api/runs/{id}/answer`. */
export async function answerRun(
  runId: string,
  questionId: string,
  said: RunAnswer,
  key: string,
  secret: string,
  options: RunsClientOptions = {},
): Promise<RunsOutcome<null>> {
  const body: Record<string, unknown> = { question_id: questionId, idempotency_key: key };
  if (said.answer !== undefined) body.answer = said.answer;
  if (said.choiceIds !== undefined) body.choice_ids = said.choiceIds;
  if (said.decision !== undefined) body.decision = said.decision;
  return done(await call("POST", runPath(runId, "answer"), secret, options, body));
}

// ---- states ---------------------------------------------------------------------------

const FINISHED_CORE = ["succeeded", "failed", "cancelled", "timed_out", "unknown", "unanswered"];
const FINISHED_BOOK = ["succeeded", "failed", "cancelled", "gone"];

/** True when the run has ended (nothing can be steered, stopped or answered). */
export function isFinished(run: Run): boolean {
  return run.coreState !== null ? FINISHED_CORE.includes(run.coreState) : FINISHED_BOOK.includes(run.state);
}

/** The legend state a run's dot shows: a question waiting first, then how it went. */
export function runState(run: Run): StateId {
  if (run.state === "gone") return "quiet";
  const s = run.coreState ?? run.state;
  if (!isFinished(run)) return run.questions.length > 0 ? "waiting" : s === "cancelling" ? "stopped" : "running";
  if (s === "succeeded") return "done";
  if (s === "cancelled") return "stopped";
  return "failed";
}

export function runWord(run: Run): string {
  return STATE_WORDS[runState(run)];
}

/** How many runs have a question waiting for the operator (the Runs button's dot). */
export function waitingCount(runs: readonly Run[]): number {
  return runs.filter((r) => runState(r) === "waiting").length;
}

/** The runs in the order the list shows them: a question waiting first, then newest first. */
export function sortRuns(runs: readonly Run[]): Run[] {
  const rank = (r: Run) => (runState(r) === "waiting" ? 0 : 1);
  return [...runs].sort((a, b) => rank(a) - rank(b) || b.updatedAt - a.updatedAt);
}

// ---- refusals -------------------------------------------------------------------------

const REFUSAL_LINES: Record<string, string> = {
  "run-refused-finished": "That run has finished.",
  "run-refused-no-run": "That run is not here.",
  "run-refused-no-token": "This run cannot be controlled from here.",
  "run-refused-bad-message": "The message is empty or too long.",
  "run-refused-bad-answer": "That answer does not fit the question.",
  "run-refused-no-question": "That question is no longer waiting.",
  "run-refused-by-core": "The control plane refused it.",
  "run-refused-timeout": "The control plane did not answer in time.",
  "run-sent-unconfirmed": "Sent, but not confirmed in time.",
  "run-refused-core-unavailable": "The control plane is not reachable.",
  "run-refused-read-timeout": "The control plane did not answer in time; nothing was sent.",
  "run-refused-which-run": "It is not clear which run that is.",
  "run-refused-unconfirmed": "Sent, but not confirmed in time.",
  "run-refused-fault": "It failed here, not at the control plane.",
  "run-refused-book": "The run could not be recorded here.",
  "runs-bad-shape": "The control plane's answer could not be read.",
  "network-error": "The daemon is not reachable.",
  [RUNS_NOT_CONFIGURED]: "Runs are not set up here.",
};

/** Every code that has a line of its own. */
export const REFUSAL_CODES: readonly string[] = Object.keys(REFUSAL_LINES);

/** The line for a code that has none. */
export const UNKNOWN_REFUSAL_LINE = "It did not go through.";

/** One short line for a refusal or failure (the code is kept for the log, not the line). */
export function refusalLine(code: string): string {
  return REFUSAL_LINES[code] ?? UNKNOWN_REFUSAL_LINE;
}
