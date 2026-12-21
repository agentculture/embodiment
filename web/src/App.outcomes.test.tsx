import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App, { } from "./App";
import { FakeSSEConnection, fakeConnect } from "./hooks/fakeSSEConnection";
import * as control from "./api/control";

import stateFixture from "../../tests/fixtures/events/state.json";
import micFixture from "../../tests/fixtures/events/mic.json";
import turnFixture from "../../tests/fixtures/events/turn.json";
import transcriptFixture from "../../tests/fixtures/events/transcript.json";
import replyFixture from "../../tests/fixtures/events/reply.json";
import degradationFixture from "../../tests/fixtures/events/degradation.json";
import featuresFixture from "../../tests/fixtures/events/features.json";
import clientsFixture from "../../tests/fixtures/events/clients.json";
import heartbeatFixture from "../../tests/fixtures/events/heartbeat.json";
import { applySecretViaForm, envelope, openStatusDrawer, refuseStream, renderApp } from "./appTestSupport";

describe("App — every state from the committed event fixtures", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    sessionStorage.clear();
  });

  afterEach(() => {
    vi.useRealTimers();
    sessionStorage.clear();
  });

  // Round 5's explicit rendering requirement: 200 -> refresh via
  // GET /api/status; 4xx -> a visible "refused: <code>" line, no secret.
  describe("control POST outcomes are rendered, never silent", () => {
    it("refreshes from GET /api/status on a 200 outcome", async () => {
      const startSpy = vi.spyOn(control, "startVoice").mockResolvedValue(
        new Response(JSON.stringify({ ok: true, result: { ear: "host" } }), { status: 200 }),
      );
      const fetchStatusFn = vi.fn(async () =>
        ({
          daemon: { ear: { active: "host", muted: false }, clients: null, recall: null },
          http: {},
        }) as unknown as Awaited<ReturnType<typeof control.fetchStatus>>,
      );
      FakeSSEConnection.reset();
      render(
        <App eventStreamOptions={{ connect: fakeConnect, fetchStatusFn }} />,
      );
      openStatusDrawer();
      const source = FakeSSEConnection.latest();
      act(() => source.open());
      fetchStatusFn.mockClear(); // ignore the connect-time seed call

      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: "Start voice" }));
      });

      expect(fetchStatusFn).toHaveBeenCalledTimes(1);
      expect(screen.getByRole("button", { name: "Stop voice" })).toBeInTheDocument();
      startSpy.mockRestore();
    });

    it("shows a visible 'refused: <code>' line on a 4xx outcome, with no secret in it", async () => {
      const startSpy = vi.spyOn(control, "startVoice").mockResolvedValue(
        new Response(
          JSON.stringify({ error: { code: "http-refused-secret", message: "no valid install secret was presented" } }),
          { status: 401 },
        ),
      );
      renderApp();
      applySecretViaForm("s3cr3t-value");

      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: "Start voice" }));
      });

      const alert = screen.getByRole("alert");
      expect(alert).toHaveTextContent("http-refused-secret");
      expect(alert.textContent).not.toContain("s3cr3t-value");
      expect(alert.textContent).not.toContain("no valid install secret was presented");
      startSpy.mockRestore();
    });

    it("clears a previous refusal once a later control POST succeeds", async () => {
      const startSpy = vi
        .spyOn(control, "startVoice")
        .mockResolvedValueOnce(
          new Response(JSON.stringify({ error: { code: "http-refused-secret", message: "x" } }), {
            status: 401,
          }),
        )
        .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, result: {} }), { status: 200 }));
      renderApp();

      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: "Start voice" }));
      });
      expect(screen.getByRole("alert")).toHaveTextContent("http-refused-secret");

      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: "Start voice" }));
      });
      expect(screen.queryByRole("alert")).toBeNull();
      startSpy.mockRestore();
    });
  });

  it("shows 'not authorised' rather than 'disconnected' when the stream errors before ever opening", () => {
    const source = renderApp();
    act(() => source.error());
    expect(screen.getByRole("status")).toHaveAttribute("data-status", "unauthorized");
    expect(screen.getByRole("status")).toHaveTextContent("not authorised");
  });

  it("still shows plain 'disconnected' (not 'not authorised') once it had opened successfully first", () => {
    const source = renderApp();
    act(() => {
      source.open();
      source.error();
    });
    expect(screen.getByRole("status")).toHaveAttribute("data-status", "disconnected");
  });

  // Brief's explicit ask: a Hebrew transcript line renders dir="auto" with
  // the text present verbatim -- Hebrew is the spoken language (CLAUDE.md).
  it("renders a Hebrew transcript event with dir=\"auto\" and the text verbatim", () => {
    const source = renderApp();
    const hebrewText = "מה מזג האוויר היום";
    act(() => {
      source.open();
      source.emit(
        "transcript",
        envelope("transcript", { role: "user", text: hebrewText }),
      );
    });
    const line = screen.getByText(hebrewText);
    expect(line).toBeInTheDocument();
    expect(line.closest("[dir]")).toHaveAttribute("dir", "auto");
    expect(line.textContent).toContain(hebrewText);
  });

  // t12 AC1 (decision c2 supersedes obligation o9): the top bar carries
  // brand, health pill and the Ask/Library/To-dos/Stats nav; the Ask view is
  // the first view; the waveform is a compact strip, never the hero.
  it("a ctrl-click on a view tab leaves this tab where it is (the browser opens a new one)", () => {
    // t19 live, 2026-10-31: ctrl-clicking Personas opened a new tab AND switched this one.
    renderApp(undefined, { drawer: false });
    const nav = within(screen.getByRole("banner")).getByRole("navigation", { name: "Views" });
    const personas = within(nav).getByRole("link", { name: "Personas" });
    const ask = within(nav).getByRole("link", { name: "Ask" });
    const noFollow = (e: Event) => e.preventDefault(); // jsdom would follow the href itself
    personas.addEventListener("click", noFollow);
    fireEvent.click(personas, { ctrlKey: true });
    fireEvent.click(personas, { metaKey: true });
    expect(ask).toHaveAttribute("aria-current", "page");
    expect(personas).not.toHaveAttribute("aria-current");
    fireEvent.click(personas);
    expect(personas).toHaveAttribute("aria-current", "page");
  });

  it("pins the chat-first order: top bar (brand, health, nav), then the Ask view, waveform a strip", () => {
    renderApp(undefined, { drawer: false });
    const bar = screen.getByRole("banner");
    const brand = within(bar).getByRole("link", { name: /gwen/i });
    const health = within(bar).getByRole("status");
    const nav = within(bar).getByRole("navigation", { name: "Views" });
    const links = within(nav).getAllByRole("link");
    expect(links.map((a) => a.textContent)).toEqual(["Ask", "Runs", "Library", "To-dos", "Stats", "Personas"]);
    expect(links.map((a) => a.getAttribute("href"))).toEqual(["#ask", "#runs", "#library", "#todos", "#stats", "#personas"]);
    expect(brand.getAttribute("href")).toBe("#ask");
    expect(health).toHaveAttribute("data-status", "connecting");

    const main = screen.getByRole("main");
    // the bar precedes main; the Ask view is the first (and current) view
    expect(bar.compareDocumentPosition(main) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    const views = main.querySelectorAll("[data-view]");
    expect(views[0].getAttribute("data-view")).toBe("ask");
    expect(views[0]).not.toHaveAttribute("hidden");
    expect(within(nav).getByRole("link", { name: "Ask" })).toHaveAttribute("aria-current", "page");
    // the composer (with voice-as-a-feature buttons) lives in the Ask view
    const ask = views[0] as HTMLElement;
    expect(within(ask).getByRole("form", { name: "composer" })).toBeInTheDocument();

    // realtime voice is its own control beside the input box (operator,
    // 2026-10-24); the level strip stays mounted with it, never a hero panel
    const canvas = document.querySelector("canvas.waveform") as HTMLElement;
    expect(canvas).not.toBeNull();
    expect(canvas.closest(".strip")).not.toBeNull();
    const liveButton = within(ask).getByRole("button", { name: "Live voice" });
    const composer = within(ask).getByRole("form", { name: "composer" });
    // beside the input box, not inside it
    expect((composer.querySelector(".dock") as HTMLElement).contains(liveButton)).toBe(false);
    expect(liveButton.closest(".live-wrap")?.contains(canvas)).toBe(true);
    expect(within(composer).getByRole("button", { name: "Record" })).toBeInTheDocument();
    // the old full-width centrepiece panel is gone
    expect(document.querySelector(".panel--waveform")).toBeNull();
  });

  it("switches views by hash nav: Library and To-dos replace Ask, Ask comes back", async () => {
    const fetchFn = vi.fn(async (url: RequestInfo | URL) => {
      const u = String(url);
      if (u.endsWith("/api/library")) return new Response(JSON.stringify({ items: [] }), { status: 200 });
      if (u.endsWith("/api/todos")) return new Response(JSON.stringify({ groups: [] }), { status: 200 });
      return new Response("{}", { status: 404 });
    });
    const originalFetch = globalThis.fetch;
    globalThis.fetch = fetchFn as unknown as typeof fetch;
    try {
      renderApp(undefined, { drawer: false });
      const nav = screen.getByRole("navigation", { name: "Views" });
      await act(async () => {
        fireEvent.click(within(nav).getByRole("link", { name: "Library" }));
      });
      expect(within(nav).getByRole("link", { name: "Library" })).toHaveAttribute("aria-current", "page");
      expect(screen.getByRole("region", { name: "Library" })).toBeInTheDocument();
      expect(document.querySelector('[data-view="ask"]')).toHaveAttribute("hidden");

      await act(async () => {
        fireEvent.click(within(nav).getByRole("link", { name: "To-dos" }));
      });
      expect(screen.getByRole("region", { name: "to-dos" })).toBeInTheDocument();
      expect(screen.queryByRole("region", { name: "Library" })).toBeNull();

      await act(async () => {
        fireEvent.click(within(nav).getByRole("link", { name: "Ask" }));
      });
      expect(document.querySelector('[data-view="ask"]')).not.toHaveAttribute("hidden");
    } finally {
      globalThis.fetch = originalFetch;
      window.location.hash = "";
    }
  });

  it("shows the install-secret form only while the stream is unauthorized", () => {
    const source = renderApp(undefined, { drawer: false });
    // connecting: no form
    expect(screen.queryByLabelText("install secret")).toBeNull();
    // the open drawer does not carry it either
    openStatusDrawer();
    expect(screen.queryByLabelText("install secret")).toBeNull();
    act(() => source.open());
    expect(screen.queryByLabelText("install secret")).toBeNull();
  });

  it("shows the install-secret form when the stream is refused before it ever opened", () => {
    renderApp(undefined, { drawer: false });
    refuseStream();
    expect(screen.getByRole("status")).toHaveAttribute("data-status", "unauthorized");
    expect(screen.getByLabelText("install secret")).toBeInTheDocument();
  });

  it("does not show the install-secret form on a plain disconnect after a successful open", () => {
    const source = renderApp(undefined, { drawer: false });
    act(() => {
      source.open();
      source.error();
    });
    expect(screen.getByRole("status")).toHaveAttribute("data-status", "disconnected");
    expect(screen.queryByLabelText("install secret")).toBeNull();
  });

  it("renders all fixtures together end to end without throwing", () => {
    const source = renderApp();
    expect(() =>
      act(() => {
        source.open();
        source.emit("state", stateFixture);
        source.emit("mic", micFixture);
        source.emit("turn", turnFixture);
        source.emit("transcript", transcriptFixture);
        source.emit("reply", replyFixture);
        source.emit("degradation", degradationFixture);
        source.emit("features", featuresFixture);
        source.emit("clients", clientsFixture);
        source.emit("heartbeat", heartbeatFixture);
      }),
    ).not.toThrow();
    // sanity: the transcript pane holds both speech-carrying entries, WITH
    // their actual text (round 1 would have passed this "not throw" check
    // too -- the assertions below are what round 1 failed).
    const transcriptPanel = screen.getByRole("heading", { name: "Transcript" }).closest("section");
    expect(transcriptPanel).not.toBeNull();
    expect(
      within(transcriptPanel as HTMLElement).getByText(new RegExp(transcriptFixture.data.text)),
    ).toBeInTheDocument();
    expect(
      within(transcriptPanel as HTMLElement).getByText(new RegExp(replyFixture.data.text)),
    ).toBeInTheDocument();
    const degradationsPanel = screen
      .getByRole("heading", { name: "Degradations" })
      .closest("section");
    expect(
      within(degradationsPanel as HTMLElement).getByText(new RegExp(degradationFixture.data.code)),
    ).toBeInTheDocument();
    expect(
      within(degradationsPanel as HTMLElement).getByText(
        new RegExp(degradationFixture.data.reason),
      ),
    ).toBeInTheDocument();
  });
});
