// A microphone granted after the session ended (a second tap, pagehide or unmount while the
// permission prompt was up) is released, not left capturing.
import { describe, expect, it } from "vitest";
import { DeviceEarSession, type DeviceEarDeps } from "./deviceEar";
import { BrowserEar } from "./browserEar";
import { MicCapture } from "./lobes/mic-capture";
import { DeltaPlayer } from "./lobes/audio-playback";
import { FakeAudioContext, FakeMediaStream, FakeWorkletNode } from "./lobes/audio-test-doubles";
import { fakeAnalyser, fakeSocket } from "./browserEarTestSupport";

describe("a late microphone grant", () => {
  it("is stopped when the session already ended", async () => {
    const stream = new FakeMediaStream();
    let grant: (s: FakeMediaStream) => void = () => {};
    const context = new FakeAudioContext(48000);
    const deps: DeviceEarDeps = {
      createContext: () => context,
      createEar: (wsUrl, ctx) =>
        new BrowserEar({ wsUrl, secret: "" }, ctx, {
          createSocket: () => fakeSocket(),
          createMicCapture: (_c, onAppend, onState) =>
            new MicCapture({
              onAppend,
              onState,
              deps: {
                isSupported: () => true,
                getUserMedia: () => new Promise((resolve) => (grant = resolve)),
                createAudioContext: () => context,
                createWorkletNode: () => new FakeWorkletNode(),
              },
            }),
          createPlayer: (c, onState, onStop) => new DeltaPlayer(c, { onState, onStop }),
          createAnalyser: () => fakeAnalyser(128),
        }),
      setTimer: () => 0,
      clearTimer: () => undefined,
    };
    const session = new DeviceEarSession("wss://thor/api/ear", () => undefined, deps);
    const started = session.start();
    session.stop("away"); // the page went away while the prompt was up
    grant(stream); // ...and the permission came after
    await started;
    expect(session.getState()).toBe("away");
    expect(stream.tracks.every((t) => t.stopped)).toBe(true);
  });
});
