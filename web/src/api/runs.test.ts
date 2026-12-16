import { describe, expect, it, vi } from "vitest";
import {
  answerRun, fetchRuns, isFinished, parseRun, refusalLine, runState, runWord, sortRuns, steerRun, stopRun, waitingCount,
  REFUSAL_CODES, UNKNOWN_REFUSAL_LINE,
  type Run,
} from "./runs";

const wire = (over: Record<string, unknown> = {}) => ({
  run_id: "run-c41e", state: "active", core_state: "running", harness: "Claude Code", task: "Notes column",
  conversation_id: "c1", created_at: 100, updated_at: 200, pending_questions: [], waiting: 0, has_token: true, ...over,
});
const run = (over: Record<string, unknown> = {}): Run => parseRun(wire(over)) as Run;
const q = { id: "q1", kind: "question", text: "Keep it?", choices: [{ id: "k", label: "Keep" }], free_text: true, multiple: false, answer_by: "" };
const reply = (status: number, body: unknown) => vi.fn<typeof fetch>(async () => new Response(JSON.stringify(body), { status }));

describe("the states of a run, one word with a dot", () => {
  it.each([
    [{}, "running", "Running"],
    [{ state: "planned", core_state: null }, "running", "Running"],
    [{ core_state: "queued" }, "running", "Running"],
    [{ pending_questions: [q] }, "waiting", "Waiting"],
    [{ state: "succeeded", core_state: "succeeded" }, "done", "Done"],
    [{ state: "failed", core_state: "failed" }, "failed", "Failed"],
    [{ core_state: "timed_out" }, "failed", "Failed"],
    [{ core_state: "unanswered" }, "failed", "Failed"],
    [{ core_state: "cancelling" }, "stopped", "Stopped"],
    [{ state: "cancelled", core_state: "cancelled" }, "stopped", "Stopped"],
    [{ state: "gone", core_state: null }, "quiet", "Quiet"],
  ])("%j is %s", (over, id, word) => {
    expect(runState(run(over))).toBe(id);
    expect(runWord(run(over))).toBe(word);
  });
  it("does not call a finished run waiting, even when a question is listed", () => {
    expect(runState(run({ core_state: "failed", pending_questions: [q] }))).toBe("failed");
  });
  it("knows a finished run from a live one", () => {
    expect(isFinished(run({ core_state: "succeeded" }))).toBe(true);
    expect(isFinished(run({ core_state: null, state: "gone" }))).toBe(true);
    expect(isFinished(run())).toBe(false);
  });
  it("counts the waiting runs, and lists them first", () => {
    const list = [run({ run_id: "a", updated_at: 900 }), run({ run_id: "b", pending_questions: [q], updated_at: 1 })];
    expect(waitingCount(list)).toBe(1);
    expect(sortRuns(list).map((r) => r.runId)).toEqual(["b", "a"]);
  });
});

describe("parseRun", () => {
  it("reads the question with its choices and keeps nothing else of the row", () => {
    const r = run({ pending_questions: [q, { nope: 1 }] });
    expect(r.questions).toHaveLength(1);
    expect(r.questions[0]).toMatchObject({ id: "q1", freeText: true, multiple: false, choices: [{ id: "k", label: "Keep" }] });
  });
  it("is null for a row with no run id", () => {
    expect(parseRun({ state: "active" })).toBeNull();
  });
});

describe("fetchRuns", () => {
  it("reads the list and the core's word", async () => {
    const fetchFn = reply(200, { ok: true, core: "unavailable", runs: [wire(), { junk: true }] });
    const out = await fetchRuns("s", { fetchFn });
    expect(out).toMatchObject({ ok: true, value: { core: "unavailable" } });
    expect(out.ok && out.value.runs).toHaveLength(1);
    expect(fetchFn).toHaveBeenCalledWith("/api/runs", { method: "GET", headers: { Authorization: "Bearer s" } });
  });
  it("tags a refusal with its code and a malformed body", async () => {
    expect(await fetchRuns("", { fetchFn: reply(503, { ok: false, code: "runs-not-configured" }) })).toEqual({ ok: false, status: 503, code: "runs-not-configured" });
    expect(await fetchRuns("", { fetchFn: reply(200, { ok: true }) })).toMatchObject({ ok: false, code: "unparseable-response" });
    expect(await fetchRuns("", { fetchFn: vi.fn(async (): Promise<Response> => { throw new Error("x"); }) })).toEqual({ ok: false, status: 0, code: "network-error" });
  });
});

describe("the controls' requests", () => {
  const sent = (fn: ReturnType<typeof reply>) => JSON.parse(String(fn.mock.calls[0][1]?.body));
  it("steers with the message and the key", async () => {
    const fetchFn = reply(200, { ok: true });
    expect(await steerRun("run-c41e", "go left", "k1", "", { fetchFn })).toEqual({ ok: true, value: null });
    expect(fetchFn.mock.calls[0][0]).toBe("/api/runs/run-c41e/steer");
    expect(sent(fetchFn)).toEqual({ message: "go left", idempotency_key: "k1" });
  });
  it("stops with an empty body", async () => {
    const fetchFn = reply(200, { ok: true });
    await stopRun("run-c41e", "", { fetchFn });
    expect(fetchFn.mock.calls[0][0]).toBe("/api/runs/run-c41e/stop");
    expect(sent(fetchFn)).toEqual({});
  });
  it("answers with only what was said", async () => {
    const fetchFn = reply(200, { ok: true });
    await answerRun("run-c41e", "q1", { choiceIds: ["k"] }, "k2", "", { fetchFn });
    expect(sent(fetchFn)).toEqual({ question_id: "q1", idempotency_key: "k2", choice_ids: ["k"] });
  });
  it("returns the refusal's code", async () => {
    const out = await stopRun("r", "", { fetchFn: reply(409, { ok: false, code: "run-refused-finished", error: { code: "run-refused-finished" } }) });
    expect(out).toEqual({ ok: false, status: 409, code: "run-refused-finished" });
  });
  it("has one short line for each declared refusal and a fallback", () => {
    expect(refusalLine("run-refused-finished")).toBe("That run has finished.");
    expect(refusalLine("anything-else")).toBe("It did not go through.");
  });
});

describe("a line for every code the daemon's run routes answer with", () => {
  // From embodiment/runs/control.py, lane.py and http/run_routes.py: what the run routes send.
  const DAEMON_CODES = [
    "run-refused-finished", "run-refused-no-token", "run-refused-bad-message", "run-refused-bad-answer",
    "run-refused-no-question", "run-refused-which-run", "run-sent-unconfirmed", "run-refused-fault",
    "run-refused-read-timeout", "run-refused-timeout", "run-refused-core-unavailable",
    "run-refused-unconfirmed", "run-refused-by-core", "run-refused-book", "run-refused-no-run",
    "runs-not-configured", "runs-bad-shape",
  ];
  it.each(DAEMON_CODES)("%s has a line of its own", (code) => {
    expect(refusalLine(code)).not.toBe(UNKNOWN_REFUSAL_LINE);
  });
  it("says nothing was sent when a read timed out before the send", () => {
    expect(refusalLine("run-refused-read-timeout")).toMatch(/nothing was sent/i);
  });
  it("lists no code the daemon does not send", () => {
    for (const code of REFUSAL_CODES) {
      if (code !== "network-error") expect(DAEMON_CODES).toContain(code);
    }
  });
});
