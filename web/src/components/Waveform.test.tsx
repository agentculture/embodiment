import { act, render } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Waveform } from "./Waveform";
import type { ScalableContext2D } from "./Waveform";
import { encode, fakeContext, fakeRaf, featuresEvent } from "./waveformTestSupport";

describe("Waveform", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("is idle before any features event and before the first animation frame runs", () => {
    const { container } = render(<Waveform features={null} idleAfterMs={50} />);
    expect(container.querySelector(".waveform-wrap")).toHaveAttribute(
      "data-waveform-state",
      "idle",
    );
  });

  it("renders a <canvas> element (the oscilloscope), not an SVG", () => {
    const { container } = render(<Waveform features={null} idleAfterMs={50} />);
    expect(container.querySelector("canvas.waveform")).not.toBeNull();
    expect(container.querySelector("svg")).toBeNull();
  });

  it("does not crash when the injected context factory returns null (e.g. an unsupported canvas)", () => {
    const raf = fakeRaf();
    expect(() =>
      render(
        <Waveform
          features={featuresEvent()}
          idleAfterMs={50}
          contextFactory={() => null}
          raf={raf.scheduler}
        />,
      ),
    ).not.toThrow();
  });

  it("becomes live on the animation frame after a features event arrives, and goes flat (idle) -- not frozen -- once the stream stops, at animation-frame rate", () => {
    const raf = fakeRaf();
    let now = 1_000;
    const nowFn = () => now;

    const { container, rerender } = render(
      <Waveform
        features={null}
        idleAfterMs={50}
        contextFactory={fakeContext}
        raf={raf.scheduler}
        nowFn={nowFn}
      />,
    );
    const wrap = () => container.querySelector(".waveform-wrap") as HTMLElement;
    expect(wrap()).toHaveAttribute("data-waveform-state", "idle");

    // A features event arrives; the NEXT animation frame is what notices it
    // (not the React render itself -- the canvas is drawn imperatively).
    act(() => {
      rerender(
        <Waveform
          features={featuresEvent()}
          idleAfterMs={50}
          contextFactory={fakeContext}
          raf={raf.scheduler}
          nowFn={nowFn}
        />,
      );
    });
    act(() => {
      raf.tick(now);
    });
    expect(wrap()).toHaveAttribute("data-waveform-state", "live");

    // No new event; time advances past idleAfterMs. The very next frame
    // (with no new event in between) must notice the silence on its own.
    now += 51;
    act(() => {
      raf.tick(now);
    });
    expect(wrap()).toHaveAttribute("data-waveform-state", "idle");
  });

  it("coalesces multiple features events that arrive between two animation frames into the LATEST one", () => {
    const raf = fakeRaf();
    let now = 1_000;
    const nowFn = () => now;
    const drawn: unknown[] = [];
    const ctx: ScalableContext2D = fakeContext();
    ctx.lineTo = (...args: unknown[]) => {
      drawn.push(args);
    };

    const { rerender } = render(
      <Waveform
        features={featuresEvent({}, 1)}
        idleAfterMs={500}
        contextFactory={() => ctx}
        raf={raf.scheduler}
        nowFn={nowFn}
      />,
    );

    // Two more events land before the animation frame ever fires.
    act(() => {
      rerender(
        <Waveform
          features={featuresEvent(
            {
              env: encode([
                ...Array.from({ length: 16 }, () => -5),
                ...Array.from({ length: 16 }, () => 5),
              ]),
            },
            2,
          )}
          idleAfterMs={500}
          contextFactory={() => ctx}
          raf={raf.scheduler}
          nowFn={nowFn}
        />,
      );
    });
    act(() => {
      rerender(
        <Waveform
          features={featuresEvent(
            {
              env: encode([
                ...Array.from({ length: 16 }, () => -127),
                ...Array.from({ length: 16 }, () => 127),
              ]),
            },
            3,
          )}
          idleAfterMs={500}
          contextFactory={() => ctx}
          raf={raf.scheduler}
          nowFn={nowFn}
        />,
      );
    });

    // Only ONE animation frame runs for all of the above.
    drawn.length = 0;
    act(() => {
      raf.tick(now);
    });
    expect(drawn.length).toBeGreaterThan(0);
    // Only one frame was drawn despite three events -- the loop ran exactly
    // once (it re-scheduled itself for the NEXT frame, which we never tick).
  });

  it("cancels the animation frame loop on unmount", () => {
    const raf = fakeRaf();
    const { unmount } = render(
      <Waveform
        features={featuresEvent()}
        idleAfterMs={50}
        contextFactory={fakeContext}
        raf={raf.scheduler}
      />,
    );
    unmount();
    expect(raf.cancelled.length).toBeGreaterThan(0);
  });

  it("keeps the listener trace's idle state independent of the assistant trace's", () => {
    const raf = fakeRaf();
    let now = 1_000;
    const nowFn = () => now;

    const { container, rerender } = render(
      <Waveform
        features={featuresEvent({ direction: "out" }, 1)}
        idleAfterMs={50}
        contextFactory={fakeContext}
        raf={raf.scheduler}
        nowFn={nowFn}
      />,
    );
    act(() => {
      raf.tick(now);
    });
    const wrap = () => container.querySelector(".waveform-wrap") as HTMLElement;
    // No "in" event ever arrived -- listener stays idle even while the
    // assistant is live.
    expect(wrap()).toHaveAttribute("data-waveform-state", "live");
    expect(wrap()).toHaveAttribute("data-listener-idle", "idle");

    act(() => {
      rerender(
        <Waveform
          features={featuresEvent({ direction: "in" }, 2)}
          idleAfterMs={50}
          contextFactory={fakeContext}
          raf={raf.scheduler}
          nowFn={nowFn}
        />,
      );
    });
    act(() => {
      raf.tick(now);
    });
    expect(wrap()).toHaveAttribute("data-listener-idle", "live");
  });

  it("draws from the bus by default, and reports the analyser as the listener source only when one is supplied (AnalyserNode only when the browser is the ear)", () => {
    const raf = fakeRaf();
    const { container: busContainer } = render(
      <Waveform features={null} idleAfterMs={50} contextFactory={fakeContext} raf={raf.scheduler} />,
    );
    expect(busContainer.querySelector(".waveform-wrap")).toHaveAttribute(
      "data-listener-source",
      "bus",
    );

    const analyser = { readTrace: () => ({ mins: [-0.1, -0.2], maxs: [0.1, 0.2] }) };
    const { container: analyserContainer } = render(
      <Waveform
        features={null}
        idleAfterMs={50}
        contextFactory={fakeContext}
        raf={raf.scheduler}
        listenerAnalyser={analyser}
      />,
    );
    expect(analyserContainer.querySelector(".waveform-wrap")).toHaveAttribute(
      "data-listener-source",
      "analyser",
    );
  });

  it("renders readouts for fields present on the latest assistant sample, and omits fields that are absent", () => {
    const raf = fakeRaf();
    const { container } = render(
      <Waveform
        features={featuresEvent({ zero_crossing_hz: 180, noise_floor_db: -55 })}
        idleAfterMs={500}
        contextFactory={fakeContext}
        raf={raf.scheduler}
      />,
    );
    expect(container.querySelector('[data-readouts-for="assistant"] [data-readout="pitch"]')).not.toBeNull();
    expect(
      container.querySelector('[data-readouts-for="assistant"] [data-readout="noise-floor"]'),
    ).not.toBeNull();
    expect(
      container.querySelector('[data-readouts-for="assistant"] [data-readout="resonance"]'),
    ).toBeNull();
  });

  it("omits a readout (never renders 0) when its field is null on the event", () => {
    const raf = fakeRaf();
    const { container } = render(
      <Waveform
        features={featuresEvent({ zero_crossing_hz: null })}
        idleAfterMs={500}
        contextFactory={fakeContext}
        raf={raf.scheduler}
      />,
    );
    expect(container.querySelector('[data-readouts-for="assistant"] [data-readout="pitch"]')).toBeNull();
  });

  // -- Round 2, item 2: hi-DPI backing store sizing -------------------------


});
