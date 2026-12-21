// audio/deviceEar.ts
//
// Device voice (owner decision d8): the page's own microphone and speaker as Gwen's ear,
// through the daemon's same-origin `GET /api/ear` relay. One `DeviceEarSession` per page;
// it composes `BrowserEar` (unchanged) with the real browser pieces and adds what a phone
// needs: a state the page can show, a start that does the gesture-bound work first, and an
// end that is clean whichever way it comes (the Live button, a refused permission, a dropped
// socket, the page put in the background).
//
// Order inside `start()`, which the click handler calls directly:
//   1. the AudioContext is created and `resume()` is called before any await, so iPhone
//      Safari counts it as inside the tap;
//   2. the microphone is asked for (the permission prompt is on this tap); refused, the
//      session ends as `denied` and the daemon was never contacted;
//   3. only then the socket opens; the daemon attaches the device ear when the relay is up,
//      and `session.created` makes the session `live`.
// Any end closes the socket (the daemon's relay then detaches the ear), stops the
// microphone's tracks and closes the AudioContext. Nothing here throws.

import type { AudioContextLike } from "./lobes/audio-graph";
import { browserAudioDeps } from "./lobes/audio-graph";
import { MicCapture } from "./lobes/mic-capture";
import { DeltaPlayer } from "./lobes/audio-playback";
import { BrowserEar, type AnalyserLike, type BrowserEarDeps, type SocketLike } from "./browserEar";

export type DeviceEarState = "off" | "starting" | "live" | "denied" | "dropped" | "away" | "failed";

/** How long `starting` may last before the session gives up (no `session.created`). */
export const DEVICE_EAR_START_TIMEOUT_MS = 10_000;

/** The narrow part of `BrowserEar` a session drives; a test passes its own. */
export interface EarLike {
  startPlayback(): void;
  startMic(): Promise<boolean>;
  connect(): void;
  close(): void;
  status(): { state: string; micState: string | null };
}

export interface SocketHooks {
  onClose(): void;
  onMessage(): void;
}

export interface DeviceEarDeps {
  createContext(): AudioContextLike;
  createEar(wsUrl: string, context: AudioContextLike, hooks: SocketHooks): EarLike;
  setTimer(fn: () => void, ms: number): unknown;
  clearTimer(handle: unknown): void;
}

/** Hostnames that are this machine: the page there uses the room ear, never the device. */
export function isLoopbackHost(hostname: string): boolean {
  const host = hostname.replace(/^\[|\]$/g, "").toLowerCase();
  return host === "localhost" || host === "::1" || /^127\.\d+\.\d+\.\d+$/.test(host);
}

/** The relay's absolute ws(s) URL from a same-origin path such as `/api/ear`. */
export function earSocketUrl(path: string, location: { protocol: string; host: string }): string {
  const scheme = location.protocol === "https:" ? "wss:" : "ws:";
  return `${scheme}//${location.host}${path}`;
}

/** A `SocketLike` over *socket* that also tells *hooks* when it closes or hears anything. */
export function observeSocket(socket: SocketLike, hooks: SocketHooks): SocketLike {
  const wrapper: SocketLike = {
    get readyState() {
      return socket.readyState;
    },
    send: (data) => socket.send(data),
    close: (code, reason) => socket.close(code, reason),
    onopen: null,
    onclose: null,
    onerror: null,
    onmessage: null,
  };
  socket.onopen = () => wrapper.onopen?.();
  socket.onerror = () => wrapper.onerror?.();
  socket.onclose = () => {
    wrapper.onclose?.();
    hooks.onClose();
  };
  socket.onmessage = (event) => {
    wrapper.onmessage?.(event);
    hooks.onMessage();
  };
  return wrapper;
}

/** The real browser pieces. Nothing runs at import time. */
export const browserDeviceEarDeps: DeviceEarDeps = {
  createContext: () => browserAudioDeps.createAudioContext(),
  createEar: (wsUrl, context, hooks) => {
    const deps: BrowserEarDeps = {
      createSocket: (url) => observeSocket(new WebSocket(url) as unknown as SocketLike, hooks),
      createMicCapture: (_context, onAppend, onState) => new MicCapture({ onAppend, onState }),
      createPlayer: (ctx, onState, onStop) => new DeltaPlayer(ctx, { onState, onStop }),
      createAnalyser: (ctx) =>
        (ctx as unknown as { createAnalyser(): AnalyserLike }).createAnalyser(),
    };
    // The secret stays empty: the relay authenticates to the endpoint itself, and drops
    // the auth message `BrowserEar` sends first.
    return new BrowserEar({ wsUrl, secret: "" }, context, deps);
  },
  setTimer: (fn, ms) => setTimeout(fn, ms),
  clearTimer: (handle) => clearTimeout(handle as ReturnType<typeof setTimeout>),
};

export class DeviceEarSession {
  private state: DeviceEarState = "off";
  private ear: EarLike | null = null;
  private context: AudioContextLike | null = null;
  private timer: unknown = null;
  /** Bumped by every start and end, so a late callback of an earlier attempt does nothing. */
  private attempt = 0;

  constructor(
    private readonly wsUrl: string,
    private readonly onState: (state: DeviceEarState) => void,
    private readonly deps: DeviceEarDeps = browserDeviceEarDeps,
  ) {}

  getState(): DeviceEarState {
    return this.state;
  }

  get active(): boolean {
    return this.state === "starting" || this.state === "live";
  }

  /** Call straight from the tap. Resolves once the microphone answered; never rejects. */
  async start(): Promise<void> {
    if (this.active) return;
    const attempt = ++this.attempt;
    this.set("starting");
    let ear: EarLike;
    try {
      this.context = this.deps.createContext();
      // Inside the tap, before any await (iPhone Safari): a failed resume is not fatal.
      void this.context.resume().catch(() => undefined);
      ear = this.deps.createEar(this.wsUrl, this.context, {
        onClose: () => this.socketClosed(attempt),
        onMessage: () => this.heard(attempt),
      });
      this.ear = ear;
      ear.startPlayback();
    } catch {
      this.end("failed");
      return;
    }
    let started = false;
    try {
      started = await ear.startMic();
    } catch {
      started = false;
    }
    if (attempt !== this.attempt) {
      // Ended while the prompt was up: a microphone granted late is released here.
      try {
        ear.close();
      } catch {
        // never throw on teardown
      }
      return;
    }
    if (!started) {
      this.end(ear.status().micState === "denied" ? "denied" : "failed");
      return;
    }
    ear.connect();
    this.timer = this.deps.setTimer(() => {
      if (attempt === this.attempt && this.state === "starting") this.end("failed");
    }, DEVICE_EAR_START_TIMEOUT_MS);
  }

  /** The Live button off (`off`) or the page put away (`away`). Idempotent. */
  stop(reason: "off" | "away" = "off"): void {
    if (!this.active && this.ear === null) {
      if (reason === "off") this.set("off");
      return;
    }
    this.end(reason);
  }

  private heard(attempt: number): void {
    if (attempt !== this.attempt || this.state !== "starting") return;
    if (this.ear?.status().state === "live") {
      this.clearTimer();
      this.set("live");
    }
  }

  private socketClosed(attempt: number): void {
    if (attempt !== this.attempt || !this.active) return;
    this.end("dropped");
  }

  private end(state: DeviceEarState): void {
    this.attempt += 1;
    this.clearTimer();
    const ear = this.ear;
    const context = this.context;
    this.ear = null;
    this.context = null;
    try {
      ear?.close();
    } catch {
      // never throw on teardown
    }
    try {
      void context?.close?.().catch(() => undefined);
    } catch {
      // never throw on teardown
    }
    this.set(state);
  }

  private clearTimer(): void {
    if (this.timer !== null) this.deps.clearTimer(this.timer);
    this.timer = null;
  }

  private set(state: DeviceEarState): void {
    if (this.state === state) return;
    this.state = state;
    try {
      this.onState(state);
    } catch {
      // a listener that throws must not break the session
    }
  }
}
