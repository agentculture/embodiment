// strip/stripSet.ts
//
// The still strip's data (D5 t23): what the page reads from `GET /api/context/points` and the
// set it hands the viewer. The daemon answers vectors, counts, `state`, `current`, `version`
// and each point's `order`, never text (embodiment/daemon/context_strip.py). The page keeps
// only the vectors, each point's order and the counts, and builds the viewer's in-memory set
// (embeddings-tumbler's data contract, schema version 1) from them and the constants below.
//
// The contract requires a `label` on every point and a model and provenance on the set. They
// are filled with the fixed constants of this one module, never with anything from the
// daemon's answer: every label is the empty string and `text_included` is false. (A proposed
// deviation for the owner: h51 read as "no text of the conversation reaches the viewer".)

/** The embedding role the daemon embeds the context with (its name, not an address). */
export const STRIP_MODEL = "gemma2-embed";
/** The contract's kind and schema version. */
export const STRIP_KIND = "embeddings-tumbler/data";
export const STRIP_SCHEMA_VERSION = 1;
/** Every point's label: the contract requires the field; it carries no text. */
export const STRIP_LABEL = "";
/** The provenance the contract requires on a replace. Fixed: nothing here is read. */
export const STRIP_PROVENANCE = Object.freeze({
  source: "gwen context",
  producer: "embodiment",
  synthetic: false,
  seed: null,
  limitations: Object.freeze([] as string[]),
  uncertain: Object.freeze([] as string[]),
});
/** The seed the strip fits its directions with: the same points draw the same picture. */
export const STRIP_SEED = 7;

/** The route's `state` values (context_strip.py). */
export const STATE_OFF = "off";
export const STATE_UPDATING = "updating";

/** What the page keeps of one answer: vectors, order and counts only. */
export interface StripPoints {
  state: string;
  current: boolean;
  version: string;
  dimensions: number;
  orders: number[];
  vectors: number[][];
}

/** The in-memory set the viewer's `update` takes. */
export interface StripSet {
  schema_version: number;
  kind: string;
  model: string;
  dimension: number;
  count: number;
  text_included: false;
  provenance: typeof STRIP_PROVENANCE;
  vectors: Float32Array;
  points: { id: string; label: string }[];
}

function rec(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function isCount(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 0;
}

function vectorOf(value: unknown, dimensions: number): number[] | null {
  if (!Array.isArray(value) || value.length !== dimensions) return null;
  return value.every((x) => typeof x === "number" && Number.isFinite(x)) ? (value as number[]) : null;
}

/** The answer's state, as a word the page knows, or null when the answer has no state. */
function stateOf(body: Record<string, unknown>): string | null {
  return typeof body.state === "string" ? body.state : null;
}

/** Read one answer of the points route. Only numbers, the state word and the version are
 *  kept; a point whose vector does not have the stated dimension, or whose order is not a
 *  count, is left out. Never throws; null for an answer of another shape. */
export function readPoints(body: unknown): StripPoints | null {
  const o = rec(body);
  const state = o ? stateOf(o) : null;
  if (!o || state === null) return null;
  const dimensions = isCount(o.dimensions) ? o.dimensions : 0;
  const orders: number[] = [];
  const vectors: number[][] = [];
  const seen = new Set<number>();
  for (const raw of Array.isArray(o.points) ? o.points : []) {
    const p = rec(raw);
    const vector = p ? vectorOf(p.vector, dimensions) : null;
    if (!p || !vector || !isCount(p.order) || seen.has(p.order)) continue;
    seen.add(p.order);
    orders.push(p.order);
    vectors.push(vector);
  }
  return {
    state,
    current: o.current === true,
    version: typeof o.version === "string" ? o.version : "",
    dimensions: vectors.length ? dimensions : 0,
    orders,
    vectors,
  };
}

/** The viewer's set for these points: ids from the order, empty labels, fixed provenance. */
export function toStripSet(points: StripPoints): StripSet {
  const count = points.vectors.length;
  const dimension = count ? points.dimensions : 1;
  const flat = new Float32Array(count * dimension);
  points.vectors.forEach((v, i) => flat.set(v, i * dimension));
  return {
    schema_version: STRIP_SCHEMA_VERSION,
    kind: STRIP_KIND,
    model: STRIP_MODEL,
    dimension,
    count,
    text_included: false,
    provenance: STRIP_PROVENANCE,
    vectors: flat,
    points: points.orders.map((order) => ({ id: String(order), label: STRIP_LABEL })),
  };
}

/** Each point's tone value: its order, so the strip colours old (cool) to new (warm). */
export function toneOf(points: StripPoints): Map<string, number> {
  return new Map(points.orders.map((order) => [String(order), order]));
}
