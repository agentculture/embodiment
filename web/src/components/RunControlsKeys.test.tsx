// The idempotency key of a control (review of b7f4c99, finding 2): kept for an identical retry,
// new when the payload differs, because the control plane answers one key with two different
// bodies as a conflict for good.
import { describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { RunQuestions, SteerForm } from "./RunControls";
import { parseRun, type Run } from "../api/runs";

const question = (over: Record<string, unknown> = {}) => ({
  id: "q1", kind: "question", text: "Keep it?", choices: [{ id: "keep", label: "Keep" }, { id: "drop", label: "Drop" }],
  free_text: true, multiple: false, answer_by: "", ...over,
});
const runOf = (q: Record<string, unknown>): Run =>
  parseRun({
    run_id: "run-a", state: "active", core_state: "running", harness: "H", task: "T",
    conversation_id: null, created_at: 1, updated_at: 2, pending_questions: [q],
  }) as Run;

/** Every request answers 504 until `fail` is cleared; the bodies are kept. */
function daemon() {
  const bodies: Record<string, unknown>[] = [];
  const state = { fail: true };
  const fetchFn = vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => {
    bodies.push(JSON.parse(String(init?.body)));
    return state.fail
      ? new Response(JSON.stringify({ ok: false, code: "run-sent-unconfirmed" }), { status: 504 })
      : new Response(JSON.stringify({ ok: true }), { status: 200 });
  }) as unknown as typeof fetch;
  return { bodies, state, fetchFn };
}
const keyOf = (b: Record<string, unknown>) => b.idempotency_key;

describe("the answer's key", () => {
  it("approve answered 504, then deny: the second send has a new key", async () => {
    const d = daemon();
    render(<RunQuestions run={runOf(question({ kind: "approval", choices: [] }))} secret="s" clientOptions={{ fetchFn: d.fetchFn }} />);
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(d.bodies).toHaveLength(1));
    await waitFor(() => expect(screen.getByRole("button", { name: "Deny" })).toBeEnabled());
    await userEvent.click(screen.getByRole("button", { name: "Deny" }));
    await waitFor(() => expect(d.bodies).toHaveLength(2));
    expect(keyOf(d.bodies[1])).not.toBe(keyOf(d.bodies[0]));
  });

  it("the same approval sent again keeps its key", async () => {
    const d = daemon();
    render(<RunQuestions run={runOf(question({ kind: "approval", choices: [] }))} secret="s" clientOptions={{ fetchFn: d.fetchFn }} />);
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Approve" })).toBeEnabled());
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(d.bodies).toHaveLength(2));
    expect(keyOf(d.bodies[1])).toBe(keyOf(d.bodies[0]));
  });

  it("a choice, then another choice, then text: a new key each time", async () => {
    const d = daemon();
    render(<RunQuestions run={runOf(question())} secret="s" clientOptions={{ fetchFn: d.fetchFn }} />);
    await userEvent.click(screen.getByRole("button", { name: "Keep" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Drop" })).toBeEnabled());
    await userEvent.click(screen.getByRole("button", { name: "Drop" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Drop" })).toBeEnabled());
    await userEvent.type(screen.getByLabelText("Answer"), "hello");
    await userEvent.click(screen.getByRole("button", { name: "Send answer" }));
    await waitFor(() => expect(d.bodies).toHaveLength(3));
    expect(new Set(d.bodies.map(keyOf)).size).toBe(3);
  });

  it("text edited after a failed send gets a new key; the same text again keeps it", async () => {
    const d = daemon();
    render(<RunQuestions run={runOf(question({ choices: [] }))} secret="s" clientOptions={{ fetchFn: d.fetchFn }} />);
    const send = () => userEvent.click(screen.getByRole("button", { name: "Send answer" }));
    await userEvent.type(screen.getByLabelText("Answer"), "one");
    await send();
    await waitFor(() => expect(screen.getByRole("button", { name: "Send answer" })).toBeEnabled());
    await send();
    await waitFor(() => expect(d.bodies).toHaveLength(2));
    expect(keyOf(d.bodies[1])).toBe(keyOf(d.bodies[0]));
    await userEvent.type(screen.getByLabelText("Answer"), " two");
    await send();
    await waitFor(() => expect(d.bodies).toHaveLength(3));
    expect(keyOf(d.bodies[2])).not.toBe(keyOf(d.bodies[0]));
  });
});

describe("the steer's key", () => {
  it("an edited message gets a new key, an identical retry keeps it, and success starts afresh", async () => {
    const d = daemon();
    render(<SteerForm run={runOf(question())} secret="s" clientOptions={{ fetchFn: d.fetchFn }} />);
    const send = async () => {
      const before = d.bodies.length;
      await userEvent.click(screen.getByRole("button", { name: "Send steer" }));
      await waitFor(() => expect(d.bodies).toHaveLength(before + 1));
      await waitFor(() => expect(screen.getByLabelText("Steer")).toBeEnabled());
    };
    await userEvent.type(screen.getByLabelText("Steer"), "go left");
    await send();
    await send();
    expect(keyOf(d.bodies[1])).toBe(keyOf(d.bodies[0]));
    await userEvent.clear(screen.getByLabelText("Steer"));
    await userEvent.type(screen.getByLabelText("Steer"), "go right");
    await send();
    expect(d.bodies).toHaveLength(3);
    expect(keyOf(d.bodies[2])).not.toBe(keyOf(d.bodies[1]));
    d.state.fail = false;
    await send();
    expect(keyOf(d.bodies[3])).toBe(keyOf(d.bodies[2]));
    await waitFor(() => expect(screen.getByLabelText("Steer")).toHaveValue(""));
    await userEvent.type(screen.getByLabelText("Steer"), "next");
    await send();
    expect(keyOf(d.bodies[4])).not.toBe(keyOf(d.bodies[3]));
  });
});
