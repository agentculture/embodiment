// api/runHistory.ts
//
// A run's History (D5 t22). The daemon serves a run's events (`GET /api/runs/{id}/events`,
// hooks/useRunHistory.ts): `runHistory` merges them with the operator's own just-made actions
// (so a click shows at once, and carries the words the core does not log) and with the arrivals
// that name the run (they carry how it ended). When the route is refused the history is built
// from what the page holds alone (when the run was submitted, those arrivals, those actions)
// and is marked partial. Newest first. Every text is the run's or the operator's own words:
// untrusted, rendered as text only.
import { arrivalTitle, type Arrival, type StateId } from "./arrivals";
import type { Run } from "./runs";
import type { RunNote } from "../hooks/useRuns";

export interface HistoryRow {
  key: string;
  at: number;
  /** The event, one word. */
  word: string;
  /** The dot of a state event; null for an action of the operator's (an ink dot). */
  state: StateId | null;
  /** The words it carried: a run's, or the operator's own. Untrusted. */
  text: string;
  quoted: boolean;
}

const ARRIVAL_STATES: Record<string, StateId> = {
  question: "waiting",
  done: "done",
  failed: "failed",
  cancelled: "stopped",
};

/** One event as `GET /api/runs/{id}/events` serves it, kept to what the page reads. */
export interface ServedEvent {
  cursor: number;
  at: number;
  kind: string;
  text: string;
  state: string | null;
}

/** The served events, or null when the body is not a list of them. Bad entries are dropped. */
export function parseServedEvents(raw: unknown): ServedEvent[] | null {
  if (!Array.isArray(raw)) return null;
  const out: ServedEvent[] = [];
  for (const e of raw) {
    if (!e || typeof e !== "object") continue;
    const o = e as Record<string, unknown>;
    if (typeof o.cursor !== "number" || typeof o.kind !== "string") continue;
    out.push({
      cursor: o.cursor,
      at: typeof o.at === "number" && Number.isFinite(o.at) ? o.at : 0,
      kind: o.kind,
      text: typeof o.text === "string" ? o.text : "",
      state: typeof o.state === "string" ? o.state : null,
    });
  }
  return out;
}

const FINISH_WORDS: Record<string, { word: string; state: StateId }> = {
  succeeded: { word: "Done", state: "done" },
  cancelled: { word: "Stopped", state: "stopped" },
};
const SERVED_WORDS: Record<string, { word: string; state: StateId | null }> = {
  started: { word: "Started", state: "running" },
  question: { word: "Question", state: "waiting" },
  answered: { word: "Answered", state: null },
  steered: { word: "Steered", state: null },
  "stop-asked": { word: "Stopping", state: null },
};
/** The served kinds an operator's note of this tab stands for (the note has the words). */
const NOTE_KINDS: Record<RunNote["kind"], string> = { Answered: "answered", Steered: "steered", Stopping: "stop-asked" };
/** An arrival or a note and the event it stands for are one when they are this close, seconds. */
const SAME_MOMENT_S = 30;
/** Served kinds an arrival of the run already says (with the run's own final words). */
const ARRIVAL_KINDS = new Set(["question", "finished"]);

function servedRow(e: ServedEvent): HistoryRow | null {
  if (e.kind === "other") return null;
  if (e.kind === "finished") {
    const f = FINISH_WORDS[e.state ?? ""] ?? { word: "Failed", state: "failed" as StateId };
    return { key: `e-${e.cursor}`, at: e.at, word: f.word, state: f.state, text: e.text, quoted: false };
  }
  const w = SERVED_WORDS[e.kind];
  if (!w) return null;
  return { key: `e-${e.cursor}`, at: e.at, word: w.word, state: w.state, text: e.text, quoted: false };
}

const near = (a: number, b: number) => Math.abs(a - b) <= SAME_MOMENT_S;

/**
 * The History rows: the served events (when `served` is not null) with the arrivals that name
 * the run and the operator's notes. An event that an arrival or a note of the same moment
 * already shows is left out, so a click shows once and a run's final words show once.
 */
export function mergeHistory(
  run: Run,
  served: readonly ServedEvent[] | null,
  arrivals: readonly Arrival[],
  notes: readonly RunNote[] = [],
): HistoryRow[] {
  if (served === null) return runHistory(run, arrivals, notes);
  const mine = arrivals.filter((a) => a.runId === run.runId && a.origin === "run");
  const noted = (e: ServedEvent) => notes.some((n) => NOTE_KINDS[n.kind] === e.kind && near(n.at, e.at));
  const arrived = (e: ServedEvent) => ARRIVAL_KINDS.has(e.kind) && mine.some((a) => near(a.at, e.at) && (e.kind === "question") === (a.kind === "question"));
  const rows = served
    .filter((e) => !noted(e) && !arrived(e))
    .map(servedRow)
    .filter((r): r is HistoryRow => r !== null);
  const own = runHistory({ ...run, createdAt: served.some((e) => e.kind === "started") ? 0 : run.createdAt }, arrivals, notes);
  return [...rows, ...own].sort((x, y) => y.at - x.at);
}

export function runHistory(run: Run, arrivals: readonly Arrival[], notes: readonly RunNote[] = []): HistoryRow[] {
  const rows: HistoryRow[] = [];
  if (run.createdAt > 0) {
    rows.push({ key: "started", at: run.createdAt, word: "Started", state: "running", text: run.harness ?? "", quoted: false });
  }
  for (const a of arrivals) {
    if (a.runId !== run.runId) continue;
    const kind = a.kind ?? "";
    rows.push({
      key: `a-${a.id}`,
      at: a.at,
      word: arrivalTitle(a).text,
      state: a.origin === "run" ? (ARRIVAL_STATES[kind] ?? null) : null,
      text: a.text,
      quoted: false,
    });
  }
  notes.forEach((n, i) => {
    rows.push({ key: `n-${i}`, at: n.at, word: n.kind, state: null, text: n.text, quoted: n.kind === "Steered" });
  });
  return rows.sort((x, y) => y.at - x.at);
}
