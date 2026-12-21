/*
 * mic-capture-types.ts — the constants, state types, options and error
 * classification of `mic-capture.ts` (moved out of it unchanged to keep each
 * file under the 400-line cap). `mic-capture.ts` re-exports every name here.
 */

import type { BrowserAudioDeps } from "./audio-graph";
import type { AppendEvent } from "./pcm-wire";

/**
 * Append-frame size.
 *
 * 40 ms sits just above the server's own 32 ms Silero VAD chunk
 * (`protocol.py`'s `VAD_CHUNK_MS`), so our batching adds at most about one
 * VAD chunk of latency to speech-onset detection — which is what barge-in
 * responsiveness is measured against — while keeping the JSON envelope
 * overhead per frame near the 33% base64 floor. 25 frames a second is
 * nothing for a WebSocket.
 */
export const DEFAULT_APPEND_FRAME_MS = 40;

/** Worklet batch size in context-rate samples: 8 render quanta, ~21 ms at 48 kHz. */
export const DEFAULT_WORKLET_BATCH_SAMPLES = 1024;

/** Where {@link MicCapture} loads its processor from (a /public asset, not a bundle). */
export const DEFAULT_WORKLET_URL = "/worklets/pcm-capture-processor.js";

/** The `registerProcessor` name inside that file. */
export const WORKLET_PROCESSOR_NAME = "pcm-capture-processor";

/**
 * The capture state machine.
 *
 * `denied` and `no-device` are first-class states, not a generic failure
 * with a different string in it: a blocked permission and an absent device
 * need different words, a different colour, and a different next step from
 * the user, and both need to be unmistakable against a mic that is simply
 * hearing silence (`capturing`, level 0).
 */
export type MicCaptureState =
  | "idle"
  | "arming"
  | "capturing"
  | "stopped"
  | "denied"
  | "no-device"
  | "unsupported"
  | "failed";

/** Extra context for a state change — the raw error name, a human message. */
export interface MicStateDetail {
  message?: string;
  errorName?: string;
}

export interface MicCaptureOptions {
  /**
   * The rate we ENCODE outbound audio at — the value that travels as the
   * `input_sample_rate` query parameter and comes back echoed in
   * `session.created`. Not the rate reply audio arrives at; see
   * `pcm-wire.ts`'s header.
   */
  inputSampleRate?: number;
  appendFrameMs?: number;
  workletUrl?: string;
  workletBatchSamples?: number;
  onAppend(event: AppendEvent): void;
  onLevel?(level: number): void;
  onState?(state: MicCaptureState, detail: MicStateDetail): void;
  deps?: Partial<BrowserAudioDeps>;
}

/**
 * The audio constraints, and why each one.
 *
 * - `echoCancellation: true` — the load-bearing one. The spec's confirmed
 *   decision is that AEC lives at the client edge (browser here, firmware on
 *   Reachy, hardware on a mic-speaker unit) and the server does none. Without
 *   it an open mic during playback transcribes the machine talking to itself.
 * - `noiseSuppression: true` — a room's HVAC floor is what makes a VAD
 *   threshold twitchy; suppressing it makes the boundaries the event stream
 *   shows mean something.
 * - `autoGainControl: false` — AGC is a moving multiplier on the signal
 *   level. This site exists partly to tune `VAD_THRESHOLD` by watching
 *   boundary events, and you cannot tune a threshold against an input whose
 *   gain is being silently rewritten under you.
 * - `channelCount: 1` — a request, not a guarantee; the worklet downmixes
 *   regardless, because the wire contract is mono and `parse_session_config`
 *   rejects anything else.
 */
export const MIC_AUDIO_CONSTRAINTS: MediaTrackConstraints = {
  echoCancellation: true,
  noiseSuppression: true,
  autoGainControl: false,
  channelCount: 1,
};

/**
 * Map a getUserMedia rejection onto a state.
 *
 * The two the acceptance criterion names get their own states. Everything
 * else lands in `failed` **carrying its real error name**, so an unexpected
 * failure stays identifiable rather than being flattened into "something
 * went wrong".
 */
export function classifyMicError(error: unknown): { state: MicCaptureState; name: string } {
  const name =
    typeof error === "object" && error !== null && "name" in error
      ? String((error as { name: unknown }).name)
      : "";
  if (name === "NotAllowedError" || name === "PermissionDeniedError" || name === "SecurityError") {
    return { state: "denied", name };
  }
  if (name === "NotFoundError" || name === "DevicesNotFoundError") {
    return { state: "no-device", name };
  }
  return { state: "failed", name: name || "Error" };
}

export function errorMessage(error: unknown): string {
  if (typeof error === "object" && error !== null && "message" in error) {
    const message = String((error as { message: unknown }).message);
    if (message) return message;
  }
  return String(error);
}
