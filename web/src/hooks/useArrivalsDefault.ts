// hooks/useArrivalsDefault.ts
//
// Which conversation events that name none go to (owner decision, 2026-12-15). Read from the
// daemon on every (re)connect of the event stream, when `refreshKey` changes (a new arrival may
// have created the default; the conversation list was read again, as after "New conversation",
// which replaces a live default), and from the answer to the page's own change. Like TodosView and
// the Runs controls, nothing shows as changed before the daemon answered: while any change is
// out (two may overlap) `busy` is true and the default is the one the daemon last named; a refusal leaves it as it was
// and is kept in `error` (its declared code) until the next change.
import { useCallback, useEffect, useRef, useState } from "react";
import type { ArrivalsClientOptions, ArrivalsOutcome } from "../api/arrivals";
import {
  fetchArrivalsDefault,
  moveArrivalsDefault,
  moveArrivalsDefaultToLive,
  newArrivalsDefault,
  type ArrivalsDefault,
} from "../api/arrivalsDefault";

export interface UseArrivalsDefaultOptions {
  connected: boolean;
  secret?: string;
  /** Changes when the page should read the default again (the newest arrival's id, and the
   *  conversation list's own refresh key). */
  refreshKey?: string | number;
  clientOptions?: ArrivalsClientOptions;
}

export interface ArrivalsDefaultView {
  /** The default as the daemon last answered; null before its first answer. */
  current: ArrivalsDefault | null;
  busy: boolean;
  /** The code of the last refused change, or null. */
  error: string | null;
  /** Make this conversation the default; true when the daemon accepted it. */
  move: (conversationId: string) => Promise<boolean>;
  /** Make the live conversation ("Now") the default; true when the daemon accepted it. */
  moveLive: () => Promise<boolean>;
  /** Open a new conversation for events; true when the daemon accepted it. */
  create: () => Promise<boolean>;
}

export function useArrivalsDefault({
  connected,
  secret = "",
  refreshKey,
  clientOptions,
}: UseArrivalsDefaultOptions): ArrivalsDefaultView {
  const [current, setCurrent] = useState<ArrivalsDefault | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const access = useRef({ secret, clientOptions });
  access.current = { secret, clientOptions };
  // Only the newest request's answer is applied: a read sent before a change must not undo it.
  const latest = useRef(0);
  // Changes still out: `busy` holds until every one has answered, not only the first.
  const out = useRef(0);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const apply = useCallback((ticket: number, out: ArrivalsOutcome<ArrivalsDefault>): boolean => {
    if (!alive.current || ticket !== latest.current) return out.ok;
    if (out.ok) setCurrent(out.value);
    return out.ok;
  }, []);

  useEffect(() => {
    if (!connected) return;
    const ticket = ++latest.current;
    const { secret: s, clientOptions: o } = access.current;
    void fetchArrivalsDefault(s, o).then((out) => apply(ticket, out));
  }, [connected, refreshKey, secret, apply]);

  const change = useCallback(
    async (send: (s: string, o?: ArrivalsClientOptions) => Promise<ArrivalsOutcome<ArrivalsDefault>>) => {
      const ticket = ++latest.current;
      out.current += 1;
      setBusy(true);
      setError(null);
      const { secret: s, clientOptions: o } = access.current;
      const answer = await send(s, o);
      out.current -= 1;
      if (!alive.current) return answer.ok;
      if (out.current === 0) setBusy(false);
      if (!answer.ok) setError(answer.code);
      return apply(ticket, answer);
    },
    [apply],
  );

  const move = useCallback((id: string) => change((s, o) => moveArrivalsDefault(id, s, o)), [change]);
  const moveLive = useCallback(() => change((s, o) => moveArrivalsDefaultToLive(s, o)), [change]);
  const create = useCallback(() => change((s, o) => newArrivalsDefault(s, o)), [change]);
  return { current, busy, error, move, moveLive, create };
}
