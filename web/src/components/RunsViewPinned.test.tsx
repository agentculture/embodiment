// The run open in the detail stays the same run when the poll re-sorts the list (review of
// b7f4c99, finding 1): a Stop confirmation, typed steer text and a "Sent" line belong to one run.
import { describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { RunsView } from "./RunsView";
import { RunsPane } from "./RunsPane";
import { parseRun, type Run, type RunsClientOptions } from "../api/runs";
import type { RunsView as RunsData } from "../hooks/useRuns";

const wire = (over: Record<string, unknown> = {}) => ({
  run_id: "run-a", state: "active", core_state: "running", harness: "OpenCode", task: "Alpha",
  conversation_id: null, created_at: 940, updated_at: 990, pending_questions: [], ...over,
});
const question = {
  id: "q1", kind: "question", text: "Keep it?", choices: [{ id: "keep", label: "Keep" }], free_text: true, multiple: false, answer_by: "",
};
const runOf = (over: Record<string, unknown> = {}): Run => parseRun(wire(over)) as Run;
const data = (runs: Run[]): RunsData => ({ runs, status: "ok", waiting: 0, refresh: vi.fn(), notes: {}, addNote: vi.fn() });

const calls: string[] = [];
const fetchFn: RunsClientOptions["fetchFn"] = vi.fn(async (input: RequestInfo | URL) => {
  const url = String(input);
  if (url.endsWith("/events")) return new Response(JSON.stringify({ ok: false, code: "run-refused-core-unavailable" }), { status: 503 });
  calls.push(url);
  return new Response(JSON.stringify({ ok: true }), { status: 200 });
}) as unknown as typeof fetch;

const A = runOf({ run_id: "run-a", task: "Alpha", updated_at: 990 });
const B = runOf({ run_id: "run-b", task: "Bravo", updated_at: 980 });
// B gets a question: the poll moves it first.
const Bq = runOf({ run_id: "run-b", task: "Bravo", updated_at: 995, pending_questions: [question] });

function shell(runs: Run[], selectedId: string | null = null) {
  return (
    <RunsView data={data(runs)} arrivals={[]} secret="s" clientOptions={{ fetchFn }} selectedId={selectedId} onSelect={vi.fn()} now={1000} />
  );
}

describe("the open run does not change under the operator", () => {
  it("a re-sort under an open Stop confirmation still stops the run that was asked about", async () => {
    calls.length = 0;
    const { rerender } = render(shell([A, B]));
    expect(screen.getByRole("heading", { name: "Alpha" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Stop" }));
    rerender(shell([Bq, A]));
    expect(screen.getByRole("heading", { name: "Alpha" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Confirm stop" }));
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0]).toContain("/runs/run-a/stop");
  });

  it("typed steer text never appears under another run", async () => {
    const { rerender } = render(shell([A, B]));
    await userEvent.type(screen.getByLabelText("Steer"), "only for Alpha");
    rerender(shell([Bq, A]));
    expect(screen.getByLabelText("Steer")).toHaveValue("only for Alpha");
    // the operator picks the other run: its detail has an empty field
    rerender(shell([Bq, A], "run-b"));
    expect(screen.getByRole("heading", { name: "Bravo" })).toBeInTheDocument();
    expect(screen.getByLabelText("Steer")).toHaveValue("");
  });

  it("a Sent line of one run does not show under another", async () => {
    const { rerender } = render(shell([A, B]));
    await userEvent.type(screen.getByLabelText("Steer"), "go");
    await userEvent.click(screen.getByRole("button", { name: "Send steer" }));
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Sent"));
    rerender(shell([Bq, A], "run-b"));
    expect(screen.getByRole("heading", { name: "Bravo" })).toBeInTheDocument();
    expect(screen.queryByText("Sent")).not.toBeInTheDocument();
  });

  it("when the run leaves the list the first of the list opens", () => {
    const { rerender } = render(shell([A, B]));
    rerender(shell([B]));
    expect(screen.getByRole("heading", { name: "Bravo" })).toBeInTheDocument();
  });
});

describe("the runs pane keeps each card's controls with its run", () => {
  it("a re-sort moves the Stop confirmation with its run", async () => {
    calls.length = 0;
    const pane = (runs: Run[]) => <RunsPane data={data(runs)} secret="s" clientOptions={{ fetchFn }} onOpen={vi.fn()} now={1000} />;
    const { rerender } = render(pane([A, B]));
    const cards = screen.getAllByRole("region", { name: /^Run / });
    await userEvent.click(cards[0].querySelector(".run-stop button") as HTMLElement);
    rerender(pane([Bq, A]));
    await userEvent.click(screen.getByRole("button", { name: "Confirm stop" }));
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0]).toContain("/runs/run-a/stop");
  });
});
