// Review of PR 133, finding S9: a read of arrivals never un-sets "seen". An older read that
// answers after a newer "seen" carries the arrival as unseen; the page keeps it seen.
import { describe, expect, it } from "vitest";
import { mergeArrivals, parseArrival, type Arrival } from "./arrivals";

const arrival = (id: string, seen: boolean): Arrival =>
  parseArrival({
    id, level: "normal", kind: "deploy", source: "culture-rules", origin: "relay",
    conversation_id: null, run_id: null, text: "x", at: 1, received_at: 1, seen, gone: false,
  }) as Arrival;

describe("a read never un-sets seen", () => {
  it("an older read of an unseen copy keeps the arrival seen", () => {
    const merged = mergeArrivals([arrival("a", true)], [arrival("a", false)]);
    expect(merged[0].seen).toBe(true);
  });
  it("a read that says seen still marks it seen", () => {
    const merged = mergeArrivals([arrival("a", false)], [arrival("a", true)]);
    expect(merged[0].seen).toBe(true);
  });
  it("the daemon's copy still wins for the other fields", () => {
    const fresh = { ...arrival("a", false), text: "newer" };
    const merged = mergeArrivals([arrival("a", true)], [fresh]);
    expect(merged[0].text).toBe("newer");
  });
});
