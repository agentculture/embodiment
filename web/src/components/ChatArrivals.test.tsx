// An arrival is an entry in its conversation (D5 t21): shown while a reply streams, in a
// conversation an event started, beside a chosen silence, and right to left for Hebrew.
import { describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Chat } from "./Chat";
import { HistoryPane } from "./HistoryPane";
import { ArrivalEntries } from "./ArrivalEntry";
import { unreadByConversation, type Arrival } from "../api/arrivals";

const arrival = (over: Partial<Arrival> = {}): Arrival => ({
  id: "a1", level: "normal", kind: "deploy", source: "culture-rules", origin: "relay",
  conversationId: null, runId: null, text: "Page two timed out", at: 1000, receivedAt: 1000,
  seen: false, gone: false, ...over,
});
const entries = (list: Arrival[]) => ({ count: list.length, list: <ArrivalEntries arrivals={list} now={1010} /> });

async function send(text: string) {
  await userEvent.type(screen.getByLabelText("message"), text);
  await userEvent.click(screen.getByRole("button", { name: "Send" }));
}

describe("an arrival while a reply is streaming", () => {
  it("shows in the thread beside the answering row, without waiting for the reply", async () => {
    let release: (body: unknown) => void = () => {};
    const fetchFn = vi.fn(
      () => new Promise<Response>((resolve) => { release = (b) => resolve({ ok: true, status: 200, json: async () => b } as Response); }),
    );
    const { rerender } = render(<Chat secret="k" clientOptions={{ fetchFn }} entries={entries([])} />);
    await send("why?");
    expect(screen.getByLabelText("Gwen is answering")).toBeInTheDocument();

    rerender(<Chat secret="k" clientOptions={{ fetchFn }} entries={entries([arrival({ text: "The backup finished" })])} />);
    const thread = screen.getByRole("list", { name: "Conversation" });
    const entry = within(thread).getByLabelText(/^Arrival/);
    expect(entry).toHaveTextContent("The backup finished");
    expect(screen.getByLabelText("Gwen is answering")).toBeInTheDocument(); // the reply is still on its way
    // the entry stands before the answering row, so the reply lands after it
    expect(entry.compareDocumentPosition(screen.getByLabelText("Gwen is answering")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    release({ reply: "Because.", sources: [], turn_serial: 1 });
    expect(await screen.findByText("Because.")).toBeInTheDocument();
    expect(within(thread).getByLabelText(/^Arrival/)).toBeInTheDocument();
  });

  it("keeps the mark of a chosen silence beside an arrival", async () => {
    const fetchFn = vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ ok: true, reply: "", sources: [], turn_serial: 1, silent: true }) }) as Response);
    render(<Chat secret="k" clientOptions={{ fetchFn }} entries={entries([arrival()])} />);
    await send("hmm");
    const mark = await screen.findByText("Silent");
    expect(mark.closest("p")).toHaveClass("answer-silent");
    expect(screen.getByLabelText(/^Arrival/)).toBeInTheDocument();
  });
});

describe("a conversation an event started", () => {
  it("is not empty: its entries show, and the welcome does not", () => {
    const { container } = render(
      <Chat entries={entries([arrival()])} emptyState={() => <p>Welcome, ask me anything</p>} />,
    );
    expect(container.querySelector(".chat")).not.toHaveAttribute("data-empty");
    expect(screen.queryByText("Welcome, ask me anything")).toBeNull();
    expect(screen.getByLabelText(/^Arrival/)).toBeInTheDocument();
  });
  it("is still empty with no entries", () => {
    const { container } = render(<Chat entries={entries([])} emptyState={() => <p>Welcome, ask me anything</p>} />);
    expect(container.querySelector(".chat")).toHaveAttribute("data-empty", "true");
    expect(screen.getByText("Welcome, ask me anything")).toBeInTheDocument();
  });
});

describe("right to left", () => {
  it("lets Hebrew words start on their own side: the entry follows the thread's start edge", () => {
    render(<Chat entries={entries([arrival({ text: "הגיבוי הסתיים בהצלחה", kind: "גיבוי" })])} />);
    const item = screen.getByLabelText(/^Arrival/).closest("li") as HTMLElement;
    expect(item).toHaveClass("turn");
    expect(item).not.toHaveAttribute("dir");
    expect(screen.getByText("הגיבוי הסתיים בהצלחה")).toHaveAttribute("dir", "auto");
    expect(screen.getByText("גיבוי")).toHaveAttribute("dir", "auto");
  });
});

describe("the unread dot in the conversation list", () => {
  const list = {
    conversations: [
      { id: "live", title: "golf?", started: 1, last: 2, turns: 1, current: true, agent: null },
      { id: "old", title: "past one", started: 1, last: 2, turns: 2, current: false, agent: null },
      { id: "calm", title: "nothing new", started: 1, last: 2, turns: 2, current: false, agent: null },
    ],
  };
  const fetchFn = vi.fn(async () => ({ ok: true, status: 200, json: async () => list }) as Response);

  it("marks a conversation holding an unseen arrival, and not the others", async () => {
    const unread = unreadByConversation([arrival({ id: "x", conversationId: "old" })]);
    render(<HistoryPane openId={null} onOpen={() => {}} clientOptions={{ fetchFn }} unread={unread} />);
    const old = (await screen.findByText("past one")).closest("button") as HTMLElement;
    expect(within(old).getByRole("img", { name: "Unread" })).toBeInTheDocument();
    expect(within(screen.getByText("nothing new").closest("button") as HTMLElement).queryByRole("img")).toBeNull();
    expect(within(screen.getByRole("button", { name: /Now/ })).queryByRole("img")).toBeNull();
  });
  it("marks Now for the live conversation's arrivals and for those naming no conversation", async () => {
    const live = unreadByConversation([arrival({ id: "x", conversationId: "live" })]);
    const { unmount } = render(<HistoryPane openId={null} onOpen={() => {}} clientOptions={{ fetchFn }} unread={live} />);
    await screen.findByText("past one");
    expect(within(screen.getByRole("button", { name: /Now/ })).getByRole("img", { name: "Unread" })).toBeInTheDocument();
    unmount();
    const unnamed = unreadByConversation([arrival({ id: "y" })]);
    render(<HistoryPane openId={null} onOpen={() => {}} clientOptions={{ fetchFn }} unread={unnamed} />);
    await screen.findByText("past one");
    expect(within(screen.getByRole("button", { name: /Now/ })).getByRole("img", { name: "Unread" })).toBeInTheDocument();
  });
  it("clears the dot once the arrivals are seen", async () => {
    const seen = unreadByConversation([arrival({ id: "x", conversationId: "old", seen: true })]);
    render(<HistoryPane openId={null} onOpen={() => {}} clientOptions={{ fetchFn }} unread={seen} />);
    const old = (await screen.findByText("past one")).closest("button") as HTMLElement;
    expect(within(old).queryByRole("img")).toBeNull();
  });
  it("tells the page which conversation is live", async () => {
    const onItems = vi.fn();
    render(<HistoryPane openId={null} onOpen={() => {}} clientOptions={{ fetchFn }} onItems={onItems} />);
    await screen.findByText("past one");
    expect(onItems.mock.calls[0][0].find((c: { current: boolean }) => c.current).id).toBe("live");
  });
});
