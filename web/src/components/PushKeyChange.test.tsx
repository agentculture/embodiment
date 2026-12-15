// A browser subscription made with an older push key (review of b7f4c99, suspected item): the
// page must not store it and say "On" while every push to it fails; it subscribes again with
// the daemon's current key first.
import { render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { PushSwitch } from "./PushSwitch";
import type { PushEnv } from "../hooks/usePush";

const CURRENT_KEY = "AQID"; // bytes 1, 2, 3
const OLD_ENDPOINT = "https://push.example.test/old";
const NEW_ENDPOINT = "https://push.example.test/new";

const subscription = (endpoint: string, key: number[] | null) => ({
  endpoint,
  options: { applicationServerKey: key ? new Uint8Array(key).buffer : null },
  toJSON: () => ({ endpoint, keys: { p256dh: "a", auth: "b" } }),
  unsubscribe: vi.fn().mockResolvedValue(true),
});

function rig(existing: ReturnType<typeof subscription>, subscribe: (options: { applicationServerKey: Uint8Array }) => Promise<unknown>) {
  const posted: { path: string; body: unknown }[] = [];
  const pushManager = { getSubscription: vi.fn().mockResolvedValue(existing), subscribe: vi.fn(subscribe) };
  const fetchFn = vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith("/key")) return new Response(JSON.stringify({ ok: true, public_key: CURRENT_KEY }), { status: 200 });
    posted.push({ path: url, body: JSON.parse(String(init?.body)) });
    return new Response(JSON.stringify({ ok: true, id: "i", removed: true }), { status: 200 });
  });
  const env: PushEnv = {
    serviceWorker: {} as ServiceWorkerContainer,
    pushManager: true,
    notification: { permission: "granted", requestPermission: vi.fn() } as never,
    ios: false,
    standalone: false,
  };
  const register = async () => ({ ok: true as const, registration: { pushManager } as never, stop: vi.fn() });
  render(<PushSwitch env={env} register={register} clientOptions={{ fetchFn: fetchFn as never }} secret="" />);
  return { pushManager, posted };
}
const sw = () => screen.getByRole("switch", { name: "Push" });

describe("a subscription made with another push key", () => {
  it("is replaced by one made with the current key before the page says on", async () => {
    const old = subscription(OLD_ENDPOINT, [9, 9, 9]);
    const fresh = subscription(NEW_ENDPOINT, [1, 2, 3]);
    const r = rig(old, async () => fresh);
    await waitFor(() => expect(sw()).toHaveAttribute("data-state", "on"));
    expect(old.unsubscribe).toHaveBeenCalledTimes(1);
    expect(Array.from(r.pushManager.subscribe.mock.calls[0][0].applicationServerKey as Uint8Array)).toEqual([1, 2, 3]);
    const stored = r.posted.filter((p) => p.path.endsWith("/subscribe"));
    expect(stored).toHaveLength(1);
    expect((stored[0].body as { endpoint: string }).endpoint).toBe(NEW_ENDPOINT);
  });

  it("is left alone when the keys are the same", async () => {
    const same = subscription(OLD_ENDPOINT, [1, 2, 3]);
    const r = rig(same, async () => subscription(NEW_ENDPOINT, [1, 2, 3]));
    await waitFor(() => expect(sw()).toHaveAttribute("data-state", "on"));
    expect(same.unsubscribe).not.toHaveBeenCalled();
    expect(r.pushManager.subscribe).not.toHaveBeenCalled();
  });

  it("is not on when the new subscription cannot be made", async () => {
    const old = subscription(OLD_ENDPOINT, [9, 9, 9]);
    const r = rig(old, async () => {
      throw new Error("refused");
    });
    await waitFor(() => expect(sw()).toHaveAttribute("data-state", "failed"));
    expect(r.posted.filter((p) => p.path.endsWith("/subscribe"))).toHaveLength(0);
  });
});
