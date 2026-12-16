// api/corrections.ts
//
// The run-claim check's correction (D5; embodiment/runs/claims.py): after a reply that claimed
// a run action no tool performed, Gwen's fixed correction is published as a `reply` event with
// `correction: "run-claim"` and written to the transcript as her row with the same field. The
// page draws it as a quiet line under the reply it corrects, never as an answer of its own.
// It names that reply by reference (`corrects`, the reply's `turn_ref`, minted by the daemon
// for each operator turn and unique across restarts), never by its place or its serial: the
// operator may have spoken again before the decision came, and serials and sequence numbers
// begin again when the daemon restarts. A correction that names no reply shown is not drawn.
import type { EventEnvelope } from "./events";

export const CORRECTION_FIELD = "correction";
export const CORRECTION_RUN_CLAIM = "run-claim";
export const CORRECTS_FIELD = "corrects";
export const TURN_REF_FIELD = "turn_ref";

type Speech = EventEnvelope<"transcript" | "reply">;

export interface Correction {
  /** The event itself: what the chat remembers as drawn (envelopes, never sequence numbers). */
  envelope: Speech;
  text: string;
  /** The `turn_ref` of the reply it corrects. */
  corrects: string;
  conversation: string;
}

/** A turn reference as the page reads one: a non-empty string, else null. */
export function refOf(value: unknown): string | null {
  return typeof value === "string" && value ? value : null;
}

/** Whether *ev* is a correction (a `reply` carrying the run-claim marker). */
export function isCorrection(ev: Speech): boolean {
  return ev.kind === "reply" && ev.data[CORRECTION_FIELD] === CORRECTION_RUN_CLAIM;
}

/**
 * The typed turns' corrections among *events*: those of *conversation* when one is named
 * (an earlier conversation's chat), any otherwise (the live chat). A spoken correction is not
 * here: the voice transcript draws it ({@link spokenLines}).
 */
export function typedCorrections(events: Speech[], conversation?: string): Correction[] {
  const out: Correction[] = [];
  for (const ev of events) {
    if (!isCorrection(ev) || ev.data.typed !== true) continue;
    const corrects = refOf(ev.data[CORRECTS_FIELD]);
    if (corrects === null) continue;
    const of = String(ev.data.conversation ?? "");
    if (conversation !== undefined && of !== conversation) continue;
    out.push({ envelope: ev, text: String(ev.data.text ?? ""), corrects, conversation: of });
  }
  return out;
}

/**
 * The voice transcript's lines in order, each spoken correction moved to the end of the turn
 * it names: the operator's words whose `turn_ref` it names, and the replies after them up to
 * the operator's next words. A correction naming no turn shown is left out.
 */
export function spokenLines(entries: Speech[]): Speech[] {
  const fixes = new Map<string, Speech[]>();
  for (const ev of entries) {
    const ref = isCorrection(ev) ? refOf(ev.data[CORRECTS_FIELD]) : null;
    if (ref !== null) fixes.set(ref, [...(fixes.get(ref) ?? []), ev]);
  }
  const out: Speech[] = [];
  let open: Speech[] = [];
  for (const ev of entries) {
    if (isCorrection(ev)) continue;
    if (ev.kind === "transcript" && ev.data.role === "user") {
      out.push(...open);
      const ref = refOf(ev.data[TURN_REF_FIELD]);
      open = ref !== null ? (fixes.get(ref) ?? []) : [];
    }
    out.push(ev);
  }
  out.push(...open);
  return out;
}
