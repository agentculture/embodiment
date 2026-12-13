import { describe, expect, it, vi } from "vitest";
import { fetchPushKey, keyBytes, subscribePush, unsubscribePush } from "./push";

const reply = (status: number, body: unknown) =>
  vi.fn().mockResolvedValue(new Response(JSON.stringify(body), { status }));
const SECRET = ["inst", "all"].join("-");

describe("the push client", () => {
  it("reads the public key with the secret as a bearer", async () => {
    const fetchFn = reply(200, { ok: true, public_key: "abc" });
    expect(await fetchPushKey(SECRET, { fetchFn })).toEqual({ ok: true, value: "abc" });
    const [url, init] = fetchFn.mock.calls[0];
    expect(url).toBe("/api/push/key");
    expect(init.headers.Authorization).toBe(`Bearer ${SECRET}`);
  });

  it("is a code when the server has no push", async () => {
    const fetchFn = reply(503, { ok: false, code: "push-not-configured", error: { code: "push-not-configured" } });
    expect(await fetchPushKey("", { fetchFn })).toEqual({ ok: false, code: "push-not-configured" });
  });

  it("sends the subscription as the body and is ok only when the daemon says ok", async () => {
    const fetchFn = reply(200, { ok: true, id: "abc123" });
    const sub = { endpoint: "https://push.example.test/x", keys: { p256dh: "a", auth: "b" } };
    expect(await subscribePush(sub, "", { fetchFn })).toEqual({ ok: true, value: { id: "abc123" } });
    expect(fetchFn.mock.calls[0][0]).toBe("/api/push/subscribe");
    expect(JSON.parse(fetchFn.mock.calls[0][1].body)).toEqual(sub);
  });

  it("a refusal is its code", async () => {
    const fetchFn = reply(400, { ok: false, code: "push-refused-bad-endpoint" });
    expect(await subscribePush({}, "", { fetchFn })).toEqual({ ok: false, code: "push-refused-bad-endpoint" });
  });

  it("a network error is a code, never a throw", async () => {
    const fetchFn = vi.fn().mockRejectedValue(new TypeError("offline"));
    expect(await unsubscribePush("https://push.example.test/x", "", { fetchFn })).toEqual({
      ok: false,
      code: "network-error",
    });
  });

  it("an answer that is not JSON is a code", async () => {
    const fetchFn = vi.fn().mockResolvedValue(new Response("<html>", { status: 200 }));
    expect(await fetchPushKey("", { fetchFn })).toEqual({ ok: false, code: "unparseable-response" });
  });

  it("an ok answer with no key is a code", async () => {
    expect(await fetchPushKey("", { fetchFn: reply(200, { ok: true }) })).toEqual({
      ok: false,
      code: "unparseable-response",
    });
  });

  it("unsubscribe sends the endpoint and reports whether one was removed", async () => {
    const fetchFn = reply(200, { ok: true, removed: true });
    expect(await unsubscribePush("https://push.example.test/x", "", { fetchFn })).toEqual({
      ok: true,
      value: { removed: true },
    });
    expect(JSON.parse(fetchFn.mock.calls[0][1].body)).toEqual({ endpoint: "https://push.example.test/x" });
  });

  it("turns a base64url key into bytes", () => {
    expect(Array.from(keyBytes("AQID"))).toEqual([1, 2, 3]);
    expect(Array.from(keyBytes("-_8"))).toEqual([251, 255]);
  });
});
