// The still strip's data (D5 t23, h51 as the proposed deviation reads it): the page keeps
// vectors, order and counts of the daemon's answer, and hands the viewer a set in which every
// label is empty and no string comes from that answer.
import { describe, expect, it } from "vitest";
import {
  STRIP_KIND,
  STRIP_LABEL,
  STRIP_MODEL,
  STRIP_PROVENANCE,
  readPoints,
  toStripSet,
  toneOf,
} from "./stripSet";
import { realViewer } from "./realViewer.testkit";

const MARKER = "ZEBRA-MARKER-7731";

/** An answer of the route with a marker planted in every string a daemon could send. */
function answer(extra: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    state: "ready",
    current: true,
    version: `${MARKER}-version`,
    dimensions: 3,
    max_points: 48,
    truncated: false,
    pending: 0,
    failure: null,
    text: MARKER,
    points: [
      { order: 0, size: 2, vector: [1, 0, 0], label: MARKER, id: MARKER, text: MARKER },
      { order: 1, size: 1, vector: [0, 1, 0], group: MARKER, metadata: { note: MARKER } },
      { order: 2, size: 1, vector: [0, 0.5, 0.5] },
    ],
    ...extra,
  };
}

function strings(value: unknown, out: string[] = []): string[] {
  if (typeof value === "string") out.push(value);
  else if (Array.isArray(value)) value.forEach((v) => strings(v, out));
  else if (value && typeof value === "object" && !(value instanceof Float32Array)) {
    Object.values(value).forEach((v) => strings(v, out));
  }
  return out;
}

describe("readPoints keeps vectors, order and counts only", () => {
  it("keeps each point's order and vector", () => {
    const points = readPoints(answer());
    expect(points?.orders).toEqual([0, 1, 2]);
    expect(points?.vectors).toEqual([
      [1, 0, 0],
      [0, 1, 0],
      [0, 0.5, 0.5],
    ]);
    expect(points?.dimensions).toBe(3);
  });

  it("keeps nothing else of a point", () => {
    const points = readPoints(answer());
    expect(Object.keys(points ?? {}).sort()).toEqual(
      ["current", "dimensions", "orders", "state", "vectors", "version"].sort(),
    );
    expect(JSON.stringify(points?.vectors)).not.toContain(MARKER);
    expect(JSON.stringify(points?.orders)).not.toContain(MARKER);
  });

  it("leaves out a point whose vector or order is not the stated shape", () => {
    const points = readPoints(
      answer({
        points: [
          { order: 0, vector: [1, 0] },
          { order: "1", vector: [1, 0, 0] },
          { order: 2, vector: [1, "x", 0] },
          { order: 3, vector: [1, 0, 0] },
          { order: 3, vector: [0, 1, 0] },
          null,
        ],
      }),
    );
    expect(points?.orders).toEqual([3]);
  });

  it("is null for an answer of another shape", () => {
    expect(readPoints(null)).toBeNull();
    expect(readPoints([])).toBeNull();
    expect(readPoints({ points: [] })).toBeNull();
  });

  it("reads the off answer as off with no points", () => {
    const points = readPoints({ state: "off", current: true, version: "", points: [] });
    expect(points?.state).toBe("off");
    expect(points?.orders).toEqual([]);
  });
});

describe("toStripSet: the viewer's set has no text of the conversation", () => {
  const set = toStripSet(readPoints(answer())!);

  it("gives every point an empty label and an id from its order", () => {
    expect(set.points).toEqual([
      { id: "0", label: STRIP_LABEL },
      { id: "1", label: STRIP_LABEL },
      { id: "2", label: STRIP_LABEL },
    ]);
    for (const p of set.points) expect(p.label).toBe("");
  });

  it("carries no string from the daemon's answer", () => {
    expect(JSON.stringify({ ...set, vectors: null })).not.toContain(MARKER);
    const allowed = new Set<string>([
      STRIP_KIND,
      STRIP_MODEL,
      STRIP_LABEL,
      STRIP_PROVENANCE.source,
      STRIP_PROVENANCE.producer,
      "0",
      "1",
      "2",
    ]);
    for (const s of strings(set)) expect(allowed.has(s), s).toBe(true);
  });

  it("has exactly the contract's fields, no group and no metadata", () => {
    expect(Object.keys(set).sort()).toEqual(
      [
        "count",
        "dimension",
        "kind",
        "model",
        "points",
        "provenance",
        "schema_version",
        "text_included",
        "vectors",
      ].sort(),
    );
    expect(set.text_included).toBe(false);
    expect(set.provenance).not.toHaveProperty("endpoint");
  });

  it("holds the vectors row after row", () => {
    expect(Array.from(set.vectors)).toEqual([1, 0, 0, 0, 1, 0, 0, 0.5, 0.5]);
    expect(set.count).toBe(3);
    expect(set.dimension).toBe(3);
  });

  it("tones each point by its order, old to new", () => {
    expect([...toneOf(readPoints(answer())!)]).toEqual([
      ["0", 0],
      ["1", 1],
      ["2", 2],
    ]);
  });
});

describe("the released viewer accepts the set (embeddings-tumbler 0.15.0, the real file)", () => {
  it("validates a set of points", () => {
    const api = realViewer();
    const result = api._internal.contract.validate(toStripSet(readPoints(answer())!), null);
    expect(result.ok, JSON.stringify(result)).toBe(true);
  });

  it("validates the empty context", () => {
    const api = realViewer();
    const empty = toStripSet(readPoints({ state: "empty", version: "", points: [] })!);
    expect(api._internal.contract.validate(empty, null).ok).toBe(true);
  });
});
