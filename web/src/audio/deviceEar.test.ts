import { describe, expect, it, vi } from "vitest";
import {
  DeviceEarSession,
  earSocketUrl,
  isLoopbackHost,
  observeSocket,
  type DeviceEarDeps,
  type DeviceEarState,
  type EarLike,
  type SocketHooks,
} from "./deviceEar";
import { fakeSocket } from "./browserEarTestSupport";
import type { AudioContextLike } from "./lobes/audio-graph";
import { deviceEarPathOf } from "../api/realtimeSettings";

interface Rig {
  deps: DeviceEarDeps;
  ear: EarLike & { closed: number; connected: number; earState: string; micState: string | null };
  hooks: () => SocketHooks;
  context: { resumed: number; closed: number };
  timers: (() => void)[];
  states: DeviceEarState[];
  resolveMic: (ok: boolean) => void;
}

function rig(): Rig {
  let hooks: SocketHooks | null = null;
  let resolveMic: (ok: boolean) => void = () => {};
  const context = { resumed: 0, closed: 0 };
  const timers: (() => void)[] = [];
  const ear = {
    closed: 0,
    connected: 0,
    earState: "idle",
    micState: null as string | null,
    startPlayback: vi.fn(),
    startMic: () =>
      new Promise<boolean>((resolve) => {
        resolveMic = resolve;
      }),
    connect() {
      this.connected += 1;
    },
    close() {
      this.closed += 1;
    },
    status() {
      return { state: this.earState, micState: this.micState };
    },
  };
  const deps: DeviceEarDeps = {
    createContext: () =>
      ({
        resume: () => {
          context.resumed += 1;
          return Promise.resolve();
        },
        close: () => {
          context.closed += 1;
          return Promise.resolve();
        },
      }) as unknown as AudioContextLike,
    createEar: (_url, _context, given) => {
      hooks = given;
      return ear;
    },
    setTimer: (fn) => {
      timers.push(fn);
      return timers.length;
    },
    clearTimer: () => undefined,
  };
  return {
    deps,
    ear,
    hooks: () => hooks as SocketHooks,
    context,
    timers,
    states: [],
    resolveMic: (ok) => resolveMic(ok),
  };
}

function session(r: Rig): DeviceEarSession {
  return new DeviceEarSession("wss://thor/api/ear", (s) => r.states.push(s), r.deps);
}

describe("DeviceEarSession", () => {
  it("resumes audio inside the tap, asks for the mic, then connects and goes live", async () => {
    const r = rig();
    const s = session(r);
    const started = s.start();
    expect(r.context.resumed).toBe(1); // before any await
    expect(r.ear.connected).toBe(0); // the daemon is not contacted before the mic answers
    r.resolveMic(true);
    await started;
    expect(r.ear.connected).toBe(1);
    expect(s.getState()).toBe("starting");
    r.ear.earState = "live";
    r.hooks().onMessage();
    expect(s.getState()).toBe("live");
    s.stop();
    expect(s.getState()).toBe("off");
    expect(r.ear.closed).toBe(1);
    expect(r.context.closed).toBe(1);
    expect(r.states).toEqual(["starting", "live", "off"]);
  });

  it("a refused permission ends as denied and never opens the socket", async () => {
    const r = rig();
    const s = session(r);
    const started = s.start();
    r.ear.micState = "denied";
    r.resolveMic(false);
    await started;
    expect(s.getState()).toBe("denied");
    expect(r.ear.connected).toBe(0);
    expect(r.ear.closed).toBe(1);
  });

  it("a mic that fails otherwise ends as failed", async () => {
    const r = rig();
    const s = session(r);
    const started = s.start();
    r.ear.micState = "no-device";
    r.resolveMic(false);
    await started;
    expect(s.getState()).toBe("failed");
  });

  it("a dropped socket ends the session as dropped and releases the mic", async () => {
    const r = rig();
    const s = session(r);
    const started = s.start();
    r.resolveMic(true);
    await started;
    r.ear.earState = "live";
    r.hooks().onMessage();
    r.hooks().onClose();
    expect(s.getState()).toBe("dropped");
    expect(r.ear.closed).toBe(1);
    // The socket closing after a deliberate stop is not a drop.
    r.hooks().onClose();
    expect(s.getState()).toBe("dropped");
  });

  it("the page going away ends it as away; a stop while the prompt is up wins", async () => {
    const r = rig();
    const s = session(r);
    const started = s.start();
    s.stop("away");
    r.resolveMic(true);
    await started;
    expect(s.getState()).toBe("away");
    expect(r.ear.connected).toBe(0);
  });

  it("no session.created inside the bound ends as failed", async () => {
    const r = rig();
    const s = session(r);
    const started = s.start();
    r.resolveMic(true);
    await started;
    r.timers[0]();
    expect(s.getState()).toBe("failed");
  });

  it("a context that cannot be made fails without throwing", async () => {
    const r = rig();
    r.deps.createContext = () => {
      throw new Error("no audio");
    };
    const s = session(r);
    await s.start();
    expect(s.getState()).toBe("failed");
    s.stop();
    expect(s.getState()).toBe("off");
  });

  it("a listener that throws does not break it, and a second start while active does nothing", async () => {
    const r = rig();
    const s = new DeviceEarSession("wss://thor/api/ear", () => {
      throw new Error("listener");
    }, r.deps);
    const started = s.start();
    void s.start();
    r.resolveMic(true);
    await started;
    expect(r.ear.connected).toBe(1);
  });
});

describe("the device ear's helpers", () => {
  it("knows a loopback host", () => {
    expect(isLoopbackHost("localhost")).toBe(true);
    expect(isLoopbackHost("127.0.0.1")).toBe(true);
    expect(isLoopbackHost("[::1]")).toBe(true);
    expect(isLoopbackHost("thor")).toBe(false);
  });

  it("builds a same-origin socket URL", () => {
    expect(earSocketUrl("/api/ear", { protocol: "https:", host: "thor" })).toBe("wss://thor/api/ear");
    expect(earSocketUrl("/api/ear", { protocol: "http:", host: "thor:8823" })).toBe(
      "ws://thor:8823/api/ear",
    );
  });

  it("reads the route only when status says the ear is on and gives a same-origin path", () => {
    expect(deviceEarPathOf({ realtime_ear_enabled: true, realtime_ws_url: "/api/ear" })).toBe("/api/ear");
    expect(deviceEarPathOf({ realtime_ear_enabled: false, realtime_ws_url: null })).toBeNull();
    expect(deviceEarPathOf({ realtime_ear_enabled: true, realtime_ws_url: "//evil/x" })).toBeNull();
    expect(deviceEarPathOf({ realtime_ear_enabled: true, realtime_ws_url: "ws://x/y" })).toBeNull();
    expect(deviceEarPathOf(null)).toBeNull();
  });

  it("observes a socket's close and messages while passing everything through", () => {
    const raw = fakeSocket();
    const seen: string[] = [];
    const wrapped = observeSocket(raw, {
      onClose: () => seen.push("close"),
      onMessage: () => seen.push("message"),
    });
    const inner: string[] = [];
    wrapped.onopen = () => inner.push("open");
    wrapped.onmessage = (e) => inner.push(e.data);
    wrapped.onclose = () => inner.push("closed");
    wrapped.onerror = () => inner.push("error");
    raw.open();
    expect(wrapped.readyState).toBe(1);
    wrapped.send("x");
    expect(raw.sent).toEqual(["x"]);
    raw.onmessage?.({ data: "hello" });
    raw.onerror?.();
    raw.onclose?.();
    wrapped.close();
    expect(inner).toEqual(["open", "hello", "error", "closed"]);
    expect(seen).toEqual(["message", "close"]);
  });
});
