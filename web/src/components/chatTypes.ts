// chatTypes.ts
//
// Chat's props and meta state and the model-unavailable code, moved out of Chat.tsx unchanged (the 400-line cap).

import type { ReactNode } from "react";
import type { EventEnvelope } from "../api/events";
import type { ChatClientOptions, ChatSource } from "../api/chat";
import type { LiveMap } from "../api/liveText";
import type { ConversationSettings } from "../api/models";

export interface ChatProps {
  /** Install secret the page already holds; sent whenever present (Access replaces it on the public Host). */
  secret?: string;
  /** Reply events from the event stream (kind "reply"). */
  replyEvents?: EventEnvelope<"transcript" | "reply">[];
  clientOptions?: ChatClientOptions;
  /** Speech-to-speech role the gateway advertises, if any; the page's Live control reports it. */
  s2sRole?: string;
  /** Called with a library citation's item id and anchor; never called for a source without item_id. */
  onOpenCitation?: (itemId: string, anchor: unknown) => void;
  /** Shown while the thread is empty; `ask` sends a question as if typed. */
  emptyState?: (ask: (question: string) => void) => ReactNode;
  /** The realtime voice control, drawn beside the dock (not inside the input box). */
  live?: ReactNode;
  /** The text box's placeholder; a phone passes a shorter one. */
  placeholder?: string;
  /** The earlier conversation this chat continues (d5); questions go into it. */
  conversation?: string;
  /** That conversation's earlier turns, shown first (their sources were not kept). A turn
   *  marked `correction` is drawn as a line under the reply its `corrects` names by `turnRef`
   *  (D5, run-claim check). */
  initialTurns?: { role: "user" | "assistant"; text: string; correction?: string | null; turnRef?: string | null; corrects?: string | null }[];
  /** Speech events that may hold run-claim corrections (D5): each is drawn under the reply of
   *  this chat it names by reference (only this conversation's, when `conversation` is set). */
  corrections?: EventEnvelope<"transcript" | "reply">[];
  /** Called once per answer with the question it answered and its sources. */
  onAnswer?: (question: string, sources: ChatSource[]) => void;
  /** Start reading a cited library item aloud on this device (embodiment#107). */
  onReadAloud?: (itemId: string) => void;
  /** Persona, model (a role name) and language chosen for this conversation; sent with every turn. */
  settings?: ConversationSettings;
  /** The settings row under the dock. `unavailable` names the role that could not answer, else null. */
  meta?: (state: ChatMetaState) => ReactNode;
  /** How often a still-running answer is asked for (GET /api/chat/{id}). */
  pollMs?: number;
  /** Streamed text by request id (d5): shown while a question of this chat is answered. */
  liveText?: LiveMap;
  /**
   * The arrival entries of this conversation (D5 t21): list items drawn in the thread after
   * the turns and before the "answering" row, so one shows while a reply streams. They are
   * not Chat's own state: an arrival never takes the conversation or waits for a turn.
   */
  entries?: { count: number; list: ReactNode };
}

export interface ChatMetaState {
  unavailable: string | null;
  /** Ask the last question again (with the settings as they are now). */
  retry: () => void;
}

/** The chat code the daemon answers with when the chosen reply model is not ready. */
export const MODEL_UNAVAILABLE = "app-text-model-unavailable";
