import { readFileSync } from "node:fs";
import { join } from "node:path";
import { act } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeSSEConnection } from "./fakeSSEConnection";
import { DISCONNECTED_AFTER_MS, EVENT_KINDS } from "../api/events";

import heartbeatFixture from "../../../tests/fixtures/events/heartbeat.json";

// Round 5: reconstructed from reading embodiment/daemon/app.py directly
// (see src/fixtures/daemon/README.md for full provenance -- not a literal
// curl capture, since that would require opening the live daemon's
// install-secret file, forbidden by the task-agent preamble).
import { FIXTURES_DIR, setUp, setUpWithReconnectKey } from "./eventStreamTestSupport";

describe("useEventStream", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  describe("every one of the committed fixture files, fed as raw file text", () => {
    for (const kind of EVENT_KINDS) {
      it(`parses tests/fixtures/events/${kind}.json's raw file text correctly`, () => {
        const raw = readFileSync(join(FIXTURES_DIR, `${kind}.json`), "utf8");
        const fixture = JSON.parse(raw) as { data: Record<string, unknown> };
        const { result, source } = setUp();
        act(() => {
          source.open();
          source.emitRaw(kind, raw);
        });

        const field = (result.current as unknown as Record<string, unknown>)[kind] as
          | { data: Record<string, unknown> }
          | undefined;

        if (kind === "transcript" || kind === "reply") {
          expect(result.current.transcript).toHaveLength(1);
          expect(result.current.transcript[0]?.data).toEqual(fixture.data);
        } else if (kind === "degradation") {
          expect(result.current.degradations).toHaveLength(1);
          expect(result.current.degradations[0]?.data).toEqual(fixture.data);
        } else if (kind === "heartbeat") {
          expect(result.current.lastHeartbeatAtMs).not.toBeNull();
        } else if (kind === "stream") {
          // Live text (d5) is folded into a map by request id, not kept as events.
          const d = fixture.data as { request_id: string; channel: "reasoning" | "content"; text: string };
          expect(result.current.liveText[d.request_id]?.[d.channel]).toBe(d.text);
        } else if (kind === "mesh") {
          // Mesh events accumulate in a bounded list, like degradations.
          expect(result.current.mesh).toHaveLength(1);
          expect(result.current.mesh[0]?.data).toEqual(fixture.data);
        } else if (kind === "run") {
          expect(result.current.runs).toHaveLength(1);
          expect(result.current.runs[0]?.data).toEqual(fixture.data);
        } else if (kind === "arrival") {
          expect(result.current.arrivals).toHaveLength(1);
          expect(result.current.arrivals[0]?.data).toEqual(fixture.data);
        } else {
          expect(field?.data).toEqual(fixture.data);
        }
        expect(result.current.droppedFrames).toBe(0);
      });
    }
  });

  // Round 3 item #1: t16's guard refuses GET /api/events until the
  // embodiment_secret cookie is set; the app sets that cookie only after
  // the operator submits the secret, which happens strictly after this
  // hook's own connect effect has already fired once. EventSource has no
  // "reconnect now" method, so a `reconnectKey` option lets the caller force
  // a close+reopen without touching `url`.
  describe("reconnectKey — forcing a reconnect after the secret cookie is set", () => {
    it("opens a fresh EventSource when reconnectKey changes", () => {
      const { rerender } = setUpWithReconnectKey(0);
      expect(FakeSSEConnection.instances).toHaveLength(1);
      rerender({ reconnectKey: 1 });
      expect(FakeSSEConnection.instances).toHaveLength(2);
    });

    it("closes the previous EventSource when reconnecting", () => {
      const { rerender } = setUpWithReconnectKey(0);
      const first = FakeSSEConnection.latest();
      rerender({ reconnectKey: 1 });
      expect(first.closed).toBe(true);
    });

    it("does NOT reconnect merely on re-render when reconnectKey is unchanged", () => {
      const { rerender } = setUpWithReconnectKey(0);
      rerender({ reconnectKey: 0 });
      rerender({ reconnectKey: 0 });
      expect(FakeSSEConnection.instances).toHaveLength(1);
    });

    it("resets status to connecting on the new connection until it opens", () => {
      const { result, rerender, source } = setUpWithReconnectKey(0);
      act(() => source.open());
      expect(result.current.status).toBe("connected");
      rerender({ reconnectKey: 1 });
      expect(result.current.status).toBe("connecting");
    });
  });

  // Round 3 item #1: distinguish "never got to open at all" (very likely the
  // guard refusing the secret -- REFUSED_SECRET_CODE / status 401) from
  // "was connected, then the connection dropped" (a real disconnect). The
  // browser's EventSource never exposes an HTTP status code to JS, so this
  // is the best signal available: an error before the FIRST successful open.
  describe("unauthorized vs disconnected (round 3 item #1)", () => {
    it("reports 'unauthorized' when the connection errors before ever opening", () => {
      const { result, source } = setUp();
      act(() => source.error());
      expect(result.current.status).toBe("unauthorized");
    });

    it("reports 'disconnected', not 'unauthorized', when the connection opened first and then errored", () => {
      const { result, source } = setUp();
      act(() => {
        source.open();
        source.error();
      });
      expect(result.current.status).toBe("disconnected");
    });

    it("reports 'disconnected', not 'unauthorized', once the heartbeat stops after a successful open", () => {
      const { result, source } = setUp();
      act(() => {
        source.open();
        source.emit("heartbeat", heartbeatFixture);
        vi.advanceTimersByTime(DISCONNECTED_AFTER_MS + 1000);
      });
      expect(result.current.status).toBe("disconnected");
    });

    it("clears 'unauthorized' once a reconnect actually opens", () => {
      const { result, rerender, source: firstSource } = setUpWithReconnectKey(0);
      act(() => firstSource.error());
      expect(result.current.status).toBe("unauthorized");
      rerender({ reconnectKey: 1 });
      const secondSource = FakeSSEConnection.latest();
      act(() => secondSource.open());
      expect(result.current.status).toBe("connected");
    });
  });

  // Round 5 [LIVE, MAJOR]: a viewer connecting after the ear was already
  // attached/muted/etc received NO snapshot over SSE, only future changes
  // -- mic/clients/recall stayed "unknown" forever. GET /api/status is
  // fetched on every successful open and reseeds them from the daemon's
  // REAL status()['ear']/['clients']/['recall'] shape (read directly from
  // /home/spark/git/.worktrees.embodiment/realtime-t15/embodiment/daemon/
  // app.py, cross-checked against that file's own test assertions).
});
