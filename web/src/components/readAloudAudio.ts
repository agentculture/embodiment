// readAloudAudio.ts
//
// The silent WAV, object-URL helpers, the made-ahead types and the audio cache
// of ReadAloud.tsx, moved out of it unchanged (the 400-line cap).

import type { ReadingUnit } from "../api/reading";

/** A 12 ms silent WAV, played inside the tap so a later play() after a fetch is allowed. */
export function silentWav(): Blob {
  const n = 100;
  const buf = new ArrayBuffer(44 + n);
  const v = new DataView(buf);
  const w = (o: number, s: string) => [...s].forEach((c, i) => v.setUint8(o + i, c.charCodeAt(0)));
  w(0, "RIFF");
  v.setUint32(4, 36 + n, true);
  w(8, "WAVEfmt ");
  v.setUint32(16, 16, true);
  v.setUint16(20, 1, true);
  v.setUint16(22, 1, true);
  v.setUint32(24, 8000, true);
  v.setUint32(28, 8000, true);
  v.setUint16(32, 1, true);
  v.setUint16(34, 8, true);
  w(36, "data");
  v.setUint32(40, n, true);
  for (let i = 0; i < n; i++) v.setUint8(44 + i, 128);
  return new Blob([buf], { type: "audio/wav" });
}

export function makeUrl(blob: Blob): string {
  try {
    return URL.createObjectURL(blob);
  } catch {
    return "";
  }
}

export function dropUrl(url: string) {
  if (!url) return;
  try {
    URL.revokeObjectURL(url);
  } catch {
    /* nothing held */
  }
}

/** The rest of a paragraph started from its first sentence (d7): its audio, and the share of
 *  the paragraph's text the first sentence holds (the bar's split point). */
export interface Rest {
  audio: Promise<Made>;
  share: number;
}

export type Ready = { kind: "unit"; unit: ReadingUnit; blob: Blob; rest?: Rest } | { kind: "done" } | { kind: "failed"; code: string };

/** d7: a paragraph at least this long, not yet made, starts from its first sentence's audio
 *  while the rest is made (the operator's phone: "send first sentence"). */
export const HEAD_MIN_CHARS = 200;
/** The pause between the first sentence and the rest when they are joined into one file:
 *  the daemon's pause after a full stop (voice.py PAUSE_AFTER_SENTENCE_S). */
export const SENTENCE_PAUSE_S = 0.53;

export const norm = (t: string) => t.replace(/\s+/g, " ").trim();

/** d6 (the operator's phone): how many paragraphs' audio the reader keeps, and how many bytes
 *  at most. Current, previous and next, plus room for a jump back; a paragraph's WAV is
 *  about 1.4 MB per 30 s, so the byte bound holds about two minutes of speech. */
export const KEEP_UNITS = 6;
export const KEEP_BYTES = 12 * 1024 * 1024;

/** Made audio, or the fixed code it failed with. */
export type Made = { blob: Blob; code: null } | { blob: null; code: string };

/** A small LRU of made audio, keyed by the unit's text, so pause/play, Previous and Next play
 *  what was already made. Failures are never kept; one request per text is in flight. */
export class AudioCache {
  private kept = new Map<string, Blob>();
  private making = new Map<string, Promise<Made>>();

  get(text: string): Blob | null {
    const key = norm(text);
    const blob = this.kept.get(key);
    if (!blob) return null;
    this.kept.delete(key);
    this.kept.set(key, blob);
    return blob;
  }

  put(text: string, blob: Blob) {
    const key = norm(text);
    this.kept.delete(key);
    this.kept.set(key, blob);
    let bytes = 0;
    for (const b of this.kept.values()) bytes += b.size;
    for (const [k, b] of this.kept) {
      if (this.kept.size <= KEEP_UNITS && bytes <= KEEP_BYTES) break;
      if (k === key) continue;
      this.kept.delete(k);
      bytes -= b.size;
    }
  }

  /** The audio for *text*: kept, already being made, or made now by *make*. */
  audio(text: string, make: () => Promise<Made>): Promise<Made> {
    const key = norm(text);
    const kept = this.get(text);
    if (kept) return Promise.resolve({ blob: kept, code: null });
    const inFlight = this.making.get(key);
    if (inFlight) return inFlight;
    const made = make()
      .then((m) => {
        if (m.blob) this.put(text, m.blob);
        return m;
      })
      .catch((): Made => ({ blob: null, code: "speak-failed" }))
      .finally(() => this.making.delete(key));
    this.making.set(key, made);
    return made;
  }

  clear() {
    this.kept.clear();
    this.making.clear();
  }
}
