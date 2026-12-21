// audio/browserEar.ts
//
// The thin, embodiment-owned adaptation the cited `audio/lobes/*` files sit
// under (task t18 instruction: "adapt only in a thin wrapper of your own").
// None of the cited files were changed; this module composes them against
// t14's wire instead of lobes' own server:
//
//   - dial a WebSocket at the configured URL (see `api/realtimeSettings.ts`)
//   - send `{"type":"auth","secret":...}` FIRST, before any audio frame
//     (`embodiment/audio/remote.py`'s own docstring: "accepts exactly ONE
//     JSON message before anything else is processed" -- a wrong/missing/
//     late auth closes the socket with code 1008 and never reads a frame)
//   - relay `MicCapture`'s `input_audio_buffer.append` events over the
//     socket once, and only once, auth has been acknowledged
//   - decode `response.audio.delta` frames the socket receives into
//     `DeltaPlayer`
//   - own an `AnalyserNode`, created and connected ONLY while `MicCapture`
//     is actually capturing (t18 instruction: "AnalyserNode only when the
//     browser is the ear"), exposed as a `ListenerAnalyserSource` for
//     `Waveform`'s listener trace.
//
// Never raises, never blocks (lesson 3 / C3): every public method degrades
// and records rather than throwing, and `status()` reports which listener
// source is actually in effect -- the same "observable, not merely correct"
// requirement `remote.py` states of itself on the server side.
//
// Device voice (owner decision d8, 2026-12-21) wires it to the Live button:
// `audio/deviceEar.ts` drives it against the daemon's same-origin `/api/ear`
// relay, off by default (`EMBODIMENT_DEVICE_VOICE`). The relay drops the auth
// message this module sends first and authenticates to the endpoint itself,
// so the page sends an empty secret and never holds the endpoint's.

import type { AudioContextLike } from "./lobes/audio-graph";
import { MicCapture, type MicCaptureState, type MicStateDetail } from "./lobes/mic-capture";
import { DeltaPlayer, type PlaybackState, type PlaybackStopInfo } from "./lobes/audio-playback";
import { AUDIO_DELTA_EVENT_TYPE, type AppendEvent } from "./lobes/pcm-wire";
import type { ListenerAnalyserSource } from "../components/Waveform";
import type { NormalizedEnvelope } from "../waveform/model";

/** `RemoteEndpoint`'s own first-message contract (`embodiment/audio/
 *  remote.py`): `{"type": "auth", "secret": "..."}`, sent before anything
 *  else, over the socket the browser just opened. */
export const AUTH_MESSAGE_TYPE = "auth";

export type BrowserEarState =
  | "idle"
  | "connecting"
  | "authenticating"
  | "live"
  | "closed"
  | "failed";

/** Degradation codes this module records, prefixed per the task-agent
 *  preamble's lesson 4 ("name the fault the host would look for"). Never
 *  carries the socket's close reason text (lesson 5: no attacker/server-
 *  controlled string in a record) -- only these static, named codes. */
export const DEGRADED_SOCKET_ERROR = "browser_ear.socket_error";
export const DEGRADED_SOCKET_CLOSED = "browser_ear.socket_closed";
export const DEGRADED_UNPARSEABLE_FRAME = "browser_ear.unparseable_frame";
export const DEGRADED_APPEND_BEFORE_AUTH = "browser_ear.append_before_auth";
/** Round 3 (coordinator review, finding 1): `socket.send()` on the auth
 *  frame can throw (the socket closed in the gap between `onopen` firing
 *  and this handler running) -- counted and recorded rather than left to
 *  propagate out of a WebSocket event handler, which this module's own
 *  never-raises contract (see the module docstring) forbids. */
export const DEGRADED_AUTH_SEND_FAILED = "browser_ear.auth_send_failed";
/** Round 3, finding 2: an append attempted while `state === "live"` but the
 *  socket itself has since closed (a race between the socket's internal
 *  close and this module noticing via `onclose`) -- distinct from
 *  `DEGRADED_APPEND_BEFORE_AUTH` (which fires before auth completes) so a
 *  host can tell "too early" apart from "the wire died mid-session". */
export const DEGRADED_APPEND_SOCKET_CLOSED = "browser_ear.append_socket_closed";

/** `remote.py`'s own server->client event on successful auth (see the
 *  module docstring's "mirror image" note: this module decodes the events
 *  lobes' own wire vocabulary names -- `session.created`, `session.updated`,
 *  `response.audio.delta`). This is the ONLY signal this module treats as
 *  "auth accepted" -- round 3 correction: the previous version treated the
 *  auth frame merely being SENT as acceptance, which claimed a state the
 *  server had not yet confirmed. */
export const SESSION_CREATED_EVENT_TYPE = "session.created";
/** `RemoteEndpoint.stop_playback`'s clear (the lobes player's own barge-in name). */
export const INTERRUPTED_EVENT_TYPE = "response.interrupted";

/** The standard `WebSocket.OPEN` numeric ready-state (1) -- this module
 *  never references the `WebSocket` global itself (`SocketLike.readyState`
 *  is typed as a plain `number` so a test double never needs to be an
 *  actual `WebSocket`), so the value is named here instead. */
const WS_OPEN_READY_STATE = 1;

export interface SocketLike {
  readonly readyState: number;
  send(data: string): void;
  close(code?: number, reason?: string): void;
  onopen: (() => void) | null;
  onclose: (() => void) | null;
  onerror: (() => void) | null;
  onmessage: ((event: { data: string }) => void) | null;
}

/** The narrow `AnalyserNode` surface this module reads -- injectable so a
 *  test never needs a real Web Audio graph, mirroring `audio-graph.ts`'s
 *  own pattern for the cited files. */
export interface AnalyserLike {
  readonly frequencyBinCount: number;
  getByteTimeDomainData(out: Uint8Array): void;
  connect(destination: unknown): unknown;
  disconnect(): void;
}

export interface BrowserEarDeps {
  createSocket(url: string): SocketLike;
  createMicCapture(
    context: AudioContextLike,
    onAppend: (event: AppendEvent) => void,
    onState: (state: MicCaptureState, detail: MicStateDetail) => void,
  ): MicCapture;
  createPlayer(
    context: AudioContextLike,
    onState: (state: PlaybackState) => void,
    onStop: (info: PlaybackStopInfo) => void,
  ): DeltaPlayer;
  createAnalyser(context: AudioContextLike): AnalyserLike;
}

export interface BrowserEarConfig {
  wsUrl: string;
  secret: string;
}

/** How many buckets `listenerAnalyserSource().readTrace()` reports -- the
 *  same count the bus `features` envelope uses (`ENVELOPE_POINTS` in
 *  `audio/envelope.ts`), so `Waveform`'s draw code treats an analyser-backed
 *  trace exactly like a bus-backed one, with no special-casing. */
const ANALYSER_BUCKETS = 16;

/** `getByteTimeDomainData` centers silence at 128 (unsigned byte PCM) --
 *  converted to the SAME min/max-per-bucket `NormalizedEnvelope` shape
 *  `waveform/model.ts`'s `sampleFromFeatures` produces from the bus (round
 *  2: previously collapsed to one peak-magnitude number per bucket, which
 *  drew as a single sawtooth line rather than a min line and a max line),
 *  so one draw path serves both sources with no special-casing. */
function analyserBytesToEnvelope(bytes: Uint8Array, bucketCount: number): NormalizedEnvelope {
  if (bytes.length === 0) {
    return { mins: new Array(bucketCount).fill(0), maxs: new Array(bucketCount).fill(0) };
  }
  const bucketSize = Math.max(1, Math.floor(bytes.length / bucketCount));
  const mins: number[] = [];
  const maxs: number[] = [];
  for (let b = 0; b < bucketCount; b += 1) {
    let min = 0;
    let max = 0;
    const start = b * bucketSize;
    const end = b === bucketCount - 1 ? bytes.length : start + bucketSize;
    for (let i = start; i < end && i < bytes.length; i += 1) {
      // Signed deviation from silence (128), normalized to [-1, 1] -- the
      // same convention `sampleFromFeatures` uses for the bus envelope's
      // signed int8 mins/maxs.
      const signed = (bytes[i] - 128) / 128;
      if (signed < min) min = signed;
      if (signed > max) max = signed;
    }
    mins.push(Math.max(-1, min));
    maxs.push(Math.min(1, max));
  }
  return { mins, maxs };
}

export interface BrowserEarStatus {
  state: BrowserEarState;
  micState: MicCaptureState | null;
  playbackState: PlaybackState | null;
  /** Which source `listenerAnalyserSource()` is currently reading from --
   *  C3: this is what makes "the browser is the ear" an observable fact,
   *  not an assumption. */
  analyserActive: boolean;
  appendsSentBeforeAuthDropped: number;
  unparseableFramesDropped: number;
  /** Round 3, finding 1: count of auth frames that failed to send. */
  authSendFailures: number;
  /** Round 3, finding 2: count of appends dropped because the socket had
   *  closed even though `state` still read "live" at the time of the call
   *  (a send that threw, or a readyState check that caught it first). */
  appendsDroppedSocketClosed: number;
  /** Round 3, finding 4: count of times `startMic()` was called while a
   *  previous capture session was still attached -- the previous one is
   *  always stopped and its analyser disconnected first, never orphaned. */
  micRestartCount: number;
}

/**
 * One browser-ear session: one socket, one `MicCapture`, one `DeltaPlayer`,
 * one optional `AnalyserNode`. A fresh instance per attempt -- `connect()`
 * is not idempotent-safe to call twice on one instance, mirroring
 * `MicCapture`'s own one-session-per-instance shape.
 */
export class BrowserEar {
  private readonly config: BrowserEarConfig;
  private readonly deps: BrowserEarDeps;
  private readonly context: AudioContextLike;

  private socket: SocketLike | null = null;
  private state: BrowserEarState = "idle";
  private micCapture: MicCapture | null = null;
  private player: DeltaPlayer | null = null;
  private analyser: AnalyserLike | null = null;
  private micState: MicCaptureState | null = null;
  private playbackState: PlaybackState | null = null;
  private appendsSentBeforeAuthDropped = 0;
  private unparseableFramesDropped = 0;
  private authSendFailures = 0;
  private appendsDroppedSocketClosed = 0;
  private micRestartCount = 0;

  constructor(config: BrowserEarConfig, context: AudioContextLike, deps: BrowserEarDeps) {
    this.config = config;
    this.context = context;
    this.deps = deps;
  }

  status(): BrowserEarStatus {
    return {
      state: this.state,
      micState: this.micState,
      playbackState: this.playbackState,
      analyserActive: this.analyser !== null,
      appendsSentBeforeAuthDropped: this.appendsSentBeforeAuthDropped,
      unparseableFramesDropped: this.unparseableFramesDropped,
      authSendFailures: this.authSendFailures,
      appendsDroppedSocketClosed: this.appendsDroppedSocketClosed,
      micRestartCount: this.micRestartCount,
    };
  }

  /**
   * Open the socket and send the auth message the instant it opens --
   * nothing else is ever sent before it. Round 3 correction: `state` only
   * becomes `"live"` once `handleMessage` sees the server's own
   * `session.created` frame (below) -- it stays `"authenticating"` from the
   * moment the auth frame is SENT until that confirmation arrives, so an
   * append attempted in that window is dropped and counted exactly like one
   * attempted before the socket ever opened, satisfying the "auth first,
   * nothing else until it's accepted" contract this module's docstring
   * claims rather than merely asserting it.
   */
  connect(): void {
    this.state = "connecting";
    const socket = this.deps.createSocket(this.config.wsUrl);
    this.socket = socket;

    socket.onopen = () => {
      this.state = "authenticating";
      // Round 3, finding 1: `send()` can throw (the socket closed in the
      // gap between `onopen` firing and this handler running) -- never let
      // that propagate out of a WebSocket event handler, which nothing
      // downstream is set up to catch.
      try {
        socket.send(JSON.stringify({ type: AUTH_MESSAGE_TYPE, secret: this.config.secret }));
      } catch {
        this.authSendFailures += 1;
        this.state = "failed";
      }
    };
    socket.onerror = () => {
      this.state = "failed";
    };
    socket.onclose = () => {
      if (this.state !== "failed") this.state = "closed";
    };
    socket.onmessage = (event) => this.handleMessage(event.data);
  }

  private handleMessage(raw: string): void {
    let parsed: unknown;
    try {
      parsed = JSON.parse(raw);
    } catch {
      this.unparseableFramesDropped += 1;
      return;
    }
    if (typeof parsed !== "object" || parsed === null) {
      this.unparseableFramesDropped += 1;
      return;
    }
    const obj = parsed as Record<string, unknown>;
    if (obj.type === SESSION_CREATED_EVENT_TYPE && this.state === "authenticating") {
      this.state = "live";
      return;
    }
    // The endpoint's barge-in: drop everything scheduled, at once (d8).
    if (obj.type === INTERRUPTED_EVENT_TYPE) this.player?.stop("interrupted");
    // `RemoteEndpoint` names the payload `delta` (the realtime wire); `audio` kept for lobes.
    const audio = typeof obj.delta === "string" ? obj.delta : obj.audio;
    if (obj.type === AUDIO_DELTA_EVENT_TYPE && typeof audio === "string" && this.player) {
      this.player.enqueueDelta(audio);
    }
  }

  /** Relay one append frame -- dropped and counted (never sent) if auth
   *  has not completed yet (`state !== "live"`) or the socket has since
   *  closed underneath an otherwise-"live" state (round 3, finding 2: a
   *  race between the socket's own close and this module noticing via
   *  `onclose`). A `send()` that itself throws is caught and counted the
   *  same way -- never an exception out of `MicCapture`'s `onAppend`
   *  callback, which this module owns and which `MicCapture` itself is not
   *  written to expect to throw. */
  private sendAppend(event: AppendEvent): void {
    if (!this.socket || this.state !== "live") {
      this.appendsSentBeforeAuthDropped += 1;
      return;
    }
    if (this.socket.readyState !== WS_OPEN_READY_STATE) {
      this.appendsDroppedSocketClosed += 1;
      return;
    }
    try {
      this.socket.send(JSON.stringify(event));
    } catch {
      this.appendsDroppedSocketClosed += 1;
    }
  }

  /**
   * Start the mic. Creates the `AnalyserNode` and connects it ONLY here --
   * never at construction, never speculatively -- so `status().
   * analyserActive` is true precisely while the browser is genuinely the
   * ear, per t18's instruction.
   *
   * Round 3, finding 4: a second call while a previous capture is still
   * attached first stops that capture and disconnects its analyser --
   * never leaves the old `getUserMedia` stream and `AnalyserNode` orphaned
   * (lesson 6: shutdown is a feature, and that applies to a capture this
   * module is about to replace, not only to `close()`).
   */
  async startMic(): Promise<boolean> {
    if (this.micCapture) {
      this.micCapture.stop();
      this.analyser?.disconnect();
      this.analyser = null;
      this.micRestartCount += 1;
    }
    const micCapture = this.deps.createMicCapture(
      this.context,
      (event) => this.sendAppend(event),
      (state) => {
        this.micState = state;
      },
    );
    this.micCapture = micCapture;
    const started = await micCapture.start(this.context);
    if (started) {
      this.analyser = this.deps.createAnalyser(this.context);
    }
    return started;
  }

  startPlayback(): void {
    this.player = this.deps.createPlayer(
      this.context,
      (state) => {
        this.playbackState = state;
      },
      () => {},
    );
  }

  /** `Waveform`'s listener-trace source while the browser mic is capturing
   *  -- `null` before `startMic()` succeeds, so `Waveform` (and this
   *  module's own README/CLAUDE.md constraint) never claims an analyser is
   *  live when nothing is attached. */
  listenerAnalyserSource(): ListenerAnalyserSource | null {
    if (!this.analyser) return null;
    const analyser = this.analyser;
    return {
      readTrace: () => {
        const bytes = new Uint8Array(analyser.frequencyBinCount);
        analyser.getByteTimeDomainData(bytes);
        return analyserBytesToEnvelope(bytes, ANALYSER_BUCKETS);
      },
    };
  }

  /** Idempotent, never raises, bounded -- tears everything this session
   *  owns down (lesson 6: shutdown is a feature). */
  close(): void {
    this.micCapture?.stop();
    this.analyser?.disconnect();
    this.analyser = null;
    try {
      this.socket?.close();
    } catch {
      // never throw on teardown
    }
    this.socket = null;
    if (this.state !== "failed") this.state = "closed";
  }
}
