// chatMessages.tsx
//
// The message model, history mapping and the reasoning and live panels, moved out of Chat.tsx unchanged (the 400-line cap).

import type { ChatSource } from "../api/chat";
import { liveReasoning, type LiveView } from "../api/liveText";
import type { PendingChat } from "../api/pendingChats";
import type { ChatProps } from "./chatTypes";

export interface Message {
  key: string;
  role: "user" | "assistant";
  text: string;
  sources: ChatSource[];
  followUp?: boolean;
  /** The code of the fixed text that stood in for the model's answer, if any. */
  fallback?: string | null;
  /** Reveal word by word (a fresh answer, motion allowed). */
  reveal?: boolean;
  /** Still running past the request's own clock: the request id it is fetched by. */
  waiting?: string;
  /** A note in place of an answer (the turn refused, or the answer was lost). */
  note?: string;
  /** The reasoning that streamed while it was answered (d5), shown folded. */
  reasoning?: string;
  /** The turn ended in chosen silence: a quiet mark stands where the reply would be. */
  silent?: boolean;
  /** The turn's reference, by which a run-claim correction names this reply (D5). */
  turnRef?: string;
  /** The run-claim check's correction, drawn as a quiet line under the reply (D5). */
  correction?: string;
}

/** Earlier turns as messages; a correction row becomes a line under the reply it names by
 *  reference (D5), wherever its row stands; one naming no reply here is not drawn. */
export function historyMessages(turns: NonNullable<ChatProps["initialTurns"]>): Message[] {
  const out: Message[] = [];
  turns.forEach((t, i) => {
    if (t.correction) return;
    out.push({ key: `h-${i}`, role: t.role, text: t.text, sources: [], turnRef: t.turnRef ?? undefined });
  });
  for (const t of turns) {
    if (!t.correction || !t.corrects) continue;
    const at = out.findIndex((m) => m.role === "assistant" && m.turnRef === t.corrects);
    if (at >= 0) out[at] = { ...out[at], correction: t.text };
  }
  return out;
}

/** The reasoning that streamed while a turn was answered, folded. */
export function Reasoning({ text }: { text?: string }) {
  if (!text) return null;
  return (
    <details className="answer-reasoning">
      <summary>Reasoning</summary>
      <p dir="auto">{text}</p>
    </details>
  );
}

/** What has streamed so far for one request: reasoning muted, then the answer. Text only. */
export function LivePanel({ view }: { view: LiveView | undefined }) {
  const reasoning = liveReasoning(view);
  if (!reasoning && !view?.content) return null;
  return (
    <div className="livetext" aria-live="off">
      {reasoning && (
        <p className="livetext__reasoning" dir="auto">
          {reasoning}
        </p>
      )}
      {view?.content && (
        <p className="livetext__answer" dir="auto">
          {view.content}
        </p>
      )}
    </div>
  );
}

/** The chat this pending question belongs to: its conversation, or the live one. */
export const sameConversation = (p: PendingChat, conversation: string | undefined) =>
  p.conversation === (conversation ?? null);

/** True when the history already holds *question* followed by an answer. */
export function answeredIn(turns: { role: string; text: string }[], question: string): boolean {
  return turns.some((t, i) => t.role === "user" && t.text === question && turns[i + 1]?.role === "assistant");
}
