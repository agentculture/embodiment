import { act, fireEvent, render, renderHook, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { LiveControl, earTag } from "./LiveControl";
import { useDeviceEar } from "../hooks/useDeviceEar";
import * as control from "../api/control";
import type { EventStreamSnapshot } from "../hooks/useEventStream";
import type { DeviceEar } from "../hooks/useDeviceEar";
import type { DeviceEarDeps } from "../audio/deviceEar";

function snapshot(over: Partial<EventStreamSnapshot> = {}): EventStreamSnapshot {
  return {
    features: null,
    s2sRole: null,
    mic: null,
    deviceEarPath: null,
    ...over,
  } as unknown as EventStreamSnapshot;
}

const noWaveform = {
  contextFactory: () => null,
  raf: () => 0,
} as never;

function renderLive(device: DeviceEar | undefined, stream: EventStreamSnapshot, voiceOn = false) {
  const runControl = vi.fn(async (_action: string, call: () => Promise<Response>) => {
    await call();
    return true;
  });
  render(
    <LiveControl
      voiceOn={voiceOn}
      micHot={voiceOn}
      runControl={runControl}
      appliedSecret=""
      stream={stream}
      waveformOptions={noWaveform}
      device={device}
    />,
  );
  return runControl;
}

describe("Live chooses the device (d8)", () => {
  it("in device mode Live toggles this page's session, not the room ear", () => {
    const start = vi.spyOn(control, "startVoice");
    const toggle = vi.fn();
    const runControl = renderLive(
      { mode: "device", state: "off", toggle },
      snapshot({ deviceEarPath: "/api/ear" }),
    );
    fireEvent.click(screen.getByRole("button", { name: "Live voice" }));
    expect(toggle).toHaveBeenCalledTimes(1);
    expect(runControl).not.toHaveBeenCalled();
    expect(start).not.toHaveBeenCalled();
    expect(screen.getByText("off")).toBeTruthy();
    start.mockRestore();
  });

  it("in room mode Live does what it always did", () => {
    const start = vi.spyOn(control, "startVoice").mockResolvedValue(new Response("{}"));
    const toggle = vi.fn();
    const runControl = renderLive({ mode: "room", state: "off", toggle }, snapshot());
    fireEvent.click(screen.getByRole("button", { name: "Live voice" }));
    expect(toggle).not.toHaveBeenCalled();
    expect(runControl).toHaveBeenCalledWith("start", expect.any(Function));
    // The lane off: no ear tag at all, the page as before.
    expect(document.querySelector(".ear-tag")).toBeNull();
    start.mockRestore();
  });

  it("shows the active ear as one word with a dot", () => {
    renderLive(
      { mode: "device", state: "live", toggle: vi.fn() },
      snapshot({
        deviceEarPath: "/api/ear",
        mic: { data: { hot: true, ear: "device" } } as never,
      }),
    );
    const tag = document.querySelector(".ear-tag");
    expect(tag?.textContent).toBe("device");
    expect(tag?.getAttribute("data-tone")).toBe("on");
    expect(screen.getByRole("button", { name: "End live voice" }).getAttribute("aria-pressed")).toBe("true");
  });

  it("names each ending and the room ear", () => {
    expect(earTag({ mode: "device", state: "denied", toggle: vi.fn() }, null)).toEqual({ word: "denied", tone: "warn" });
    expect(earTag({ mode: "device", state: "dropped", toggle: vi.fn() }, null).word).toBe("dropped");
    expect(earTag({ mode: "device", state: "starting", toggle: vi.fn() }, null).tone).toBe("wait");
    expect(earTag(undefined, "host")).toEqual({ word: "room", tone: "on" });
    expect(earTag(undefined, null)).toEqual({ word: "off", tone: "off" });
  });
});

describe("useDeviceEar", () => {
  const away = { protocol: "https:", host: "thor", hostname: "thor" };
  const here = { protocol: "http:", host: "127.0.0.1:8823", hostname: "127.0.0.1" };

  function fakeDeps(): DeviceEarDeps & { asked: number } {
    const deps = {
      asked: 0,
      createContext: () => ({ resume: () => Promise.resolve(), close: () => Promise.resolve() }) as never,
      createEar: () => ({
        startPlayback: () => undefined,
        startMic: () => {
          deps.asked += 1;
          return Promise.resolve(false);
        },
        connect: () => undefined,
        close: () => undefined,
        status: () => ({ state: "idle", micState: "denied" }),
      }),
      setTimer: () => 0,
      clearTimer: () => undefined,
    };
    return deps;
  }

  it("is room mode on loopback or with the lane off, device mode elsewhere", () => {
    expect(renderHook(() => useDeviceEar("/api/ear", { location: here })).result.current.mode).toBe("room");
    expect(renderHook(() => useDeviceEar(null, { location: away })).result.current.mode).toBe("room");
    expect(renderHook(() => useDeviceEar("/api/ear", { location: away })).result.current.mode).toBe("device");
  });

  it("a refused permission shows denied; room mode never starts a session", async () => {
    const deps = fakeDeps();
    const room = renderHook(() => useDeviceEar(null, { location: away, deps }));
    act(() => room.result.current.toggle());
    expect(deps.asked).toBe(0);
    const { result } = renderHook(() => useDeviceEar("/api/ear", { location: away, deps }));
    await act(async () => {
      result.current.toggle();
    });
    expect(deps.asked).toBe(1);
    expect(result.current.state).toBe("denied");
  });

  it("the page hidden ends a running session as away", async () => {
    const deps = fakeDeps();
    deps.createEar = () => ({
      startPlayback: () => undefined,
      startMic: () => Promise.resolve(true),
      connect: () => undefined,
      close: () => undefined,
      status: () => ({ state: "connecting", micState: "capturing" }),
    });
    const { result, unmount } = renderHook(() => useDeviceEar("/api/ear", { location: away, deps }));
    await act(async () => {
      result.current.toggle();
    });
    expect(result.current.state).toBe("starting");
    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    expect(result.current.state).toBe("away");
    visibility.mockRestore();
    unmount();
  });
});
