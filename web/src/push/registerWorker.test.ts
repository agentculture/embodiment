import { describe, expect, it, vi } from "vitest";
import { WORKER_URL, registerWorker } from "./registerWorker";

function doc(state: "visible" | "hidden" = "hidden") {
  const listeners = new Set<() => void>();
  return {
    visibilityState: state as DocumentVisibilityState,
    addEventListener: vi.fn((_n: string, fn: () => void) => listeners.add(fn)),
    removeEventListener: vi.fn((_n: string, fn: () => void) => listeners.delete(fn)),
    fire: () => listeners.forEach((fn) => fn()),
    listeners,
  };
}

describe("registering the worker on every load", () => {
  it("registers /sw.js at the root with updateViaCache none", async () => {
    const update = vi.fn().mockResolvedValue(undefined);
    const register = vi.fn().mockResolvedValue({ update });
    const out = await registerWorker({ serviceWorker: { register } }, doc());
    expect(out.ok).toBe(true);
    expect(register).toHaveBeenCalledWith(WORKER_URL, { scope: "/", updateViaCache: "none" });
  });

  it("asks for an update when the page becomes visible, not while hidden", async () => {
    const update = vi.fn().mockResolvedValue(undefined);
    const d = doc();
    await registerWorker({ serviceWorker: { register: vi.fn().mockResolvedValue({ update }) } }, d);
    d.fire();
    expect(update).not.toHaveBeenCalled();
    d.visibilityState = "visible";
    d.fire();
    expect(update).toHaveBeenCalledTimes(1);
  });

  it("stops listening when asked", async () => {
    const d = doc();
    const out = await registerWorker(
      { serviceWorker: { register: vi.fn().mockResolvedValue({ update: vi.fn() }) } },
      d,
    );
    out.stop();
    expect(d.listeners.size).toBe(0);
  });

  it("a failed update is not an unhandled rejection", async () => {
    const update = vi.fn().mockRejectedValue(new Error("offline"));
    const d = doc("visible");
    await registerWorker({ serviceWorker: { register: vi.fn().mockResolvedValue({ update }) } }, d);
    d.fire();
    await Promise.resolve();
    expect(update).toHaveBeenCalled();
  });

  it("says so when there is no service worker support", async () => {
    const out = await registerWorker({}, doc());
    expect(out).toMatchObject({ ok: false, code: "no-service-worker" });
  });

  it("says so when registering fails", async () => {
    const out = await registerWorker({ serviceWorker: { register: vi.fn().mockRejectedValue(new Error("x")) } }, doc());
    expect(out).toMatchObject({ ok: false, code: "register-failed" });
  });
});
