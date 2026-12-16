// A run's served History (D5 t22): served events, the fallback and its one line, a refused
// read, hostile and right-to-left text, and the merge with the operator's own actions.
import { describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import { RunsView } from "./RunsView";
import { parseRun, type Run } from "../api/runs";
import { mergeHistory, parseServedEvents } from "../api/runHistory";
import type { RunsView as RunsData } from "../hooks/useRuns";

const run = parseRun({
  run_id: "run-c41e", state: "active", core_state: "running", harness: "OpenCode", task: "Manifest",
  conversation_id: null, created_at: 940, updated_at: 990, pending_questions: [],
}) as Run;
const ev = (cursor: number, kind: string, text = "", state: string | null = null, at = 900 + cursor) => ({ cursor, at, kind, text, state });
const served = (events: unknown[]) => vi.fn<typeof fetch>(async () => new Response(JSON.stringify({ ok: true, core: "ok", run_id: "run-c41e", events, truncated: false }), { status: 200 }));
const refused = (status = 503, code = "run-refused-core-unavailable") => vi.fn<typeof fetch>(async () => new Response(JSON.stringify({ ok: false, code, error: { code } }), { status }));
const data = (notes: RunsData["notes"] = {}): RunsData => ({ runs: [run], status: "ok", waiting: 0, refresh: vi.fn(), notes, addNote: vi.fn() });

function show(fetchFn: typeof fetch, notes: RunsData["notes"] = {}) {
  render(<RunsView data={data(notes)} arrivals={[]} secret="s" clientOptions={{ fetchFn }} selectedId={null} onSelect={vi.fn()} now={1000} />);
  return screen.getByRole("region", { name: "History" });
}

describe("served history", () => {
  it("asks the route of the open run and shows its events, one word each", async () => {
    const fetchFn = served([ev(1, "started"), ev(2, "question", "Keep a copy?"), ev(3, "finished", "all good", "succeeded")]);
    const history = show(fetchFn);
    expect(await within(history).findByText("Keep a copy?")).toBeInTheDocument();
    expect(fetchFn.mock.calls[0][0]).toBe("/api/runs/run-c41e/events");
    expect([...history.querySelectorAll("li b")].map((b) => b.textContent)).toEqual(["Done", "Question", "Started"]);
    expect(within(history).queryByText(/Partial/)).toBeNull();
  });
  it("leaves out the events that are only other", async () => {
    const history = show(served([ev(1, "started"), ev(2, "other", "x")]));
    await within(history).findByText("Started");
    expect(within(history).queryByText("x")).toBeNull();
  });
  it("shows a hostile text as text, aligned by its direction", async () => {
    const hostile = '<img src=x onerror=alert(1)><a href="javascript:x">go</a>';
    const history = show(served([ev(2, "question", hostile)]));
    const text = await within(history).findByText(hostile);
    expect(text).toHaveAttribute("dir", "auto");
    expect(history.querySelector("img")).toBeNull();
    expect(history.querySelector("a")).toBeNull();
  });
  it("shows right-to-left text with dir auto", async () => {
    const hebrew = "לשמור עותק לגרסה אחת?";
    const history = show(served([ev(2, "question", hebrew)]));
    expect(await within(history).findByText(hebrew)).toHaveAttribute("dir", "auto");
  });
});

describe("the fallback", () => {
  it("builds the history it can and says it is partial when the route refuses", async () => {
    const fetchFn = refused();
    const history = show(fetchFn, { "run-c41e": [{ at: 995, kind: "Steered", text: "Go left" }] });
    expect(await within(history).findByText(/Partial/)).toBeInTheDocument();
    expect(within(history).getByText("Started")).toBeInTheDocument();
    expect(within(history).getByText("“Go left”")).toBeInTheDocument();
  });
  it("says it is partial when the daemon cannot be reached", async () => {
    const fetchFn = vi.fn<typeof fetch>(async () => { throw new Error("down"); });
    expect(await within(show(fetchFn)).findByText(/Partial/)).toBeInTheDocument();
  });
  it("does not say partial while the first answer is out", () => {
    const history = show(vi.fn<typeof fetch>(() => new Promise<Response>(() => undefined)));
    expect(within(history).queryByText(/Partial/)).toBeNull();
    expect(within(history).getByText("Started")).toBeInTheDocument();
  });
});

describe("the merge", () => {
  const events = parseServedEvents([ev(1, "started"), ev(2, "steered", "", null, 1000), ev(3, "steered", "", null, 5000)]);
  it("shows an action of the operator's once, with his words, and keeps older ones", () => {
    const rows = mergeHistory(run, events, [], [{ at: 1002, kind: "Steered", text: "Go left" }]);
    expect(rows.filter((r) => r.word === "Steered").map((r) => r.text).sort()).toEqual(["", "Go left"]);
  });
  it("shows a click before the daemon has logged it", () => {
    const rows = mergeHistory(run, parseServedEvents([ev(1, "started")]), [], [{ at: 1200, kind: "Stopping", text: "" }]);
    expect(rows[0].word).toBe("Stopping");
  });
  it("keeps the run's own start when the window did not reach it", () => {
    expect(mergeHistory(run, parseServedEvents([ev(9, "question", "Q?")]), []).map((r) => r.word)).toContain("Started");
  });
  it("drops what is not an event list", () => {
    expect(parseServedEvents("no")).toBeNull();
    expect(parseServedEvents([null, { cursor: "1", kind: "started" }, ev(1, "started")])).toHaveLength(1);
  });
  it("falls back to the built history with no served events", () => {
    expect(mergeHistory(run, null, []).map((r) => r.word)).toEqual(["Started"]);
  });
});
