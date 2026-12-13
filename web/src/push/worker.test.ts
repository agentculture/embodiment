// The service worker's logic (D5 t24; c47, h35): loaded as plain text, as the build copies it,
// and run against fake globals. No browser, no network.
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it, vi } from "vitest";
import { PLACEHOLDER, VERSION_RE, SCHEMA, stamp, versionOf } from "../../scripts/worker-version.mjs";

const SOURCE = readFileSync(join(process.cwd(), "public", "sw.js"), "utf8");

interface Exports {
  VERSION: string;
  parsePush: (text: string) => { level: string; count: number } | null;
  notificationFor: (text: string) => { title: string; options: Record<string, unknown> };
  focusOrOpen: (c: unknown, origin: string, path: string) => Promise<unknown>;
  register: (scope: unknown) => void;
}

function load(source = SOURCE): Exports {
  const mod: { exports: Partial<Exports> } = { exports: {} };
  new Function("self", "module", source)({}, mod);
  return mod.exports as Exports;
}

const worker = load();
const push = (level: unknown, count: unknown) => JSON.stringify({ level, count });

describe("what a push shows", () => {
  it("is the level word and the count, with the app's name", () => {
    const { title, options } = worker.notificationFor(push("urgent", 1));
    expect(title).toBe("Gwen");
    expect(options.body).toBe("Urgent · 1 waiting");
  });

  it("says Normal for a normal arrival and shows the count", () => {
    expect(worker.notificationFor(push("normal", 7)).options.body).toBe("Normal · 7 waiting");
  });

  it("replaces the last one instead of stacking, and renotifies", () => {
    const { options } = worker.notificationFor(push("urgent", 2));
    expect(options.tag).toBe("gwen-arrivals");
    expect(options.renotify).toBe(true);
  });

  it("carries the worker's version in the notification's data and nothing about content", () => {
    const { options } = worker.notificationFor(push("urgent", 2));
    expect(Object.keys(options.data as object).sort()).toEqual(["path", "version"]);
  });

  it("never shows text a push carries beyond the level and the count", () => {
    const text = JSON.stringify({ level: "urgent", count: 2, text: "the door code is 4", title: "x" });
    expect(JSON.stringify(worker.notificationFor(text))).not.toContain("door code");
  });

  it("caps an absurd count", () => {
    expect(worker.notificationFor(push("urgent", 1e9)).options.body).toBe("Urgent · 9999 waiting");
  });

  it.each([
    ["not json", "{{"],
    ["empty", ""],
    ["a quiet level", push("quiet", 1)],
    ["an unknown level", push("loud", 1)],
    ["a zero count", push("urgent", 0)],
    ["a fractional count", push("urgent", 1.5)],
    ["a string count", push("urgent", "3")],
    ["an array", "[1]"],
  ])("still shows one notification, saying only that something waits (%s)", (_name, text) => {
    const { title, options } = worker.notificationFor(text);
    expect(title).toBe("Gwen");
    expect(options.body).toBe("Something is waiting");
  });
});

interface FakeScope {
  listeners: Record<string, (event: any) => void>;
  addEventListener: (name: string, fn: (event: any) => void) => void;
  skipWaiting: ReturnType<typeof vi.fn>;
  registration: { showNotification: ReturnType<typeof vi.fn> };
  clients: { claim: ReturnType<typeof vi.fn>; matchAll: ReturnType<typeof vi.fn>; openWindow: ReturnType<typeof vi.fn> };
  location: { origin: string };
}

function scope(open: unknown[] = []): FakeScope {
  const listeners: FakeScope["listeners"] = {};
  return {
    listeners,
    addEventListener: (name, fn) => {
      listeners[name] = fn;
    },
    skipWaiting: vi.fn().mockResolvedValue(undefined),
    registration: { showNotification: vi.fn().mockResolvedValue(undefined) },
    clients: {
      claim: vi.fn().mockResolvedValue(undefined),
      matchAll: vi.fn().mockResolvedValue(open),
      openWindow: vi.fn().mockResolvedValue("opened"),
    },
    location: { origin: "https://gwen.example.test" },
  };
}

function waitable() {
  const waits: Promise<unknown>[] = [];
  return { waits, waitUntil: (p: Promise<unknown>) => waits.push(p) };
}

describe("the worker's events", () => {
  it("shows the notification when a push arrives", async () => {
    const s = scope();
    worker.register(s);
    const event = { ...waitable(), data: { text: () => push("urgent", 3) } };
    s.listeners.push(event);
    await Promise.all(event.waits);
    expect(s.registration.showNotification).toHaveBeenCalledWith(
      "Gwen",
      expect.objectContaining({ body: "Urgent · 3 waiting" }),
    );
  });

  it("shows one notification for a push with no data", async () => {
    const s = scope();
    worker.register(s);
    const event = { ...waitable(), data: null };
    s.listeners.push(event);
    await Promise.all(event.waits);
    expect(s.registration.showNotification.mock.calls[0][1].body).toBe("Something is waiting");
  });

  it("shows one notification when reading the data throws", async () => {
    const s = scope();
    worker.register(s);
    const event = {
      ...waitable(),
      data: {
        text: () => {
          throw new Error("unreadable");
        },
      },
    };
    s.listeners.push(event);
    await Promise.all(event.waits);
    expect(s.registration.showNotification).toHaveBeenCalledTimes(1);
  });

  it("skips waiting on install and claims the pages on activate, so a release replaces it", async () => {
    const s = scope();
    worker.register(s);
    const install = waitable();
    s.listeners.install(install);
    const activate = waitable();
    s.listeners.activate(activate);
    await Promise.all([...install.waits, ...activate.waits]);
    expect(s.skipWaiting).toHaveBeenCalledTimes(1);
    expect(s.clients.claim).toHaveBeenCalledTimes(1);
  });

  it("focuses an open page of this origin when the notification is tapped", async () => {
    const focus = vi.fn().mockResolvedValue("focused");
    const s = scope([{ url: "https://gwen.example.test/#runs", focus }]);
    worker.register(s);
    const close = vi.fn();
    const event = { ...waitable(), notification: { close } };
    s.listeners.notificationclick(event);
    await Promise.all(event.waits);
    expect(close).toHaveBeenCalled();
    expect(focus).toHaveBeenCalled();
    expect(s.clients.openWindow).not.toHaveBeenCalled();
  });

  it("opens the page when none is open, and never another origin's window", async () => {
    const focus = vi.fn();
    const s = scope([{ url: "https://elsewhere.example.test/", focus }]);
    worker.register(s);
    const event = { ...waitable(), notification: { close: vi.fn() } };
    s.listeners.notificationclick(event);
    await Promise.all(event.waits);
    expect(focus).not.toHaveBeenCalled();
    expect(s.clients.openWindow).toHaveBeenCalledWith("/");
  });

  it("answers a version request with its version", () => {
    const s = scope();
    worker.register(s);
    const postMessage = vi.fn();
    s.listeners.message({ data: { type: "version" }, source: { postMessage } });
    expect(postMessage).toHaveBeenCalledWith({ type: "version", version: worker.VERSION });
  });

  it("ignores a message that is not a version request", () => {
    const s = scope();
    worker.register(s);
    const postMessage = vi.fn();
    s.listeners.message({ data: { type: "other" }, source: { postMessage } });
    s.listeners.message({ data: null, source: { postMessage } });
    expect(postMessage).not.toHaveBeenCalled();
  });
});

describe("the worker fetches nothing", () => {
  it("has no fetch, no importScripts, no XMLHttpRequest and no web address", () => {
    for (const needle of ["fetch(", "importScripts", "XMLHttpRequest", "sendBeacon", "http://", "https://"]) {
      expect(SOURCE).not.toContain(needle);
    }
  });
});

describe("the worker's version (a release replaces it)", () => {
  it("is a placeholder in the source and a stamp in the build", () => {
    expect(SOURCE).toContain(`const VERSION = "${PLACEHOLDER}"`);
  });

  it("is <schema>.<8 hex>", () => {
    expect(versionOf(SOURCE)).toMatch(VERSION_RE);
    expect(versionOf(SOURCE).startsWith(`${SCHEMA}.`)).toBe(true);
  });

  it("changes when the worker's source changes", () => {
    expect(versionOf(SOURCE + "\n// a release")).not.toBe(versionOf(SOURCE));
  });

  it("is the same for the same source", () => {
    expect(versionOf(SOURCE)).toBe(versionOf(SOURCE));
  });

  it("is stamped into every place the placeholder stands, and the stamped worker reports it", () => {
    const { source, version } = stamp(SOURCE);
    expect(source).not.toContain(PLACEHOLDER);
    expect(load(source).VERSION).toBe(version);
  });

  it("refuses a source with no placeholder", () => {
    expect(() => stamp("const VERSION = '1.deadbeef';")).toThrow();
  });
});
