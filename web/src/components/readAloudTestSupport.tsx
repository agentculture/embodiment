// Test support: the helpers of ReadAloud.test.tsx, moved out of it unchanged (the 400-line cap).
import { expect, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Reader } from "./Reader";


// Synthetic data only: no real library item, text or id.
export const PARAS = ["Alpha synthetic paragraph.", "Beta synthetic paragraph.", "Gamma synthetic paragraph.", "Delta synthetic paragraph."];
export const doc = {
  item: { id: "syn-1", title: "A synthetic book", kind: "book", author: "", created_at: "2026-01-02" },
  passages: PARAS.map((text, i) => ({ anchor: `s0.p${i}`, heading: i === 0 ? "One" : "", text, start_s: null, end_s: null, speaker: "" })),
};
export const unit = (paragraph: number) => ({
  item_id: "syn-1",
  sha256: "sha-syn",
  title: "A synthetic book",
  section: 0,
  section_count: 3,
  heading: "One",
  paragraph,
  paragraph_count: PARAS.length,
  part: 0,
  part_count: 1,
  text: PARAS[paragraph],
  position: `pos-0-${paragraph}`,
});

export class FakeAudio {
  static made: FakeAudio[] = [];
  src = "";
  currentTime = 0;
  duration = NaN;
  onended: (() => void) | null = null;
  onerror: (() => void) | null = null;
  ontimeupdate: (() => void) | null = null;
  play = vi.fn(async () => {});
  pause = vi.fn(() => {});
  constructor() {
    FakeAudio.made.push(this);
  }
  fire(name: "ended" | "error" | "timeupdate") {
    const h = this[`on${name}` as "onended"];
    if (h) act(() => h());
  }
}

export interface Rig {
  fetchFn: ReturnType<typeof vi.fn>;
  heard: string[];
  spoken: string[];
  nexts: string[];
  cursor: { p: number };
  /** With `hold`, every /next after the first waits here until `release()`. */
  release: () => void;
}

export function rig(opts: { gone?: boolean; done?: number; hold?: boolean } = {}): Rig {
  let gate: Promise<void> = Promise.resolve();
  let open = () => {};
  if (opts.hold) gate = new Promise<void>((done) => (open = done));
  const r: Rig = { heard: [], spoken: [], nexts: [], cursor: { p: 0 }, fetchFn: vi.fn(), release: () => open() };
  r.fetchFn = vi.fn(async (u: RequestInfo | URL, init?: RequestInit) => {
    const url = String(u);
    const json = (status: number, body: unknown) => ({ ok: status < 300, status, json: async () => body }) as Response;
    if (url === "/api/library/syn-1") return json(200, doc);
    if (url.startsWith("/api/reading/syn-1/next")) {
      r.nexts.push(url);
      if (r.nexts.length > 1) await gate;
      if (opts.gone) return json(410, { error: { code: "library-item-gone" } });
      const m = /paragraph=(\d+)/.exec(url);
      const p = m ? Number(m[1]) : r.cursor.p;
      if (p >= (opts.done ?? PARAS.length)) return json(200, { done: true });
      return json(200, unit(p));
    }
    if (url === "/api/reading/syn-1/heard") {
      const pos = JSON.parse(String(init?.body)).position as string;
      r.heard.push(pos);
      r.cursor.p = Number(pos.split("-")[2]) + 1;
      return json(200, { moved: true, cursor: {} });
    }
    if (url === "/api/speak") {
      r.spoken.push(JSON.parse(String(init?.body)).text);
      return { ok: true, status: 200, blob: async () => new Blob(["RIFF"], { type: "audio/wav" }) } as unknown as Response;
    }
    return json(404, {});
  });
  return r;
}

export const audio = () => FakeAudio.made[FakeAudio.made.length - 1];

export async function openAndStart(r: Rig, props: Record<string, unknown> = {}) {
  const view = render(
    <Reader id="syn-1" onClose={() => {}} clientOptions={{ fetchFn: r.fetchFn as unknown as typeof fetch }} audioFactory={() => new FakeAudio() as unknown as HTMLAudioElement} {...props} />,
  );
  await screen.findByText(PARAS[0]);
  fireEvent.click(screen.getByRole("button", { name: /Read aloud on this/ }));
  await waitFor(() => expect(screen.getByRole("group", { name: "Reading aloud" })).toHaveAttribute("data-status", "playing"));
  return view;
}

