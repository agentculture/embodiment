import { describe, expect, it, vi } from "vitest";
import {
  ARRIVALS_KEPT,
  STATE_WORDS,
  arrivalState,
  arrivalTime,
  arrivalTitle,
  arrivalsFor,
  fetchArrivals,
  newestArrivalId,
  markArrivalsSeen,
  mergeArrivals,
  parseArrival,
  shortRunId,
  unreadByConversation,
  unseenCount,
  withSeen,
  type Arrival,
} from "./arrivals";

const wire = (over: Record<string, unknown> = {}) => ({
  id: "a1",
  level: "normal",
  kind: "deploy",
  source: "culture-rules",
  origin: "relay",
  conversation_id: null,
  run_id: null,
  text: "Page two timed out",
  at: 100,
  received_at: 101,
  seen: false,
  gone: false,
  ...over,
});
const arrival = (over: Partial<Arrival> = {}): Arrival => ({ ...(parseArrival(wire()) as Arrival), ...over });
const reply = (body: unknown, status = 200) =>
  vi.fn(async () => new Response(JSON.stringify(body), { status }));

describe("parseArrival", () => {
  it("reads the daemon's shape", () => {
    expect(parseArrival(wire({ conversation_id: "c1", run_id: "r9" }))).toMatchObject({
      id: "a1", level: "normal", kind: "deploy", conversationId: "c1", runId: "r9", receivedAt: 101, seen: false,
    });
  });
  it("refuses what is not an arrival", () => {
    expect(parseArrival(null)).toBeNull();
    expect(parseArrival(wire({ id: "" }))).toBeNull();
    expect(parseArrival(wire({ level: "loud" }))).toBeNull();
  });
  it("keeps `entered` only when the daemon sends it", () => {
    expect(parseArrival(wire())).not.toHaveProperty("entered");
    expect(parseArrival(wire({ entered: false }))).toHaveProperty("entered", false);
  });
});

describe("the reads", () => {
  it("asks for the arrivals after an id, with the secret in the header", async () => {
    const fetchFn = reply({ ok: true, arrivals: [wire()], unseen: 1, after_found: true });
    const out = await fetchArrivals("s", { after: "x y", unseen: true }, { fetchFn: fetchFn as unknown as typeof fetch });
    expect(out).toMatchObject({ ok: true, value: { unseen: 1, afterFound: true } });
    const [url, init] = fetchFn.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/arrivals?after=x%20y&unseen=1");
    expect((init.headers as Record<string, string>).Authorization).toBe("Bearer s");
  });
  it("says when the id it was given is no longer kept", async () => {
    const fetchFn = reply({ ok: true, arrivals: [], unseen: 0, after_found: false });
    const out = await fetchArrivals("", { after: "gone" }, { fetchFn: fetchFn as unknown as typeof fetch });
    expect(out).toMatchObject({ ok: true, value: { afterFound: false } });
  });
  it("turns a refusal and a network failure into a fixed code", async () => {
    const refused = reply({ ok: false, code: "runs-not-configured", error: { code: "runs-not-configured" } }, 503);
    expect(await fetchArrivals("", {}, { fetchFn: refused as unknown as typeof fetch })).toEqual({ ok: false, code: "runs-not-configured" });
    const down = vi.fn(async () => {
      throw new Error("down");
    });
    expect(await fetchArrivals("", {}, { fetchFn: down as unknown as typeof fetch })).toEqual({ ok: false, code: "network-error" });
  });
  it("marks arrivals seen with one POST, and refuses an empty or oversized batch unsent", async () => {
    const fetchFn = reply({ ok: true, changed: 2, unseen: 0 });
    const opts = { fetchFn: fetchFn as unknown as typeof fetch };
    expect(await markArrivalsSeen(["a", "b"], "", opts)).toEqual({ ok: true, value: { changed: 2, unseen: 0 } });
    const [url, init] = fetchFn.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/arrivals/seen");
    expect(init.method).toBe("POST");
    expect(init.body).toBe('{"ids":["a","b"]}');
    expect((await markArrivalsSeen([], "", opts)).ok).toBe(false);
    expect((await markArrivalsSeen(Array.from({ length: 201 }, (_, i) => `i${i}`), "", opts)).ok).toBe(false);
    expect(fetchFn).toHaveBeenCalledTimes(1);
  });
});

describe("folding", () => {
  it("merges by id, the daemon's copy winning, oldest first", () => {
    const merged = mergeArrivals(
      [arrival({ id: "b", receivedAt: 5 }), arrival({ id: "a", receivedAt: 1 })],
      [arrival({ id: "b", receivedAt: 5, seen: true }), arrival({ id: "c", receivedAt: 9 })],
    );
    expect(merged.map((a) => a.id)).toEqual(["a", "b", "c"]);
    expect(merged[1].seen).toBe(true);
  });
  it("keeps only the newest ARRIVALS_KEPT", () => {
    const many = Array.from({ length: ARRIVALS_KEPT + 3 }, (_, i) => arrival({ id: `i${i}`, receivedAt: i }));
    const merged = mergeArrivals([], many);
    expect(merged).toHaveLength(ARRIVALS_KEPT);
    expect(merged[0].id).toBe("i3");
  });
  it("marks seen, and returns the same list when nothing changes", () => {
    const list = [arrival({ id: "a" }), arrival({ id: "b", seen: true })];
    expect(withSeen(list, new Set(["a"])).map((a) => a.seen)).toEqual([true, true]);
    expect(withSeen(list, new Set(["b", "zz"]))).toBe(list);
    expect(unseenCount(list)).toBe(1);
  });
  it("puts an arrival with no conversation in the live thread, and the others in theirs", () => {
    const list = [arrival({ id: "n" }), arrival({ id: "l", conversationId: "live" }), arrival({ id: "p", conversationId: "past" })];
    expect(arrivalsFor(list, null, "live").map((a) => a.id)).toEqual(["n", "l"]);
    expect(arrivalsFor(list, null).map((a) => a.id)).toEqual(["n"]);
    expect(arrivalsFor(list, "past").map((a) => a.id)).toEqual(["p"]);
  });
  it("counts the unseen per conversation", () => {
    const list = [arrival({ id: "a" }), arrival({ id: "b", conversationId: "c" }), arrival({ id: "d", conversationId: "c" }), arrival({ id: "e", conversationId: "c", seen: true })];
    const counts = unreadByConversation(list);
    expect(counts.get(null)).toBe(1);
    expect(counts.get("c")).toBe(2);
  });
});

describe("the legend", () => {
  it("is eight one-word states (Stopped is the runs view's)", () => {
    expect(Object.values(STATE_WORDS)).toEqual(["Waiting", "Running", "Done", "Failed", "Stopped", "Unread", "Queued", "Quiet"]);
    for (const word of Object.values(STATE_WORDS)) expect(word).not.toMatch(/\s/);
  });
  const run = (kind: string, over: Partial<Arrival> = {}) => arrival({ origin: "run", kind, runId: "r-c41e", level: "normal", ...over });
  it("names a run's question Waiting, its end Done or Failed", () => {
    expect(arrivalState(run("question", { level: "urgent" }))).toBe("waiting");
    expect(arrivalState(run("done"))).toBe("done");
    expect(arrivalState(run("failed"))).toBe("failed");
  });
  it("names a stopped or removed run Quiet", () => {
    expect(arrivalState(run("cancelled", { level: "quiet" }))).toBe("quiet");
    expect(arrivalState(run("question", { gone: true }))).toBe("quiet");
  });
  it("names a relayed event Unread until seen, then Quiet; a quiet one is Quiet", () => {
    expect(arrivalState(arrival())).toBe("unread");
    expect(arrivalState(arrival({ seen: true }))).toBe("quiet");
    expect(arrivalState(arrival({ level: "quiet" }))).toBe("quiet");
  });
  it("titles a run by our word and a relayed event by its own, marked untrusted", () => {
    expect(arrivalTitle(run("cancelled"))).toEqual({ text: "Stopped", untrusted: false });
    expect(arrivalTitle(run("question", { gone: true }))).toEqual({ text: "Gone", untrusted: false });
    expect(arrivalTitle(arrival())).toEqual({ text: "deploy", untrusted: true });
    expect(arrivalTitle(arrival({ kind: null }))).toEqual({ text: "Event", untrusted: false });
  });
  it("shortens a run id and a time", () => {
    expect(shortRunId("run-7f3a")).toBe("7f3a");
    expect(arrivalTime(100, 130)).toBe("now");
    expect(arrivalTime(100, 280)).toBe("3 min");
    expect(arrivalTime(100, 100 + 7200)).toMatch(/^\d\d:\d\d$/);
  });
});

describe("newestArrivalId", () => {
  it("is empty for no arrivals and names the newest one", () => {
    expect(newestArrivalId([])).toBe("");
    expect(newestArrivalId([arrival({ id: "a1", receivedAt: 1 }), arrival({ id: "a2", receivedAt: 2 })])).toBe("a2");
  });
  it("changes with a new arrival when the list is already full, where its length does not", () => {
    const full = Array.from({ length: ARRIVALS_KEPT }, (_, i) => arrival({ id: `a${i}`, receivedAt: i }));
    const next = mergeArrivals(full, [arrival({ id: "new", receivedAt: ARRIVALS_KEPT + 1 })]);
    expect(next).toHaveLength(full.length);
    expect(newestArrivalId(next)).not.toBe(newestArrivalId(full));
  });
});
