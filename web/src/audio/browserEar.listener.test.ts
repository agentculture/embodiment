import { describe, expect, it, vi } from "vitest";
import {
  BrowserEar,
  type BrowserEarDeps,
} from "./browserEar";
import { fakeAnalyser, fakeContext, makeDeps } from "./browserEarTestSupport";

describe("BrowserEar listener analyser source -- AnalyserNode only when the browser is the ear", () => {
  it("has no analyser source before the mic ever starts", () => {
    const { deps } = makeDeps();
    const ear = new BrowserEar({ wsUrl: "ws://x", secret: "s" }, fakeContext(), deps);
    expect(ear.listenerAnalyserSource()).toBeNull();
    expect(ear.status().analyserActive).toBe(false);
  });

  it("creates and exposes the analyser once mic capture starts successfully", async () => {
    const micCapture = { start: vi.fn(async () => true), stop: vi.fn() };
    const { deps } = makeDeps({
      createMicCapture: () => micCapture as unknown as ReturnType<BrowserEarDeps["createMicCapture"]>,
    });
    const ear = new BrowserEar({ wsUrl: "ws://x", secret: "s" }, fakeContext(), deps);
    const started = await ear.startMic();
    expect(started).toBe(true);
    expect(ear.status().analyserActive).toBe(true);
    const source = ear.listenerAnalyserSource();
    expect(source).not.toBeNull();
    const envelope = source?.readTrace();
    expect(envelope?.mins).toHaveLength(16);
    expect(envelope?.maxs).toHaveLength(16);
  });

  it("stays without an analyser when mic capture fails to start (e.g. permission denied)", async () => {
    const micCapture = { start: vi.fn(async () => false), stop: vi.fn() };
    const { deps } = makeDeps({
      createMicCapture: () => micCapture as unknown as ReturnType<BrowserEarDeps["createMicCapture"]>,
    });
    const ear = new BrowserEar({ wsUrl: "ws://x", secret: "s" }, fakeContext(), deps);
    const started = await ear.startMic();
    expect(started).toBe(false);
    expect(ear.listenerAnalyserSource()).toBeNull();
  });

  it("converts analyser bytes to the same min/max-per-bucket NormalizedEnvelope shape the bus envelope uses", () => {
    const { deps } = makeDeps({ createAnalyser: () => fakeAnalyser(255) }); // full-scale positive
    const ear = new BrowserEar({ wsUrl: "ws://x", secret: "s" }, fakeContext(), deps);
    const micCapture = { start: vi.fn(async () => true), stop: vi.fn() };
    (deps as { createMicCapture: unknown }).createMicCapture = () =>
      micCapture as unknown as ReturnType<BrowserEarDeps["createMicCapture"]>;
    return ear.startMic().then(() => {
      const envelope = ear.listenerAnalyserSource()?.readTrace();
      expect(envelope?.mins).toHaveLength(16);
      expect(envelope?.maxs).toHaveLength(16);
      envelope?.maxs.forEach((v) => {
        expect(v).toBeGreaterThanOrEqual(-1);
        expect(v).toBeLessThanOrEqual(1);
      });
      // Every analyser byte is 255 (constant full-scale positive), so the
      // bucket never sees a value below the initial min=0 -- the min line
      // stays 0 and the max line saturates near +1 (|255-128|/128, clamped).
      expect(envelope?.mins[0]).toBe(0);
      expect(envelope?.maxs[0]).toBeCloseTo(127 / 128, 5);
    });
  });

  it("removes the analyser on close (shutdown tears down everything it owns)", async () => {
    const disconnect = vi.fn();
    const { deps } = makeDeps({
      createAnalyser: () => ({ ...fakeAnalyser(200), disconnect }),
    });
    const micCapture = { start: vi.fn(async () => true), stop: vi.fn() };
    (deps as { createMicCapture: unknown }).createMicCapture = () =>
      micCapture as unknown as ReturnType<BrowserEarDeps["createMicCapture"]>;
    const ear = new BrowserEar({ wsUrl: "ws://x", secret: "s" }, fakeContext(), deps);
    await ear.startMic();
    ear.close();
    expect(disconnect).toHaveBeenCalledTimes(1);
    expect(ear.listenerAnalyserSource()).toBeNull();
  });

  it("round 3, finding 4: a second startMic() stops and disconnects the previous capture/analyser -- never orphans them", async () => {
    const stops = [vi.fn(), vi.fn()];
    const disconnects = [vi.fn(), vi.fn()];
    let micCalls = 0;
    let analyserCalls = 0;
    const { deps } = makeDeps({
      createMicCapture: () => {
        const stop = stops[micCalls];
        micCalls += 1;
        return { start: vi.fn(async () => true), stop } as unknown as ReturnType<
          BrowserEarDeps["createMicCapture"]
        >;
      },
      createAnalyser: () => {
        const disconnect = disconnects[analyserCalls];
        analyserCalls += 1;
        return { ...fakeAnalyser(200), disconnect };
      },
    });
    const ear = new BrowserEar({ wsUrl: "ws://x", secret: "s" }, fakeContext(), deps);

    await ear.startMic();
    expect(stops[0]).not.toHaveBeenCalled();
    expect(disconnects[0]).not.toHaveBeenCalled();
    expect(ear.status().micRestartCount).toBe(0);

    await ear.startMic();
    expect(stops[0]).toHaveBeenCalledTimes(1); // the FIRST capture was stopped
    expect(disconnects[0]).toHaveBeenCalledTimes(1); // the FIRST analyser was disconnected
    expect(stops[1]).not.toHaveBeenCalled(); // the new one is still running
    expect(ear.status().micRestartCount).toBe(1);
    expect(ear.status().analyserActive).toBe(true); // still an (new) analyser attached
  });
});
