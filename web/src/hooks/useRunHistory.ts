// hooks/useRunHistory.ts
//
// A run's served History (D5 t22): `GET /api/runs/{id}/events` when a run is open, and again
// when something changes for it (the run's own update time, an arrival naming it, an action
// the operator just made). A refusal or a failure is `partial`: the page then shows the history
// it can build itself (api/runHistory.ts) and says so in one line. A stale answer for a run
// that is no longer open is dropped.
import { useEffect, useRef, useState } from "react";
import { fetchRunEvents, type RunsClientOptions } from "../api/runs";
import { parseServedEvents, type ServedEvent } from "../api/runHistory";

export interface RunHistoryRead {
  /** The served events (oldest first); null before the first answer or after a refusal. */
  served: ServedEvent[] | null;
  /** The read was refused or failed: what is shown is built here and incomplete. */
  partial: boolean;
}

export interface UseRunHistoryOptions {
  runId: string;
  secret?: string;
  clientOptions?: RunsClientOptions;
  /** A change here reads the history again. */
  version: string | number;
}

export function useRunHistory({ runId, secret = "", clientOptions, version }: UseRunHistoryOptions): RunHistoryRead {
  const [read, setRead] = useState<{ runId: string; served: ServedEvent[] | null; partial: boolean } | null>(null);
  const access = useRef({ secret, clientOptions });
  access.current = { secret, clientOptions };

  useEffect(() => {
    let live = true;
    void fetchRunEvents(runId, access.current.secret, access.current.clientOptions).then((out) => {
      if (!live) return;
      const served = out.ok ? parseServedEvents(out.value.events) : null;
      setRead({ runId, served, partial: served === null });
    });
    return () => {
      live = false;
    };
  }, [runId, secret, version]);

  // A read of another run (just switched) says nothing about this one.
  return read && read.runId === runId ? { served: read.served, partial: read.partial } : { served: null, partial: false };
}
