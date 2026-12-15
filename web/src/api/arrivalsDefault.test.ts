// The default conversation's client: the route's shape, and a body that is not it.
import { describe, expect, it, vi } from "vitest";
import { fetchArrivalsDefault, moveArrivalsDefault, newArrivalsDefault } from "./arrivalsDefault";

const answering = (status: number, body: unknown) => {
  const calls: { url: string; init?: RequestInit }[] = [];
  const fetchFn = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
    calls.push({ url: String(url), init });
    return new Response(JSON.stringify(body), { status });
  }) as unknown as typeof fetch;
  return { fetchFn, calls };
};

describe("api/arrivalsDefault", () => {
  it("reads the default", async () => {
    const { fetchFn, calls } = answering(200, { ok: true, conversation_id: "c1", exists: true });
    expect(await fetchArrivalsDefault("", { fetchFn })).toEqual({ ok: true, value: { conversationId: "c1", exists: true } });
    expect(calls[0].url).toBe("/api/arrivals/default");
  });

  it("reads no default as null", async () => {
    const { fetchFn } = answering(200, { ok: true, conversation_id: null, exists: false });
    expect(await fetchArrivalsDefault("", { fetchFn })).toEqual({ ok: true, value: { conversationId: null, exists: false } });
  });

  it("sends a move and a create as the route's two bodies, with the secret in the header", async () => {
    const { fetchFn, calls } = answering(200, { ok: true, conversation_id: "c2", exists: true });
    await moveArrivalsDefault("c2", "s3", { fetchFn });
    await newArrivalsDefault("s3", { fetchFn });
    expect(calls.map((c) => JSON.parse(String(c.init?.body)))).toEqual([{ conversation_id: "c2" }, { new: true }]);
    expect((calls[0].init?.headers as Record<string, string>).Authorization).toBe("Bearer s3");
  });

  it("calls an answer of another shape unparseable", async () => {
    const { fetchFn } = answering(200, { ok: true, conversation_id: 5 });
    expect(await fetchArrivalsDefault("", { fetchFn })).toEqual({ ok: false, code: "unparseable-response" });
  });

  it("passes a refusal's declared code on", async () => {
    const { fetchFn } = answering(404, { ok: false, code: "arrivals-default-missing" });
    expect(await moveArrivalsDefault("gone", "", { fetchFn })).toEqual({ ok: false, code: "arrivals-default-missing" });
  });
});
