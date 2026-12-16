import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, render, screen, within } from "@testing-library/react";
import { ARRIVAL_ENTRY_STATES, SEEN_AFTER_MS, ArrivalEntries, ArrivalEntry } from "./ArrivalEntry";
import { StateDot } from "./StateDot";
import { STATE_WORDS, type Arrival, type StateId } from "../api/arrivals";

const base: Arrival = {
  id: "a1", level: "normal", kind: "deploy", source: "culture-rules", origin: "relay",
  conversationId: null, runId: null, text: "Page two timed out", at: 1000, receivedAt: 1000,
  seen: false, gone: false,
};
const make = (over: Partial<Arrival> = {}): Arrival => ({ ...base, ...over });
const run = (kind: string, over: Partial<Arrival> = {}) =>
  make({ origin: "run", kind, runId: "run-c41e", source: "runs", ...over });

describe("the legend: one word with a dot", () => {
  it("draws every state's dot with its word as the name", () => {
    for (const [id, word] of Object.entries(STATE_WORDS)) {
      const { unmount } = render(<StateDot state={id as StateId} />);
      expect(screen.getByRole("img", { name: word })).toBeInTheDocument();
      unmount();
    }
  });
  it("writes the word beside the dot when asked", () => {
    render(<StateDot state="queued" showWord />);
    expect(screen.getByText("Queued", { selector: ".state__word" })).toBeInTheDocument();
  });
});

describe("ArrivalEntry, state by state", () => {
  const cases: [string, Arrival, StateId][] = [
    ["a question waiting on the operator", run("question", { level: "urgent", text: "Keep a copy of the old column?" }), "waiting"],
    ["a run that ended well", run("done", { text: "2 commits" }), "done"],
    ["a run that ended badly", run("failed", { text: "deadline" }), "failed"],
    ["an event not seen yet", make(), "unread"],
    ["an event seen", make({ seen: true }), "quiet"],
    ["a quiet event", make({ level: "quiet", kind: "recording" }), "quiet"],
    ["a run that was stopped", run("cancelled", { level: "quiet" }), "quiet"],
  ];
  it.each(cases)("%s shows the %s dot", (_name, arrival, state) => {
    render(<ArrivalEntry arrival={arrival} now={1010} />);
    const entry = screen.getByLabelText(/^Arrival/);
    expect(entry).toHaveAttribute("data-state", state);
    expect(within(entry).getByRole("img", { name: STATE_WORDS[state] })).toBeInTheDocument();
  });
  it("covers every legend state an arrival can have", () => {
    expect([...ARRIVAL_ENTRY_STATES].sort()).toEqual(["done", "failed", "queued", "quiet", "unread", "waiting"]);
  });
  it("shows a Queued line, with its dot, only while Gwen has not read it", () => {
    const { rerender } = render(<ArrivalEntry arrival={make({ entered: false })} now={1010} />);
    expect(within(screen.getByLabelText(/^Arrival/)).getByText("Queued", { selector: ".state__word" })).toBeInTheDocument();
    rerender(<ArrivalEntry arrival={make({ entered: true })} now={1010} />);
    expect(screen.queryByText("Queued", { selector: ".state__word" })).toBeNull();
    rerender(<ArrivalEntry arrival={make()} now={1010} />);
    expect(screen.queryByText("Queued", { selector: ".state__word" })).toBeNull();
  });
  it("names a run's change in our words and shows its short id", () => {
    render(<ArrivalEntry arrival={run("question")} now={1010} />);
    expect(screen.getByText("Question", { selector: "b" }).tagName).toBe("B");
    expect(screen.getByText("c41e")).toBeInTheDocument();
  });
});

describe("the unread mark", () => {
  it("marks an unseen entry, for the eye (the border) and for a reader (the word)", () => {
    const { rerender } = render(<ArrivalEntry arrival={make()} now={1010} />);
    const entry = screen.getByLabelText(/^Arrival/);
    expect(entry).toHaveAttribute("data-unread", "true");
    expect(within(entry).getByText("unread")).toHaveClass("sr-only");
    rerender(<ArrivalEntry arrival={make({ seen: true })} now={1010} />);
    expect(entry).not.toHaveAttribute("data-unread");
    expect(screen.queryByText("unread")).toBeNull();
  });
  it("keeps the state colours in the dot's own rules: no entry, card or band is filled with one", () => {
    const css = readFileSync(join(__dirname, "../styles/app.css"), "utf8");
    const states = css.slice(css.indexOf("states and arrivals (D5 t21"));
    const colourRules = states.split("\n").filter((l) => /var\(--(st-waiting|danger|cobalt|muted)\)/.test(l));
    expect(colourRules.length).toBeGreaterThan(0);
    for (const line of colourRules) expect(line).toMatch(/^\.state(\[| )/);
    for (const rule of states.split("}").filter((r) => /^\s*\.(arrival|turn--arrival)\b/.test(r))) {
      expect(rule).not.toMatch(/background:\s*var\(--(st-|danger|cobalt)/);
    }
  });
});

describe("untrusted text", () => {
  const hostile = '<img src=x onerror=alert(1)> <a href="javascript:x">go</a>';
  it("renders the words, the source and the kind as text, never as markup", () => {
    const { container } = render(
      <ArrivalEntry arrival={make({ text: hostile, source: "<b>src</b>", kind: "<script>k</script>" })} now={1010} />,
    );
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("a")).toBeNull();
    expect(container.querySelector("script")).toBeNull();
    expect(screen.getByText(hostile).tagName).toBe("BLOCKQUOTE");
    expect(screen.getByText("<b>src</b>")).toBeInTheDocument();
    expect(screen.getByText("<script>k</script>")).toBeInTheDocument();
  });
  it("lets the browser decide each untrusted span's direction, and leaves our labels outside them", () => {
    render(<ArrivalEntry arrival={make({ text: "הגיבוי הסתיים", source: "culture-rules", kind: "גיבוי" })} now={1010} />);
    expect(screen.getByText("הגיבוי הסתיים")).toHaveAttribute("dir", "auto");
    expect(screen.getByText("גיבוי")).toHaveAttribute("dir", "auto");
    expect(screen.getByText("culture-rules")).toHaveAttribute("dir", "auto");
    expect(screen.getByLabelText(/^Arrival/)).not.toHaveAttribute("dir");
    expect(screen.getByText("unread")).not.toHaveAttribute("dir");
  });
  it("our own title for a run is not marked as untrusted text", () => {
    render(<ArrivalEntry arrival={run("done")} now={1010} />);
    expect(screen.getByText("Done", { selector: "b" })).not.toHaveAttribute("dir");
  });
});

describe("seen after being in view", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("reports an unseen entry once it has stood in view, and not before", () => {
    const onSeen = vi.fn();
    render(<ArrivalEntry arrival={make()} now={1010} onSeen={onSeen} />);
    act(() => void vi.advanceTimersByTime(SEEN_AFTER_MS - 10));
    expect(onSeen).not.toHaveBeenCalled();
    act(() => void vi.advanceTimersByTime(20));
    expect(onSeen).toHaveBeenCalledExactlyOnceWith("a1");
  });
  it("never reports a seen entry", () => {
    const onSeen = vi.fn();
    render(<ArrivalEntry arrival={make({ seen: true })} now={1010} onSeen={onSeen} />);
    act(() => void vi.advanceTimersByTime(SEEN_AFTER_MS * 3));
    expect(onSeen).not.toHaveBeenCalled();
  });
  it("does not report while the page is hidden", () => {
    const onSeen = vi.fn();
    const state = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    render(<ArrivalEntry arrival={make()} now={1010} onSeen={onSeen} />);
    act(() => void vi.advanceTimersByTime(SEEN_AFTER_MS * 3));
    expect(onSeen).not.toHaveBeenCalled();
    state.mockReturnValue("visible");
    act(() => void document.dispatchEvent(new Event("visibilitychange")));
    act(() => void vi.advanceTimersByTime(SEEN_AFTER_MS + 10));
    expect(onSeen).toHaveBeenCalledTimes(1);
    state.mockRestore();
  });
  it("waits for the entry to be in view when the browser can say so", () => {
    const observers: { cb: IntersectionObserverCallback }[] = [];
    vi.stubGlobal(
      "IntersectionObserver",
      class {
        constructor(cb: IntersectionObserverCallback) {
          observers.push({ cb });
        }
        observe() {}
        disconnect() {}
      },
    );
    const onSeen = vi.fn();
    render(<ArrivalEntry arrival={make()} now={1010} onSeen={onSeen} />);
    act(() => void vi.advanceTimersByTime(SEEN_AFTER_MS * 3));
    expect(onSeen).not.toHaveBeenCalled();
    act(() => observers[0].cb([{ isIntersecting: true, intersectionRatio: 1 } as IntersectionObserverEntry], {} as IntersectionObserver));
    act(() => void vi.advanceTimersByTime(SEEN_AFTER_MS + 10));
    expect(onSeen).toHaveBeenCalledTimes(1);
    vi.unstubAllGlobals();
  });
});

describe("ArrivalEntries", () => {
  it("is one list item per arrival", () => {
    render(
      <ol>
        <ArrivalEntries arrivals={[make({ id: "x" }), make({ id: "y" })]} now={1010} />
      </ol>,
    );
    expect(screen.getAllByRole("listitem")).toHaveLength(2);
  });
});
