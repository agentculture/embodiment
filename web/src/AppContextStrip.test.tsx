// The page and the strip's switch (D5 t23): with EMBODIMENT_CONTEXT_STRIP off (the default) the
// page shows no strip, reserves no space and asks the points route once; on, the strip sits at
// the top of the chat, under the bar, above the history, and the input is below the history.
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { FakeSSEConnection, fakeConnect } from "./hooks/fakeSSEConnection";
import { STRIP_POLL_MS } from "./hooks/useContextStrip";
import { CONTEXT_POINTS_PATH } from "./api/contextStrip";

const NOOP_STATUS_FN = async () => ({ daemon: null }) as unknown as Awaited<ReturnType<typeof import("./api/control").fetchStatus>>;

const OFF = { state: "off", current: true, version: "", dimensions: 0, points: [], turn_on_with: "EMBODIMENT_CONTEXT_STRIP=on" };
const READY = {
  state: "ready", current: true, version: "v1", dimensions: 2,
  points: [{ order: 0, size: 1, vector: [1, 0] }, { order: 1, size: 1, vector: [0, 1] }],
};

describe("App - the context strip", () => {
  let answer: unknown = OFF;
  let reads = 0;
  let originalFetch: typeof fetch;
  beforeEach(() => {
    reads = 0;
    answer = OFF;
    window.localStorage.clear();
    originalFetch = globalThis.fetch;
    globalThis.fetch = (async (url: RequestInfo | URL) => {
      const u = String(url);
      const json = (b: unknown, status = 200) => new Response(JSON.stringify(b), { status });
      if (u === CONTEXT_POINTS_PATH) {
        reads += 1;
        return json(answer);
      }
      return json({ error: { code: "not-found" } }, 404);
    }) as typeof fetch;
    FakeSSEConnection.reset();
    // The viewer's file is not loaded in these tests: a stand-in global answers mountStrip.
    window.EmbeddingsTumbler = {
      mountStrip: () => ({ update: () => ({ ok: true }), tone: () => 0, redraw: () => {}, destroy: () => true }),
    };
  });
  afterEach(() => {
    globalThis.fetch = originalFetch;
    delete window.EmbeddingsTumbler;
    vi.useRealTimers();
  });

  const mount = () => {
    const view = render(<App eventStreamOptions={{ connect: fakeConnect, fetchStatusFn: NOOP_STATUS_FN }} />);
    act(() => FakeSSEConnection.latest().open());
    return view;
  };

  it("off: no strip, no space reserved, the route asked once", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { container } = mount();
    await waitFor(() => expect(reads).toBe(1));
    await act(async () => {
      vi.advanceTimersByTime(STRIP_POLL_MS * 4);
    });
    expect(reads).toBe(1);
    expect(screen.queryByRole("region", { name: "Context" })).toBeNull();
    expect(container.querySelector(".ws-head")).not.toHaveAttribute("data-strip");
    expect(document.head.querySelector('script[src="/vendor/embeddings-tumbler.js"]')).toBeNull();
  });

  it("a route that does not answer is no strip", async () => {
    answer = { error: { code: "x" } };
    mount();
    await waitFor(() => expect(reads).toBe(1));
    expect(screen.queryByRole("region", { name: "Context" })).toBeNull();
  });

  it("on: the strip is at the top of the chat, above the history and the input", async () => {
    answer = READY;
    const { container } = mount();
    const strip = await screen.findByRole("region", { name: "Context" });
    expect(container.querySelector(".ws-head")).toHaveAttribute("data-strip", "on");
    expect(strip.closest(".ws-head")).not.toBeNull();
    const history = screen.getByRole("list", { name: "Conversation", hidden: true });
    const input = container.querySelector(".dock-wrap") as HTMLElement;
    expect(strip.compareDocumentPosition(history) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(history.compareDocumentPosition(input) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("on: a theme change draws the dots after the page has the new theme", async () => {
    answer = READY;
    const seen: (string | null)[] = [];
    window.EmbeddingsTumbler = {
      mountStrip: () => ({
        update: () => ({ ok: true }),
        tone: () => 0,
        redraw: () => void seen.push(document.documentElement.getAttribute("data-theme")),
        destroy: () => true,
      }),
    };
    mount();
    await screen.findByRole("region", { name: "Context" });
    await waitFor(() => expect(seen.length).toBeGreaterThan(0));
    const before = document.documentElement.getAttribute("data-theme");
    await userEvent.click(screen.getByRole("button", { name: "Switch colour theme" }));
    const after = document.documentElement.getAttribute("data-theme");
    expect(after).not.toBe(before);
    expect(seen[seen.length - 1]).toBe(after);
  });

  it("on: the route is read again while the strip is on", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    answer = READY;
    mount();
    await screen.findByRole("region", { name: "Context" });
    const before = reads;
    await act(async () => {
      vi.advanceTimersByTime(STRIP_POLL_MS + 10);
    });
    await waitFor(() => expect(reads).toBeGreaterThan(before));
  });
});
