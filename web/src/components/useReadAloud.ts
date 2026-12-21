// useReadAloud.ts
//
// The read-aloud hook of ReadAloud.tsx, moved out of it unchanged (the 400-line
// cap). See ReadAloud.tsx's header for what it does.

import { useCallback, useEffect, useRef, useState } from "react";
import { speakMessage } from "../api/audio";
import { joinWav, splitHead } from "../audio/wav";
import { fetchNext, reportHeard, type At, type ReadingUnit } from "../api/reading";
import { IDLE, neighbour, type ListenControls, type ListenState, type UseReadAloudOptions } from "./readAloudShared";
import {
  AudioCache,
  HEAD_MIN_CHARS,
  SENTENCE_PAUSE_S,
  dropUrl,
  makeUrl,
  norm,
  silentWav,
  type Made,
  type Ready,
  type Rest,
} from "./readAloudAudio";

export function useReadAloud({ itemId, secret, clientOptions, audioFactory, peekFollowing, peekPreceding }: UseReadAloudOptions): [ListenState, ListenControls] {
  const [state, setState] = useState<ListenState>(IDLE);
  const stateRef = useRef<ListenState>(IDLE);
  const token = useRef(0);
  const audio = useRef<HTMLAudioElement | null>(null);
  const url = useRef("");
  const cache = useRef(new AudioCache());
  const opts = useRef({ itemId, secret, clientOptions, audioFactory, peekFollowing, peekPreceding });
  opts.current = { itemId, secret, clientOptions, audioFactory, peekFollowing, peekPreceding };

  /** One paragraph's audio from the cache, or made (and kept) through /api/speak. */
  const audioOf = useCallback((text: string): Promise<Made> => {
    const { secret: key, clientOptions: co } = opts.current;
    return cache.current.audio(text, () =>
      speakMessage(text, key, co).then((r): Made => {
        if (!r.ok) return { blob: null, code: r.code };
        // A cut answer is never played as the whole unit: it would be reported heard
        // past words that were not spoken (code review of #110). Never kept either.
        return r.truncated ? { blob: null, code: "speak-truncated" } : { blob: r.blob, code: null };
      }),
    );
  }, []);

  const set = useCallback((patch: Partial<ListenState>) => {
    stateRef.current = { ...stateRef.current, ...patch };
    setState(stateRef.current);
  }, []);

  const element = useCallback((): HTMLAudioElement | null => {
    if (!audio.current) {
      try {
        audio.current = (opts.current.audioFactory ?? (() => new Audio()))();
      } catch {
        audio.current = null;
      }
    }
    return audio.current;
  }, []);

  /** d7: once a split paragraph's rest is made, keep the two joined as the paragraph's audio. */
  const keepJoined = useCallback(async (text: string, head: Blob, restAudio: Promise<Made>) => {
    const rest = await restAudio;
    if (!rest.blob) return;
    try {
      const [a, b] = await Promise.all([head.arrayBuffer(), rest.blob.arrayBuffer()]);
      const joined = joinWav(new Uint8Array(a), new Uint8Array(b), SENTENCE_PAUSE_S);
      if (joined) cache.current.put(text, new Blob([joined], { type: "audio/wav" }));
    } catch {
      /* not joined: the next play makes it whole */
    }
  }, []);

  /** Silence the element and detach every handler: nothing it does now is a report. */
  const halt = useCallback(() => {
    const a = audio.current;
    if (!a) return;
    a.onended = null;
    a.onerror = null;
    a.ontimeupdate = null;
    try {
      a.pause();
    } catch {
      /* already stopped */
    }
  }, []);

  const ready = useCallback(async (at: At | undefined): Promise<Ready> => {
    const { itemId: id, secret: key, clientOptions: co } = opts.current;
    const next = await fetchNext(id, key, co, at);
    if (!next.ok) return { kind: "failed", code: next.code };
    if (next.value.done) return { kind: "done" };
    const text = next.value.unit.text;
    const split = !cache.current.get(text) && text.length >= HEAD_MIN_CHARS ? splitHead(text) : null;
    if (split) {
      // The tts lane makes one sentence at a time: the first sentence alone first, then the rest.
      const head = await audioOf(split.head);
      if (head.blob) {
        const restAudio = audioOf(split.rest);
        void keepJoined(text, head.blob, restAudio);
        return { kind: "unit", unit: next.value.unit, blob: head.blob, rest: { audio: restAudio, share: split.head.length / text.length } };
      }
    }
    const made = await audioOf(text);
    if (!made.blob) return { kind: "failed", code: made.code };
    return { kind: "unit", unit: next.value.unit, blob: made.blob };
  }, [audioOf, keepJoined]);

  // Declared before use through refs, so the handlers always see the current ones.
  const playRef = useRef<(t: number, unit: ReadingUnit, blob: Blob, rest?: Rest) => void>(() => {});
  const loadRef = useRef<(t: number, at: At | undefined) => void>(() => {});

  const settle = useCallback(
    (t: number, r: Ready) => {
      if (t !== token.current) return;
      if (r.kind === "unit") playRef.current(t, r.unit, r.blob, r.rest);
      else if (r.kind === "done") set({ status: "done", played: 1 });
      else if (r.code === "library-item-gone") set({ status: "gone", code: r.code });
      else set({ status: "error", code: r.code });
    },
    [set],
  );

  loadRef.current = (t: number, at: At | undefined) => {
    if (t !== token.current) return;
    // played is left as it was: a paragraph just heard stays full while the next one loads
    // (d3: the bar used to snap back to empty between paragraphs).
    set({ status: "loading", code: null });
    void ready(at).then((r) => settle(t, r));
  };

  const onEnded = useCallback(
    (t: number, unit: ReadingUnit) => {
      if (t !== token.current || stateRef.current.status !== "playing" || stateRef.current.unit !== unit) return;
      set({ played: 1 });
      const { itemId: id, secret: key, clientOptions: co } = opts.current;
      void reportHeard(id, unit.position, key, co).then((heard) => {
        if (t !== token.current) return;
        set({ note: heard.ok ? null : heard.code });
        // Continue at the cursor just moved; the prefetched audio is used when it matches.
        loadRef.current(t, undefined);
      });
    },
    [set, settle],
  );

  /** Play one clip of *unit*: its audio fills the bar from *from* over *span*, then *done*. */
  const playClip = (t: number, unit: ReadingUnit, blob: Blob, from: number, span: number, done: () => void) => {
    if (t !== token.current) return;
    const a = element();
    if (!a) {
      set({ status: "error", code: "no-audio", unit });
      return;
    }
    halt();
    dropUrl(url.current);
    url.current = makeUrl(blob);
    a.src = url.current;
    try {
      a.currentTime = 0;
    } catch {
      /* not seekable yet */
    }
    a.ontimeupdate = () => {
      if (t !== token.current) return;
      const d = a.duration;
      if (Number.isFinite(d) && d > 0) set({ played: Math.min(1, from + span * (a.currentTime / d)) });
    };
    a.onerror = () => {
      if (t !== token.current) return;
      halt();
      set({ status: "error", code: "playback-failed" });
    };
    a.onended = done;
    set({ status: "playing", unit, played: from, code: null });
    let started: Promise<void> | undefined;
    try {
      started = a.play();
    } catch {
      started = Promise.reject(new Error("play"));
    }
    void Promise.resolve(started).catch((e: unknown) => {
      if (t !== token.current) return;
      halt();
      const blocked = e instanceof Error && e.name === "NotAllowedError";
      set({ status: blocked ? "blocked" : "error", code: blocked ? null : "playback-failed" });
    });
  };

  playRef.current = (t: number, unit: ReadingUnit, blob: Blob, rest?: Rest) => {
    if (t !== token.current) return;
    if (rest) {
      // d7: the first sentence now, the rest after it; heard only once the rest has ended.
      playClip(t, unit, blob, 0, rest.share, () => {
        if (t !== token.current) return;
        set({ status: "loading" });
        void rest.audio.then((made) => {
          if (t !== token.current) return;
          if (made.blob) playClip(t, unit, made.blob, rest.share, 1 - rest.share, () => onEnded(t, unit));
          else set({ status: "error", code: made.code });
        });
      });
    } else {
      playClip(t, unit, blob, 0, 1, () => onEnded(t, unit));
      cache.current.put(unit.text, blob);
    }
    // Keep this paragraph's audio for a pause or a Previous (above; a split one is kept joined),
    // and make the next and then the previous ahead (d6), one at a time.
    const peek = (f: ((u: ReadingUnit) => string | null) | undefined): string | null => {
      try {
        const text = f?.(unit) ?? null;
        return text && norm(text) ? text : null;
      } catch {
        return null;
      }
    };
    const following = peek(opts.current.peekFollowing);
    const preceding = peek(opts.current.peekPreceding);
    // After a split paragraph's rest is made, so the made-ahead never queues in front of it.
    const after: Promise<unknown> = rest ? rest.audio : Promise.resolve(null);
    void after
      .then(() => (following ? audioOf(following) : null))
      .then(() => (preceding ? audioOf(preceding) : null));
  };

  const begin = useCallback(
    (at: At | undefined) => {
      token.current += 1;
      halt();
      set({ played: 0 });
      loadRef.current(token.current, at);
    },
    [halt, set],
  );

  const start = useCallback(
    (at?: At) => {
      // Inside the tap: let this element play later, after the fetch resolves.
      const a = element();
      if (a && !a.src) {
        const u = makeUrl(silentWav());
        if (u) {
          a.src = u;
          try {
            void Promise.resolve(a.play()).catch(() => {});
          } catch {
            /* the tap still counts on most browsers */
          }
        }
      }
      begin(at);
    },
    [begin, element],
  );

  const pause = useCallback(() => {
    const s = stateRef.current.status;
    if (s !== "playing" && s !== "loading") return;
    token.current += 1;
    halt();
    set({ status: "paused", played: 0 });
  }, [halt, set]);

  // Resume continues at the saved cursor, which is always the first unit not fully heard:
  // the paragraph cut off by a pause plays again from its start, and a pause while the
  // next one was loading does not replay (or seek the cursor back to) the one just heard.
  const resume = useCallback(() => {
    begin(undefined);
  }, [begin]);

  const stop = useCallback(() => {
    token.current += 1;
    halt();
    set({ status: "stopped", played: 0 });
  }, [halt, set]);

  const move = useCallback(
    (delta: -1 | 1) => {
      const u = stateRef.current.unit;
      if (!u) return;
      const at = neighbour(u, delta);
      if (!at) return;
      begin(at);
    },
    [begin],
  );

  // A new item, or the page going away: nothing playing now is reported heard.
  useEffect(() => {
    set(IDLE);
    return () => {
      token.current += 1;
      halt();
      dropUrl(url.current);
      url.current = "";
      cache.current.clear();
      stateRef.current = IDLE;
    };
  }, [itemId, halt, set]);

  return [state, { start, pause, resume, stop, move }];
}
