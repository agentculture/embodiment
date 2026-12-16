// hooks/useArrivals.ts
//
// The page's list of arrivals (D5 t21). The bus `arrival` event carries no text and is not
// replayed, so this hook reads the arrivals from the daemon:
//
//  - on every (re)connect of the event stream: the arrivals after the last one the page has
//    (or, for a page just opened, after the last one the operator saw, kept in this browser),
//    and, for a page with nothing yet, every unseen one: each comes back marked unread until
//    the operator has seen it;
//  - when an `arrival` event names an arrival the page does not hold: the same read, so an
//    arrival shows at once, also while a reply is streaming (this hook never touches a turn);
//  - when an `arrival` event says one was seen (on another device): it is marked seen here.
//
// Seeing is the page's to report (`markSeen`): the daemon marks it and publishes it again.
import { useCallback, useEffect, useRef, useState } from "react";
import {
  fetchArrivals,
  markArrivalsSeen,
  mergeArrivals,
  unseenCount,
  withSeen,
  MAX_SEEN_IDS,
  type Arrival,
  type ArrivalsClientOptions,
  type ArrivalsQuery,
} from "../api/arrivals";
import type { ArrivalData, EventEnvelope } from "../api/events";

/** Where this browser remembers the last arrival the operator saw. */
export const LAST_SEEN_KEY = "embodiment.arrivals.last-seen";

function remembered(): string | undefined {
  try {
    return window.localStorage.getItem(LAST_SEEN_KEY) ?? undefined;
  } catch {
    return undefined;
  }
}

function remember(id: string): void {
  try {
    window.localStorage.setItem(LAST_SEEN_KEY, id);
  } catch {
    // storage refused (a private window): the page asks for the unseen ones instead
  }
}

export interface UseArrivalsOptions {
  /** The stream's `arrivals` events, oldest first. */
  events: readonly EventEnvelope<"arrival">[];
  /** True while the event stream is connected. */
  connected: boolean;
  secret?: string;
  clientOptions?: ArrivalsClientOptions;
}

export interface ArrivalsView {
  arrivals: Arrival[];
  /** How many of them the operator has not seen. */
  unseen: number;
  /** Report arrivals as seen (the daemon is told, then the list changes). */
  markSeen: (ids: readonly string[]) => Promise<void>;
}

export function useArrivals({ events, connected, secret = "", clientOptions }: UseArrivalsOptions): ArrivalsView {
  const [arrivals, setArrivals] = useState<Arrival[]>([]);
  const held = useRef<Arrival[]>([]);
  held.current = arrivals;
  const access = useRef({ secret, clientOptions });
  access.current = { secret, clientOptions };
  const reading = useRef(false);
  const again = useRef(false);
  const marking = useRef<Set<string>>(new Set());
  // The envelopes already handled. Not a highest sequence number: the daemon's sequence begins
  // again at 1 when the daemon restarts, so a number kept across a reconnect would hide every
  // live arrival until the new sequence passed the old one.
  const processed = useRef(new WeakSet<EventEnvelope<"arrival">>());

  const read = useCallback(async () => {
    if (reading.current) {
      again.current = true;
      return;
    }
    reading.current = true;
    try {
      do {
        again.current = false;
        const { secret: s, clientOptions: o } = access.current;
        const have = held.current;
        const after = have.length > 0 ? have[have.length - 1].id : remembered();
        const queries: ArrivalsQuery[] = [after === undefined ? { unseen: true } : { after }];
        // A page with nothing yet also asks for every unseen one: one that arrived before
        // the last one seen (on another device, in another conversation) is still unread.
        if (have.length === 0 && after !== undefined) queries.push({ unseen: true });
        const got = await Promise.all(queries.map((q) => fetchArrivals(s, q, o)));
        const fresh = got.flatMap((g) => (g.ok ? g.value.arrivals : []));
        if (fresh.length > 0) {
          held.current = mergeArrivals(held.current, fresh);
          setArrivals(held.current);
        }
      } while (again.current);
    } finally {
      reading.current = false;
    }
  }, []);

  // The catch-up: on connect, and again on every reconnect.
  useEffect(() => {
    if (connected) void read();
  }, [connected, read]);

  // A live arrival, or another device's "seen".
  useEffect(() => {
    const fresh = events.filter((e) => !processed.current.has(e));
    if (fresh.length === 0) return;
    fresh.forEach((e) => processed.current.add(e));
    const known = new Set(held.current.map((a) => a.id));
    const seen = fresh.map((e) => e.data as ArrivalData).filter((d) => d.seen === true);
    const seenElsewhere = new Set(seen.filter((d) => known.has(d.id)).map((d) => d.id));
    if (seenElsewhere.size > 0) {
      held.current = withSeen(held.current, seenElsewhere);
      setArrivals(held.current);
    }
    if (fresh.some((e) => (e.data as ArrivalData).seen !== true && !known.has((e.data as ArrivalData).id))) void read();
  }, [events, read]);

  const markSeen = useCallback(async (ids: readonly string[]) => {
    const unseenIds = [...new Set(ids)].filter((id) => !marking.current.has(id) && held.current.some((a) => a.id === id && !a.seen));
    if (unseenIds.length === 0) return;
    unseenIds.forEach((id) => marking.current.add(id));
    try {
      for (let i = 0; i < unseenIds.length; i += MAX_SEEN_IDS) {
        const batch = unseenIds.slice(i, i + MAX_SEEN_IDS);
        const { secret: s, clientOptions: o } = access.current;
        const out = await markArrivalsSeen(batch, s, o);
        if (!out.ok) continue; // it stays unread, and the next arrival or reconnect reads it again
        held.current = withSeen(held.current, new Set(batch));
        setArrivals(held.current);
        remember(batch[batch.length - 1]);
      }
    } finally {
      unseenIds.forEach((id) => marking.current.delete(id));
    }
  }, []);

  return { arrivals, unseen: unseenCount(arrivals), markSeen };
}
