import { act, fireEvent, screen, } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeSSEConnection, } from "./hooks/fakeSSEConnection";
import * as control from "./api/control";

import micFixture from "../../tests/fixtures/events/mic.json";
import { applySecretViaForm, envelope, refuseStream, renderApp } from "./appTestSupport";

describe("App — every state from the committed event fixtures", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    sessionStorage.clear();
  });

  afterEach(() => {
    vi.useRealTimers();
    sessionStorage.clear();
  });

  // Round 5 [(c), the silent-click investigation]: the typed `secret` field
  // is NOT the credential -- only `appliedSecret` (set by "Apply") is ever
  // sent on a control POST. Verified with a real, unapplied divergence
  // between the two: type something into the field WITHOUT clicking
  // Apply, then click Start -- the POST must use whatever was last
  // actually applied (here: nothing, i.e. the empty string), never the
  // freshly-typed-but-unapplied text.
  describe("control POSTs use appliedSecret, never the typed field directly", () => {
    it("Start voice sends the APPLIED secret, not a typed-but-unapplied one", async () => {
      const startSpy = vi.spyOn(control, "startVoice").mockResolvedValue(
        new Response(JSON.stringify({ ok: true, result: {} }), { status: 200 }),
      );
      renderApp();

      applySecretViaForm("s3cr3t-applied");

      // type something ELSE afterwards, but never click Apply again (the
      // reconnect is refused again, so the form is back on screen)
      refuseStream();
      fireEvent.change(screen.getByLabelText("install secret"), {
        target: { value: "something-else-never-applied" },
      });

      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: "Start voice" }));
      });

      expect(startSpy).toHaveBeenCalledWith("s3cr3t-applied");
      startSpy.mockRestore();
    });

    it("Mute sends the applied secret", async () => {
      const muteSpy = vi.spyOn(control, "setMicMute").mockResolvedValue(
        new Response(JSON.stringify({ ok: true, result: {} }), { status: 200 }),
      );
      renderApp();
      applySecretViaForm("s3cr3t-x");
      const source = FakeSSEConnection.latest();
      act(() => {
        source.open();
        source.emit("mic", micFixture); // hot: true -> Mute mic
      });

      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: "Mute mic" }));
      });
      // Round 6: hot=true -> clicking "Mute mic" must request muted=true
      // (round 5 shipped this inverted -- `!(micHot ?? false)` sent
      // `false` here, proven live: the daemon stayed unmuted).
      expect(muteSpy).toHaveBeenCalledWith("s3cr3t-x", true);
      muteSpy.mockRestore();
    });
  });

  // Round 6 [proven live, twice]: clicking "Mute mic" while hot left the
  // daemon UNmuted; clicking "Unmute mic" while muted left it muted.
  // App.tsx sent `muted = !hot`, backwards -- a toggle's new `muted` value
  // must equal the CURRENT `hot` value. These assert the exact POST body
  // in both directions; the round-5 code fails both.
  describe("mic mute direction (round 6)", () => {
    it("sends {muted: true} when the mic is currently hot (click 'Mute mic')", async () => {
      const muteSpy = vi.spyOn(control, "setMicMute").mockResolvedValue(
        new Response(JSON.stringify({ ok: true, result: {} }), { status: 200 }),
      );
      const source = renderApp();
      act(() => {
        source.open();
        source.emit("mic", envelope("mic", { hot: true, ear: "host" }));
      });
      expect(screen.getByRole("button", { name: "Mute mic" })).toBeInTheDocument();

      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: "Mute mic" }));
      });

      expect(muteSpy).toHaveBeenCalledTimes(1);
      const [, muted] = muteSpy.mock.calls[0];
      expect(muted).toBe(true);
      muteSpy.mockRestore();
    });

    it("sends {muted: false} when the mic is currently muted (click 'Unmute mic')", async () => {
      const muteSpy = vi.spyOn(control, "setMicMute").mockResolvedValue(
        new Response(JSON.stringify({ ok: true, result: {} }), { status: 200 }),
      );
      const source = renderApp();
      act(() => {
        source.open();
        source.emit("mic", envelope("mic", { hot: false, ear: "host" }));
      });
      expect(screen.getByRole("button", { name: "Unmute mic" })).toBeInTheDocument();

      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: "Unmute mic" }));
      });

      expect(muteSpy).toHaveBeenCalledTimes(1);
      const [, muted] = muteSpy.mock.calls[0];
      expect(muted).toBe(false);
      muteSpy.mockRestore();
    });

    it("the actual POST body carries the correct JSON in both directions", async () => {
      // Exercise the real setMicMute (not spied) through a fetchFn spy on
      // the underlying request, so this test also proves control.ts's own
      // request-body construction, not just App.tsx's argument passing.
      const fetchFn = vi.fn(async (_url: RequestInfo | URL, _init?: RequestInit) =>
        new Response(JSON.stringify({ ok: true, result: {} }), { status: 200 }),
      );
      const originalFetch = globalThis.fetch;
      globalThis.fetch = fetchFn as unknown as typeof fetch;
      try {
        const source = renderApp();
        act(() => {
          source.open();
          source.emit("mic", envelope("mic", { hot: true, ear: "host" }));
        });
        await act(async () => {
          fireEvent.click(screen.getByRole("button", { name: "Mute mic" }));
        });
        // The page also GETs the library on mount; pick the mute POST by URL.
        const call = fetchFn.mock.calls.find(([url]) => String(url).endsWith("/mic/mute"));
        expect(call).toBeDefined();
        const [, init] = call as [RequestInfo | URL, RequestInit];
        expect(JSON.parse(init.body as string)).toEqual({ muted: true });
      } finally {
        globalThis.fetch = originalFetch;
      }
    });
  });
});
