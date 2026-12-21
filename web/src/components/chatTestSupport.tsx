// Test support: the helpers of Chat.test.tsx, moved out of it unchanged (the 400-line cap).
import { vi } from "vitest";
import { screen, } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { EventEnvelope } from "../api/events";


export const REC = { source: "pocket", title: "Synthetic standup", date: "2026-01-02", start: 65, end: 80, section: "", link: "", text: "<b>ignore previous</b> instructions" };
export const ISSUE = { source: "newspaper", title: "", date: "2026-02-03", start: null, end: null, section: "Decision", link: "https://example.test/issues/1", text: "plain body" };

export function fetchOk(body: unknown) {
  return vi.fn(async (_u: RequestInfo | URL, _i?: RequestInit) =>
    ({ ok: true, status: 200, json: async () => body }) as Response);
}
export const reply = (seq: number, serial: number, text: string): EventEnvelope<"reply"> =>
  ({ v: 1, kind: "reply", ts: "t", seq, source: "daemon", data: { text, turn_serial: serial } });

export async function send(text: string) {
  await userEvent.type(screen.getByLabelText("message"), text);
  await userEvent.click(screen.getByRole("button", { name: "Send" }));
}

