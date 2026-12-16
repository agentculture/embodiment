// The run-claim check's correction (D5): a quiet line under the reply it names by reference
// (`corrects`, the reply's `turn_ref`), from a live event and after a reload from the
// transcript, never under another reply and never in another conversation.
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
  data: { text: FIX, conversation: "c1", correction: "run-claim", typed: true, corrects: "r7", ...over },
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
    const fetchFn = fetchOk({ ok: true, reply: CLAIM, sources: [], turn_serial: 7, turn_ref: "r7" });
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
    const fetchFn = fetchOk({ ok: true, reply: CLAIM, sources: [], turn_serial: 7, turn_ref: "r7" });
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
          { role: "assistant", text: CLAIM, turnRef: "r7" },
          { role: "assistant", text: HEBREW_FIX, correction: "run-claim", corrects: "r7" },
          { role: "user", text: "thanks" },
        ]}
      />,
    );
    const line = within(answerOf(CLAIM)).getByRole("note", { name: "Correction" });
    expect(within(line).getByText(HEBREW_FIX)).toHaveAttribute("dir", "auto");
    expect(document.querySelectorAll("li[data-role='assistant']")).toHaveLength(1);
  });

  it("never appears in another conversation", async () => {
    const fetchFn = fetchOk({ ok: true, reply: CLAIM, sources: [], turn_serial: 7, turn_ref: "r7" });
    const { rerender } = render(<Chat secret="k" conversation="c1" clientOptions={{ fetchFn }} corrections={[]} />);
    await send(ASK);
    await screen.findByText(CLAIM);
    rerender(
      <Chat
        secret="k"
        conversation="c1"
        clientOptions={{ fetchFn }}
        corrections={[correction(10, { conversation: "c2" }), correction(11, { corrects: "r8" })]}
      />,
    );
    expect(screen.queryByRole("note", { name: "Correction" })).toBeNull();
    expect(screen.queryByText(FIX)).toBeNull();
  });

  it("stays text: markup in it is never parsed", async () => {
    const fetchFn = fetchOk({ ok: true, reply: CLAIM, sources: [], turn_serial: 7, turn_ref: "r7" });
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
    const heard: EventEnvelope<"transcript"> = { v: 1, kind: "transcript", ts: "t", seq: 2, source: "app://embodiment", data: { role: "user", text: ASK, turn_ref: "v1" } };
    render(<Transcript entries={[heard, spoken, correction(4, { typed: false, corrects: "v1" })]} />);
    expect(screen.getAllByText("Gwen, spoken")).toHaveLength(1);
    const line = screen.getByRole("note", { name: "Correction" });
    expect(within(line).getByText(FIX)).toHaveAttribute("dir", "auto");
  });

  it("is not a typed correction for a chat", () => {
    expect(typedCorrections([correction(4, { typed: false })])).toEqual([]);
    const five = correction(5);
    expect(typedCorrections([five], "c1")).toEqual([{ envelope: five, text: FIX, corrects: "r7", conversation: "c1" }]);
    expect(typedCorrections([correction(5)], "c2")).toEqual([]);
  });
});

describe("the history client", () => {
  it("carries the correction marker of a turn, and null for any other", async () => {
    const { fetchConversation } = await import("../api/history");
    const body = {
      conversation: { id: "c1", title: "t", started: 1, last: 2, turns: 1, current: false, agent: null },
      turns: [
        { role: "assistant", text: CLAIM, ts: 1, correction: null, turn_ref: "r1", corrects: null },
        { role: "assistant", text: FIX, ts: 2, correction: "run-claim", turn_ref: null, corrects: "r1" },
        { role: "assistant", text: FIX, ts: 3, correction: "run-claim", corrects: 5 },
      ],
    };
    const got = await fetchConversation("c1", "k", { fetchFn: fetchOk(body) });
    if (!got.ok) throw new Error(got.code);
    expect(got.value.turns.map((t) => t.correction)).toEqual([null, "run-claim", "run-claim"]);
    expect(got.value.turns.map((t) => t.turnRef)).toEqual(["r1", null, null]);
    expect(got.value.turns.map((t) => t.corrects)).toEqual([null, "r1", null]);
  });
});

// ── the correction names its reply: two turns before the decision (review finding 2) ──

const LATER = "It is sunny today.";

function fetchSeq(...bodies: unknown[]) {
  let n = 0;
  return vi.fn(async (_u: RequestInfo | URL, _i?: RequestInit) =>
    ({ ok: true, status: 200, json: async () => bodies[Math.min(n++, bodies.length - 1)] }) as Response);
}

describe("a correction that comes after a later reply", () => {
  it("is drawn under the reply it names, live, and the later reply carries none", async () => {
    const fetchFn = fetchSeq(
      { ok: true, reply: CLAIM, sources: [], turn_serial: 1, turn_ref: "r1" },
      { ok: true, reply: LATER, sources: [], turn_serial: 2, turn_ref: "r2" },
    );
    const { rerender } = render(<Chat secret="k" clientOptions={{ fetchFn }} corrections={[]} />);
    await send(ASK);
    await screen.findByText(CLAIM);
    await send("and the weather?");
    await screen.findByText(LATER);
    rerender(<Chat secret="k" clientOptions={{ fetchFn }} corrections={[correction(10, { corrects: "r1" })]} />);
    await within(answerOf(CLAIM)).findByRole("note", { name: "Correction" });
    expect(within(answerOf(LATER)).queryByRole("note", { name: "Correction" })).toBeNull();
  });

  it("is drawn under the reply it names after a reload, wherever its row stands", () => {
    render(
      <Chat
        secret="k"
        conversation="c1"
        initialTurns={[
          { role: "user", text: ASK },
          { role: "assistant", text: CLAIM, turnRef: "r1" },
          { role: "user", text: "and the weather?" },
          { role: "assistant", text: LATER, turnRef: "r2" },
          { role: "assistant", text: HEBREW_FIX, correction: "run-claim", corrects: "r1" },
        ]}
      />,
    );
    within(answerOf(CLAIM)).getByRole("note", { name: "Correction" });
    expect(within(answerOf(LATER)).queryByRole("note", { name: "Correction" })).toBeNull();
    expect(document.querySelectorAll("li[data-role='assistant']")).toHaveLength(2);
  });

  it("is never drawn after a reload when it names no reply shown", () => {
    render(
      <Chat
        secret="k"
        conversation="c1"
        initialTurns={[
          { role: "user", text: ASK },
          { role: "assistant", text: CLAIM, turnRef: "r1" },
          { role: "assistant", text: HEBREW_FIX, correction: "run-claim", corrects: "gone" },
          { role: "assistant", text: HEBREW_FIX, correction: "run-claim" },
        ]}
      />,
    );
    expect(screen.queryByRole("note", { name: "Correction" })).toBeNull();
    expect(screen.queryByText(HEBREW_FIX)).toBeNull();
  });

  it("is drawn in the voice transcript after its own turn's lines, not after a later turn", () => {
    const env = (seq: number, kind: "transcript" | "reply", data: Record<string, unknown>) =>
      ({ v: 1, kind, ts: "t", seq, source: "app://embodiment", data }) as EventEnvelope<"transcript" | "reply">;
    render(
      <Transcript
        entries={[
          env(1, "transcript", { role: "user", text: ASK, turn_ref: "v1" }),
          env(2, "reply", { text: CLAIM }),
          env(3, "transcript", { role: "user", text: "and the weather?", turn_ref: "v2" }),
          env(4, "reply", { text: LATER }),
          correction(5, { typed: false, corrects: "v1" }),
          correction(6, { typed: false, corrects: "unknown" }),
        ]}
      />,
    );
    const lines = Array.from(document.querySelectorAll(".transcript > *")).map((n) => n.textContent ?? "");
    expect(lines).toHaveLength(5);
    expect(lines[2]).toContain(FIX); // right after the first turn's reply
    expect(lines[4]).toContain(LATER);
    expect(screen.getAllByRole("note", { name: "Correction" })).toHaveLength(1);
  });
});

// ── after a daemon restart serials and sequence numbers begin again (review finding 3) ──

describe("a correction across a daemon restart", () => {
  it("does not attach to a new reply that has the old reply's serial", async () => {
    // Before the restart: serial 7 (r-old) was corrected. After it, a new reply is serial 7 again.
    const fetchFn = fetchOk({ ok: true, reply: CLAIM, sources: [], turn_serial: 7, turn_ref: "r-new" });
    const old = correction(10, { corrects: "r-old", corrects_serial: 7 }); // as the older page read it
    const { rerender } = render(<Chat secret="k" clientOptions={{ fetchFn }} corrections={[old]} />);
    await send(ASK);
    await screen.findByText(CLAIM);
    rerender(<Chat secret="k" clientOptions={{ fetchFn }} corrections={[old]} />);
    expect(screen.queryByRole("note", { name: "Correction" })).toBeNull();
  });

  it("draws a new correction whose sequence number was used before the restart", async () => {
    const fetchFn = fetchSeq(
      { ok: true, reply: CLAIM, sources: [], turn_serial: 1, turn_ref: "r1" },
      { ok: true, reply: LATER, sources: [], turn_serial: 1, turn_ref: "r2" },
    );
    const { rerender } = render(<Chat secret="k" clientOptions={{ fetchFn }} corrections={[]} />);
    await send(ASK);
    await screen.findByText(CLAIM);
    const before = correction(3, { corrects: "r1" });
    rerender(<Chat secret="k" clientOptions={{ fetchFn }} corrections={[before]} />);
    await within(answerOf(CLAIM)).findByRole("note", { name: "Correction" });
    // the daemon restarts: its events begin at 1 again, and the stream holds the new ones only
    await send("and the weather?");
    await screen.findByText(LATER);
    const after = correction(3, { corrects: "r2", text: "second" });
    rerender(<Chat secret="k" clientOptions={{ fetchFn }} corrections={[after]} />);
    const line = await within(answerOf(LATER)).findByRole("note", { name: "Correction" });
    expect(line).toHaveTextContent("second");
  });
});
