// Device voice (d8): the endpoint's `response.interrupted` silences the device at once,
// and its deltas (payload field `delta`) reach the player.
import { describe, expect, it } from "vitest";
import { AUDIO_DELTA_EVENT_TYPE } from "./lobes/pcm-wire";
import { DeltaPlayer } from "./lobes/audio-playback";
import { FakeAudioContext, type FakeBufferSource } from "./lobes/audio-test-doubles";
import { BrowserEar, INTERRUPTED_EVENT_TYPE, type BrowserEarDeps } from "./browserEar";
import { fakeAnalyser, fakeSocket } from "./browserEarTestSupport";

// 40 samples of pcm16 silence, base64.
const DELTA = btoa(String.fromCharCode(...new Uint8Array(80)));

function rig() {
  const socket = fakeSocket();
  const context = new FakeAudioContext(48000);
  const stops: string[] = [];
  const deps: BrowserEarDeps = {
    createSocket: () => socket,
    createMicCapture: () => {
      throw new Error("not used");
    },
    createPlayer: (ctx, onState, onStop) =>
      new DeltaPlayer(ctx, { onState, onStop: (info) => { stops.push(info.reason); onStop(info); } }),
    createAnalyser: () => fakeAnalyser(128),
  };
  const ear = new BrowserEar({ wsUrl: "ws://x", secret: "" }, context, deps);
  ear.connect();
  ear.startPlayback();
  socket.open();
  const send = (payload: object) => socket.onmessage?.({ data: JSON.stringify(payload) });
  send({ type: "session.created" });
  return { ear, context, stops, send };
}

describe("BrowserEar and the endpoint's clear", () => {
  it("plays the endpoint's `delta` payload", () => {
    const { context, send, ear } = rig();
    send({ type: AUDIO_DELTA_EVENT_TYPE, delta: DELTA });
    expect(context.sources).toHaveLength(1);
    expect(ear.status().playbackState).toBe("playing");
  });

  it("stops and flushes everything scheduled on response.interrupted", () => {
    const { context, send, stops, ear } = rig();
    send({ type: AUDIO_DELTA_EVENT_TYPE, delta: DELTA });
    send({ type: AUDIO_DELTA_EVENT_TYPE, delta: DELTA });
    send({ type: INTERRUPTED_EVENT_TYPE });
    expect((context.sources as FakeBufferSource[]).every((s) => s.stopped)).toBe(true);
    expect(stops).toEqual(["interrupted"]);
    expect(ear.status().playbackState).toBe("idle");
  });

  it("a clear with nothing playing does nothing, and audio after a clear plays", () => {
    const { context, send, stops } = rig();
    send({ type: INTERRUPTED_EVENT_TYPE });
    expect(stops).toEqual([]);
    send({ type: AUDIO_DELTA_EVENT_TYPE, delta: DELTA });
    send({ type: INTERRUPTED_EVENT_TYPE });
    send({ type: AUDIO_DELTA_EVENT_TYPE, delta: DELTA });
    const last = context.sources[context.sources.length - 1] as FakeBufferSource;
    expect(last.stopped).toBe(false);
    expect(last.startedAt).not.toBeNull();
  });
});

// The barge-in decider's pause: the endpoint sends the same clear, holds the unheard audio
// and, on resume, sends it again from where the device was. The page needs no new event.
describe("BrowserEar across the endpoint's pause and resume", () => {
  it("is silent after the pause's clear and plays the re-sent audio in order on resume", () => {
    const { context, send, stops, ear } = rig();
    send({ type: AUDIO_DELTA_EVENT_TYPE, delta: DELTA });
    send({ type: AUDIO_DELTA_EVENT_TYPE, delta: DELTA });
    const beforePause = context.sources.length;
    send({ type: INTERRUPTED_EVENT_TYPE }); // pause
    expect((context.sources as FakeBufferSource[]).every((s) => s.stopped)).toBe(true);
    expect(ear.status().playbackState).toBe("idle");
    send({ type: AUDIO_DELTA_EVENT_TYPE, delta: DELTA }); // resume: the held audio again
    send({ type: AUDIO_DELTA_EVENT_TYPE, delta: DELTA });
    const resumed = context.sources.slice(beforePause) as FakeBufferSource[];
    expect(resumed).toHaveLength(2);
    expect(resumed.every((s) => !s.stopped)).toBe(true);
    expect(resumed[1].startedAt ?? 0).toBeGreaterThan(resumed[0].startedAt ?? 0);
    expect(stops).toEqual(["interrupted"]);
    expect(ear.status().playbackState).toBe("playing");
  });
});
