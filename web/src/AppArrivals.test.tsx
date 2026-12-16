// The page end to end for D5 t21: an arrival event shows as an entry in the live thread,
// a reconnect brings the ones missed, and the unseen ones are marked and counted.
import { act, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import App from "./App";
import { FakeSSEConnection, fakeConnect } from "./hooks/fakeSSEConnection";

const NOOP_STATUS_FN = async () => ({ daemon: null }) as unknown as Awaited<ReturnType<typeof import("./api/control").fetchStatus>>;

const wire = (id: string, over: Record<string, unknown> = {}) => ({
  id, level: "normal", kind: "deploy", source: "culture-rules", origin: "relay", conversation_id: null,
  run_id: null, text: `Words of ${id}`, at: 100, received_at: 100 + Number(id.slice(1)), seen: false, gone: false, ...over,
});

describe("App — arrivals", () => {
  const store: Record<string, unknown>[] = [];
  const reads: string[] = [];
  let originalFetch: typeof fetch;
  beforeEach(() => {
    store.length = 0;
    reads.length = 0;
    originalFetch = globalThis.fetch;
    globalThis.fetch = (async (url: RequestInfo | URL, init?: RequestInit) => {
      const u = String(url);
      const json = (b: unknown, status = 200) => new Response(JSON.stringify(b), { status });
      if (u.startsWith("/api/arrivals/seen")) {
        const ids = JSON.parse(String(init?.body)).ids as string[];
        for (const r of store) if (ids.includes(String(r.id))) r.seen = true;
        return json({ ok: true, changed: ids.length, unseen: store.filter((r) => !r.seen).length });
      }
      if (u.startsWith("/api/arrivals/default")) {
        return json({ ok: true, conversation_id: null, exists: false, live: false });
      }
      if (u.startsWith("/api/arrivals")) {
        reads.push(u);
        const after = new URL(u, "http://x").searchParams.get("after");
        const at = store.findIndex((r) => r.id === after);
        return json({ ok: true, arrivals: after && at >= 0 ? store.slice(at + 1) : store, unseen: store.filter((r) => !r.seen).length, after_found: true });
      }
      if (u.startsWith("/api/conversations")) {
        return json({ conversations: [{ id: "live", title: "now", started: 1, last: 2, turns: 0, current: true, agent: null }] });
      }
      return json({ error: { code: "not-found" } }, 404);
    }) as typeof fetch;
    FakeSSEConnection.reset();
  });
  afterEach(() => {
    globalThis.fetch = originalFetch;
    window.location.hash = "";
  });

  const mount = () => {
    render(<App eventStreamOptions={{ connect: fakeConnect, fetchStatusFn: NOOP_STATUS_FN }} />);
    return FakeSSEConnection.latest();
  };
  const thread = () => screen.getByRole("list", { name: "Conversation" });

  it("reads what was missed when the page connects, each entry marked unread, and counts them in the list", async () => {
    store.push(wire("a1"), wire("a2", { level: "urgent", kind: "question", origin: "run", run_id: "run-c41e", text: "Keep a copy?" }));
    const source = mount();
    act(() => source.open());
    expect(await within(thread()).findByText("Words of a1")).toBeInTheDocument();
    const entries = within(thread()).getAllByLabelText(/^Arrival/);
    expect(entries).toHaveLength(2);
    expect(entries.every((e) => e.getAttribute("data-unread") === "true")).toBe(true);
    expect(entries[1]).toHaveAttribute("data-state", "waiting");
    await waitFor(() => expect(screen.getAllByRole("img", { name: "Unread" }).length).toBeGreaterThan(0));
  });

  it("shows a live arrival at once, and one more after the stream drops and returns", async () => {
    const source = mount();
    act(() => source.open());
    await waitFor(() => expect(reads.length).toBeGreaterThan(0));
    store.push(wire("a1"));
    act(() => source.emit("arrival", { v: 1, kind: "arrival", ts: "t", seq: 1, source: "daemon", data: { id: "a1", level: "normal", source: "culture-rules", conversation_id: null, seen: false, at: 101 } }));
    expect(await within(thread()).findByText("Words of a1")).toBeInTheDocument();

    act(() => source.error());
    store.push(wire("a2")); // arrives while the page was not listening
    act(() => FakeSSEConnection.latest().open());
    expect(await within(thread()).findByText("Words of a2")).toBeInTheDocument();
    expect(reads[reads.length - 1]).toContain("after=a1");
    expect(within(thread()).getAllByLabelText(/^Arrival/)).toHaveLength(2);
  });
});
