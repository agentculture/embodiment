// api/push.ts
//
// The page's side of push (D5 t24): the guarded routes of `embodiment/http/push_routes.py`.
//
//   GET  /api/push/key                -> {"ok", "public_key"}
//   POST /api/push/subscribe   {endpoint, keys}  -> {"ok", "id"}   (stored before it says ok)
//   POST /api/push/unsubscribe {endpoint}        -> {"ok", "removed"}
//
// A push carries a level and a count and nothing else; the page reads what waits through the
// arrivals read after it opens. The endpoint is a capability to send to this browser: it goes
// to the daemon and nowhere else, and no code here logs it.

export type PushOutcome<T> = { ok: true; value: T } | { ok: false; code: string };

export interface PushClientOptions {
  basePath?: string;
  fetchFn?: typeof fetch;
}

/** The server has no push (no public hostname). */
export const PUSH_NOT_CONFIGURED = "push-not-configured";
const FAILED_CODE = "unparseable-response";

const rec = (v: unknown): Record<string, unknown> | null =>
  v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
const str = (v: unknown): string | null => (typeof v === "string" ? v : null);

async function call(
  method: "GET" | "POST",
  path: string,
  secret: string,
  options: PushClientOptions,
  body?: unknown,
): Promise<PushOutcome<Record<string, unknown>>> {
  const headers: Record<string, string> = {};
  if (secret) headers.Authorization = `Bearer ${secret}`;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let response: Response;
  try {
    response = await (options.fetchFn ?? fetch)(`${options.basePath ?? "/api"}${path}`, {
      method,
      headers,
      ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
    });
  } catch {
    return { ok: false, code: "network-error" };
  }
  let parsed: unknown;
  try {
    parsed = await response.json();
  } catch {
    parsed = undefined;
  }
  const o = rec(parsed);
  if (!response.ok) return { ok: false, code: str(o?.code) ?? str(rec(o?.error)?.code) ?? FAILED_CODE };
  return o && o.ok === true ? { ok: true, value: o } : { ok: false, code: FAILED_CODE };
}

/** `GET /api/push/key`: the public key to subscribe with. Never throws. */
export async function fetchPushKey(secret: string, options: PushClientOptions = {}): Promise<PushOutcome<string>> {
  const out = await call("GET", "/push/key", secret, options);
  if (!out.ok) return out;
  const key = str(out.value.public_key);
  return key ? { ok: true, value: key } : { ok: false, code: FAILED_CODE };
}

/** `POST /api/push/subscribe`: ok only once the daemon stored the subscription. Never throws. */
export async function subscribePush(
  subscription: PushSubscriptionJSON,
  secret: string,
  options: PushClientOptions = {},
): Promise<PushOutcome<{ id: string }>> {
  const out = await call("POST", "/push/subscribe", secret, options, subscription);
  if (!out.ok) return out;
  return { ok: true, value: { id: str(out.value.id) ?? "" } };
}

/** `POST /api/push/unsubscribe`: forget this browser's endpoint. Never throws. */
export async function unsubscribePush(
  endpoint: string,
  secret: string,
  options: PushClientOptions = {},
): Promise<PushOutcome<{ removed: boolean }>> {
  const out = await call("POST", "/push/unsubscribe", secret, options, { endpoint });
  if (!out.ok) return out;
  return { ok: true, value: { removed: out.value.removed === true } };
}

/** A base64url key as the bytes `pushManager.subscribe` takes. */
export function keyBytes(key: string): Uint8Array {
  const padded = key.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(key.length / 4) * 4, "=");
  const raw = atob(padded);
  return Uint8Array.from(raw, (c) => c.charCodeAt(0));
}
