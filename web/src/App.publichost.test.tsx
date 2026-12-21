import { act, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, } from "vitest";

import { envelope, renderApp } from "./appTestSupport";

// t12 AC1 + AC2: on the public Host a Cloudflare Access session carries the
// credential (a same-origin cookie the browser sends; nothing the page holds),
// so the page must load, chat and open the reader at a citation with no
// install secret ever entered. The fake below answers every route without
// demanding an Authorization header, and records each request's headers so
// the test can prove none was sent.
describe("App — a public-host session with no secret (Access), end to end", () => {
  const LIB_SOURCE = {
    source: "library",
    title: "Daily newspaper",
    date: "2026-10-23",
    start: null,
    end: null,
    section: "",
    link: "",
    text: "Jetson news, quoted",
    item_id: "12",
    anchor: "p-2",
  };
  const DOC = {
    item: { id: "12", title: "Daily newspaper", kind: "article", author: "", created_at: "2026-10-23T06:00:00Z" },
    passages: [
      { anchor: "p-1", heading: "Jobs", text: "first passage", start_s: null, end_s: null, speaker: "" },
      { anchor: "p-2", heading: "Jetson news", text: "the cited passage", start_s: null, end_s: null, speaker: "" },
    ],
  };
  let originalFetch: typeof fetch;
  let requests: { url: string; headers: Record<string, string> }[];

  beforeEach(() => {
    sessionStorage.clear();
    requests = [];
    originalFetch = globalThis.fetch;
    globalThis.fetch = (async (url: RequestInfo | URL, init?: RequestInit) => {
      const u = String(url);
      requests.push({ url: u, headers: { ...((init?.headers as Record<string, string>) ?? {}) } });
      if (u.endsWith("/api/chat")) {
        return new Response(
          JSON.stringify({ reply: "From the paper [1].", sources: [LIB_SOURCE], turn_serial: 1 }),
          { status: 200 },
        );
      }
      if (u.endsWith("/api/library/12")) return new Response(JSON.stringify(DOC), { status: 200 });
      return new Response(JSON.stringify({ error: { code: "not-found" } }), { status: 404 });
    }) as typeof fetch;
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    window.location.hash = "";
  });

  it("loads, chats and opens the reader at the cited passage with no secret entered", async () => {
    const source = renderApp(undefined, { drawer: false });
    act(() => source.open());
    expect(source.headers.Authorization).toBeUndefined();
    expect(screen.getByRole("status")).toHaveAttribute("data-status", "connected");
    expect(screen.queryByLabelText("install secret")).toBeNull();

    fireEvent.change(screen.getByLabelText("message"), { target: { value: "what is new on Jetson?" } });
    await act(async () => {
      fireEvent.submit(screen.getByRole("form", { name: "composer" }));
    });
    const cite = await screen.findByRole("button", { name: /Open source 1/ });
    await act(async () => {
      fireEvent.click(cite);
    });

    const reader = await screen.findByRole("complementary", { name: "Reader" });
    const cited = await within(reader).findByText("the cited passage");
    expect(cited.closest("li")).toHaveAttribute("aria-current", "true");
    expect(within(reader).getByText("first passage").closest("li")).not.toHaveAttribute("aria-current");

    // no request carried a credential, and the form never appeared
    expect(requests.map((r) => r.url)).toEqual(expect.arrayContaining(["/api/chat", "/api/library/12"]));
    for (const r of requests) expect(r.headers.Authorization).toBeUndefined();
    expect(screen.queryByLabelText("install secret")).toBeNull();
  });

  it("a cited past conversation opens in the middle to be continued, not in the reader (d8)", async () => {
    globalThis.fetch = (async (url: RequestInfo | URL) => {
      const u = String(url);
      if (u.endsWith("/api/chat")) {
        const past = { ...LIB_SOURCE, source: "conversation", kind: "conversation", item_id: "conv-7", title: "Conversation 2026-10-20: tomatoes" };
        return new Response(JSON.stringify({ reply: "You asked about it [1].", sources: [past], turn_serial: 1 }), { status: 200 });
      }
      if (u.endsWith("/api/conversations/conv-7")) {
        return new Response(
          JSON.stringify({
            conversation: { id: "conv-7", title: "tomatoes", started: 1, last: 2, turns: 1, current: false },
            turns: [{ role: "user", text: "how often to water tomatoes", ts: 1, via: "typed" }],
          }),
          { status: 200 },
        );
      }
      return new Response(JSON.stringify({ error: { code: "not-found" } }), { status: 404 });
    }) as typeof fetch;
    const source = renderApp(undefined, { drawer: false });
    act(() => source.open());
    fireEvent.change(screen.getByLabelText("message"), { target: { value: "what did I ask last week?" } });
    await act(async () => {
      fireEvent.submit(screen.getByRole("form", { name: "composer" }));
    });
    await act(async () => {
      fireEvent.click(await screen.findByRole("button", { name: /Open source 1/ }));
    });
    expect(await screen.findByText("how often to water tomatoes")).toBeInTheDocument();
    expect(screen.getByText(/Continuing an earlier conversation/)).toBeInTheDocument();
    expect(screen.queryByRole("complementary", { name: "Reader" })).toBeNull();
  });

  it("New conversation posts to the daemon and empties the thread", async () => {
    const posted: string[] = [];
    globalThis.fetch = (async (url: RequestInfo | URL, init?: RequestInit) => {
      const u = String(url);
      if (init?.method === "POST") posted.push(u);
      if (u.endsWith("/api/chat")) {
        return new Response(JSON.stringify({ reply: "first answer", sources: [], turn_serial: 1 }), { status: 200 });
      }
      if (u.endsWith("/api/conversation/new")) {
        return new Response(JSON.stringify({ ok: true, result: { started: true, ended: "s1" } }), { status: 200 });
      }
      if (u.endsWith("/api/conversations")) return new Response(JSON.stringify({ conversations: [] }), { status: 200 });
      return new Response(JSON.stringify({ error: { code: "not-found" } }), { status: 404 });
    }) as typeof fetch;
    const source = renderApp(undefined, { drawer: false });
    act(() => source.open());
    fireEvent.change(screen.getByLabelText("message"), { target: { value: "hello" } });
    await act(async () => {
      fireEvent.submit(screen.getByRole("form", { name: "composer" }));
    });
    expect(await screen.findByText("first answer")).toBeInTheDocument();
    await act(async () => {
      fireEvent.click(screen.getAllByRole("button", { name: "New conversation", hidden: true })[0]);
    });
    expect(posted).toContain("/api/conversation/new");
    expect(screen.queryByText("first answer")).toBeNull();
  });

  it("after New conversation the voice transcript shows only what came after it", async () => {
    globalThis.fetch = (async (url: RequestInfo | URL) => {
      const u = String(url);
      if (u.endsWith("/api/conversation/new")) {
        return new Response(JSON.stringify({ ok: true, result: { started: true, ended: "s1" } }), { status: 200 });
      }
      if (u.endsWith("/api/conversations")) return new Response(JSON.stringify({ conversations: [] }), { status: 200 });
      return new Response(JSON.stringify({ error: { code: "not-found" } }), { status: 404 });
    }) as typeof fetch;
    const source = renderApp(undefined, { drawer: false });
    act(() => {
      source.open();
      source.emit("transcript", envelope("transcript", { role: "user", text: "before the reset" }, 1));
    });
    expect(screen.getAllByText("before the reset").length).toBeGreaterThan(0);
    await act(async () => {
      fireEvent.click(screen.getAllByRole("button", { name: "New conversation", hidden: true })[0]);
    });
    act(() => {
      source.emit("transcript", envelope("transcript", { role: "user", text: "after the reset" }, 2));
    });
    expect(screen.getAllByText("after the reset").length).toBeGreaterThan(0);
    expect(screen.queryByText("before the reset")).toBeNull();
  });

  it("a busy New conversation leaves the thread as it was", async () => {
    globalThis.fetch = (async (url: RequestInfo | URL) => {
      const u = String(url);
      if (u.endsWith("/api/chat")) {
        return new Response(JSON.stringify({ reply: "kept answer", sources: [], turn_serial: 1 }), { status: 200 });
      }
      if (u.endsWith("/api/conversation/new")) {
        return new Response(JSON.stringify({ error: { code: "conversation-busy" } }), { status: 409 });
      }
      if (u.endsWith("/api/conversations")) return new Response(JSON.stringify({ conversations: [] }), { status: 200 });
      return new Response(JSON.stringify({ error: { code: "not-found" } }), { status: 404 });
    }) as typeof fetch;
    const source = renderApp(undefined, { drawer: false });
    act(() => source.open());
    fireEvent.change(screen.getByLabelText("message"), { target: { value: "hello" } });
    await act(async () => {
      fireEvent.submit(screen.getByRole("form", { name: "composer" }));
    });
    expect(await screen.findByText("kept answer")).toBeInTheDocument();
    await act(async () => {
      fireEvent.click(screen.getAllByRole("button", { name: "New conversation", hidden: true })[0]);
    });
    expect(screen.getByText("kept answer")).toBeInTheDocument();
  });

  it("a second citation to the open item moves the reader to the new anchor; Close dismisses it", async () => {
    globalThis.fetch = (async (url: RequestInfo | URL) => {
      const u = String(url);
      if (u.endsWith("/api/chat")) {
        return new Response(
          JSON.stringify({
            reply: "See [1] and [2].",
            sources: [LIB_SOURCE, { ...LIB_SOURCE, anchor: "p-1", text: "other" }],
            turn_serial: 1,
          }),
          { status: 200 },
        );
      }
      if (u.endsWith("/api/library/12")) return new Response(JSON.stringify(DOC), { status: 200 });
      return new Response("{}", { status: 404 });
    }) as typeof fetch;
    const source = renderApp(undefined, { drawer: false });
    act(() => source.open());
    fireEvent.change(screen.getByLabelText("message"), { target: { value: "q" } });
    await act(async () => {
      fireEvent.submit(screen.getByRole("form", { name: "composer" }));
    });
    await act(async () => {
      fireEvent.click(await screen.findByRole("button", { name: /Open source 1/ }));
    });
    const reader = await screen.findByRole("complementary", { name: "Reader" });
    await within(reader).findByText("the cited passage");
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /Open source 2/ }));
    });
    expect(within(reader).getByText("first passage").closest("li")).toHaveAttribute("aria-current", "true");
    fireEvent.click(within(reader).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("complementary", { name: "Reader" })).toBeNull();
  });
});
