// api/arrivals.ts
//
// What reached Gwen without the operator speaking (D5 t21): the arrivals read and the
// mark-seen route of `embodiment/http/run_routes.py`, and the pure functions the page
// folds them with.
//
//   GET  /api/arrivals?after=<id>&since=<epoch>&unseen=0|1
//        -> {"ok", "arrivals": [...], "unseen", "after_found"}   (oldest first)
//   POST /api/arrivals/seen {"ids": [...]} -> {"ok", "changed", "unseen"}
//
// An arrival's `text`, `source` and `kind` come from OUTSIDE (a workflow's event, a run's
// own words): they are data. Nothing here interprets them; the components render them as
// text nodes only. The bus `arrival` event carries no text, so the page reads the text from
// the read above.

export type ArrivalLevel = "quiet" | "normal" | "urgent";
export type ArrivalOrigin = "relay" | "run";

export interface Arrival {
  id: string;
  level: ArrivalLevel;
  /** The kind of the event, or of the run's change (`question`, `done`, `failed`, ...). Untrusted. */
  kind: string | null;
  /** Where it came from. Untrusted. */
  source: string;
  origin: ArrivalOrigin;
  /** The conversation it belongs to, or null for the live one. */
  conversationId: string | null;
  runId: string | null;
  /** The words it carried. Untrusted. */
  text: string;
  /** When it happened, epoch seconds. */
  at: number;
  /** When Gwen received it, epoch seconds: the order the list is kept in. */
  receivedAt: number;
  seen: boolean;
  /** The run is no longer in the core. */
  gone: boolean;
  /** Gwen has read it into a completion. Not in the read today (see ArrivalEntry's queued line). */
  entered?: boolean;
}

export type ArrivalsOutcome<T> = { ok: true; value: T } | { ok: false; code: string };

export interface ArrivalsClientOptions {
  basePath?: string;
  fetchFn?: typeof fetch;
}

export interface ArrivalsRead {
  arrivals: Arrival[];
  /** The count of unseen arrivals the daemon holds. */
  unseen: number;
  /** False when the `after` id is no longer kept: then every kept arrival came back. */
  afterFound: boolean;
}

export interface ArrivalsQuery {
  after?: string;
  since?: number;
  unseen?: boolean;
}

/** The most arrivals one mark-seen call may name (`MAX_SEEN_IDS` on the server). */
export const MAX_SEEN_IDS = 200;
/** How many arrivals the page keeps (the daemon keeps 500). */
export const ARRIVALS_KEPT = 500;

const LEVELS: readonly string[] = ["quiet", "normal", "urgent"];
const FAILED_CODE = "unparseable-response";

const str = (v: unknown): string | null => (typeof v === "string" ? v : null);
const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);
const rec = (v: unknown): Record<string, unknown> | null =>
  v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;

/** One arrival as the daemon sends it, or null when it is not one. */
export function parseArrival(raw: unknown): Arrival | null {
  const o = rec(raw);
  const id = str(o?.id);
  const level = str(o?.level);
  if (!o || !id || !level || !LEVELS.includes(level)) return null;
  const receivedAt = num(o.received_at) ?? num(o.at) ?? 0;
  return {
    id,
    level: level as ArrivalLevel,
    kind: str(o.kind),
    source: str(o.source) ?? "",
    origin: o.origin === "run" ? "run" : "relay",
    conversationId: str(o.conversation_id),
    runId: str(o.run_id),
    text: str(o.text) ?? "",
    at: num(o.at) ?? receivedAt,
    receivedAt,
    seen: o.seen === true,
    gone: o.gone === true,
    ...(typeof o.entered === "boolean" ? { entered: o.entered } : {}),
  };
}

function codeOf(body: unknown): string {
  const o = rec(body);
  return str(o?.code) ?? str(rec(o?.error)?.code) ?? FAILED_CODE;
}

/** One request to an arrivals route; never throws. Shared with api/arrivalsDefault.ts. */
export async function call(
  method: "GET" | "POST",
  path: string,
  secret: string,
  options: ArrivalsClientOptions,
  body?: unknown,
): Promise<ArrivalsOutcome<Record<string, unknown>>> {
  const headers: Record<string, string> = {};
  if (secret) headers.Authorization = `Bearer ${secret}`;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let response: Response;
  try {
    response = await (options.fetchFn ?? fetch)(`${options.basePath ?? "/api"}${path}`, {
      method,
      headers,
      ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
    });
  } catch {
    return { ok: false, code: "network-error" };
  }
  let parsed: unknown;
  try {
    parsed = await response.json();
  } catch {
    parsed = undefined;
  }
  const o = rec(parsed);
  if (!response.ok) return { ok: false, code: codeOf(o) };
  return o && o.ok === true ? { ok: true, value: o } : { ok: false, code: FAILED_CODE };
}

function queryString(q: ArrivalsQuery): string {
  const parts: string[] = [];
  if (q.after !== undefined) parts.push(`after=${encodeURIComponent(q.after)}`);
  if (q.since !== undefined) parts.push(`since=${encodeURIComponent(String(q.since))}`);
  if (q.unseen) parts.push("unseen=1");
  return parts.length ? `?${parts.join("&")}` : "";
}

/** `GET /api/arrivals`: the arrivals after an id or a time, oldest first. Never throws. */
export async function fetchArrivals(
  secret: string,
  query: ArrivalsQuery = {},
  options: ArrivalsClientOptions = {},
): Promise<ArrivalsOutcome<ArrivalsRead>> {
  const out = await call("GET", `/arrivals${queryString(query)}`, secret, options);
  if (!out.ok) return out;
  const list = out.value.arrivals;
  if (!Array.isArray(list)) return { ok: false, code: FAILED_CODE };
  return {
    ok: true,
    value: {
      arrivals: list.map(parseArrival).filter((a): a is Arrival => a !== null),
      unseen: num(out.value.unseen) ?? 0,
      afterFound: out.value.after_found !== false,
    },
  };
}

/** `POST /api/arrivals/seen`: mark arrivals seen (at most MAX_SEEN_IDS). Never throws. */
export async function markArrivalsSeen(
  ids: readonly string[],
  secret: string,
  options: ArrivalsClientOptions = {},
): Promise<ArrivalsOutcome<{ changed: number; unseen: number }>> {
  if (ids.length === 0 || ids.length > MAX_SEEN_IDS) return { ok: false, code: "http-bad-request" };
  const out = await call("POST", "/arrivals/seen", secret, options, { ids });
  if (!out.ok) return out;
  return { ok: true, value: { changed: num(out.value.changed) ?? 0, unseen: num(out.value.unseen) ?? 0 } };
}

// ---- folding ------------------------------------------------------------------------

/** The arrivals of `prev` and `incoming` by id (incoming wins: the daemon is the record,
 *  except that a read never un-sets seen), oldest first, the newest ARRIVALS_KEPT kept. */
export function mergeArrivals(prev: readonly Arrival[], incoming: readonly Arrival[]): Arrival[] {
  const byId = new Map<string, Arrival>();
  for (const a of prev) byId.set(a.id, a);
  // The daemon's copy wins, except that a read never un-sets "seen" (review of PR 133, S9):
  // the daemon never un-sets it, so an unseen copy is an older read answering late.
  for (const a of incoming) byId.set(a.id, byId.get(a.id)?.seen && !a.seen ? { ...a, seen: true } : a);
  const all = [...byId.values()].sort((x, y) => x.receivedAt - y.receivedAt || (x.id < y.id ? -1 : 1));
  return all.length > ARRIVALS_KEPT ? all.slice(-ARRIVALS_KEPT) : all;
}

/** The id of the newest arrival, "" for none: a key that changes with every new arrival, also
 *  once the list holds ARRIVALS_KEPT and its length no longer does. */
export function newestArrivalId(list: readonly Arrival[]): string {
  return list.length > 0 ? list[list.length - 1].id : "";
}

/** The same list with those ids marked seen; the same array when nothing changed. */
export function withSeen(list: readonly Arrival[], ids: ReadonlySet<string>): Arrival[] {
  if (!list.some((a) => ids.has(a.id) && !a.seen)) return list as Arrival[];
  return list.map((a) => (ids.has(a.id) && !a.seen ? { ...a, seen: true } : a));
}

export function unseenCount(list: readonly Arrival[]): number {
  return list.filter((a) => !a.seen).length;
}

/**
 * The arrivals that belong in one conversation's thread. `conversationId` is the
 * conversation shown; for the live thread pass null with `liveId`, the id of the
 * live conversation when known: an arrival with no conversation is the live one's.
 */
export function arrivalsFor(
  list: readonly Arrival[],
  conversationId: string | null,
  liveId: string | null = null,
): Arrival[] {
  return list.filter((a) =>
    conversationId === null
      ? a.conversationId === null || a.conversationId === liveId
      : a.conversationId === conversationId,
  );
}

/** Unseen arrivals per conversation id (null: those with no conversation). */
export function unreadByConversation(list: readonly Arrival[]): Map<string | null, number> {
  const out = new Map<string | null, number>();
  for (const a of list) if (!a.seen) out.set(a.conversationId, (out.get(a.conversationId) ?? 0) + 1);
  return out;
}

// ---- the legend ---------------------------------------------------------------------

/** The legend of docs/d5/design/Arrivals.dc.html: each state is one word with a dot. */
export const STATE_WORDS = {
  waiting: "Waiting",
  running: "Running",
  done: "Done",
  failed: "Failed",
  stopped: "Stopped",
  unread: "Unread",
  queued: "Queued",
  quiet: "Quiet",
} as const;

export type StateId = keyof typeof STATE_WORDS;

/** What an arrival's dot says. A run's own words decide first; an event a workflow relayed
 *  says nothing of how it went, so it is Unread until seen and Quiet after (and always Quiet
 *  at the quiet level). */
export function arrivalState(a: Arrival): StateId {
  if (a.origin === "run") {
    if (a.gone) return "quiet";
    if (a.kind === "question") return "waiting";
    if (a.kind === "done") return "done";
    if (a.kind === "failed") return "failed";
    if (a.kind === "cancelled") return "quiet";
  }
  return !a.seen && a.level !== "quiet" ? "unread" : "quiet";
}

const RUN_TITLES: Record<string, string> = {
  question: "Question",
  done: "Done",
  failed: "Failed",
  cancelled: "Stopped",
};

/** The entry's title: a run's change is named by us; a relayed event by its own kind. */
export function arrivalTitle(a: Arrival): { text: string; untrusted: boolean } {
  if (a.origin === "run") {
    if (a.gone) return { text: "Gone", untrusted: false };
    return { text: RUN_TITLES[a.kind ?? ""] ?? "Run", untrusted: false };
  }
  return a.kind ? { text: a.kind, untrusted: true } : { text: "Event", untrusted: false };
}

/** A run's id as the page shows it: its last four characters (the design's `c41e`). */
export function shortRunId(runId: string): string {
  return runId.slice(-4);
}

/** "now", "3 min", or the clock time, from epoch seconds. */
export function arrivalTime(at: number, now: number): string {
  const age = Math.max(0, now - at);
  if (age < 60) return "now";
  if (age < 3600) return `${Math.floor(age / 60)} min`;
  return new Date(at * 1000).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
}
