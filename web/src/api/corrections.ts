// api/corrections.ts
//
// The run-claim check's correction (D5; embodiment/runs/claims.py): after a reply that claimed
// a run action no tool performed, Gwen's fixed correction is published as a `reply` event with
// `correction: "run-claim"` and written to the transcript as her row with the same field. The
// page draws it as a quiet line under the reply it follows, never as an answer of its own.
// A typed turn's correction names the turn's serial (`corrects_serial`), which is how the chat
// that asked it finds the reply; a spoken one is drawn in the voice transcript.
import type { EventEnvelope } from "./events";

export const CORRECTION_FIELD = "correction";
export const CORRECTION_RUN_CLAIM = "run-claim";
export const CORRECTS_SERIAL_FIELD = "corrects_serial";

export interface Correction {
  seq: number;
  text: string;
  serial: number;
}

type Speech = EventEnvelope<"transcript" | "reply">;

/** Whether *ev* is a correction (a `reply` carrying the run-claim marker). */
export function isCorrection(ev: Speech): boolean {
  return ev.kind === "reply" && ev.data[CORRECTION_FIELD] === CORRECTION_RUN_CLAIM;
}

/**
 * The typed turns' corrections among *events*: those of *conversation* when one is named
 * (an earlier conversation's chat), any otherwise (the live chat, which knows its replies by
 * serial). A spoken correction is not here: the voice transcript draws it.
 */
export function typedCorrections(events: Speech[], conversation?: string): Correction[] {
  const out: Correction[] = [];
  for (const ev of events) {
    if (!isCorrection(ev) || ev.data.typed !== true) continue;
    const serial = ev.data[CORRECTS_SERIAL_FIELD];
    if (typeof serial !== "number") continue;
    if (conversation !== undefined && ev.data.conversation !== conversation) continue;
    out.push({ seq: ev.seq, text: String(ev.data.text ?? ""), serial });
  }
  return out;
}
