// hooks/usePush.ts
//
// The Push switch's state (D5 t24). The switch is "on" only when this browser holds a push
// subscription AND the daemon stored it: a page opened with a subscription asks the daemon to
// store it again (the route is idempotent) before it says on, and a tap that subscribes says
// on only after the daemon answered ok. Otherwise it says why push is not available, in words:
// no service worker support, permission denied, an iPhone page not opened from the home screen,
// or a server without push.
import { useCallback, useEffect, useRef, useState } from "react";
import {
  PUSH_NOT_CONFIGURED,
  fetchPushKey,
  keyBytes,
  subscribePush,
  unsubscribePush,
  type PushClientOptions,
} from "../api/push";
import { registerWorker, type Registered } from "../push/registerWorker";

export type PushState =
  | "checking" // reading what this browser and the daemon hold
  | "off"
  | "on"
  | "working" // a tap is being carried out
  | "home-screen" // iPhone: push works only from the page added to the home screen
  | "unsupported" // no service worker or push support
  | "denied" // the permission is blocked
  | "server-off" // the daemon has no push
  | "failed"; // something went wrong; `detail` names it

/** The states in which the switch cannot be turned on or off. */
const UNAVAILABLE: readonly PushState[] = ["home-screen", "unsupported", "denied", "server-off", "checking", "working"];

export interface PushEnv {
  /** The browser's APIs; undefined members are what it lacks. */
  serviceWorker?: ServiceWorkerContainer;
  pushManager: boolean;
  notification?: Pick<typeof Notification, "permission" | "requestPermission">;
  /** An iPhone or iPad. */
  ios: boolean;
  /** Opened from the home screen (display mode standalone). */
  standalone: boolean;
}

export function detectEnv(): PushEnv {
  const nav = typeof navigator === "undefined" ? undefined : navigator;
  const ua = nav?.userAgent ?? "";
  const touchMac = /Macintosh/.test(ua) && (nav?.maxTouchPoints ?? 0) > 1;
  let standalone = false;
  try {
    standalone =
      (nav as unknown as { standalone?: boolean } | undefined)?.standalone === true ||
      window.matchMedia("(display-mode: standalone)").matches;
  } catch {
    standalone = false;
  }
  return {
    serviceWorker: nav && "serviceWorker" in nav ? nav.serviceWorker : undefined,
    pushManager: typeof window !== "undefined" && "PushManager" in window,
    notification: typeof Notification === "undefined" ? undefined : Notification,
    ios: /iPhone|iPad|iPod/.test(ua) || touchMac,
    standalone,
  };
}

/** Why push cannot be used here at all, or null when it can be tried. */
export function unavailableBecause(env: PushEnv): PushState | null {
  if (env.ios && !env.standalone) return "home-screen";
  if (!env.serviceWorker || !env.pushManager || !env.notification) return "unsupported";
  if (env.notification.permission === "denied") return "denied";
  return null;
}

/** True when the subscription was made with another key than `key`; false when it cannot tell. */
function madeWithAnotherKey(subscription: PushSubscription, key: string): boolean {
  const made = subscription.options?.applicationServerKey;
  if (!made) return false;
  const have = new Uint8Array(made);
  const want = keyBytes(key);
  return have.length !== want.length || have.some((b, i) => b !== want[i]);
}

export interface UsePushOptions {
  secret?: string;
  env?: PushEnv;
  clientOptions?: PushClientOptions;
  /** Test seam: how the worker is registered. */
  register?: () => Promise<Registered & { stop: () => void }>;
}

export interface PushView {
  state: PushState;
  /** A code, when `state` is failed. */
  detail: string | null;
  /** Whether the switch can be tapped. */
  available: boolean;
  toggle: () => void;
}

interface Held {
  registration: ServiceWorkerRegistration;
  subscription: PushSubscription | null;
}

export function usePush({ secret = "", env, clientOptions, register }: UsePushOptions = {}): PushView {
  const [state, setState] = useState<PushState>("checking");
  const [detail, setDetail] = useState<string | null>(null);
  const held = useRef<Held | null>(null);
  const access = useRef({ secret, clientOptions });
  access.current = { secret, clientOptions };
  const environment = useRef<PushEnv>(env ?? detectEnv());
  const doRegister = useRef(register ?? (() => registerWorker()));

  const fail = useCallback((code: string) => {
    setDetail(code);
    setState(code === PUSH_NOT_CONFIGURED ? "server-off" : "failed");
  }, []);

  useEffect(() => {
    let cancelled = false;
    let stop = () => {};
    const blocked = unavailableBecause(environment.current);
    if (blocked) {
      setState(blocked);
      return;
    }
    void (async () => {
      const worker = await doRegister.current();
      stop = worker.stop;
      if (cancelled) return;
      if (!worker.ok) return fail(worker.code);
      const existing = await worker.registration.pushManager.getSubscription().catch(() => null);
      held.current = { registration: worker.registration, subscription: existing };
      if (!existing) return setState("off");
      // The browser holds one: it is on only once the daemon holds it too, and only when it was
      // made with the key the daemon has now (a regenerated key makes every push to it fail).
      const { secret: s, clientOptions: o } = access.current;
      let current: PushSubscription = existing;
      const key = await fetchPushKey(s, o);
      if (cancelled) return;
      if (!key.ok && key.code === PUSH_NOT_CONFIGURED) return fail(key.code);
      // A key that cannot be read leaves the comparison undone: the store below then says why.
      if (key.ok && madeWithAnotherKey(existing, key.value)) {
        const endpoint = existing.endpoint;
        await existing.unsubscribe().catch(() => false);
        try {
          current = await worker.registration.pushManager.subscribe({
            userVisibleOnly: true,
            applicationServerKey: keyBytes(key.value) as BufferSource,
          });
        } catch {
          held.current = { registration: worker.registration, subscription: null };
          return fail("subscribe-failed");
        }
        held.current = { registration: worker.registration, subscription: current };
        void unsubscribePush(endpoint, s, o); // the daemon forgets the old one; best effort
        if (cancelled) return;
      }
      const stored = await subscribePush(current.toJSON(), s, o);
      if (cancelled) return;
      if (stored.ok) return setState("on");
      if (stored.code === PUSH_NOT_CONFIGURED) return fail(stored.code);
      setState("off");
      setDetail(stored.code);
    })();
    return () => {
      cancelled = true;
      stop();
    };
  }, [fail]);

  const turnOn = useCallback(async () => {
    const env0 = environment.current;
    const here = held.current;
    if (!here || !env0.notification) return;
    const { secret: s, clientOptions: o } = access.current;
    const permission = await env0.notification.requestPermission();
    if (permission === "denied") return setState("denied");
    if (permission !== "granted") return setState("off");
    const key = await fetchPushKey(s, o);
    if (!key.ok) return fail(key.code);
    let made: PushSubscription;
    try {
      made = await here.registration.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: keyBytes(key.value) as BufferSource,
      });
    } catch {
      return fail("subscribe-failed");
    }
    const stored = await subscribePush(made.toJSON(), s, o);
    if (!stored.ok) {
      // The daemon does not hold it: take it back, so this browser is not half subscribed.
      await made.unsubscribe().catch(() => false);
      return fail(stored.code);
    }
    here.subscription = made;
    setDetail(null);
    setState("on");
  }, [fail]);

  const turnOff = useCallback(async () => {
    const here = held.current;
    const current = here?.subscription;
    if (!here || !current) return setState("off");
    const { secret: s, clientOptions: o } = access.current;
    const endpoint = current.endpoint;
    const ended = await current.unsubscribe().catch(() => false);
    if (!ended) return fail("unsubscribe-failed");
    here.subscription = null;
    const told = await unsubscribePush(endpoint, s, o);
    setDetail(told.ok ? null : told.code);
    setState("off");
  }, [fail]);

  const toggle = useCallback(() => {
    if (state !== "on" && state !== "off" && state !== "failed") return;
    const was = state;
    setState("working");
    void (was === "on" ? turnOff() : turnOn());
  }, [state, turnOn, turnOff]);

  return { state, detail, available: !UNAVAILABLE.includes(state), toggle };
}
