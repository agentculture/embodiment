// Test support: the helpers of Waveform.test.tsx, moved out of it unchanged (the 400-line cap).
import type { RafScheduler, ScalableContext2D } from "./Waveform";
import type { EventEnvelope } from "../api/events";
import type { ResizeObserverLike } from "../waveform/hidpi";

export function encode(values: number[]): string {
  const bytes = new Uint8Array(values.map((v) => v & 0xff));
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary);
}

export function featuresEvent(
  overrides: Record<string, unknown> = {},
  seq = 1,
): EventEnvelope<"features"> {
  const mins = Array.from({ length: 16 }, () => -40);
  const maxs = Array.from({ length: 16 }, () => 40);
  return {
    v: 1,
    kind: "features",
    ts: "2026-09-22T12:00:00.000Z",
    seq,
    source: "app://embodiment",
    data: {
      direction: "out",
      env: encode([...mins, ...maxs]),
      level_db: -20,
      noise_floor_db: -60,
      zero_crossing_hz: 200,
      ...overrides,
    },
  };
}

/** A controllable requestAnimationFrame double: `tick()` runs the most
 *  recently scheduled callback exactly once, at the caller's chosen time --
 *  never a real timer, so the test drives frame cadence deterministically. */
export function fakeRaf(): { scheduler: RafScheduler; tick: (nowMs: number) => void; cancelled: number[] } {
  let pending: FrameRequestCallback | null = null;
  let nextId = 1;
  const cancelled: number[] = [];
  const scheduler: RafScheduler = {
    request: (cb) => {
      pending = cb;
      return nextId++;
    },
    cancel: (id) => {
      cancelled.push(id);
      pending = null;
    },
  };
  return {
    scheduler,
    tick: (nowMs: number) => {
      const cb = pending;
      pending = null;
      cb?.(nowMs);
    },
    cancelled,
  };
}

export function fakeContext(): ScalableContext2D {
  return {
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
}

/** A controllable ResizeObserver double: `trigger()` invokes whatever
 *  callback the component last registered; `observedCount`/`disconnected`
 *  let a test assert the wiring itself (observe on mount, disconnect on
 *  unmount) without a real `ResizeObserver` -- jsdom has none at all. */
export function fakeResizeObserverFactory(): {
  factory: (callback: () => void) => ResizeObserverLike;
  trigger: () => void;
  observedCount: () => number;
  disconnected: () => boolean;
} {
  let callback: (() => void) | null = null;
  let observed = 0;
  let disconnected = false;
  return {
    factory: (cb: () => void) => {
      callback = cb;
      return {
        observe: () => {
          observed += 1;
        },
        disconnect: () => {
          disconnected = true;
        },
      };
    },
    trigger: () => callback?.(),
    observedCount: () => observed,
    disconnected: () => disconnected,
  };
}
