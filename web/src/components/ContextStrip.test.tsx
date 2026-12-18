// The still strip (D5 t23; c64, h52, c69, h54): dots only, one collapse control the keyboard
// reaches, the collapse remembered for the visitor, no focus or pointer taken from the chat,
// and nothing that moves.
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ContextStrip, STRIP_COLLAPSED_KEY } from "./ContextStrip";
import { readPoints, toStripSet, toneOf, type StripPoints, type StripSet } from "../strip/stripSet";
import type { StripHandle, StripOptions, TumblerApi } from "../strip/viewer";
import { realViewer } from "../strip/realViewer.testkit";

function points(state = "ready", version = "v1", n = 3): StripPoints {
  return readPoints({
    state,
    current: state === "ready",
    version,
    dimensions: 2,
    points: Array.from({ length: n }, (_, i) => ({ order: i, size: 1, vector: [i, 1 - i] })),
  })!;
}

class FakeViewer implements TumblerApi {
  mounts: StripOptions[] = [];
  updates: StripSet[] = [];
  tones: (Map<string, number> | null)[] = [];
  redraws = 0;
  destroyed = 0;
  mountStrip(_el: HTMLElement, options: StripOptions): StripHandle {
    this.mounts.push(options);
    return {
      update: (data) => {
        this.updates.push(data);
        return { ok: true };
      },
      tone: (values) => {
        this.tones.push(values);
        return values?.size ?? 0;
      },
      redraw: () => {
        this.redraws += 1;
      },
      destroy: () => {
        this.destroyed += 1;
        return true;
      },
    };
  }
}

describe("ContextStrip", () => {
  let viewer: FakeViewer;
  const load = () => Promise.resolve(viewer as TumblerApi);
  beforeEach(() => {
    viewer = new FakeViewer();
    window.localStorage.clear();
  });
  afterEach(() => vi.restoreAllMocks());

  it("mounts the still form with the provenance left out and draws the points", async () => {
    render(<ContextStrip points={points()} loadViewer={load} />);
    await waitFor(() => expect(viewer.updates).toHaveLength(1));
    expect(viewer.mounts[0]).toMatchObject({ provenance: false });
    expect(viewer.updates[0].count).toBe(3);
    expect([...(viewer.tones[0] ?? [])]).toEqual([
      ["0", 0],
      ["1", 1],
      ["2", 2],
    ]);
  });

  it("draws again only when the context changed, and keeps the picture while it updates", async () => {
    const { rerender } = render(<ContextStrip points={points("ready", "v1")} loadViewer={load} />);
    await waitFor(() => expect(viewer.updates).toHaveLength(1));
    rerender(<ContextStrip points={points("ready", "v1")} loadViewer={load} />);
    rerender(<ContextStrip points={points("updating", "v2")} loadViewer={load} />);
    expect(viewer.updates).toHaveLength(1);
    rerender(<ContextStrip points={points("ready", "v2", 4)} loadViewer={load} />);
    await waitFor(() => expect(viewer.updates).toHaveLength(2));
    expect(viewer.updates[1].count).toBe(4);
  });

  it("draws the points that arrive while the context is still partly embedded", async () => {
    const { rerender } = render(<ContextStrip points={points("partial", "v1", 3)} loadViewer={load} />);
    await waitFor(() => expect(viewer.updates).toHaveLength(1));
    rerender(<ContextStrip points={points("partial", "v1", 5)} loadViewer={load} />);
    await waitFor(() => expect(viewer.updates).toHaveLength(2));
    expect(viewer.updates[1].count).toBe(5);
  });

  it("draws again when the system's colour scheme changes", async () => {
    const listeners: (() => void)[] = [];
    const removed: (() => void)[] = [];
    vi.spyOn(window, "matchMedia").mockImplementation(
      (query: string) =>
        ({
          matches: false,
          media: query,
          addEventListener: (_: string, fn: () => void) => listeners.push(fn),
          removeEventListener: (_: string, fn: () => void) => removed.push(fn),
        }) as unknown as MediaQueryList,
    );
    const { unmount } = render(<ContextStrip points={points()} loadViewer={load} />);
    await waitFor(() => expect(viewer.updates).toHaveLength(1));
    const before = viewer.redraws;
    act(() => listeners.forEach((fn) => fn()));
    expect(viewer.redraws).toBe(before + 1);
    unmount();
    expect(removed).toEqual(listeners);
  });

  it("shows no text and one control, its collapse button", async () => {
    render(<ContextStrip points={points()} loadViewer={load} />);
    const region = screen.getByRole("region", { name: "Context" });
    expect(region.textContent).toBe("");
    expect(within(region).getAllByRole("button")).toHaveLength(1);
    expect(within(region).getByRole("button", { name: "Collapse" })).toHaveAttribute("aria-expanded", "true");
  });

  it("holds nothing focusable but the collapse button (h52)", () => {
    render(<ContextStrip points={points()} loadViewer={load} />);
    const region = screen.getByRole("region", { name: "Context" });
    const focusable = region.querySelectorAll("a, button, input, select, textarea, [tabindex]");
    expect(focusable).toHaveLength(1);
    expect(focusable[0]).toHaveClass("context-strip__fold");
  });

  it("collapses and opens with one control the keyboard reaches", async () => {
    render(
      <>
        <button type="button">before</button>
        <ContextStrip points={points()} loadViewer={load} />
      </>,
    );
    const user = userEvent.setup();
    await user.tab();
    await user.tab();
    const fold = screen.getByRole("button", { name: "Collapse" });
    expect(fold).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(screen.getByRole("button", { name: "Expand" })).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByRole("region", { name: "Context" })).toHaveAttribute("data-collapsed", "true");
    await user.keyboard(" ");
    expect(screen.getByRole("button", { name: "Collapse" })).toHaveAttribute("aria-expanded", "true");
  });

  it("remembers the collapse for the visitor", async () => {
    const { unmount } = render(<ContextStrip points={points()} loadViewer={load} />);
    await userEvent.click(screen.getByRole("button", { name: "Collapse" }));
    expect(window.localStorage.getItem(STRIP_COLLAPSED_KEY)).toBe("1");
    unmount();
    render(<ContextStrip points={points()} loadViewer={load} />);
    expect(screen.getByRole("button", { name: "Expand" })).toBeInTheDocument();
  });

  it("works with a blocked store", async () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    render(<ContextStrip points={points()} loadViewer={load} />);
    await userEvent.click(screen.getByRole("button", { name: "Collapse" }));
    expect(screen.getByRole("button", { name: "Expand" })).toBeInTheDocument();
  });

  it("draws nothing and shows only the button when the viewer could not load", async () => {
    render(<ContextStrip points={points()} loadViewer={() => Promise.resolve(null)} />);
    await act(async () => {});
    expect(screen.getByRole("button", { name: "Collapse" })).toBeInTheDocument();
  });

  it("destroys the strip when it leaves the page", async () => {
    const { unmount } = render(<ContextStrip points={points()} loadViewer={load} />);
    await waitFor(() => expect(viewer.mounts).toHaveLength(1));
    unmount();
    expect(viewer.destroyed).toBe(1);
  });
});

describe("ContextStrip with the released viewer (the real file): still", () => {
  beforeEach(() => window.localStorage.clear());
  afterEach(() => vi.restoreAllMocks());

  const prefer = (reduce: boolean) => {
    window.matchMedia = vi.fn().mockImplementation((query: string) => ({
      matches: reduce && query.includes("reduce"),
      media: query,
      addEventListener: () => {},
      removeEventListener: () => {},
    })) as unknown as typeof window.matchMedia;
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
  };

  for (const reduce of [false, true]) {
    it(`asks for no animation frame and sets no timer (reduced motion ${reduce ? "on" : "off"})`, async () => {
      prefer(reduce);
      const api = realViewer();
      const frames = vi.spyOn(window, "requestAnimationFrame");
      const timers = vi.spyOn(window, "setTimeout");
      const intervals = vi.spyOn(window, "setInterval");
      const el = document.createElement("div");
      document.body.appendChild(el);
      const strip = api.mountStrip(el, { seed: 7, provenance: false });
      expect(strip.update(toStripSet(points())).ok).toBe(true);
      strip.tone(toneOf(points()));
      strip.redraw();
      await new Promise((resolve) => queueMicrotask(() => resolve(null)));
      expect(frames).not.toHaveBeenCalled();
      expect(timers).not.toHaveBeenCalled();
      expect(intervals).not.toHaveBeenCalled();
      strip.destroy();
      el.remove();
    });
  }

  it("mounts the real still form: no text, nothing focusable, no pointer", async () => {
    prefer(false);
    const api = realViewer();
    render(<ContextStrip points={points()} loadViewer={() => Promise.resolve(api)} />);
    const region = screen.getByRole("region", { name: "Context" });
    await waitFor(() => expect(region.querySelector(".tumbler-still")).not.toBeNull());
    const still = region.querySelector(".tumbler-still") as HTMLElement;
    expect(still.textContent).toBe("");
    expect(still.querySelectorAll("a, button, input, [tabindex]")).toHaveLength(0);
    expect(getComputedStyle(still).pointerEvents).toBe("none");
  });
});
