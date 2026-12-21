import { readFileSync } from "node:fs";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Reader } from "./Reader";
import { FakeAudio, PARAS, audio, doc, openAndStart, rig, unit } from "./readAloudTestSupport";

beforeEach(() => {
  FakeAudio.made = [];
  Element.prototype.scrollIntoView = vi.fn();
  URL.createObjectURL = vi.fn(() => `blob:syn-${Math.random()}`);
  URL.revokeObjectURL = vi.fn();
});
afterEach(() => vi.restoreAllMocks());

describe("ReadAloud: what the phone test asked for (d3, live t9 2026-10-26)", () => {
  it("tapping a paragraph starts reading there: a seek, so it is reported heard on ended", async () => {
    const r = rig();
    render(<Reader id="syn-1" onClose={() => {}} clientOptions={{ fetchFn: r.fetchFn as unknown as typeof fetch }} audioFactory={() => new FakeAudio() as unknown as HTMLAudioElement} />);
    await screen.findByText(PARAS[0]);
    fireEvent.click(screen.getByText(PARAS[2]));
    await waitFor(() => expect(screen.getByText(PARAS[2]).closest("li")).toHaveClass("speaking"));
    expect(r.nexts[0]).toBe("/api/reading/syn-1/next?section=0&paragraph=2");
    audio().fire("ended");
    await waitFor(() => expect(r.heard).toEqual(["pos-0-2"]));
  });

  it("tapping another paragraph while one plays jumps there and never reports the one left", async () => {
    const r = rig();
    await openAndStart(r);
    fireEvent.click(screen.getByText(PARAS[3]));
    await waitFor(() => expect(screen.getByText(PARAS[3]).closest("li")).toHaveClass("speaking"));
    expect(r.nexts).toContain("/api/reading/syn-1/next?section=0&paragraph=3");
    expect(r.heard).toEqual([]);
  });

  it("a paragraph is a keyboard target too: Enter starts reading there", async () => {
    const r = rig();
    render(<Reader id="syn-1" onClose={() => {}} clientOptions={{ fetchFn: r.fetchFn as unknown as typeof fetch }} audioFactory={() => new FakeAudio() as unknown as HTMLAudioElement} />);
    await screen.findByText(PARAS[0]);
    const li = screen.getByText(PARAS[1]).closest("li") as HTMLElement;
    expect(li).toHaveAttribute("tabindex", "0");
    fireEvent.keyDown(li, { key: "Enter" });
    await waitFor(() => expect(r.nexts[0]).toBe("/api/reading/syn-1/next?section=0&paragraph=1"));
  });

  it("a finished paragraph's bar stays full while the next one loads, never snapping back", async () => {
    const r = rig({ hold: true });
    const { container } = await openAndStart(r);
    const a = audio();
    a.duration = 4;
    a.currentTime = 4;
    a.fire("timeupdate");
    a.fire("ended");
    await waitFor(() => expect(r.heard).toEqual(["pos-0-0"]));
    await waitFor(() => expect(screen.getByRole("group", { name: "Reading aloud" })).toHaveAttribute("data-status", "loading"));
    const now = container.querySelector(".where-bar span.now") as HTMLElement;
    expect(now).toHaveAttribute("data-played", "1");
    const li = screen.getByText(PARAS[0]).closest("li") as HTMLElement;
    expect(li).toHaveAttribute("data-played", "1");
    act(() => r.release());
    await waitFor(() => expect(screen.getByText(PARAS[1]).closest("li")).toHaveClass("speaking"));
    expect(container.querySelector(".where-bar span.heard")).not.toBeNull();
  });

  it("past the end every paragraph reads as heard: the last is not 'paused', the bar and map are full", async () => {
    const r = rig({ done: 1 });
    const { container } = await openAndStart(r);
    audio().fire("ended");
    await waitFor(() => expect(screen.getByText(/reached the end/)).toBeInTheDocument());
    expect(screen.queryByText("Paused here")).toBeNull();
    expect(screen.getByText(PARAS[0]).closest("li")).toHaveClass("heard");
    const segs = container.querySelectorAll(".where-bar span");
    expect(segs).toHaveLength(PARAS.length);
    for (const seg of segs) expect(seg).toHaveClass("heard");
    for (const sec of container.querySelectorAll(".reader-map span")) expect(sec).toHaveClass("heard");
  });

  it("while the next paragraph loads the play button turns a ring and says it is loading (d4)", async () => {
    const r = rig({ hold: true });
    await openAndStart(r);
    const play = screen.getByRole("button", { name: "Pause" });
    expect(play).not.toHaveAttribute("aria-busy");
    fireEvent.click(screen.getByText(PARAS[2]));
    await waitFor(() => expect(screen.getByRole("group", { name: "Reading aloud" })).toHaveAttribute("data-status", "loading"));
    // a ring and nothing else: the label stays Pause, and no loading words are shown or announced
    // a wait you notice (past RING_DELAY_MS) shows the ring
    await waitFor(() => expect(screen.getByRole("button", { name: "Pause" })).toHaveAttribute("aria-busy", "true"));
    const busy = screen.getByRole("button", { name: "Pause" });
    expect(busy.querySelector(".play-ring")).not.toBeNull();
    expect(screen.queryByText(/ready|Loading/i)).toBeNull();
    act(() => r.release());
    await waitFor(() => expect(screen.getByText(PARAS[2]).closest("li")).toHaveClass("speaking"));
    expect(screen.getByRole("button", { name: "Pause" })).not.toHaveAttribute("aria-busy");
  });

  it("the ring turns only when motion is allowed", () => {
    const css = readFileSync("src/styles/library.css", "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
    expect(css).toMatch(/\.play-ring\s*\{/);
    const motion = [...css.matchAll(/@media \(prefers-reduced-motion: no-preference\) \{([\s\S]*?)\n\}/g)].map((m) => m[1]).join("\n");
    expect(motion).toMatch(/\.play-ring\s*\{[^}]*animation/);
    expect(css.replace(/@media \(prefers-reduced-motion: no-preference\) \{[\s\S]*?\n\}/g, "")).not.toMatch(/\.play-ring\s*\{[^}]*animation/);
  });

  it("pause then play reuses the paragraph's audio: it is made once (d6)", async () => {
    const r = rig();
    await openAndStart(r);
    fireEvent.click(screen.getByRole("button", { name: "Pause" }));
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => expect(screen.getByRole("group", { name: "Reading aloud" })).toHaveAttribute("data-status", "playing"));
    expect(r.spoken.filter((t) => t === PARAS[0])).toHaveLength(1);
  });

  it("while a paragraph plays, the next and the previous are made ahead; Previous and Next reuse them (d6)", async () => {
    const r = rig();
    render(<Reader id="syn-1" onClose={() => {}} clientOptions={{ fetchFn: r.fetchFn as unknown as typeof fetch }} audioFactory={() => new FakeAudio() as unknown as HTMLAudioElement} />);
    await screen.findByText(PARAS[0]);
    fireEvent.click(screen.getByText(PARAS[1]));
    await waitFor(() => expect(screen.getByText(PARAS[1]).closest("li")).toHaveClass("speaking"));
    await waitFor(() => expect(r.spoken).toEqual(expect.arrayContaining([PARAS[2], PARAS[0]])));
    fireEvent.click(screen.getByRole("button", { name: "Previous paragraph" }));
    await waitFor(() => expect(screen.getByText(PARAS[0]).closest("li")).toHaveClass("speaking"));
    fireEvent.click(screen.getByRole("button", { name: "Next paragraph" }));
    await waitFor(() => expect(screen.getByText(PARAS[1]).closest("li")).toHaveClass("speaking"));
    for (const p of PARAS.slice(0, 3)) expect(r.spoken.filter((t) => t === p)).toHaveLength(1);
  });

  it("a failed synthesis is not kept: the next try asks again", async () => {
    const r = rig();
    let fail = true;
    const inner = r.fetchFn.getMockImplementation() as (u: RequestInfo | URL, i?: RequestInit) => Promise<Response>;
    r.fetchFn.mockImplementation(async (u: RequestInfo | URL, init?: RequestInit) => {
      if (String(u) === "/api/speak" && fail) {
        fail = false;
        return { ok: false, status: 503, json: async () => ({ error: { code: "tts-unavailable" } }) } as Response;
      }
      return inner(u, init);
    });
    render(<Reader id="syn-1" onClose={() => {}} clientOptions={{ fetchFn: r.fetchFn as unknown as typeof fetch }} audioFactory={() => new FakeAudio() as unknown as HTMLAudioElement} />);
    await screen.findByText(PARAS[0]);
    fireEvent.click(screen.getByRole("button", { name: /Read aloud on this/ }));
    await waitFor(() => expect(screen.getByRole("group", { name: "Reading aloud" })).toHaveAttribute("data-status", "error"));
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => expect(screen.getByRole("group", { name: "Reading aloud" })).toHaveAttribute("data-status", "playing"));
  });

  it("a quick load shows no ring: a cached replay stays still (d4)", async () => {
    const r = rig();
    await openAndStart(r);
    fireEvent.click(screen.getByRole("button", { name: "Pause" }));
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    // the replay's /next answers at once and its audio is kept: playing again with no ring shown
    await waitFor(() => expect(screen.getByRole("group", { name: "Reading aloud" })).toHaveAttribute("data-status", "playing"));
    expect(document.querySelector(".play-ring")).toBeNull();
  });

  it("at a section's edges Previous and Next are made ahead too: they target what the buttons do (d6)", async () => {
    // Two sections of two paragraphs: s0.p0 s0.p1 | s1.p0 s1.p1
    const texts = ["S0 first synthetic.", "S0 second synthetic.", "S1 first synthetic.", "S1 second synthetic."];
    const anchors = ["s0.p0", "s0.p1", "s1.p0", "s1.p1"];
    const doc2 = { item: doc.item, passages: texts.map((text, i) => ({ anchor: anchors[i], heading: "", text, start_s: null, end_s: null, speaker: "" })) };
    const spoken: string[] = [];
    const u2 = (section: number, paragraph: number) => ({ ...unit(0), section, section_count: 2, paragraph, paragraph_count: 2, text: texts[section * 2 + paragraph], position: `pos-${section}-${paragraph}` });
    const fetchFn = vi.fn(async (u: RequestInfo | URL, init?: RequestInit) => {
      const url = String(u);
      const json = (status: number, body: unknown) => ({ ok: status < 300, status, json: async () => body }) as Response;
      if (url === "/api/library/syn-1") return json(200, doc2);
      if (url.startsWith("/api/reading/syn-1/next")) {
        const m = /section=(\d+)&paragraph=(\d+)/.exec(url);
        return json(200, m ? u2(Number(m[1]), Number(m[2])) : u2(0, 0));
      }
      if (url === "/api/speak") {
        spoken.push(JSON.parse(String(init?.body)).text);
        return { ok: true, status: 200, blob: async () => new Blob(["RIFF"], { type: "audio/wav" }) } as unknown as Response;
      }
      return json(404, {});
    });
    render(<Reader id="syn-1" onClose={() => {}} clientOptions={{ fetchFn: fetchFn as unknown as typeof fetch }} audioFactory={() => new FakeAudio() as unknown as HTMLAudioElement} />);
    await screen.findByText(texts[0]);
    // last paragraph of section 0: Next is section 1's first paragraph
    fireEvent.click(screen.getByText(texts[1]));
    await waitFor(() => expect(spoken).toContain(texts[2]));
    // first paragraph of section 1: Previous is section 0's first paragraph (the button's rule)
    fireEvent.click(screen.getByText(texts[2]));
    await waitFor(() => expect(spoken).toContain(texts[0]));
  });

  it("a long paragraph starts from its first sentence, plays the rest after it, and is heard once at the end (d7)", async () => {
    const head = "The first synthetic sentence of a long paragraph, written to be read aloud on its own.";
    const rest = "Then the rest of it follows, sentence after sentence, " + "long enough to matter. ".repeat(6).trim();
    const text = `${head} ${rest}`;
    const docL = { item: doc.item, passages: [{ anchor: "s0.p0", heading: "", text, start_s: null, end_s: null, speaker: "" }] };
    const wav = (n: number) => {
      const b = new Uint8Array(44 + n * 2);
      const v = new DataView(b.buffer);
      [..."RIFF"].forEach((c, i) => (b[i] = c.charCodeAt(0)));
      [..."WAVEfmt "].forEach((c, i) => (b[8 + i] = c.charCodeAt(0)));
      v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, 24000, true);
      v.setUint32(28, 48000, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
      [..."data"].forEach((c, i) => (b[36 + i] = c.charCodeAt(0)));
      v.setUint32(40, n * 2, true);
      return b;
    };
    const spoken: string[] = [];
    const heard: string[] = [];
    const fetchFn = vi.fn(async (u: RequestInfo | URL, init?: RequestInit) => {
      const url = String(u);
      const json = (status: number, body: unknown) => ({ ok: status < 300, status, json: async () => body }) as Response;
      if (url === "/api/library/syn-1") return json(200, docL);
      if (url.startsWith("/api/reading/syn-1/next")) return json(200, { ...unit(0), paragraph_count: 1, text });
      if (url === "/api/reading/syn-1/heard") {
        heard.push(JSON.parse(String(init?.body)).position);
        return json(200, { moved: true, cursor: {} });
      }
      if (url === "/api/speak") {
        const t = JSON.parse(String(init?.body)).text as string;
        spoken.push(t);
        return { ok: true, status: 200, blob: async () => new Blob([wav(t.length * 10)], { type: "audio/wav" }) } as unknown as Response;
      }
      return json(404, {});
    });
    render(<Reader id="syn-1" onClose={() => {}} clientOptions={{ fetchFn: fetchFn as unknown as typeof fetch }} audioFactory={() => new FakeAudio() as unknown as HTMLAudioElement} />);
    await screen.findByText(text);
    fireEvent.click(screen.getByRole("button", { name: /Read aloud on this/ }));
    await waitFor(() => expect(screen.getByRole("group", { name: "Reading aloud" })).toHaveAttribute("data-status", "playing"));
    expect(spoken[0]).toBe(head); // the first sentence is asked for alone, first
    expect(spoken).not.toContain(text);
    const a = audio();
    a.duration = 2;
    a.currentTime = 2;
    a.fire("timeupdate");
    const share = head.length / text.length;
    expect(Number(document.querySelector(".where-bar span.now")?.getAttribute("data-played"))).toBeCloseTo(share, 5);
    const headSrc = a.src;
    a.fire("ended"); // the first sentence ended: not heard yet, the rest plays on
    await waitFor(() => expect(a.src).not.toBe(headSrc));
    expect(spoken).toContain(rest);
    expect(heard).toEqual([]);
    a.fire("ended");
    await waitFor(() => expect(heard).toEqual(["pos-0-0"]));
    // a replay plays the two joined: no new speech is made
    const made = spoken.length;
    fireEvent.click(screen.getByText(text));
    await waitFor(() => expect(screen.getByRole("group", { name: "Reading aloud" })).toHaveAttribute("data-status", "playing"));
    expect(spoken.length).toBe(made);
  });

  it("a speak answer the daemon cut is not played as the unit and never reported heard (code review of #110)", async () => {
    const r = rig();
    const inner = r.fetchFn.getMockImplementation() as (u: RequestInfo | URL, i?: RequestInit) => Promise<Response>;
    r.fetchFn.mockImplementation(async (u: RequestInfo | URL, init?: RequestInit) => {
      if (String(u) === "/api/speak") {
        return {
          ok: true,
          status: 200,
          headers: { get: (n: string) => (n === "X-Speak-Truncated" ? "1" : null) },
          blob: async () => new Blob(["RIFF"], { type: "audio/wav" }),
        } as unknown as Response;
      }
      return inner(u, init);
    });
    render(<Reader id="syn-1" onClose={() => {}} clientOptions={{ fetchFn: r.fetchFn as unknown as typeof fetch }} audioFactory={() => new FakeAudio() as unknown as HTMLAudioElement} />);
    await screen.findByText(PARAS[0]);
    fireEvent.click(screen.getByRole("button", { name: /Read aloud on this/ }));
    await waitFor(() => expect(screen.getByRole("group", { name: "Reading aloud" })).toHaveAttribute("data-status", "error"));
    expect(screen.getByRole("alert")).toHaveTextContent("speak-truncated");
    expect(r.heard).toEqual([]);
  });
});
