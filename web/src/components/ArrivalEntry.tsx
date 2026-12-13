// components/ArrivalEntry.tsx
//
// An arrival as an entry in its conversation (D5 t21; design: docs/d5/design/Arrivals.dc.html
// for the legend and the entry, PhoneChat.dc.html for where it sits). A dot and one word say
// what happened; an arrival the operator has not seen has the strong border and is read aloud
// as unread; the words it carried are a quotation.
//
// UNTRUSTED TEXT, as in MeshCards: the arrival's text, source and kind come from outside (a
// workflow's event, a run's own words). They are JSX text nodes only, in a blockquote or a
// span with dir="auto" (so Hebrew aligns and runs right to left), never markup, never a link.
// The labels we write stay outside the dir="auto" spans. No colour here is a state colour:
// the dot alone carries it (app.css).
import { useEffect, useRef, useState } from "react";
import {
  arrivalState,
  arrivalTime,
  arrivalTitle,
  shortRunId,
  type Arrival,
  type StateId,
} from "../api/arrivals";
import { StateDot } from "./StateDot";

/** The legend states an entry's dot or its queued line can show (Running is a run's, in the runs view). */
export const ARRIVAL_ENTRY_STATES: readonly StateId[] = ["waiting", "done", "failed", "unread", "queued", "quiet"];

/** How long an entry must stand in view before the operator is taken to have seen it. */
export const SEEN_AFTER_MS = 1200;

export interface ArrivalEntryProps {
  arrival: Arrival;
  /** Epoch seconds, for "3 min"; defaults to the real clock. */
  now?: number;
  /** Called once the entry has stood in view (page visible) for SEEN_AFTER_MS, while unseen. */
  onSeen?: (id: string) => void;
  /** A run's arrival opens that run in the Runs view. */
  onOpenRun?: (runId: string) => void;
}

function usePageVisible(): boolean {
  const [visible, setVisible] = useState(() => typeof document === "undefined" || document.visibilityState !== "hidden");
  useEffect(() => {
    const on = () => setVisible(document.visibilityState !== "hidden");
    document.addEventListener("visibilitychange", on);
    return () => document.removeEventListener("visibilitychange", on);
  }, []);
  return visible;
}

/** True once `ref` has been in view; false again when it leaves. Without IntersectionObserver
 *  (an old browser, a test) the element counts as in view. */
function useInView(ref: React.RefObject<Element>): boolean {
  const [inView, setInView] = useState(() => typeof IntersectionObserver === "undefined");
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof IntersectionObserver === "undefined") return;
    const io = new IntersectionObserver((entries) => {
      for (const e of entries) setInView(e.isIntersecting && e.intersectionRatio >= 0.5);
    }, { threshold: [0, 0.5, 1] });
    io.observe(el);
    return () => io.disconnect();
  }, [ref]);
  return inView;
}

export function ArrivalEntry({ arrival, now, onSeen, onOpenRun }: ArrivalEntryProps) {
  const ref = useRef<HTMLElement>(null);
  const seenCb = useRef(onSeen);
  seenCb.current = onSeen;
  const inView = useInView(ref);
  const pageVisible = usePageVisible();
  const watching = !arrival.seen && inView && pageVisible && onSeen !== undefined;
  useEffect(() => {
    if (!watching) return;
    const timer = setTimeout(() => seenCb.current?.(arrival.id), SEEN_AFTER_MS);
    return () => clearTimeout(timer);
  }, [watching, arrival.id]);

  const state = arrivalState(arrival);
  const title = arrivalTitle(arrival);
  const clock = now ?? Date.now() / 1000;
  return (
    <section
      ref={ref}
      className="arrival"
      aria-label={`Arrival: ${title.untrusted ? "event" : title.text}`}
      data-state={state}
      data-level={arrival.level}
      data-unread={arrival.seen ? undefined : "true"}
      data-untrusted="true"
    >
      <div className="arrival__head">
        <StateDot state={state} />
        {title.untrusted ? <b dir="auto">{title.text}</b> : <b>{title.text}</b>}
        {arrival.runId && <span className="arrival__id">{shortRunId(arrival.runId)}</span>}
        {arrival.source && (
          <span className="arrival__source" dir="auto">
            {arrival.source}
          </span>
        )}
        {!arrival.seen && <span className="sr-only">unread</span>}
        <span className="arrival__time">{arrivalTime(arrival.at, clock)}</span>
        {arrival.runId && onOpenRun && (
          <button
            type="button"
            className="arrival__open"
            aria-label={`Open run ${shortRunId(arrival.runId)}`}
            onClick={() => onOpenRun(arrival.runId as string)}
          >
            Open
          </button>
        )}
      </div>
      {arrival.text && <blockquote dir="auto">{arrival.text}</blockquote>}
      {arrival.entered === false && (
        <div className="arrival__queued">
          <StateDot state="queued" showWord />
        </div>
      )}
    </section>
  );
}

export interface ArrivalEntriesProps {
  arrivals: readonly Arrival[];
  now?: number;
  onSeen?: (id: string) => void;
  onOpenRun?: (runId: string) => void;
}

/** The entries of one conversation as list items, for the thread's `ol` (Chat's `entries`). */
export function ArrivalEntries({ arrivals, now, onSeen, onOpenRun }: ArrivalEntriesProps) {
  return (
    <>
      {arrivals.map((a) => (
        <li key={a.id} className="turn turn--arrival" data-role="arrival">
          <ArrivalEntry arrival={a} now={now} onSeen={onSeen} onOpenRun={onOpenRun} />
        </li>
      ))}
    </>
  );
}
