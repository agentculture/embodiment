// hooks/eventStreamReducer.ts
//
// The state, actions and reducer of `useEventStream.ts`, moved out of it
// unchanged (the 400-line cap). `useEventStream.ts` re-exports the limits.

import { applyStream, type LiveMap } from "../api/liveText";
import type {
  ClientsData,
  ConversationData,
  EventEnvelopeData,
  DegradationData,
  EventEnvelope,
  FeaturesData,
  MicData,
  ReplyData,
  StateData,
  TranscriptData,
  TurnData,
} from "../api/events";

/** How many speech-log / degradation-log entries to keep. Chosen, not
 *  measured — a round number generous enough for a single sitting, bounded
 *  so a long-running daemon cannot grow the tab's memory without limit
 *  (lesson 3: a bounded buffer, never an unbounded one). */
export const TRANSCRIPT_LOG_LIMIT = 500;
export const DEGRADATION_LOG_LIMIT = 200;

export interface DataState {
  state: EventEnvelope<"state"> | null;
  mic: EventEnvelope<"mic"> | null;
  turn: EventEnvelope<"turn"> | null;
  features: EventEnvelope<"features"> | null;
  clients: EventEnvelope<"clients"> | null;
  /** The last conversation that settled (d7), or null before the first. */
  conversation: EventEnvelope<"conversation"> | null;
  todo: EventEnvelope<"todo"> | null;
  silence: EventEnvelope<"silence"> | null;
  mesh: EventEnvelope<"mesh">[];
  runs: EventEnvelope<"run">[];
  arrivals: EventEnvelope<"arrival">[];
  liveText: LiveMap;
  transcript: EventEnvelope<"transcript" | "reply">[];
  degradations: EventEnvelope<"degradation">[];
  droppedFrames: number;
  recallStatusMode: string | null;
  recallConfiguredMode: string | null;
  s2sRole: string | null;
  /** The device ear's same-origin route when device voice is on (d8), else null. */
  deviceEarPath: string | null;
}

export const INITIAL_DATA: DataState = {
  state: null,
  mic: null,
  turn: null,
  features: null,
  clients: null,
  conversation: null,
  todo: null,
  silence: null,
  mesh: [],
  runs: [],
  arrivals: [],
  liveText: {},
  transcript: [],
  degradations: [],
  droppedFrames: 0,
  recallStatusMode: null,
  recallConfiguredMode: null,
  s2sRole: null,
  deviceEarPath: null,
};

export type Action =
  | { type: "state"; envelope: EventEnvelope<"state">; data: StateData }
  | { type: "mic"; envelope: EventEnvelope<"mic">; data: MicData }
  | { type: "turn"; envelope: EventEnvelope<"turn">; data: TurnData }
  | { type: "features"; envelope: EventEnvelope<"features">; data: FeaturesData }
  | { type: "clients"; envelope: EventEnvelope<"clients">; data: ClientsData }
  | { type: "conversation"; envelope: EventEnvelope<"conversation">; data: ConversationData }
  | { type: "todo"; envelope: EventEnvelope<"todo">; data: EventEnvelopeData }
  | { type: "silence"; envelope: EventEnvelope<"silence"> }
  | { type: "mesh"; envelope: EventEnvelope<"mesh"> }
  | { type: "stream"; data: Record<string, unknown> }
  | { type: "run"; envelope: EventEnvelope<"run"> }
  | { type: "arrival"; envelope: EventEnvelope<"arrival"> }
  | { type: "speech"; envelope: EventEnvelope<"transcript" | "reply">; data: TranscriptData | ReplyData }
  | { type: "degradation"; envelope: EventEnvelope<"degradation">; data: DegradationData }
  | { type: "dropped" }
  | { type: "recallStatusMode"; mode: string | null; configuredMode: string | null; s2sRole: string | null; deviceEarPath?: string | null };

/** How many mesh events the page keeps: a long afternoon of asks and agent contacts. */
const MESH_EVENTS_KEPT = 200;

/** How many run and arrival events the page keeps, each. */
const RUN_EVENTS_KEPT = 200;

export function reducer(prev: DataState, action: Action): DataState {
  switch (action.type) {
    case "state":
      return { ...prev, state: action.envelope };
    case "mic":
      return { ...prev, mic: action.envelope };
    case "turn":
      return { ...prev, turn: action.envelope };
    case "features":
      return { ...prev, features: action.envelope };
    case "clients":
      return { ...prev, clients: action.envelope };
    case "conversation":
      return { ...prev, conversation: action.envelope };
    case "todo":
      return { ...prev, todo: action.envelope };
    case "silence":
      return { ...prev, silence: action.envelope };
    case "stream": {
      const liveText = applyStream(prev.liveText, action.data);
      return liveText === prev.liveText ? prev : { ...prev, liveText };
    }
    case "mesh": {
      const next = [...prev.mesh, action.envelope];
      return { ...prev, mesh: next.length > MESH_EVENTS_KEPT ? next.slice(-MESH_EVENTS_KEPT) : next };
    }
    case "run": {
      const next = [...prev.runs, action.envelope];
      return { ...prev, runs: next.length > RUN_EVENTS_KEPT ? next.slice(-RUN_EVENTS_KEPT) : next };
    }
    case "arrival": {
      const next = [...prev.arrivals, action.envelope];
      return { ...prev, arrivals: next.length > RUN_EVENTS_KEPT ? next.slice(-RUN_EVENTS_KEPT) : next };
    }
    case "speech": {
      const next = [...prev.transcript, action.envelope];
      const overflow = next.length - TRANSCRIPT_LOG_LIMIT;
      return { ...prev, transcript: overflow > 0 ? next.slice(overflow) : next };
    }
    case "degradation": {
      const next = [...prev.degradations, action.envelope];
      const overflow = next.length - DEGRADATION_LOG_LIMIT;
      return { ...prev, degradations: overflow > 0 ? next.slice(overflow) : next };
    }
    case "dropped":
      return { ...prev, droppedFrames: prev.droppedFrames + 1 };
    case "recallStatusMode":
      return {
        ...prev,
        recallStatusMode: action.mode,
        recallConfiguredMode: action.configuredMode,
        s2sRole: action.s2sRole,
        deviceEarPath: action.deviceEarPath ?? null,
      };
    default:
      return prev;
  }
}
