import type { EventEnvelope } from "../api/events";
import { isCorrection, spokenLines } from "../api/corrections";
import { CorrectionLine } from "./CorrectionLine";

export interface TranscriptProps {
  entries: EventEnvelope<"transcript" | "reply">[];
}

/**
 * Hebrew is the spoken language (CLAUDE.md's "The realtime interface"
 * section): every line sets `dir="auto"` so the browser's bidi algorithm
 * picks the right direction per line from its own first strong character,
 * rather than forcing one document-wide direction that would misrender an
 * English status string next to a Hebrew transcript line.
 */
export function Transcript({ entries: all }: TranscriptProps) {
  // Typed turns are published with `typed: true` (daemon/app.py run_text_turn) and
  // the chat already shows them; this log is the room's spoken conversation only.
  // A spoken correction stands at the end of the turn it names (D5), never after a later one.
  const entries = spokenLines(all.filter((e) => e.data.typed !== true));
  if (entries.length === 0) {
    return <p className="transcript__empty">No speech yet.</p>;
  }
  return (
    <div className="transcript">
      {entries.map((entry, index) => {
        // A spoken reply's run-claim correction (D5): the quiet line under it, not a line of speech.
        if (isCorrection(entry)) return <CorrectionLine key={`correction-${index}-${entry.seq}`} text={String(entry.data.text ?? "")} />;
        const role = entry.kind === "reply" ? "assistant" : String(entry.data.role ?? "user");
        const text = String(entry.data.text ?? "");
        return (
          <div key={`${entry.kind}-${index}-${entry.seq}`} className="transcript__line" data-role={role}>
            <span className="transcript__who">{role === "assistant" ? "Gwen, spoken" : "Spoken"}</span>
            <span className="sr-only">{role}: </span>
            <p dir="auto">{text}</p>
          </div>
        );
      })}
    </div>
  );
}
