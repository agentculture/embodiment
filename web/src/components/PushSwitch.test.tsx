// The Push switch in each state (D5 t24; c47, h35, c49): never "on" before the daemon stored
// the subscription, and honest when push is not available.
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { PushSwitch } from "./PushSwitch";
import { unavailableBecause, type PushEnv } from "../hooks/usePush";

const ENDPOINT = "https://push.example.test/abc";
const KEY = "AQID";

function sub(overrides: Partial<{ unsubscribe: () => Promise<boolean> }> = {}) {
  return {
    endpoint: ENDPOINT,
    toJSON: () => ({ endpoint: ENDPOINT, keys: { p256dh: "a", auth: "b" } }),
    unsubscribe: vi.fn().mockResolvedValue(true),
    ...overrides,
  };
}

interface Rig {
  env: PushEnv;
  register: () => Promise<any>;
  pushManager: { getSubscription: ReturnType<typeof vi.fn>; subscribe: ReturnType<typeof vi.fn> };
  fetchFn: ReturnType<typeof vi.fn>;
  requestPermission: ReturnType<typeof vi.fn>;
  stop: ReturnType<typeof vi.fn>;
}

function rig(opts: {
  existing?: ReturnType<typeof sub> | null;
  permission?: NotificationPermission;
  asked?: NotificationPermission;
  server?: (url: string, init: RequestInit) => Response | Promise<Response>;
  env?: Partial<PushEnv>;
  registerOk?: boolean;
} = {}): Rig {
  const pushManager = {
    getSubscription: vi.fn().mockResolvedValue(opts.existing ?? null),
    subscribe: vi.fn().mockResolvedValue(sub()),
  };
  const requestPermission = vi.fn().mockResolvedValue(opts.asked ?? "granted");
  const stop = vi.fn();
  const server =
    opts.server ??
    ((url: string) =>
      new Response(JSON.stringify(url.endsWith("/key") ? { ok: true, public_key: KEY } : { ok: true, id: "i", removed: true }), {
        status: 200,
      }));
  const fetchFn = vi.fn(async (url: string, init: RequestInit) => server(url, init));
  return {
    env: {
      serviceWorker: {} as ServiceWorkerContainer,
      pushManager: true,
      notification: { permission: opts.permission ?? "default", requestPermission } as any,
      ios: false,
      standalone: false,
      ...opts.env,
    },
    register: async () =>
      opts.registerOk === false
        ? { ok: false, code: "register-failed", stop }
        : { ok: true, registration: { pushManager } as any, stop },
    pushManager,
    fetchFn,
    requestPermission,
    stop,
  };
}

function show(r: Rig) {
  return render(
    <PushSwitch env={r.env} register={r.register} clientOptions={{ fetchFn: r.fetchFn as any }} secret="" />,
  );
}

const status = () => document.getElementById("push-status") as HTMLElement;
const sw = () => screen.getByRole("switch", { name: "Push" });

describe("the switch itself", () => {
  it("is a real switch with an accessible name, off by default, and keyboard reachable", async () => {
    show(rig());
    await waitFor(() => expect(sw()).toHaveAttribute("aria-checked", "false"));
    expect(sw().tagName).toBe("BUTTON");
    expect(sw()).not.toHaveAttribute("tabindex", "-1");
  });

  it("is at least 44 px tall in its stylesheet", async () => {
    const { readFileSync } = await import("node:fs");
    const css = readFileSync(`${process.cwd()}/src/styles/app.css`, "utf8");
    expect(css).toMatch(/\.push__switch \{[^}]*min-height: 44px/);
  });

  it("shows the iPhone note and the three levels", async () => {
    show(rig());
    await waitFor(() => expect(sw()).toHaveAttribute("data-state", "off"));
    expect(screen.getByText("iPhone: from the home screen")).toBeInTheDocument();
    const levels = screen.getByRole("list", { name: "Push levels" });
    expect(levels).toHaveTextContent("Urgent · push");
    expect(levels).toHaveTextContent("Normal · push");
    expect(levels).toHaveTextContent("Quiet · none");
  });

  it("can be turned on from the keyboard", async () => {
    const r = rig();
    const user = userEvent.setup();
    show(r);
    await waitFor(() => expect(sw()).toHaveAttribute("data-state", "off"));
    sw().focus();
    await user.keyboard("{Enter}");
    await waitFor(() => expect(sw()).toHaveAttribute("aria-checked", "true"));
  });
});

describe("turning it on", () => {
  it("asks permission from the tap, subscribes with the server's key, and is on only after the daemon stored it", async () => {
    let release: (r: Response) => void = () => {};
    const r = rig({
      server: (url) =>
        url.endsWith("/subscribe")
          ? new Promise<Response>((resolve) => (release = resolve))
          : new Response(JSON.stringify({ ok: true, public_key: KEY }), { status: 200 }),
    });
    const user = userEvent.setup();
    show(r);
    await waitFor(() => expect(sw()).toHaveAttribute("data-state", "off"));
    await user.click(sw());
    await waitFor(() => expect(r.pushManager.subscribe).toHaveBeenCalled());
    expect(r.requestPermission).toHaveBeenCalledTimes(1);
    expect(Array.from(r.pushManager.subscribe.mock.calls[0][0].applicationServerKey)).toEqual([1, 2, 3]);
    expect(r.pushManager.subscribe.mock.calls[0][0].userVisibleOnly).toBe(true);
    // the daemon has not answered yet: it must not say on
    await waitFor(() => expect(r.fetchFn).toHaveBeenCalledTimes(2));
    expect(sw()).toHaveAttribute("aria-checked", "false");
    expect(sw()).toHaveAttribute("data-state", "working");
    release(new Response(JSON.stringify({ ok: true, id: "i" }), { status: 200 }));
    await waitFor(() => expect(sw()).toHaveAttribute("aria-checked", "true"));
  });

  it("is not on, and takes the browser subscription back, when the daemon refuses it", async () => {
    const made = sub();
    const r = rig({
      server: (url) =>
        url.endsWith("/subscribe")
          ? new Response(JSON.stringify({ ok: false, code: "push-refused-too-many" }), { status: 409 })
          : new Response(JSON.stringify({ ok: true, public_key: KEY }), { status: 200 }),
    });
    r.pushManager.subscribe.mockResolvedValue(made);
    const user = userEvent.setup();
    show(r);
    await waitFor(() => expect(sw()).toHaveAttribute("data-state", "off"));
    await user.click(sw());
    await waitFor(() => expect(sw()).toHaveAttribute("data-state", "failed"));
    expect(sw()).toHaveAttribute("aria-checked", "false");
    expect(made.unsubscribe).toHaveBeenCalled();
    expect(status()).toHaveTextContent("push-refused-too-many");
  });

  it("says denied when the permission is refused at the prompt, and subscribes to nothing", async () => {
    const r = rig({ asked: "denied" });
    const user = userEvent.setup();
    show(r);
    await waitFor(() => expect(sw()).toHaveAttribute("data-state", "off"));
    await user.click(sw());
    await waitFor(() => expect(sw()).toHaveAttribute("data-state", "denied"));
    expect(r.pushManager.subscribe).not.toHaveBeenCalled();
  });

  it("stays off when the prompt is dismissed", async () => {
    const r = rig({ asked: "default" });
    const user = userEvent.setup();
    show(r);
    await waitFor(() => expect(sw()).toHaveAttribute("data-state", "off"));
    await user.click(sw());
    await waitFor(() => expect(r.requestPermission).toHaveBeenCalled());
    await waitFor(() => expect(sw()).toHaveAttribute("data-state", "off"));
    expect(r.pushManager.subscribe).not.toHaveBeenCalled();
  });

  it("says failed when the browser refuses to subscribe", async () => {
    const r = rig();
    r.pushManager.subscribe.mockRejectedValue(new Error("no"));
    const user = userEvent.setup();
    show(r);
    await waitFor(() => expect(sw()).toHaveAttribute("data-state", "off"));
    await user.click(sw());
    await waitFor(() => expect(status()).toHaveTextContent("subscribe-failed"));
  });

  it("says the server has no push when the key route says so", async () => {
    const r = rig({
      server: () => new Response(JSON.stringify({ ok: false, code: "push-not-configured" }), { status: 503 }),
    });
    const user = userEvent.setup();
    show(r);
    await waitFor(() => expect(sw()).toHaveAttribute("data-state", "off"));
    await user.click(sw());
    await waitFor(() => expect(sw()).toHaveAttribute("data-state", "server-off"));
    expect(status()).toHaveTextContent("Push is not set up on this server.");
  });
});

describe("a page opened with a subscription", () => {
  it("is on only after the daemon stored it again", async () => {
    let release: (r: Response) => void = () => {};
    const r = rig({
      existing: sub(),
      server: (url) =>
        url.endsWith("/key")
          ? new Response(JSON.stringify({ ok: true, public_key: KEY }), { status: 200 })
          : new Promise<Response>((resolve) => (release = resolve)),
    });
    show(r);
    await waitFor(() => expect(r.fetchFn).toHaveBeenCalledWith("/api/push/subscribe", expect.anything()));
    expect(sw()).toHaveAttribute("aria-checked", "false");
    release(new Response(JSON.stringify({ ok: true, id: "i" }), { status: 200 }));
    await waitFor(() => expect(sw()).toHaveAttribute("aria-checked", "true"));
  });

  it("is off, with the reason, when the daemon will not hold it", async () => {
    const r = rig({
      existing: sub(),
      server: () => new Response(JSON.stringify({ ok: false, code: "push-refused-bad-endpoint" }), { status: 400 }),
    });
    show(r);
    await waitFor(() => expect(sw()).toHaveAttribute("data-state", "off"));
    expect(sw()).toHaveAttribute("aria-checked", "false");
    expect(status()).toHaveTextContent("push-refused-bad-endpoint");
  });

  it("is off when the daemon cannot be reached", async () => {
    const r = rig({ existing: sub() });
    r.fetchFn.mockRejectedValue(new TypeError("offline"));
    show(r);
    await waitFor(() => expect(sw()).toHaveAttribute("data-state", "off"));
    expect(sw()).toHaveAttribute("aria-checked", "false");
  });
});

describe("turning it off", () => {
  it("unsubscribes the browser and tells the daemon, then says off", async () => {
    const existing = sub();
    const r = rig({ existing });
    const user = userEvent.setup();
    show(r);
    await waitFor(() => expect(sw()).toHaveAttribute("aria-checked", "true"));
    await user.click(sw());
    await waitFor(() => expect(sw()).toHaveAttribute("data-state", "off"));
    expect(existing.unsubscribe).toHaveBeenCalled();
    const calls = r.fetchFn.mock.calls.map((c) => c[0]);
    expect(calls).toContain("/api/push/unsubscribe");
  });

  it("says failed, and stays on, when the browser will not unsubscribe", async () => {
    const existing = sub({ unsubscribe: vi.fn().mockResolvedValue(false) });
    const r = rig({ existing });
    const user = userEvent.setup();
    show(r);
    await waitFor(() => expect(sw()).toHaveAttribute("aria-checked", "true"));
    await user.click(sw());
    await waitFor(() => expect(status()).toHaveTextContent("unsubscribe-failed"));
  });
});

describe("when push is not available, it says why", () => {
  it("no service worker support", async () => {
    show(rig({ env: { serviceWorker: undefined } }));
    expect(sw()).toHaveAttribute("data-state", "unsupported");
    expect(status()).toHaveTextContent("This browser cannot receive push.");
  });

  it("no push manager", () => {
    show(rig({ env: { pushManager: false } }));
    expect(sw()).toHaveAttribute("data-state", "unsupported");
  });

  it("permission denied", () => {
    show(rig({ permission: "denied" }));
    expect(sw()).toHaveAttribute("data-state", "denied");
    expect(status()).toHaveTextContent("blocked");
  });

  it("an iPhone page that is not on the home screen", () => {
    show(rig({ env: { ios: true, standalone: false, pushManager: false } }));
    expect(sw()).toHaveAttribute("data-state", "home-screen");
    expect(status()).toHaveTextContent("home screen");
  });

  it("an iPhone page opened from the home screen can be tried", async () => {
    show(rig({ env: { ios: true, standalone: true } }));
    await waitFor(() => expect(sw()).toHaveAttribute("data-state", "off"));
  });

  it("the worker could not be registered", async () => {
    show(rig({ registerOk: false }));
    await waitFor(() => expect(sw()).toHaveAttribute("data-state", "failed"));
    expect(status()).toHaveTextContent("register-failed");
  });

  it("a tap does nothing while it is unavailable", async () => {
    const r = rig({ permission: "denied" });
    const user = userEvent.setup();
    show(r);
    await user.click(sw());
    expect(r.requestPermission).not.toHaveBeenCalled();
    expect(sw()).toHaveAttribute("aria-disabled", "true");
  });

  it("stops listening for updates when the page goes", async () => {
    const r = rig();
    const view = show(r);
    await waitFor(() => expect(sw()).toHaveAttribute("data-state", "off"));
    view.unmount();
    expect(r.stop).toHaveBeenCalled();
  });
});

describe("unavailableBecause", () => {
  const base: PushEnv = {
    serviceWorker: {} as ServiceWorkerContainer,
    pushManager: true,
    notification: { permission: "default", requestPermission: vi.fn() } as any,
    ios: false,
    standalone: false,
  };

  it("is null when push can be tried", () => {
    expect(unavailableBecause(base)).toBeNull();
  });

  it("puts the home screen before every other reason on an iPhone", () => {
    expect(unavailableBecause({ ...base, ios: true, serviceWorker: undefined })).toBe("home-screen");
  });

  it("is unsupported with no Notification", () => {
    expect(unavailableBecause({ ...base, notification: undefined })).toBe("unsupported");
  });
});
