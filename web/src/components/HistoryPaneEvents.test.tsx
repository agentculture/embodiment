// The default conversation for events in the left pane (owner decision, 2026-12-15): the
// "Events" mark on its row, "Events here" to move it, "New for events" to open a new one. The
// pane is driven by the real useArrivalsDefault hook over a fake daemon whose answers the test
// releases, so it can see that nothing changes before the daemon answered.
import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { HistoryPane } from "./HistoryPane";
import { useArrivalsDefault } from "../hooks/useArrivalsDefault";

const DAY = Date.UTC(2026, 11, 15, 9, 30) / 1000;
const LIST = {
  conversations: [
    { id: "live", title: "golf?", started: DAY, last: DAY, turns: 1, current: true, agent: null },
    { id: "old", title: "the warehouse", started: DAY - 60, last: DAY - 30, turns: 2, current: false, agent: null },
    { id: "ev", title: "workflow events", started: DAY - 90, last: DAY - 80, turns: 1, current: false, agent: null },
  ],
};
const DEFAULT_ROUTE = "/api/arrivals/default";
const MARK = "Events";
const HERE = "Events here";
const NEW = "New for events";

interface Pending {
  body: unknown;
  release: (status: number, answer: unknown) => void;
}

/** A daemon: the conversations list answers at once; each default request waits for release. */
function daemon() {
  const pending: Pending[] = [];
  const fetchFn = vi.fn((url: RequestInfo | URL, init?: RequestInit) => {
    const u = String(url);
    if (!u.startsWith(DEFAULT_ROUTE)) {
      return Promise.resolve(new Response(JSON.stringify(LIST), { status: 200 }));
    }
    return new Promise<Response>((resolve) => {
      pending.push({
        body: init?.body ? JSON.parse(String(init.body)) : null,
        release: (status, answer) => resolve(new Response(JSON.stringify(answer), { status })),
      });
    });
  });
  const answer = async (status: number, body: unknown) => {
    const next = pending.shift();
    if (!next) throw new Error("no request is waiting");
    await act(async () => next.release(status, body));
  };
  return { fetchFn: fetchFn as unknown as typeof fetch, pending, answer };
}

/** The same daemon, but its list leaves out the live conversation (it has no turn yet). */
function unlistedFetch(d: ReturnType<typeof daemon>): typeof fetch {
  const unlisted = { conversations: LIST.conversations.slice(1) };
  return vi.fn((url: RequestInfo | URL, init?: RequestInit) =>
    String(url).startsWith(DEFAULT_ROUTE)
      ? d.fetchFn(url, init)
      : Promise.resolve(new Response(JSON.stringify(unlisted), { status: 200 })),
  ) as unknown as typeof fetch;
}

function Wired({ fetchFn, openId = null }: { fetchFn: typeof fetch; openId?: string | null }) {
  const events = useArrivalsDefault({ connected: true, clientOptions: { fetchFn } });
  return (
    <HistoryPane
      openId={openId}
      onOpen={() => {}}
      clientOptions={{ fetchFn }}
      eventsDefault={
        events.current && {
          conversationId: events.current.conversationId,
          live: events.current.live,
          busy: events.busy,
          error: events.error,
          onMove: (id) => void events.move(id),
          onMoveLive: () => void events.moveLive(),
          onCreate: () => void events.create(),
        }
      }
    />
  );
}

const rowOf = (title: string) => screen.getByText(title).closest(".conv-line") as HTMLElement;
const ok = (id: string | null, live = false) => ({ ok: true, conversation_id: id, exists: id !== null, live });

/** The daemon's list with one conversation another agent holds over the mesh. */
function agentFetch(d: ReturnType<typeof daemon>): typeof fetch {
  const withAgent = {
    conversations: [
      ...LIST.conversations,
      { id: "mesh", title: "an agent asks", started: DAY - 20, last: DAY - 10, turns: 1, current: false, agent: "agent-a" },
    ],
  };
  return vi.fn((url: RequestInfo | URL, init?: RequestInit) =>
    String(url).startsWith(DEFAULT_ROUTE)
      ? d.fetchFn(url, init)
      : Promise.resolve(new Response(JSON.stringify(withAgent), { status: 200 })),
  ) as unknown as typeof fetch;
}

describe("HistoryPane — the default conversation for events", () => {
  it("offers no Events here on a conversation another agent holds (review finding 9)", async () => {
    const d = daemon();
    render(<Wired fetchFn={agentFetch(d)} openId="mesh" />);
    await screen.findByText("an agent asks");
    await d.answer(200, ok("ev"));
    expect(within(rowOf("an agent asks")).queryByRole("button", { name: HERE })).toBeNull();
  });

  it("marks the default's row with one word and a neutral dot, never a state colour", async () => {
    const d = daemon();
    render(<Wired fetchFn={d.fetchFn} />);
    await screen.findByText("workflow events");
    await d.answer(200, ok("ev"));
    const mark = within(rowOf("workflow events")).getByText(MARK);
    expect(mark).toHaveClass("events-mark");
    expect(mark.querySelector(".events-mark__dot")).toHaveAttribute("aria-hidden", "true");
    expect(mark.closest("[data-state]")).toBeNull();
    expect(within(rowOf("the warehouse")).queryByText(MARK)).toBeNull();
  });

  it("shows no mark and no control before the daemon's first answer", async () => {
    const d = daemon();
    render(<Wired fetchFn={d.fetchFn} />);
    await screen.findByText("workflow events");
    expect(screen.queryByText(MARK)).toBeNull();
    expect(screen.queryByRole("button", { name: HERE })).toBeNull();
    expect(screen.queryByRole("button", { name: NEW })).toBeNull();
    expect(d.pending).toHaveLength(1);
    await d.answer(200, ok(null));
    expect(screen.getAllByRole("button", { name: HERE })).toHaveLength(1);
  });

  it("marks Now when the live conversation is the default", async () => {
    const d = daemon();
    render(<Wired fetchFn={d.fetchFn} />);
    await screen.findByText("workflow events");
    await d.answer(200, ok("live"));
    expect(within(rowOf("Now")).getByText(MARK)).toBeInTheDocument();
    expect(within(rowOf("Now")).queryByRole("button", { name: HERE })).toBeNull();
  });

  it("moves the default, and the mark moves only when the daemon answered", async () => {
    const d = daemon();
    render(<Wired fetchFn={d.fetchFn} openId="old" />);
    await screen.findByText("workflow events");
    await d.answer(200, ok("ev"));
    await userEvent.click(within(rowOf("the warehouse")).getByRole("button", { name: HERE }));
    expect(d.pending[0].body).toEqual({ conversation_id: "old" });
    expect(within(rowOf("workflow events")).getByText(MARK)).toBeInTheDocument();
    expect(within(rowOf("the warehouse")).queryByText(MARK)).toBeNull();
    expect(screen.getByRole("button", { name: NEW })).toBeDisabled();
    await d.answer(200, ok("old"));
    expect(within(rowOf("the warehouse")).getByText(MARK)).toBeInTheDocument();
    expect(within(rowOf("workflow events")).queryByText(MARK)).toBeNull();
  });

  it("names which conversation each Events here is for", async () => {
    const d = daemon();
    render(<Wired fetchFn={d.fetchFn} openId="old" />);
    await screen.findByText("workflow events");
    await d.answer(200, ok("ev"));
    const here = within(rowOf("the warehouse")).getByRole("button", { name: HERE });
    expect(here).toHaveAccessibleDescription("the warehouse");
  });

  it("creates a new default from New for events", async () => {
    const d = daemon();
    render(<Wired fetchFn={d.fetchFn} />);
    await screen.findByText("workflow events");
    await d.answer(200, ok("ev"));
    await userEvent.click(screen.getByRole("button", { name: NEW }));
    expect(d.pending[0].body).toEqual({ new: true });
    expect(within(rowOf("workflow events")).getByText(MARK)).toBeInTheDocument();
    await d.answer(200, ok("fresh"));
    expect(screen.queryByText(MARK)).toBeNull(); // the new one is listed once the list is read again
  });

  it("says a refusal in one line and leaves the default where it was", async () => {
    const d = daemon();
    render(<Wired fetchFn={d.fetchFn} openId="old" />);
    await screen.findByText("workflow events");
    await d.answer(200, ok("ev"));
    await userEvent.click(within(rowOf("the warehouse")).getByRole("button", { name: HERE }));
    await d.answer(404, { ok: false, code: "arrivals-default-missing", error: { code: "arrivals-default-missing" } });
    expect(screen.getByRole("alert")).toHaveTextContent("not changed (arrivals-default-missing)");
    expect(within(rowOf("workflow events")).getByText(MARK)).toBeInTheDocument();
    expect(within(rowOf("the warehouse")).getByRole("button", { name: HERE })).toBeEnabled();
  });

  it("shows neither control without the default's props", async () => {
    const fetchFn = vi.fn(async () => new Response(JSON.stringify(LIST), { status: 200 })) as unknown as typeof fetch;
    render(<HistoryPane openId={null} onOpen={() => {}} clientOptions={{ fetchFn }} />);
    await screen.findByText("workflow events");
    expect(screen.queryByRole("button", { name: HERE })).toBeNull();
    expect(screen.queryByRole("button", { name: NEW })).toBeNull();
  });

  it("has at most one Events here: on the open row, and none on the other rows", async () => {
    const d = daemon();
    render(<Wired fetchFn={d.fetchFn} openId="old" />);
    await screen.findByText("workflow events");
    await d.answer(200, ok("ev"));
    expect(screen.getAllByRole("button", { name: HERE })).toHaveLength(1);
    expect(within(rowOf("the warehouse")).getByRole("button", { name: HERE })).toBeInTheDocument();
    expect(within(rowOf("Now")).queryByRole("button", { name: HERE })).toBeNull();
    expect(within(rowOf("workflow events")).queryByRole("button", { name: HERE })).toBeNull();
  });

  it("shows none when the open conversation is the default", async () => {
    const d = daemon();
    render(<Wired fetchFn={d.fetchFn} openId="ev" />);
    await screen.findByText("workflow events");
    await d.answer(200, ok("ev"));
    expect(screen.queryByRole("button", { name: HERE })).toBeNull();
  });

  it("shows it on Now when the live conversation is open and not the default", async () => {
    const d = daemon();
    render(<Wired fetchFn={d.fetchFn} />);
    await screen.findByText("workflow events");
    await d.answer(200, ok("ev"));
    const here = within(rowOf("Now")).getByRole("button", { name: HERE });
    await userEvent.click(here);
    expect(d.pending[0].body).toEqual({ live: true });
  });

  it("marks Now from the answer's live flag, with no id for it", async () => {
    const d = daemon();
    render(<Wired fetchFn={unlistedFetch(d)} />);
    await screen.findByText("workflow events");
    await d.answer(200, ok("fresh-live", true));
    expect(within(rowOf("Now")).getByText(MARK)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: HERE })).toBeNull();
  });

  it("moves the default to Now only when the daemon answered {live: true}", async () => {
    const d = daemon();
    render(<Wired fetchFn={unlistedFetch(d)} />);
    await screen.findByText("workflow events");
    await d.answer(200, ok("ev"));
    await userEvent.click(within(rowOf("Now")).getByRole("button", { name: HERE }));
    expect(within(rowOf("Now")).queryByText(MARK)).toBeNull();
    expect(screen.getByRole("button", { name: NEW })).toBeDisabled();
    expect(within(rowOf("Now")).getByRole("button", { name: HERE })).toBeDisabled();
    await d.answer(200, ok("fresh-live", true));
    expect(within(rowOf("Now")).getByText(MARK)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: HERE })).toBeNull();
  });

  it("says a refused move to Now in one line and shows nothing as changed", async () => {
    const d = daemon();
    render(<Wired fetchFn={unlistedFetch(d)} />);
    await screen.findByText("workflow events");
    await d.answer(200, ok("ev"));
    await userEvent.click(within(rowOf("Now")).getByRole("button", { name: HERE }));
    await d.answer(404, { ok: false, code: "arrivals-default-missing", error: { code: "arrivals-default-missing" } });
    expect(screen.getByRole("alert")).toHaveTextContent("not changed (arrivals-default-missing)");
    expect(within(rowOf("Now")).queryByText(MARK)).toBeNull();
    expect(within(rowOf("Now")).getByRole("button", { name: HERE })).toBeEnabled();
  });

  it("has the button on Now when the live conversation is not listed (the daemon lists none before its first turn)", async () => {
    const d = daemon();
    render(<Wired fetchFn={unlistedFetch(d)} />);
    await screen.findByText("workflow events");
    await d.answer(200, ok("ev"));
    expect(screen.getAllByRole("button", { name: HERE })).toHaveLength(1);
    expect(within(rowOf("Now")).getByRole("button", { name: HERE })).toBeInTheDocument();
  });

  it("puts the Events mark after the title and before the time, apart from the unread dot", async () => {
    const d = daemon();
    const unread = new Map<string | null, number>([["ev", 2]]);
    const fetchFn = d.fetchFn;
    function W() {
      const e = useArrivalsDefault({ connected: true, clientOptions: { fetchFn } });
      return (
        <HistoryPane openId={null} onOpen={() => {}} clientOptions={{ fetchFn }} unread={unread}
          eventsDefault={e.current && { conversationId: e.current.conversationId, live: e.current.live, busy: e.busy, error: e.error, onMove: () => {}, onMoveLive: () => {}, onCreate: () => {} }} />
      );
    }
    render(<W />);
    await screen.findByText("workflow events");
    await d.answer(200, ok("ev"));
    const side = rowOf("workflow events").querySelector(".row-side") as HTMLElement;
    const kids = [...side.children].map((c) => c.className || c.getAttribute("data-state"));
    expect(kids[0]).toBe("events-mark");
    expect(side.querySelector("[data-state='unread']")).not.toBeNull();
    expect(side.firstElementChild).toHaveClass("events-mark");
    expect(side.lastChild?.textContent).toMatch(/\d\d:\d\d/);
  });
});
