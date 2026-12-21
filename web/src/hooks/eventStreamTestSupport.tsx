// Test support: the helpers of useEventStream.test.tsx, moved out of it unchanged (the 400-line cap).
import { join } from "node:path";
import { renderHook } from "@testing-library/react";
import { useEventStream } from "./useEventStream";
import { FakeSSEConnection, fakeConnect } from "./fakeSSEConnection";


// Round 5: reconstructed from reading embodiment/daemon/app.py directly
// (see src/fixtures/daemon/README.md for full provenance -- not a literal
// curl capture, since that would require opening the live daemon's
// install-secret file, forbidden by the task-agent preamble).

export const FIXTURES_DIR = join(__dirname, "../../../tests/fixtures/events");
export const TEST_SECRET = "s3cr3t-test";

/** Build a synthetic-but-wire-shaped envelope for tests that need arbitrary
 *  data (bounded-log stress tests) rather than a committed fixture. */
export function envelope(kind: string, data: Record<string, unknown>, seq = 1) {
  return { v: 1, kind, ts: "2026-09-22T12:00:00.000Z", seq, source: "app://embodiment", data };
}

/** A no-op GET /api/status stub -- every existing test that doesn't care
 *  about round 5's status-seeding gets one by default, so `source.open()`
 *  never issues (or waits on) a real network call. `daemon: null` makes
 *  `seedFromStatus` skip every dispatch (falsy `response.daemon` short-
 *  circuits before touching `.ear`/`.clients`/`.recall`), so it is a true
 *  no-op, not merely "resolves to something".
 */
export const NOOP_STATUS_FN = async () => ({ daemon: null }) as unknown as Awaited<
  ReturnType<typeof import("../api/control").fetchStatus>
>;

export function setUp() {
  FakeSSEConnection.reset();
  const { result, unmount } = renderHook(() =>
    useEventStream("/api/events", TEST_SECRET, { connect: fakeConnect, fetchStatusFn: NOOP_STATUS_FN }),
  );
  const source = FakeSSEConnection.latest();
  return { result, unmount, source };
}

export function setUpWithReconnectKey(initialKey: number) {
  FakeSSEConnection.reset();
  const { result, rerender, unmount } = renderHook(
    ({ reconnectKey }: { reconnectKey: number }) =>
      useEventStream("/api/events", TEST_SECRET, {
        connect: fakeConnect,
        reconnectKey,
        fetchStatusFn: NOOP_STATUS_FN,
      }),
    { initialProps: { reconnectKey: initialKey } },
  );
  const source = FakeSSEConnection.latest();
  return { result, rerender, unmount, source };
}
