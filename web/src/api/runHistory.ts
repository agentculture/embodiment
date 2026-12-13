// api/runHistory.ts
//
// A run's History (D5 t22). The daemon does not serve a run's event log, so it is built from
// what the page holds: when the run was submitted, the arrivals that name it (a question, how
// it ended) and what the operator did from this tab (the hook's notes). Newest first. The text
// of an arrival is the run's own words: untrusted, rendered as text only.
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
