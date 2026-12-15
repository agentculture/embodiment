import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { LAST_SEEN_KEY, useArrivals } from "./useArrivals";
import type { EventEnvelope } from "../api/events";

const wire = (id: string, over: Record<string, unknown> = {}) => ({
  id, level: "normal", kind: "deploy", source: "culture-rules", origin: "relay",
  conversation_id: null, run_id: null, text: `text of ${id}`, at: 100, received_at: 100 + Number(id.slice(1)),
  seen: false, gone: false, ...over,
});

/** A daemon that serves `store` for the arrivals read and records the mark-seen calls. */
function daemon(store: Record<string, unknown>[]) {
  const reads: string[] = [];
  const marks: string[][] = [];
  const fetchFn = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
    const u = String(url);
    const json = (b: unknown) => ({ ok: true, status: 200, json: async () => b }) as Response;
    if (u.startsWith("/api/arrivals/seen")) {
      const ids = JSON.parse(String(init?.body)).ids as string[];
      marks.push(ids);
      for (const r of store) if (ids.includes(String(r.id))) r.seen = true;
      return json({ ok: true, changed: ids.length, unseen: store.filter((r) => !r.seen).length });
    }
    reads.push(u);
    const q = new URL(u, "http://x").searchParams;
    const after = q.get("after");
    let found = store;
    if (after !== null) {
      const at = store.findIndex((r) => r.id === after);
      found = at < 0 ? store : store.slice(at + 1);
    }
    if (q.get("unseen") === "1") found = found.filter((r) => !r.seen);
    return json({ ok: true, arrivals: found, unseen: store.filter((r) => !r.seen).length, after_found: true });
  });
  return { fetchFn: fetchFn as unknown as typeof fetch, reads, marks };
}

let seq = 0;
const event = (id: string, seen = false): EventEnvelope<"arrival"> => ({
  v: 1, kind: "arrival", ts: "t", seq: ++seq, source: "daemon",
  data: { id, level: "normal", source: "culture-rules", conversation_id: "", seen, at: 1 } as EventEnvelope<"arrival">["data"],
});

describe("useArrivals", () => {
  it("reads nothing while the stream is not connected, and the unseen ones when it first connects", async () => {
    const d = daemon([wire("a1"), wire("a2", { seen: true }), wire("a3")]);
    const { result, rerender } = renderHook((p: { connected: boolean }) => useArrivals({ events: [], connected: p.connected, clientOptions: { fetchFn: d.fetchFn } }), {
      initialProps: { connected: false },
    });
    expect(d.reads).toHaveLength(0);
    rerender({ connected: true });
    await waitFor(() => expect(result.current.arrivals).toHaveLength(2));
    expect(d.reads).toEqual(["/api/arrivals?unseen=1"]);
    expect(result.current.arrivals.map((a) => a.id)).toEqual(["a1", "a3"]);
    expect(result.current.unseen).toBe(2);
  });

  it("a page that reconnects reads every arrival after the last one it has, once each", async () => {
    const store = [wire("a1"), wire("a2")];
    const d = daemon(store);
    const { result, rerender } = renderHook((p: { connected: boolean }) => useArrivals({ events: [], connected: p.connected, clientOptions: { fetchFn: d.fetchFn } }), {
      initialProps: { connected: true },
    });
    await waitFor(() => expect(result.current.arrivals).toHaveLength(2));
    rerender({ connected: false }); // the page is closed or the network drops
    store.push(wire("a3"), wire("a4"));
    rerender({ connected: true });
    await waitFor(() => expect(result.current.arrivals).toHaveLength(4));
    expect(d.reads[d.reads.length - 1]).toBe("/api/arrivals?after=a2");
    expect(result.current.arrivals.map((a) => a.id)).toEqual(["a1", "a2", "a3", "a4"]);
    expect(result.current.arrivals.every((a) => !a.seen)).toBe(true);
  });

  it("a reopened page asks after the last one this browser saw, and for the unseen ones before it", async () => {
    localStorage.setItem(LAST_SEEN_KEY, "a2");
    const d = daemon([wire("a1"), wire("a2", { seen: true }), wire("a3")]);
    const { result } = renderHook(() => useArrivals({ events: [], connected: true, clientOptions: { fetchFn: d.fetchFn } }));
    await waitFor(() => expect(result.current.arrivals).toHaveLength(2));
    expect([...d.reads].sort()).toEqual(["/api/arrivals?after=a2", "/api/arrivals?unseen=1"]);
    expect(result.current.arrivals.map((a) => a.id)).toEqual(["a1", "a3"]);
  });

  it("reads a live arrival at once when the stream names one the page lacks, and only then", async () => {
    const store = [wire("a1")];
    const d = daemon(store);
    const { result, rerender } = renderHook((p: { events: EventEnvelope<"arrival">[] }) => useArrivals({ events: p.events, connected: true, clientOptions: { fetchFn: d.fetchFn } }), {
      initialProps: { events: [] as EventEnvelope<"arrival">[] },
    });
    await waitFor(() => expect(result.current.arrivals).toHaveLength(1));
    const before = d.reads.length;
    store.push(wire("a2"));
    rerender({ events: [event("a2")] });
    await waitFor(() => expect(result.current.arrivals).toHaveLength(2));
    expect(d.reads).toHaveLength(before + 1);
    rerender({ events: [event("a2")] }); // the same event again: nothing is read
    expect(d.reads).toHaveLength(before + 1);
  });

  it("reads a live arrival after the daemon restarted and its sequence began again at 1", async () => {
    const store = [wire("a1")];
    const d = daemon(store);
    const at = (id: string, n: number): EventEnvelope<"arrival"> => ({ ...event(id), seq: n });
    const { result, rerender } = renderHook(
      (p: { events: EventEnvelope<"arrival">[]; connected: boolean }) => useArrivals({ events: p.events, connected: p.connected, clientOptions: { fetchFn: d.fetchFn } }),
      { initialProps: { events: [] as EventEnvelope<"arrival">[], connected: true } },
    );
    await waitFor(() => expect(result.current.arrivals).toHaveLength(1));
    store.push(wire("a2"));
    const old = [at("a2", 40)];
    rerender({ events: old, connected: true });
    await waitFor(() => expect(result.current.arrivals).toHaveLength(2));
    rerender({ events: old, connected: false }); // the daemon restarts
    const before = d.reads.length;
    rerender({ events: old, connected: true });
    await waitFor(() => expect(d.reads.length).toBeGreaterThan(before)); // the catch-up on connect
    store.push(wire("a3"));
    rerender({ events: [...old, at("a3", 2)], connected: true }); // its sequence is 2 now
    await waitFor(() => expect(result.current.arrivals).toHaveLength(3));
  });

  it("marks one seen when the stream says another device saw it", async () => {
    const d = daemon([wire("a1")]);
    const { result, rerender } = renderHook((p: { events: EventEnvelope<"arrival">[] }) => useArrivals({ events: p.events, connected: true, clientOptions: { fetchFn: d.fetchFn } }), {
      initialProps: { events: [] as EventEnvelope<"arrival">[] },
    });
    await waitFor(() => expect(result.current.unseen).toBe(1));
    const reads = d.reads.length;
    rerender({ events: [event("a1", true)] });
    await waitFor(() => expect(result.current.unseen).toBe(0));
    expect(d.reads).toHaveLength(reads);
  });

  it("tells the daemon what the operator saw, then marks it, and remembers it for the next visit", async () => {
    const d = daemon([wire("a1"), wire("a2")]);
    const { result } = renderHook(() => useArrivals({ events: [], connected: true, clientOptions: { fetchFn: d.fetchFn } }));
    await waitFor(() => expect(result.current.unseen).toBe(2));
    await act(async () => {
      await result.current.markSeen(["a1", "a1", "unknown"]);
    });
    expect(d.marks).toEqual([["a1"]]);
    expect(result.current.unseen).toBe(1);
    expect(localStorage.getItem(LAST_SEEN_KEY)).toBe("a1");
    await act(async () => {
      await result.current.markSeen(["a1"]); // already seen: nothing is sent
    });
    expect(d.marks).toHaveLength(1);
  });

  it("leaves an arrival unread when the daemon refuses the mark", async () => {
    const d = daemon([wire("a1")]);
    const refuse = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) =>
      String(url).includes("/seen") ? ({ ok: false, status: 503, json: async () => ({ ok: false, code: "runs-not-configured" }) } as Response) : d.fetchFn(url, init),
    );
    const { result } = renderHook(() => useArrivals({ events: [], connected: true, clientOptions: { fetchFn: refuse as unknown as typeof fetch } }));
    await waitFor(() => expect(result.current.unseen).toBe(1));
    await act(async () => {
      await result.current.markSeen(["a1"]);
    });
    expect(result.current.unseen).toBe(1);
  });
});
