// App test support: the helpers of App.test.tsx, moved out of it unchanged (the 400-line cap).
import { act, fireEvent, render, screen, } from "@testing-library/react";
import App, { type AppProps } from "./App";
import { FakeSSEConnection, fakeConnect } from "./hooks/fakeSSEConnection";


/** Build a synthetic-but-wire-shaped envelope, for attack tests that need
 *  arbitrary/malformed `data` rather than a committed fixture. Emitting
 *  only a bare `data`-shaped object (round 1's bug) would now be silently
 *  DROPPED by parseEnvelopeFrame, so an attack payload has to travel
 *  inside a real envelope to actually reach the components under test. */
export function envelope(kind: string, data: Record<string, unknown>, seq = 1) {
  return { v: 1, kind, ts: "2026-09-22T12:00:00.000Z", seq, source: "app://embodiment", data };
}

/** A no-op GET /api/status stub for every test that isn't specifically
 *  about round 5's status seeding -- keeps `source.open()` from issuing
 *  (or waiting on) a real network call. */
export const NOOP_STATUS_FN = async () => ({ daemon: null }) as unknown as Awaited<
  ReturnType<typeof import("./api/control").fetchStatus>
>;

export function renderApp(
  waveformOptions?: AppProps["waveformOptions"],
  { drawer = true }: { drawer?: boolean } = {},
) {
  FakeSSEConnection.reset();
  render(
    <App
      eventStreamOptions={{ connect: fakeConnect, fetchStatusFn: NOOP_STATUS_FN }}
      waveformOptions={waveformOptions}
    />,
  );
  if (drawer) openStatusDrawer();
  return FakeSSEConnection.latest();
}

/** The status drawer (voice controls, recall mode, degradations) is
 *  collapsed by default (t12, decision c2): tests that drive those
 *  controls open it first, the way the operator would. */
export function openStatusDrawer() {
  const toggle = screen.getByRole("button", { name: /status/i });
  if (toggle.getAttribute("aria-expanded") !== "true") fireEvent.click(toggle);
}

/** The install-secret form appears only on an unauthorized stream (t12
 *  AC2): an error before the first open is what the hook reads as
 *  "refused". */
export function refuseStream() {
  act(() => FakeSSEConnection.latest().error());
}

/** Type and apply an install secret through the (unauthorized-only) form. */
export function applySecretViaForm(value: string) {
  refuseStream();
  fireEvent.change(screen.getByLabelText("install secret"), { target: { value } });
  fireEvent.click(screen.getByRole("button", { name: "Apply" }));
}

/** Task t18: the oscilloscope's canvas draw loop, made observable under
 *  jsdom (which has no canvas backend at all -- see `Waveform.test.tsx`'s
 *  own copy of this pattern). `tick()` runs the single most recently
 *  scheduled animation-frame callback. */
export function fakeWaveformSeam() {
  let pending: FrameRequestCallback | null = null;
  const ctx = {
    clearRect: () => {},
    beginPath: () => {},
    moveTo: () => {},
    lineTo: () => {},
    closePath: () => {},
    stroke: () => {},
    fill: () => {},
    fillRect: () => {},
    setTransform: () => {},
    strokeStyle: "",
    fillStyle: "",
    lineWidth: 0,
    globalAlpha: 1,
  };
  return {
    options: {
      contextFactory: () => ctx as never,
      raf: {
        request: (cb: FrameRequestCallback) => {
          pending = cb;
          return 1;
        },
        cancel: () => {
          pending = null;
        },
      },
    },
    tick: (nowMs: number) => {
      const cb = pending;
      pending = null;
      cb?.(nowMs);
    },
  };
}
