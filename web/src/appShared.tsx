// appShared.tsx
//
// The view, theme, citation and control types, small helpers and the icon, moved out of App.tsx unchanged (the 400-line cap).

import type { Dispatch, SetStateAction } from "react";

export type View = "ask" | "runs" | "library" | "todos" | "stats" | "personas";

export const VIEWS: { id: View; label: string }[] = [
  { id: "ask", label: "Ask" },
  { id: "runs", label: "Runs" },
  { id: "library", label: "Library" },
  { id: "todos", label: "To-dos" },
  { id: "stats", label: "Stats" },
  { id: "personas", label: "Personas" },
];

/** The view a location hash names; anything else (or none) is Ask. */
export function viewFromHash(hash: string): View {
  const id = hash.replace(/^#/, "");
  return VIEWS.some((v) => v.id === id) ? (id as View) : "ask";
}

export function currentHash(): string {
  return typeof window === "undefined" ? "" : window.location.hash;
}

/** A citation's anchor is opaque on the wire; the reader addresses passages by string. */
export function anchorString(anchor: unknown): string | undefined {
  if (typeof anchor === "string") return anchor;
  if (typeof anchor === "number" && Number.isFinite(anchor)) return String(anchor);
  return undefined;
}

export function wide(min: number): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return false;
  return window.matchMedia(`(min-width: ${min}px)`).matches;
}

export type Theme = "light" | "dark" | null;

export function loadTheme(): Theme {
  try {
    const t = window.localStorage.getItem("gwen-theme");
    return t === "light" || t === "dark" ? t : null;
  } catch {
    return null;
  }
}

export interface Citation {
  itemId: string;
  anchor?: string;
}

export type ControlAction = "start" | "stop" | "mute" | "new";

export const ACTION_LABEL: Record<ControlAction, string> = {
  start: "start voice",
  stop: "stop voice",
  mute: "mic mute",
  new: "new conversation",
};

export function Icon({ d, size = 18 }: { d: string; size?: number }) {
  return (
    <svg viewBox="0 0 24 24" width={size} height={size} aria-hidden="true">
      <path d={d} />
    </svg>
  );
}

// The left pane is the conversations; the right pane is the library and the sources.
export const ICON_HISTORY = "M12 7v5l3 2M3.5 12a8.5 8.5 0 1 0 2.5-6M3 4v4h4";
export const ICON_SIDE = "M4 5h16v14H4zM14.5 5v14";

export type Setter<T> = Dispatch<SetStateAction<T>>;

/** Run one control POST; true when the daemon accepted it. */
export type RunControl = (action: ControlAction, call: () => Promise<Response>) => Promise<boolean>;
