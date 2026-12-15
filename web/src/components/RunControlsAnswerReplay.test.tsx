// Review of PR 133, finding S8: a successful answer keeps its key, so a second press of the same
// answer (the buttons come back before the answered question leaves the list) replays it instead
// of sending a second answer with a new key.
import { describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { RunQuestions } from "./RunControls";
import { parseRun, type Run } from "../api/runs";

const runOf = (q: Record<string, unknown>): Run =>
  parseRun({
    run_id: "run-a", state: "active", core_state: "running", harness: "H", task: "T",
    conversation_id: null, created_at: 1, updated_at: 2, pending_questions: [q],
  }) as Run;

const approval = {
  id: "q1", kind: "approval", text: "Deploy?", choices: [], free_text: false, multiple: false, answer_by: "",
};

/** Every request is accepted; the bodies are kept. */
function daemon() {
  const bodies: Record<string, unknown>[] = [];
  const fetchFn = vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => {
    bodies.push(JSON.parse(String(init?.body)));
    return new Response(JSON.stringify({ ok: true }), { status: 200 });
  }) as unknown as typeof fetch;
  return { bodies, fetchFn };
}

describe("a successful answer keeps its key", () => {
  it("a second press of the same answer replays the first key", async () => {
    const d = daemon();
    render(<RunQuestions run={runOf(approval)} secret="s" clientOptions={{ fetchFn: d.fetchFn }} />);
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Approve" })).toBeEnabled());
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(d.bodies).toHaveLength(2));
    expect(d.bodies[1].idempotency_key).toBe(d.bodies[0].idempotency_key);
  });

  it("a different answer after a success still gets its own key", async () => {
    const d = daemon();
    render(<RunQuestions run={runOf(approval)} secret="s" clientOptions={{ fetchFn: d.fetchFn }} />);
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Deny" })).toBeEnabled());
    await userEvent.click(screen.getByRole("button", { name: "Deny" }));
    await waitFor(() => expect(d.bodies).toHaveLength(2));
    expect(d.bodies[1].idempotency_key).not.toBe(d.bodies[0].idempotency_key);
  });
});
