// api/arrivalsDefault.ts
//
// The one default conversation for events (owner decision, 2026-12-15: "1 default conversation
// by default, but side conversations allowed. Default conversation can change (Move to another
// one or create a new one)"). The guarded route of `embodiment/http/arrival_default_routes.py`:
//
//   GET  /api/arrivals/default                          -> {"ok", "conversation_id", "exists", "live"}
//   POST /api/arrivals/default {"conversation_id": id}  -> the same shape (move)
//   POST /api/arrivals/default {"new": true}            -> the same shape (a new conversation)
//   POST /api/arrivals/default {"live": true}           -> the same shape (move to the live
//                                                          conversation, which the daemon names)
//
// A refusal answers its declared code (`arrivals-default-missing` for a move to a conversation
// Gwen does not have). The page shows a default only from the daemon's answer.
import { call, type ArrivalsClientOptions, type ArrivalsOutcome } from "./arrivals";

export interface ArrivalsDefault {
  /** The default conversation's id, or null when there is none yet. */
  conversationId: string | null;
  /** Whether Gwen still has it (a deleted one is replaced by the next event). */
  exists: boolean;
  /** Whether the default is the daemon's live conversation ("Now"), whatever its id. */
  live: boolean;
}

const PATH = "/arrivals/default";
const UNPARSEABLE = "unparseable-response";

function parse(out: ArrivalsOutcome<Record<string, unknown>>): ArrivalsOutcome<ArrivalsDefault> {
  if (!out.ok) return out;
  const id = out.value.conversation_id;
  if (
    !(id === null || typeof id === "string") || typeof out.value.exists !== "boolean" ||
    typeof out.value.live !== "boolean"
  ) {
    return { ok: false, code: UNPARSEABLE };
  }
  return { ok: true, value: { conversationId: id, exists: out.value.exists, live: out.value.live } };
}

/** `GET /api/arrivals/default`. Never throws. */
export async function fetchArrivalsDefault(
  secret: string,
  options: ArrivalsClientOptions = {},
): Promise<ArrivalsOutcome<ArrivalsDefault>> {
  return parse(await call("GET", PATH, secret, options));
}

/** Move the default to a conversation Gwen has. Never throws. */
export async function moveArrivalsDefault(
  conversationId: string,
  secret: string,
  options: ArrivalsClientOptions = {},
): Promise<ArrivalsOutcome<ArrivalsDefault>> {
  return parse(await call("POST", PATH, secret, options, { conversation_id: conversationId }));
}

/** Open a new conversation for events; it becomes the default. Never throws. */
export async function newArrivalsDefault(
  secret: string,
  options: ArrivalsClientOptions = {},
): Promise<ArrivalsOutcome<ArrivalsDefault>> {
  return parse(await call("POST", PATH, secret, options, { new: true }));
}

/** Move the default to the daemon's live conversation, even one with no turn yet. Never throws. */
export async function moveArrivalsDefaultToLive(
  secret: string,
  options: ArrivalsClientOptions = {},
): Promise<ArrivalsOutcome<ArrivalsDefault>> {
  return parse(await call("POST", PATH, secret, options, { live: true }));
}
