// Review of PR 133, finding S10: the Runs view's time labels follow the clock. The view kept the
// time it was mounted at, so a run updated after the mount read "now" until a remount.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, render, screen } from "@testing-library/react";
import { RunsView } from "./RunsView";
import { parseRun, type Run } from "../api/runs";
import type { RunsView as RunsData } from "../hooks/useRuns";

const START_MS = Date.UTC(2026, 11, 15, 12, 0, 0);
const START_S = START_MS / 1000;

const runOf = (updatedAt: number): Run =>
  parseRun({
    run_id: "run-c41e", state: "active", core_state: "running", harness: "OpenCode", task: "Manifest",
    conversation_id: null, created_at: updatedAt, updated_at: updatedAt, pending_questions: [],
  }) as Run;

const data = (runs: Run[]): RunsData => ({
  runs, status: "ok", waiting: 0, refresh: vi.fn(), notes: {}, addNote: vi.fn(),
});

/** The History read is refused: these tests read the list's time label only. */
const fetchFn = vi.fn(async () => new Response(JSON.stringify({ ok: false, code: "run-refused-core-unavailable" }), { status: 503 })) as unknown as typeof fetch;

describe("the Runs view's clock", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(START_MS);
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("a run's label moves on with the clock, with no remount", () => {
    render(<RunsView data={data([runOf(START_S)])} arrivals={[]} secret="s" clientOptions={{ fetchFn }} selectedId={null} onSelect={vi.fn()} />);
    expect(screen.getByText("now", { selector: ".run-item__time" })).toBeInTheDocument();
    act(() => {
      vi.advanceTimersByTime(5 * 60 * 1000);
    });
    expect(screen.getByText("5 min", { selector: ".run-item__time" })).toBeInTheDocument();
  });

  it("a run updated after the mount is timed against the clock now", () => {
    const { rerender } = render(
      <RunsView data={data([runOf(START_S)])} arrivals={[]} secret="s" clientOptions={{ fetchFn }} selectedId={null} onSelect={vi.fn()} />,
    );
    act(() => {
      vi.advanceTimersByTime(20 * 60 * 1000);
    });
    const later = START_S + 10 * 60;
    rerender(<RunsView data={data([runOf(later)])} arrivals={[]} secret="s" clientOptions={{ fetchFn }} selectedId={null} onSelect={vi.fn()} />);
    expect(screen.getByText("10 min", { selector: ".run-item__time" })).toBeInTheDocument();
  });
});
