// The page end to end for D5 t22: the Runs button's dot comes from the run list, a run's
// arrival opens that run in the Runs view, the pane on the Ask view carries the same controls,
// and a control goes through the guarded routes.
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import App from "./App";
import { FakeSSEConnection, fakeConnect } from "./hooks/fakeSSEConnection";

const NOOP_STATUS_FN = async () => ({ daemon: null }) as unknown as Awaited<ReturnType<typeof import("./api/control").fetchStatus>>;

const question = { id: "q1", kind: "question", text: "Keep a copy for one release?", choices: [{ id: "keep", label: "Keep" }], free_text: true, multiple: false, answer_by: "" };
const row = (over: Record<string, unknown> = {}) => ({
  run_id: "run-c41e", state: "active", core_state: "running", harness: "OpenCode", task: "Notes column",
  conversation_id: null, created_at: 100, updated_at: 200, pending_questions: [question], waiting: 1, ...over,
});

describe("App - runs", () => {
  let runs: Record<string, unknown>[] = [];
  let off = false;
  const posts: { url: string; body: Record<string, unknown> }[] = [];
  let originalFetch: typeof fetch;
  beforeEach(() => {
    runs = [row()];
    off = false;
    posts.length = 0;
    originalFetch = globalThis.fetch;
    globalThis.fetch = (async (url: RequestInfo | URL, init?: RequestInit) => {
      const u = String(url);
      const json = (b: unknown, status = 200) => new Response(JSON.stringify(b), { status });
      if (u === "/api/runs") return off ? json({ ok: false, code: "runs-not-configured" }, 503) : json({ ok: true, core: "ok", runs });
      if (u.startsWith("/api/runs/")) {
        posts.push({ url: u, body: JSON.parse(String(init?.body)) });
        runs = runs.map((r) => ({ ...r, pending_questions: [], waiting: 0 }));
        return json({ ok: true });
      }
      if (u.startsWith("/api/arrivals")) {
        return json({
          ok: true, unseen: 1, after_found: true,
          arrivals: [{ id: "a1", level: "urgent", kind: "question", source: "runs", origin: "run", conversation_id: null, run_id: "run-c41e", text: "Keep a copy?", at: 100, received_at: 101, seen: false, gone: false }],
        });
      }
      if (u.startsWith("/api/conversations")) return json({ conversations: [{ id: "live", title: "now", started: 1, last: 2, turns: 0, current: true, agent: null }] });
      return json({ error: { code: "not-found" } }, 404);
    }) as typeof fetch;
    FakeSSEConnection.reset();
  });
  afterEach(() => {
    globalThis.fetch = originalFetch;
    window.location.hash = "";
  });

  const mount = () => {
    render(<App eventStreamOptions={{ connect: fakeConnect, fetchStatusFn: NOOP_STATUS_FN }} />);
    act(() => FakeSSEConnection.latest().open());
  };
  const nav = () => screen.getByRole("navigation", { name: "Views" });

  it("puts a waiting dot on the Runs button, from the run list", async () => {
    mount();
    const link = within(nav()).getByRole("link", { name: /^Runs/ });
    await waitFor(() => expect(within(link).getByText("1 waiting")).toBeInTheDocument());
    expect(within(link).getByRole("img", { name: "Waiting" })).toBeInTheDocument();
  });

  it("shows no dot when nothing waits", async () => {
    runs = [row({ pending_questions: [], waiting: 0 })];
    mount();
    await userEvent.click(within(nav()).getByRole("link", { name: /^Runs/ }));
    await screen.findByText("Notes column", { selector: "b" });
    expect(within(within(nav()).getByRole("link", { name: /^Runs/ })).queryByRole("img")).toBeNull();
  });

  it("opens the run an arrival names, and answers its question from the view", async () => {
    mount();
    const thread = screen.getByRole("list", { name: "Conversation" });
    const open = await within(thread).findByRole("button", { name: "Open run c41e" });
    await userEvent.click(open);
    expect(window.location.hash).toBe("#runs");
    const detail = await screen.findByRole("region", { name: "Run" });
    expect(within(detail).getByRole("heading", { name: "Notes column" })).toBeInTheDocument();
    await userEvent.click(within(detail).getByRole("button", { name: "Keep" }));
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0].url).toBe("/api/runs/run-c41e/answer");
    expect(posts[0].body).toMatchObject({ question_id: "q1", choice_ids: ["keep"] });
    await waitFor(() => expect(screen.queryByRole("region", { name: "Question" })).toBeNull());
  });

  it("carries the same controls in the runs pane of the Ask view", async () => {
    mount();
    await userEvent.click(screen.getAllByRole("button", { name: "Show library and sources" })[0]);
    await userEvent.click(await screen.findByRole("tab", { name: /^Runs/ }));
    const pane = screen.getByRole("tabpanel", { name: "Runs" });
    expect(within(pane).getByRole("region", { name: "Question" })).toBeInTheDocument();
    await userEvent.type(within(pane).getByLabelText("Steer"), "left");
    await userEvent.click(within(pane).getByRole("button", { name: "Send steer" }));
    await waitFor(() => expect(posts[0]?.url).toBe("/api/runs/run-c41e/steer"));
    expect(posts[0].body.message).toBe("left");
  });

  it("says runs are not set up when the daemon says so, and stops asking", async () => {
    off = true;
    mount();
    await userEvent.click(within(nav()).getByRole("link", { name: /^Runs/ }));
    expect(await screen.findByText("Runs are not set up here.")).toBeInTheDocument();
  });
});
