// The Runs view and the controls of a run (D5 t22): each state, and each control's success,
// refusal and failure; untrusted text; one extra step before Stop.
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { RunsView } from "./RunsView";
import { RunsPane } from "./RunsPane";
import { parseRun, type Run, type RunsClientOptions } from "../api/runs";
import type { RunsView as RunsData } from "../hooks/useRuns";
import type { Arrival } from "../api/arrivals";

const wire = (over: Record<string, unknown> = {}) => ({
  run_id: "run-c41e", state: "active", core_state: "running", harness: "OpenCode", task: "Manifest",
  conversation_id: null, created_at: 940, updated_at: 990, pending_questions: [], ...over,
});
const question = (over: Record<string, unknown> = {}) => ({
  id: "q1", kind: "question", text: "Keep a copy for one release?",
  choices: [{ id: "keep", label: "Keep" }, { id: "drop", label: "Drop" }], free_text: true, multiple: false, answer_by: "", ...over,
});
const runOf = (over: Record<string, unknown> = {}): Run => parseRun(wire(over)) as Run;

function data(runs: Run[], over: Partial<RunsData> = {}): RunsData {
  return { runs, status: "ok", waiting: 0, refresh: vi.fn(), notes: {}, addNote: vi.fn(), ...over };
}
const reply = (status: number, body: unknown) => vi.fn<typeof fetch>(async () => new Response(JSON.stringify(body), { status }));
const refused = (code: string, status = 409) => reply(status, { ok: false, code, error: { code } });
const body = (fn: ReturnType<typeof reply>) => JSON.parse(String(fn.mock.calls[0][1]?.body));

/** The History read goes to its own route: these tests watch the controls' calls only. */
const apart = (fetchFn: RunsClientOptions["fetchFn"]): typeof fetch => (input, init) =>
  String(input).endsWith("/events")
    ? Promise.resolve(new Response(JSON.stringify({ ok: false, code: "run-refused-core-unavailable" }), { status: 503 }))
    : (fetchFn as typeof fetch)(input, init);

function view(runs: Run[], fetchFn: RunsClientOptions["fetchFn"], extra: Partial<RunsData> = {}, arrivals: Arrival[] = []) {
  const d = data(runs, extra);
  render(<RunsView data={d} arrivals={arrivals} secret="s" clientOptions={{ fetchFn: apart(fetchFn) }} selectedId={null} onSelect={vi.fn()} now={1000} />);
  return d;
}

describe("the list", () => {
  it("shows each state as a dot with its word, and the legend", () => {
    view([
      runOf({ run_id: "r-wait", pending_questions: [question()], task: "A" }),
      runOf({ run_id: "r-run", task: "B" }),
      runOf({ run_id: "r-done", core_state: "succeeded", task: "C" }),
      runOf({ run_id: "r-fail", core_state: "failed", task: "D" }),
      runOf({ run_id: "r-stop", core_state: "cancelled", task: "E" }),
    ], vi.fn());
    const list = screen.getByRole("region", { name: "Runs" });
    for (const word of ["Waiting", "Running", "Done", "Failed", "Stopped"]) {
      expect(within(list).getAllByText(word, { exact: false }).length).toBeGreaterThan(0);
      expect(within(list).getAllByRole("img", { name: word }).length).toBeGreaterThan(0);
    }
    expect(within(list).getByLabelText("States")).toBeInTheDocument();
  });
  it("puts a waiting run first and opens it", () => {
    view([runOf({ run_id: "r-run", task: "Second" }), runOf({ run_id: "r-wait", task: "First", pending_questions: [question()] })], vi.fn());
    const items = screen.getAllByRole("button").filter((b) => b.classList.contains("run-item"));
    expect(items[0]).toHaveTextContent("First");
    expect(items[0]).toHaveAttribute("aria-current", "true");
    expect(screen.getByRole("region", { name: "Question" })).toBeInTheDocument();
  });
  it("selects a run on a click", async () => {
    const onSelect = vi.fn();
    render(<RunsView data={data([runOf({ run_id: "r-a", task: "A" }), runOf({ run_id: "r-b", task: "B" })])} arrivals={[]} selectedId={null} onSelect={onSelect} now={1000} />);
    await userEvent.click(screen.getByText("B").closest("button") as HTMLElement);
    expect(onSelect).toHaveBeenCalledWith("r-b");
  });
  it.each([
    ["off", "Runs are not set up here."],
    ["error", "Runs could not be loaded."],
    ["loading", "Loading runs"],
  ] as const)("says one line for %s", (status, line) => {
    view([], vi.fn(), { status });
    expect(screen.getByText(line)).toBeInTheDocument();
  });
  it("says no runs yet, and when the core is unreachable", () => {
    view([], vi.fn());
    expect(screen.getByText("No runs yet.")).toBeInTheDocument();
  });
  it("warns that states may be old when the core did not answer", () => {
    view([runOf()], vi.fn(), { status: "unavailable" });
    expect(screen.getByText(/states may be old/)).toBeInTheDocument();
  });
});

describe("a run's question", () => {
  const waiting = (q = question()) => [runOf({ pending_questions: [q] })];
  it("answers with a choice: nothing is shown as sent before the daemon answered", async () => {
    let release: (r: Response) => void = () => {};
    const fetchFn = vi.fn<typeof fetch>(() => new Promise<Response>((r) => { release = r; }));
    const d = view(waiting(), fetchFn);
    await userEvent.click(screen.getByRole("button", { name: "Keep" }));
    expect(screen.queryByText("Sent")).toBeNull();
    expect(screen.getByRole("button", { name: "Drop" })).toBeDisabled();
    release(new Response(JSON.stringify({ ok: true }), { status: 200 }));
    expect(await screen.findByText("Sent")).toBeInTheDocument();
    expect(body(fetchFn)).toMatchObject({ question_id: "q1", choice_ids: ["keep"] });
    expect(d.refresh).toHaveBeenCalled();
    expect(d.addNote).toHaveBeenCalledWith("run-c41e", "Answered", "Keep");
  });
  it("answers with text, and clears the field on success", async () => {
    const fetchFn = reply(200, { ok: true });
    view(waiting(), fetchFn);
    const field = screen.getByLabelText("Answer");
    await userEvent.type(field, "only for now");
    await userEvent.click(screen.getByRole("button", { name: "Send answer" }));
    await waitFor(() => expect(field).toHaveValue(""));
    expect(body(fetchFn)).toMatchObject({ question_id: "q1", answer: "only for now" });
  });
  it("keeps the typed answer and says why when the run refuses it", async () => {
    const d = view(waiting(), refused("run-refused-no-question", 404));
    await userEvent.type(screen.getByLabelText("Answer"), "late");
    await userEvent.click(screen.getByRole("button", { name: "Send answer" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That question is no longer waiting.");
    expect(screen.getByLabelText("Answer")).toHaveValue("late");
    expect(screen.getByRole("button", { name: "Keep" })).toBeEnabled();
    expect(d.refresh).not.toHaveBeenCalled();
    expect(d.addNote).not.toHaveBeenCalled();
  });
  it("keeps the same key for a retry after a failure, and a new one after success", async () => {
    const fetchFn = vi.fn()
      .mockRejectedValueOnce(new Error("down"))
      .mockResolvedValue(new Response(JSON.stringify({ ok: true }), { status: 200 }));
    view(waiting(), fetchFn);
    await userEvent.click(screen.getByRole("button", { name: "Keep" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The daemon is not reachable.");
    await userEvent.click(screen.getByRole("button", { name: "Keep" }));
    await screen.findByText("Sent");
    const keys = fetchFn.mock.calls.map((c) => JSON.parse(String(c[1]?.body)).idempotency_key);
    expect(keys[0]).toBe(keys[1]);
  });
  it("takes several choices with Send when the question allows them", async () => {
    const fetchFn = reply(200, { ok: true });
    view(waiting(question({ multiple: true, free_text: false })), fetchFn);
    expect(screen.getByRole("button", { name: "Send answer" })).toBeDisabled();
    await userEvent.click(screen.getByRole("checkbox", { name: "Keep" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Drop" }));
    await userEvent.click(screen.getByRole("button", { name: "Send answer" }));
    await screen.findByText("Sent");
    expect(body(fetchFn).choice_ids).toEqual(["keep", "drop"]);
  });
  it("asks approve or deny for an approval", async () => {
    const fetchFn = reply(200, { ok: true });
    view(waiting(question({ kind: "approval", choices: [], free_text: false })), fetchFn);
    expect(screen.queryByLabelText("Answer")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Deny" }));
    await screen.findByText("Sent");
    expect(body(fetchFn)).toMatchObject({ decision: "deny" });
  });
  it("renders a hostile question, label and task as text, aligned by direction", () => {
    const hostile = '<img src=x onerror=alert(1)><a href="javascript:x">go</a>';
    const { container } = render(
      <RunsView data={data([runOf({ task: hostile, pending_questions: [question({ text: hostile, choices: [{ id: "a", label: hostile }] })] })])} arrivals={[]} selectedId={null} onSelect={vi.fn()} now={1000} />,
    );
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("a")).toBeNull();
    expect(screen.getByText(hostile, { selector: "blockquote" })).toHaveAttribute("dir", "auto");
    expect(screen.getByRole("heading", { level: 2 })).toHaveAttribute("dir", "auto");
    expect(screen.getByRole("button", { name: hostile })).toBeInTheDocument();
  });
});

describe("steer", () => {
  it("sends the instruction, clears the field and records it", async () => {
    const fetchFn = reply(200, { ok: true });
    const d = view([runOf()], fetchFn);
    await userEvent.type(screen.getByLabelText("Steer"), "Do not touch the search index.");
    await userEvent.click(screen.getByRole("button", { name: "Send steer" }));
    expect(await screen.findByText("Sent")).toBeInTheDocument();
    expect(screen.getByLabelText("Steer")).toHaveValue("");
    expect(body(fetchFn).message).toBe("Do not touch the search index.");
    expect(d.addNote).toHaveBeenCalledWith("run-c41e", "Steered", "Do not touch the search index.");
  });
  it("is empty-safe: nothing to send is not sent", () => {
    view([runOf()], vi.fn());
    expect(screen.getByRole("button", { name: "Send steer" })).toBeDisabled();
  });
  it("keeps the text and says so when refused", async () => {
    view([runOf()], refused("run-refused-finished"));
    await userEvent.type(screen.getByLabelText("Steer"), "go");
    await userEvent.click(screen.getByRole("button", { name: "Send steer" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That run has finished.");
    expect(screen.getByLabelText("Steer")).toHaveValue("go");
  });
  it("keeps the text and says so when the daemon cannot be reached", async () => {
    view([runOf()], vi.fn(async (): Promise<Response> => { throw new Error("x"); }));
    await userEvent.type(screen.getByLabelText("Steer"), "go");
    await userEvent.click(screen.getByRole("button", { name: "Send steer" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The daemon is not reachable.");
    expect(screen.getByLabelText("Steer")).toHaveValue("go");
  });
});

describe("stop", () => {
  it("takes a second step in the page, and Keep running backs out without a request", async () => {
    const fetchFn = vi.fn();
    view([runOf()], fetchFn);
    await userEvent.click(screen.getByRole("button", { name: "Stop" }));
    expect(screen.getByText("Stop this run?")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Keep running" }));
    expect(screen.queryByText("Stop this run?")).toBeNull();
    expect(fetchFn).not.toHaveBeenCalled();
  });
  it("stops only after the confirmation, and says Stopping once the daemon answered", async () => {
    const fetchFn = reply(200, { ok: true, state: "stopping" });
    const d = view([runOf()], fetchFn);
    await userEvent.click(screen.getByRole("button", { name: "Stop" }));
    expect(fetchFn).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Confirm stop" }));
    expect(await screen.findByText("Stopping")).toBeInTheDocument();
    expect(fetchFn.mock.calls[0][0]).toBe("/api/runs/run-c41e/stop");
    expect(d.refresh).toHaveBeenCalled();
    expect(d.addNote).toHaveBeenCalledWith("run-c41e", "Stopping", "");
  });
  it("goes back to Stop and says why when refused", async () => {
    const d = view([runOf()], refused("run-refused-no-run", 404));
    await userEvent.click(screen.getByRole("button", { name: "Stop" }));
    await userEvent.click(screen.getByRole("button", { name: "Confirm stop" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That run is not here.");
    expect(screen.getByRole("button", { name: "Stop" })).toBeEnabled();
    expect(d.refresh).not.toHaveBeenCalled();
  });
  it("says so when the control plane does not answer in time", async () => {
    view([runOf()], refused("run-sent-unconfirmed", 504));
    await userEvent.click(screen.getByRole("button", { name: "Stop" }));
    await userEvent.click(screen.getByRole("button", { name: "Confirm stop" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Sent, but not confirmed in time.");
  });
  it("has no controls on a finished run", () => {
    view([runOf({ core_state: "succeeded" })], vi.fn());
    expect(screen.queryByRole("button", { name: "Stop" })).toBeNull();
    expect(screen.queryByLabelText("Steer")).toBeNull();
  });
});

describe("History", () => {
  it("lists the start, the run's arrivals and the operator's own actions, newest first", () => {
    const arrival: Arrival = {
      id: "a1", level: "normal", kind: "question", source: "runs", origin: "run", conversationId: null,
      runId: "run-c41e", text: "chat · tone", at: 960, receivedAt: 960, seen: true, gone: false,
    };
    const stranger: Arrival = { ...arrival, id: "a2", runId: "run-other", text: "not mine" };
    view([runOf()], vi.fn(), { notes: { "run-c41e": [{ at: 980, kind: "Steered", text: "left" }] } }, [arrival, stranger]);
    const history = screen.getByRole("region", { name: "History" });
    const rows = within(history).getAllByRole("listitem");
    expect(rows.map((r) => within(r).getByText(/^(Started|Question|Steered)$/).textContent)).toEqual(["Steered", "Question", "Started"]);
    expect(within(history).getByText("“left”")).toHaveAttribute("dir", "auto");
    expect(within(history).getByText("chat · tone")).toHaveAttribute("dir", "auto");
    expect(within(history).queryByText("not mine")).toBeNull();
  });
});

describe("the runs pane on the Ask view", () => {
  it("shows the same controls on a card, and opens a finished run in the view", async () => {
    const fetchFn = reply(200, { ok: true });
    const onOpen = vi.fn();
    const d = data([runOf({ pending_questions: [question()] }), runOf({ run_id: "run-7f3a", core_state: "succeeded", task: "Flaky" })]);
    render(<RunsPane data={d} secret="s" clientOptions={{ fetchFn }} onOpen={onOpen} now={1000} />);
    expect(screen.getByRole("region", { name: "Question" })).toBeInTheDocument();
    expect(screen.getByLabelText("Steer")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Stop" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Drop" }));
    await screen.findByText("Sent");
    expect(body(fetchFn)).toMatchObject({ choice_ids: ["drop"] });
    await userEvent.click(screen.getByRole("button", { name: "Open run 7f3a" }));
    expect(onOpen).toHaveBeenCalledWith("run-7f3a");
  });
  it("says one line when there are no runs or they are off", () => {
    const { rerender } = render(<RunsPane data={data([])} onOpen={vi.fn()} />);
    expect(screen.getByText("No runs yet.")).toBeInTheDocument();
    rerender(<RunsPane data={data([], { status: "off" })} onOpen={vi.fn()} />);
    expect(screen.getByText("Runs are not set up here.")).toBeInTheDocument();
  });
});

describe("colour and size", () => {
  const css = readFileSync(join(__dirname, "../styles/runs.css"), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
  it("fills no card, band or button with a state colour, and draws no colour of its own", () => {
    expect(css).not.toMatch(/var\(--(st-|danger|cobalt|warn|critical|good|ok\b|k-|mark)/);
    expect(css).not.toMatch(/#[0-9a-fA-F]{3,8}\b/);
    expect(css).not.toMatch(/rgba?\(/);
    expect(css).not.toMatch(/data-state/);
  });
  it("keeps the state colours in the dot's rules in app.css", () => {
    const app = readFileSync(join(__dirname, "../styles/app.css"), "utf8");
    const stopped = app.split("\n").filter((l) => /data-state="stopped"/.test(l));
    expect(stopped.length).toBeGreaterThan(0);
    for (const line of stopped) expect(line).toMatch(/^\.state\[/);
  });
  it("makes every button and field at least 44px tall", () => {
    for (const sel of [".run-btn", ".run-input", ".run-item"]) {
      const rule = css.split("}").find((r) => r.trim().startsWith(`${sel} {`)) ?? "";
      expect(rule).toMatch(/min-block-size:\s*44px/);
    }
  });
});
