import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useEventStream } from "./useEventStream";
import { FakeSSEConnection, fakeConnect } from "./fakeSSEConnection";


// Round 5: reconstructed from reading embodiment/daemon/app.py directly
// (see src/fixtures/daemon/README.md for full provenance -- not a literal
// curl capture, since that would require opening the live daemon's
// install-secret file, forbidden by the task-agent preamble).
import statusEarAttachedFixture from "../fixtures/daemon/status-ear-attached.json";
import statusEarDetachedFixture from "../fixtures/daemon/status-ear-detached.json";
import { TEST_SECRET } from "./eventStreamTestSupport";

describe("useEventStream", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  describe("GET /api/status seeding on connect (round 5)", () => {
    function daemonStatus(overrides: {
      ear?: { active: string | null; muted: boolean };
      clients?: { count: number; remote: number };
      recall?: { mode: string | null; semantic?: boolean; configured_mode?: string };
    }) {
      // Cast: a real status() body always has ear/clients/recall present
      // (embodiment/daemon/app.py's `_status`), but these tests also want
      // to exercise "the field is missing/null" defensively -- hence the
      // loosened test-only shape rather than widening the production type.
      return {
        daemon: {
          ear: overrides.ear ?? null,
          clients: overrides.clients ?? null,
          recall: overrides.recall ? { semantic: false, ...overrides.recall } : null,
        },
        http: {},
      } as unknown as Awaited<ReturnType<typeof import("../api/control").fetchStatus>>;
    }

    function setUpWithStatus(status: ReturnType<typeof daemonStatus>) {
      FakeSSEConnection.reset();
      const fetchStatusFn = vi.fn(async () => status);
      const { result, unmount } = renderHook(() =>
        useEventStream("/api/events", TEST_SECRET, { connect: fakeConnect, fetchStatusFn }),
      );
      const source = FakeSSEConnection.latest();
      return { result, unmount, source, fetchStatusFn };
    }

    it("calls fetchStatusFn with the current secret exactly once per successful open", async () => {
      const { source, fetchStatusFn } = setUpWithStatus(daemonStatus({}));
      await act(async () => {
        source.open();
      });
      expect(fetchStatusFn).toHaveBeenCalledTimes(1);
      expect(fetchStatusFn).toHaveBeenCalledWith(TEST_SECRET);
    });

    // Against the reconstructed real fixture files (src/fixtures/daemon/),
    // not a synthetic shape built by this test file's own daemonStatus()
    // helper -- proves the hook reads the actual GET /api/status envelope
    // shape (`{"daemon": {...}, "http": {...}}`), not merely a JS object
    // this test file was free to invent to match its own code.
    it("seeds correctly from the real status-ear-attached.json fixture", async () => {
      FakeSSEConnection.reset();
      const fetchStatusFn = vi.fn(async () => statusEarAttachedFixture as unknown as Awaited<ReturnType<typeof import("../api/control").fetchStatus>>);
      const { result } = renderHook(() =>
        useEventStream("/api/events", TEST_SECRET, { connect: fakeConnect, fetchStatusFn }),
      );
      await act(async () => {
        FakeSSEConnection.latest().open();
      });
      expect(result.current.mic?.data).toEqual({ hot: true, ear: "host" });
      expect(result.current.clients?.data).toEqual({ count: 1, remote: 1 });
      expect(result.current.recallStatusMode).toBe("lexical");
      expect(result.current.recallConfiguredMode).toBe("keyword");
    });

    it("seeds correctly from the real status-ear-detached.json fixture", async () => {
      FakeSSEConnection.reset();
      const fetchStatusFn = vi.fn(async () => statusEarDetachedFixture as unknown as Awaited<ReturnType<typeof import("../api/control").fetchStatus>>);
      const { result } = renderHook(() =>
        useEventStream("/api/events", TEST_SECRET, { connect: fakeConnect, fetchStatusFn }),
      );
      await act(async () => {
        FakeSSEConnection.latest().open();
      });
      expect(result.current.mic?.data).toEqual({ hot: false, ear: null });
      expect(result.current.clients?.data).toEqual({ count: 0, remote: 0 });
      expect(result.current.recallStatusMode).toBeNull();
      // the exact gap round 6 addresses: mode null, but a configured mode
      // is still available to show.
      expect(result.current.recallConfiguredMode).toBe("keyword");
    });

    it("seeds mic as hot=true, ear=<name> when an ear is attached and unmuted", async () => {
      const { result, source } = setUpWithStatus(daemonStatus({ ear: { active: "host", muted: false } }));
      await act(async () => {
        source.open();
      });
      expect(result.current.mic?.data).toEqual({ hot: true, ear: "host" });
    });

    it("seeds mic as hot=false, ear=null when no ear is attached", async () => {
      const { result, source } = setUpWithStatus(daemonStatus({ ear: { active: null, muted: false } }));
      await act(async () => {
        source.open();
      });
      expect(result.current.mic?.data).toEqual({ hot: false, ear: null });
    });

    it("seeds mic as hot=false when an ear is attached but muted", async () => {
      const { result, source } = setUpWithStatus(daemonStatus({ ear: { active: "host", muted: true } }));
      await act(async () => {
        source.open();
      });
      expect(result.current.mic?.data).toEqual({ hot: false, ear: "host" });
    });

    it("treats the STRING ear name \"null\" as attached, not as JS null (the daemon's own null-endpoint name)", async () => {
      const { result, source } = setUpWithStatus(daemonStatus({ ear: { active: "null", muted: false } }));
      await act(async () => {
        source.open();
      });
      expect(result.current.mic?.data).toEqual({ hot: true, ear: "null" });
    });

    it("seeds clients from status()['clients']", async () => {
      const { result, source } = setUpWithStatus(daemonStatus({ clients: { count: 3, remote: 1 } }));
      await act(async () => {
        source.open();
      });
      expect(result.current.clients?.data).toEqual({ count: 3, remote: 1 });
    });

    it("seeds recallStatusMode from status()['recall']['mode']", async () => {
      const { result, source } = setUpWithStatus(daemonStatus({ recall: { mode: "lexical" } }));
      await act(async () => {
        source.open();
      });
      expect(result.current.recallStatusMode).toBe("lexical");
    });

    // Round 6: status()["recall"]["configured_mode"] (AppConfig.recall_mode,
    // default "keyword") is seeded alongside mode, so the indicator can show
    // what recall WILL do before the daemon has completed a call.
    it("seeds recallConfiguredMode from status()['recall']['configured_mode']", async () => {
      const { result, source } = setUpWithStatus(
        daemonStatus({ recall: { mode: null, configured_mode: "keyword" } }),
      );
      await act(async () => {
        source.open();
      });
      expect(result.current.recallStatusMode).toBeNull();
      expect(result.current.recallConfiguredMode).toBe("keyword");
    });

    it("leaves recallStatusMode null when the daemon has never completed a recall call", async () => {
      const { result, source } = setUpWithStatus(daemonStatus({ recall: { mode: null } }));
      await act(async () => {
        source.open();
      });
      expect(result.current.recallStatusMode).toBeNull();
    });

    it("does not throw and leaves state unchanged when GET /api/status rejects", async () => {
      FakeSSEConnection.reset();
      const fetchStatusFn = vi.fn(async () => {
        throw new Error("network error");
      });
      const { result, unmount } = renderHook(() =>
        useEventStream("/api/events", TEST_SECRET, { connect: fakeConnect, fetchStatusFn }),
      );
      const source = FakeSSEConnection.latest();
      await expect(
        act(async () => {
          source.open();
        }),
      ).resolves.not.toThrow();
      expect(result.current.mic).toBeNull();
      expect(result.current.status).toBe("connected"); // the STREAM itself is fine
      unmount();
    });

    it("re-seeds on every reconnect, not just the first connect", async () => {
      FakeSSEConnection.reset();
      const fetchStatusFn = vi
        .fn()
        .mockResolvedValueOnce(daemonStatus({ ear: { active: "host", muted: false } }))
        .mockResolvedValueOnce(daemonStatus({ ear: { active: null, muted: false } }));
      const { result, rerender } = renderHook(
        ({ reconnectKey }: { reconnectKey: number }) =>
          useEventStream("/api/events", TEST_SECRET, {
            connect: fakeConnect,
            fetchStatusFn,
            reconnectKey,
          }),
        { initialProps: { reconnectKey: 0 } },
      );
      await act(async () => {
        FakeSSEConnection.latest().open();
      });
      expect(result.current.mic?.data.ear).toBe("host");

      rerender({ reconnectKey: 1 });
      await act(async () => {
        FakeSSEConnection.latest().open();
      });
      expect(result.current.mic?.data.ear).toBeNull();
      expect(fetchStatusFn).toHaveBeenCalledTimes(2);
    });

    // Brief's explicit ask: refreshStatus() re-fetches and reseeds on
    // demand -- App.tsx calls this after a control POST resolves 200.
    it("refreshStatus() re-fetches and reseeds without requiring a reconnect", async () => {
      FakeSSEConnection.reset();
      const fetchStatusFn = vi
        .fn()
        .mockResolvedValueOnce(daemonStatus({ ear: { active: null, muted: false } }))
        .mockResolvedValueOnce(daemonStatus({ ear: { active: "browser", muted: false } }));
      const { result } = renderHook(() =>
        useEventStream("/api/events", TEST_SECRET, { connect: fakeConnect, fetchStatusFn }),
      );
      await act(async () => {
        FakeSSEConnection.latest().open();
      });
      expect(result.current.mic?.data.ear).toBeNull();

      await act(async () => {
        await result.current.refreshStatus();
      });
      expect(result.current.mic?.data.ear).toBe("browser");
      expect(fetchStatusFn).toHaveBeenCalledTimes(2);
      // still the SAME underlying connection -- refreshStatus never
      // reconnects, it only re-fetches the status snapshot.
      expect(FakeSSEConnection.instances).toHaveLength(1);
    });

    it("refreshStatus() never throws even when GET /api/status rejects", async () => {
      FakeSSEConnection.reset();
      const fetchStatusFn = vi.fn(async () => {
        throw new Error("network error");
      });
      const { result } = renderHook(() =>
        useEventStream("/api/events", TEST_SECRET, { connect: fakeConnect, fetchStatusFn }),
      );
      await act(async () => {
        FakeSSEConnection.latest().open();
      });
      await expect(result.current.refreshStatus()).resolves.toBeUndefined();
    });
  });
});
