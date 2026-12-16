// hooks/useRuns.ts
//
// The page's list of runs (D5 t22), read from `GET /api/runs`: on mount, every
// RUNS_POLL_MS while the page is connected, when `refreshKey` changes (an arrival is the
// stream's word that a run changed), and after a control (`refresh`). The Runs button's
// "Waiting" count comes from this list, not from arrivals.
//
// The daemon does not serve a run's event history, so `notes` keeps what the operator did from
// this page (an answer, a steer, a stop) for the run's History, in this tab only.
import { useCallback, useEffect, useRef, useState } from "react";
import { fetchRuns, RUNS_NOT_CONFIGURED, waitingCount, type Run, type RunsClientOptions } from "../api/runs";

export const RUNS_POLL_MS = 10_000;

export interface RunNote {
  at: number;
  kind: "Answered" | "Steered" | "Stopping";
  text: string;
}

export interface RunsView {
  runs: Run[];
  /** "off" when runs are not set up on the daemon; "unavailable" when the core did not answer. */
  status: "loading" | "ok" | "unavailable" | "off" | "error";
  waiting: number;
  refresh: () => void;
  notes: Record<string, RunNote[]>;
  addNote: (runId: string, kind: RunNote["kind"], text: string) => void;
}

export interface UseRunsOptions {
  secret?: string;
  connected: boolean;
  /** A change here reads the list again. */
  refreshKey?: number | string;
  clientOptions?: RunsClientOptions;
}

export function useRuns({ secret = "", connected, refreshKey = 0, clientOptions }: UseRunsOptions): RunsView {
  const [runs, setRuns] = useState<Run[]>([]);
  const [status, setStatus] = useState<RunsView["status"]>("loading");
  const [notes, setNotes] = useState<Record<string, RunNote[]>>({});
  const [tick, setTick] = useState(0);
  const access = useRef({ secret, clientOptions });
  access.current = { secret, clientOptions };
  const off = useRef(false);

  useEffect(() => {
    if (!connected) {
      // A new connection asks again: a daemon that restarted may have turned the lane on.
      off.current = false;
      return;
    }
    if (off.current) return;
    let live = true;
    void fetchRuns(access.current.secret, access.current.clientOptions).then((out) => {
      if (!live) return;
      if (out.ok) {
        setRuns(out.value.runs);
        setStatus(out.value.core === "ok" ? "ok" : "unavailable");
      } else if (out.code === RUNS_NOT_CONFIGURED) {
        off.current = true;
        setStatus("off");
      } else {
        setStatus("error");
      }
    });
    return () => {
      live = false;
    };
  }, [connected, secret, refreshKey, tick]);

  useEffect(() => {
    if (!connected) return;
    const id = window.setInterval(() => setTick((t) => t + 1), RUNS_POLL_MS);
    return () => window.clearInterval(id);
  }, [connected]);

  const refresh = useCallback(() => setTick((t) => t + 1), []);
  const addNote = useCallback((runId: string, kind: RunNote["kind"], text: string) => {
    setNotes((cur) => ({ ...cur, [runId]: [...(cur[runId] ?? []), { at: Date.now() / 1000, kind, text }] }));
  }, []);

  return { runs, status, waiting: waitingCount(runs), refresh, notes, addNote };
}
