// hooks/useContextStrip.ts
//
// Whether the still strip is on, and its latest points (D5 t23). On each connect the page asks
// the points route once. When the daemon answers `off` (EMBODIMENT_CONTEXT_STRIP is off, the
// default), or does not answer a points payload, there is no strip and the route is not asked
// again until the next connect. When it answers anything else the strip is on and the route is
// read every STRIP_POLL_MS (the daemon re-chunks at most once per 5 seconds).
import { useEffect, useState } from "react";
import { fetchContextPoints, type ContextPointsOptions } from "../api/contextStrip";
import { STATE_OFF, type StripPoints } from "../strip/stripSet";

/** How often the page reads the points while the strip is on (the daemon's own interval). */
export const STRIP_POLL_MS = 5_000;

export interface UseContextStripOptions extends ContextPointsOptions {
  secret: string;
  connected: boolean;
  pollMs?: number;
}

export interface ContextStripState {
  on: boolean;
  points: StripPoints | null;
}

export function useContextStrip({
  secret,
  connected,
  pollMs = STRIP_POLL_MS,
  fetchFn,
}: UseContextStripOptions): ContextStripState {
  const [state, setState] = useState<ContextStripState>({ on: false, points: null });
  useEffect(() => {
    if (!connected) return;
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let on = false;
    const read = async () => {
      const points = await fetchContextPoints(secret, { fetchFn });
      if (!live) return;
      if (points?.state === STATE_OFF || (points === null && !on)) {
        on = false;
        setState({ on: false, points: null });
        return; // no strip: not asked again until the next connect
      }
      on = true;
      // A read that failed while the strip is on keeps the picture and asks again.
      if (points !== null) setState({ on: true, points });
      timer = setTimeout(() => void read(), pollMs);
    };
    void read();
    return () => {
      live = false;
      if (timer !== undefined) clearTimeout(timer);
    };
  }, [connected, secret, pollMs, fetchFn]);
  return state;
}
