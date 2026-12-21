// hooks/eventStreamRouting.ts
//
// The per-kind routing of `useEventStream.ts`'s frame handler, moved out of it
// unchanged (the 400-line cap): one envelope in, one reducer action out.

import type { Dispatch } from "react";
import type {
  ClientsData,
  ConversationData,
  DegradationData,
  EventEnvelope,
  EventKind,
  FeaturesData,
  MicData,
  ReplyData,
  StateData,
  TranscriptData,
  TurnData,
} from "../api/events";
import type { Action } from "./eventStreamReducer";

export function routeEnvelope(
  kind: EventKind,
  envelope: EventEnvelope<EventKind>,
  dispatch: Dispatch<Action>,
): void {
  switch (kind) {
    case "state":
      dispatch({ type: "state", envelope: envelope as EventEnvelope<"state">, data: envelope.data as StateData });
      break;
    case "mic":
      dispatch({ type: "mic", envelope: envelope as EventEnvelope<"mic">, data: envelope.data as MicData });
      break;
    case "turn":
      dispatch({ type: "turn", envelope: envelope as EventEnvelope<"turn">, data: envelope.data as TurnData });
      break;
    case "features":
      dispatch({
        type: "features",
        envelope: envelope as EventEnvelope<"features">,
        data: envelope.data as FeaturesData,
      });
      break;
    case "clients":
      dispatch({
        type: "clients",
        envelope: envelope as EventEnvelope<"clients">,
        data: envelope.data as ClientsData,
      });
      break;
    case "todo":
      dispatch({ type: "todo", envelope: envelope as EventEnvelope<"todo">, data: envelope.data });
      break;
    case "silence":
      dispatch({ type: "silence", envelope: envelope as EventEnvelope<"silence"> });
      break;
    case "mesh":
      dispatch({ type: "mesh", envelope: envelope as EventEnvelope<"mesh"> });
      break;
    case "stream":
      dispatch({ type: "stream", data: envelope.data as Record<string, unknown> });
      break;
    case "run":
      dispatch({ type: "run", envelope: envelope as EventEnvelope<"run"> });
      break;
    case "arrival":
      dispatch({ type: "arrival", envelope: envelope as EventEnvelope<"arrival"> });
      break;
    case "conversation":
      dispatch({
        type: "conversation",
        envelope: envelope as EventEnvelope<"conversation">,
        data: envelope.data as ConversationData,
      });
      break;
    case "transcript":
    case "reply":
      dispatch({
        type: "speech",
        envelope: envelope as EventEnvelope<"transcript" | "reply">,
        data: envelope.data as TranscriptData | ReplyData,
      });
      break;
    case "degradation":
      dispatch({
        type: "degradation",
        envelope: envelope as EventEnvelope<"degradation">,
        data: envelope.data as DegradationData,
      });
      break;
    case "heartbeat":
      // no data state to update beyond lastHeartbeatAtMs, set above
      break;
    default:
      break;
  }
}
