// The run-claim check's correction (D5): a quiet line under the reply it follows, from a live
// event and after a reload from the transcript, and never in another conversation.
import { describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Chat } from "./Chat";
import { Transcript } from "./Transcript";
import type { EventEnvelope } from "../api/events";
import { typedCorrections } from "../api/corrections";

const ASK = "fix the tests";
const CLAIM = "I started a run to fix the failing tests.";
const FIX = "To be clear: no run was started, stopped, steered or answered just now. The Runs view shows what is running.";
const HEBREW_FIX = "לשם הדיוק: לא התחלתי, לא עצרתי, לא הכוונתי ולא עניתי לאף ריצה עכשיו. מה שרץ מופיע בתצוגת הריצות.";

function fetchOk(body: unknown) {
  return vi.fn(async (_u: RequestInfo | URL, _i?: RequestInit) =>
    ({ ok: true, status: 200, json: async () => body }) as Response);
}

const correction = (
  seq: number,
  over: Record<string, unknown> = {},
): EventEnvelope<"reply"> => ({
  v: 1, kind: "reply", ts: "t", seq, source: "app://embodiment",
  data: { text: FIX, conversation: "c1", correction: "run-claim", typed: true, corrects_serial: 7, ...over },
});

async function send(text: string) {
  await userEvent.type(screen.getByLabelText("message"), text);
  await userEvent.click(screen.getByRole("button", { name: "Send" }));
}

function answerOf(text: string): HTMLElement {
  const item = screen.getByText(text).closest("li");
  if (!item) throw new Error("no answer item");
  return item as HTMLElement;
}

describe("the correction after a reply that claimed a run action", () => {
  it("appears under the reply it corrects when its live event comes", async () => {
    const fetchFn = fetchOk({ ok: true, reply: CLAIM, sources: [], turn_serial: 7 });
    const { rerender } = render(<Chat secret="k" clientOptions={{ fetchFn }} corrections={[]} />);
    await send(ASK);
    await screen.findByText(CLAIM);
    expect(screen.queryByRole("note", { name: "Correction" })).toBeNull();

    rerender(<Chat secret="k" clientOptions={{ fetchFn }} corrections={[correction(10)]} />);
    const line = await within(answerOf(CLAIM)).findByRole("note", { name: "Correction" });
    expect(line).toHaveTextContent("Correction");
    expect(within(line).getByText(FIX)).toHaveAttribute("dir", "auto");
    expect(line.querySelector("[aria-hidden='true']")).not.toBeNull();
    // one answer, with the line in it: the correction is not an answer of its own
    expect(document.querySelectorAll("li[data-role='assistant']")).toHaveLength(1);
  });

  it("is never drawn as a new answer from the reply events", async () => {
    const fetchFn = fetchOk({ ok: true, reply: CLAIM, sources: [], turn_serial: 7 });
    const { rerender, container } = render(<Chat secret="k" clientOptions={{ fetchFn }} />);
    await send(ASK);
    await screen.findByText(CLAIM);
    rerender(<Chat secret="k" clientOptions={{ fetchFn }} replyEvents={[correction(10)]} />);
    expect(container.querySelectorAll("li[data-role='assistant']")).toHaveLength(1);
    expect(screen.queryByText(FIX)).toBeNull();
  });

  it("appears under its reply after a reload, from the transcript's marked row", () => {
    render(
      <Chat
        secret="k"
        conversation="c1"
        initialTurns={[
          { role: "user", text: ASK },
          { role: "assistant", text: CLAIM },
          { role: "assistant", text: HEBREW_FIX, correction: "run-claim" },
          { role: "user", text: "thanks" },
        ]}
      />,
    );
    const line = within(answerOf(CLAIM)).getByRole("note", { name: "Correction" });
    expect(within(line).getByText(HEBREW_FIX)).toHaveAttribute("dir", "auto");
    expect(document.querySelectorAll("li[data-role='assistant']")).toHaveLength(1);
  });

  it("never appears in another conversation", async () => {
    const fetchFn = fetchOk({ ok: true, reply: CLAIM, sources: [], turn_serial: 7 });
    const { rerender } = render(<Chat secret="k" conversation="c1" clientOptions={{ fetchFn }} corrections={[]} />);
    await send(ASK);
    await screen.findByText(CLAIM);
    rerender(
      <Chat
        secret="k"
        conversation="c1"
        clientOptions={{ fetchFn }}
        corrections={[correction(10, { conversation: "c2" }), correction(11, { corrects_serial: 8 })]}
      />,
    );
    expect(screen.queryByRole("note", { name: "Correction" })).toBeNull();
    expect(screen.queryByText(FIX)).toBeNull();
  });

  it("stays text: markup in it is never parsed", async () => {
    const fetchFn = fetchOk({ ok: true, reply: CLAIM, sources: [], turn_serial: 7 });
    const { rerender, container } = render(<Chat secret="k" clientOptions={{ fetchFn }} corrections={[]} />);
    await send(ASK);
    await screen.findByText(CLAIM);
    rerender(<Chat secret="k" clientOptions={{ fetchFn }} corrections={[correction(10, { text: "<i>no</i>" })]} />);
    await screen.findByText("<i>no</i>");
    expect(container.querySelector("i")).toBeNull();
  });
});

describe("a spoken reply's correction", () => {
  it("is drawn in the voice transcript as the quiet line, not as a spoken line", () => {
    const spoken: EventEnvelope<"reply"> = { v: 1, kind: "reply", ts: "t", seq: 3, source: "app://embodiment", data: { text: CLAIM } };
    render(<Transcript entries={[spoken, correction(4, { typed: false, corrects_serial: undefined })]} />);
    expect(screen.getAllByText("Gwen, spoken")).toHaveLength(1);
    const line = screen.getByRole("note", { name: "Correction" });
    expect(within(line).getByText(FIX)).toHaveAttribute("dir", "auto");
  });

  it("is not a typed correction for a chat", () => {
    expect(typedCorrections([correction(4, { typed: false })])).toEqual([]);
    expect(typedCorrections([correction(5)], "c1")).toEqual([{ seq: 5, text: FIX, serial: 7 }]);
    expect(typedCorrections([correction(5)], "c2")).toEqual([]);
  });
});

describe("the history client", () => {
  it("carries the correction marker of a turn, and null for any other", async () => {
    const { fetchConversation } = await import("../api/history");
    const body = {
      conversation: { id: "c1", title: "t", started: 1, last: 2, turns: 1, current: false, agent: null },
      turns: [
        { role: "assistant", text: CLAIM, ts: 1, correction: null },
        { role: "assistant", text: FIX, ts: 2, correction: "run-claim" },
      ],
    };
    const got = await fetchConversation("c1", "k", { fetchFn: fetchOk(body) });
    if (!got.ok) throw new Error(got.code);
    expect(got.value.turns.map((t) => t.correction)).toEqual([null, "run-claim"]);
  });
});
