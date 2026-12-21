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
