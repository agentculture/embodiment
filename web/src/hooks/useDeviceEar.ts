// hooks/useDeviceEar.ts
//
// Device voice (owner decision d8) for the Live button. `mode` is "device" only when the
// daemon names a same-origin ear route (the lane is on) AND this page is not open on a
// loopback origin; everywhere else it is "room" and the Live button does what it always
// did. One session per page; it ends when the page is hidden or left (iPhone Safari stops
// a background page's audio anyway), and on unmount.

import { useCallback, useEffect, useRef, useState } from "react";
import {
  DeviceEarSession,
  earSocketUrl,
  isLoopbackHost,
  type DeviceEarDeps,
  type DeviceEarState,
} from "../audio/deviceEar";

export interface DeviceEar {
  mode: "device" | "room";
  state: DeviceEarState;
  /** Start or end this page's session (call from the tap). */
  toggle: () => void;
}

export interface DeviceEarOptions {
  location?: { protocol: string; host: string; hostname: string };
  deps?: DeviceEarDeps;
}

function currentLocation(): { protocol: string; host: string; hostname: string } {
  if (typeof window === "undefined") return { protocol: "http:", host: "", hostname: "localhost" };
  return window.location;
}

export function useDeviceEar(path: string | null | undefined, options: DeviceEarOptions = {}): DeviceEar {
  const where = options.location ?? currentLocation();
  const mode: "device" | "room" = path && !isLoopbackHost(where.hostname) ? "device" : "room";
  const wsUrl = path ? earSocketUrl(path, where) : "";
  const [state, setState] = useState<DeviceEarState>("off");
  const session = useRef<DeviceEarSession | null>(null);
  const deps = options.deps;

  const toggle = useCallback(() => {
    const current = session.current;
    if (current?.active) {
      current.stop("off");
      return;
    }
    if (mode !== "device") return;
    const next = new DeviceEarSession(wsUrl, setState, deps);
    session.current = next;
    void next.start();
  }, [mode, wsUrl, deps]);

  useEffect(() => {
    if (typeof document === "undefined") return undefined;
    const away = () => {
      if (document.visibilityState === "hidden") session.current?.stop("away");
    };
    const leave = () => session.current?.stop("away");
    document.addEventListener("visibilitychange", away);
    window.addEventListener("pagehide", leave);
    return () => {
      document.removeEventListener("visibilitychange", away);
      window.removeEventListener("pagehide", leave);
      session.current?.stop("off");
    };
  }, []);

  useEffect(() => {
    // The lane turned off, or the route changed, under a running session: end it.
    if (mode !== "device") session.current?.stop("off");
  }, [mode]);

  return { mode, state, toggle };
}
