// The events default on the page after "New conversation" (review finding 4): the daemon
// replaces the live conversation, so the default it named ("Now") is read again rather than
// kept, and the Events mark leaves Now when the daemon no longer names it.
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import App from "./App";
import { FakeSSEConnection, fakeConnect } from "./hooks/fakeSSEConnection";

const NOOP_STATUS_FN = async () => ({ daemon: null }) as unknown as Awaited<ReturnType<typeof import("./api/control").fetchStatus>>;

describe("App — the events default after a new conversation", () => {
  let originalFetch: typeof fetch;
  let defaultReads = 0;
  let renewed = false;
  beforeEach(() => {
    defaultReads = 0;
    renewed = false;
    originalFetch = globalThis.fetch;
    globalThis.fetch = (async (url: RequestInfo | URL) => {
      const u = String(url);
      const json = (b: unknown, status = 200) => new Response(JSON.stringify(b), { status });
      if (u.startsWith("/api/conversation/new")) {
        renewed = true;
        return json({ ok: true });
      }
      if (u.startsWith("/api/arrivals/default")) {
        defaultReads += 1;
        // Before: the live conversation, no turn yet. After: that conversation was replaced.
        return json({ ok: true, conversation_id: "live-1", exists: false, live: !renewed });
      }
      if (u.startsWith("/api/arrivals")) return json({ ok: true, arrivals: [], unseen: 0, after_found: true });
      if (u.startsWith("/api/conversations")) return json({ conversations: [] });
      return json({ error: { code: "not-found" } }, 404);
    }) as typeof fetch;
    FakeSSEConnection.reset();
  });
  afterEach(() => {
    globalThis.fetch = originalFetch;
    window.location.hash = "";
  });

  it("reads the default again after New conversation, and Now loses the Events mark", async () => {
    render(<App eventStreamOptions={{ connect: fakeConnect, fetchStatusFn: NOOP_STATUS_FN }} />);
    act(() => FakeSSEConnection.latest().open());
    expect(await screen.findByText("Events")).toBeInTheDocument();
    const before = defaultReads;
    await userEvent.click(screen.getByRole("button", { name: "New conversation", hidden: true }));
    await waitFor(() => expect(defaultReads).toBeGreaterThan(before));
    await waitFor(() => expect(screen.queryByText("Events")).toBeNull());
  });
});
