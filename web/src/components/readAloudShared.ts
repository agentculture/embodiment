// readAloudShared.ts
//
// The types and pure helpers of ReadAloud.tsx, moved out of it unchanged (the
// 400-line cap). ReadAloud.tsx re-exports every public name.

import type { At, ReadingClientOptions, ReadingUnit } from "../api/reading";

export type ListenStatus =
  | "idle"
  | "loading"
  | "playing"
  | "paused"
  | "stopped"
  | "blocked"
  | "done"
  | "gone"
  | "error";

export interface ListenState {
  status: ListenStatus;
  /** The unit playing, paused or last stopped; null before the first one arrives. */
  unit: ReadingUnit | null;
  /** How far this unit's audio has played, 0..1 (currentTime / duration). */
  played: number;
  /** A fixed failure code (error), never a response body. */
  code: string | null;
  /** A heard report that did not reach the daemon: listening goes on, the position may lag. */
  note: string | null;
}

export interface ListenControls {
  /** Start or continue: at the cursor when `at` is absent. Call from a tap. */
  start: (at?: At) => void;
  pause: () => void;
  /** Continue after a pause: the paragraph plays again from its start. */
  resume: () => void;
  stop: () => void;
  /** The previous (-1) or next (+1) paragraph; nothing is reported heard. */
  move: (delta: -1 | 1) => void;
}

export type AudioFactory = () => HTMLAudioElement;

export interface UseReadAloudOptions {
  itemId: string;
  secret: string;
  clientOptions?: ReadingClientOptions;
  audioFactory?: AudioFactory;
  /** The text of the unit after `unit`, from the reader's copy of the item; null when unknown. */
  peekFollowing?: (unit: ReadingUnit) => string | null;
  /** The text Previous would play from `unit` (d6, made ahead); null when unknown. */
  peekPreceding?: (unit: ReadingUnit) => string | null;
}

export const IDLE: ListenState = { status: "idle", unit: null, played: 0, code: null, note: null };

/** Where Previous (-1) and Next (+1) go from *u*: the paragraph before or after in its
 *  section; across a section edge, the first paragraph of the section before or after; Next
 *  past the end is null. Pure: the buttons and the made-ahead audio (d6) share it. */
export function neighbour(u: ReadingUnit, delta: -1 | 1): At | null {
  if (delta < 0) {
    if (u.paragraph > 0) return { section: u.section, paragraph: u.paragraph - 1 };
    return u.section > 0 ? { section: u.section - 1, paragraph: 0 } : { section: 0, paragraph: 0 };
  }
  if (u.paragraph + 1 < u.paragraphCount) return { section: u.section, paragraph: u.paragraph + 1 };
  return u.section + 1 < u.sectionCount ? { section: u.section + 1, paragraph: 0 } : null;
}

/** How far the current unit has played, for every bar: its audio while it plays, kept while
 * the next one loads, full past the end, empty when paused or stopped (it plays again). */
export function playedOf(state: ListenState): number {
  const { status, played } = state;
  if (status === "done") return 1;
  return status === "playing" || status === "loading" ? played : 0;
}

/** One paragraph's progress (parts folded in) and its section's share. Pure. */
export function progressOf(unit: ReadingUnit, played: number): { paragraph: number; section: number } {
  const p = Math.min(1, Math.max(0, Number.isFinite(played) ? played : 0));
  const paragraph = (unit.part + p) / unit.partCount;
  return { paragraph, section: (unit.paragraph + paragraph) / unit.paragraphCount };
}

/** "phone" or "laptop": which device the audio comes out of. */
export function deviceKind(): "phone" | "laptop" {
  try {
    if (/iPhone|iPod|Android.*Mobile|Mobi/i.test(navigator.userAgent)) return "phone";
    if (typeof window.matchMedia === "function" && window.matchMedia("(pointer: coarse) and (max-width: 860px)").matches) {
      return "phone";
    }
  } catch {
    /* fall through */
  }
  return "laptop";
}
