// useArrivalsDefault's busy flag (review finding 10): with two changes out at once, `busy`
// stays true until both have answered, not only the first.
import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { useArrivalsDefault } from "./useArrivalsDefault";

const ROUTE = "/api/arrivals/default";
const answer = (id: string) => ({ ok: true, conversation_id: id, exists: true, live: false });

function daemon() {
  const posts: ((body: unknown) => void)[] = [];
  const fetchFn = vi.fn((url: RequestInfo | URL, init?: RequestInit) => {
    if (!String(url).startsWith(ROUTE)) return Promise.reject(new Error("unexpected"));
    if (init?.method !== "POST") return Promise.resolve(new Response(JSON.stringify(answer("a")), { status: 200 }));
    return new Promise<Response>((resolve) => {
      posts.push((body) => resolve(new Response(JSON.stringify(body), { status: 200 })));
    });
  });
  return { fetchFn: fetchFn as unknown as typeof fetch, posts };
}

describe("useArrivalsDefault — overlapping changes", () => {
  it("stays busy until every change out has answered", async () => {
    const d = daemon();
    const { result } = renderHook(() => useArrivalsDefault({ connected: true, clientOptions: { fetchFn: d.fetchFn } }));
    await waitFor(() => expect(result.current.current?.conversationId).toBe("a"));
    let first!: Promise<boolean>;
    let second!: Promise<boolean>;
    act(() => {
      first = result.current.move("b");
      second = result.current.move("c");
    });
    await waitFor(() => expect(d.posts).toHaveLength(2));
    expect(result.current.busy).toBe(true);
    await act(async () => {
      d.posts[0](answer("b"));
      await first;
    });
    expect(result.current.busy).toBe(true);
    await act(async () => {
      d.posts[1](answer("c"));
      await second;
    });
    expect(result.current.busy).toBe(false);
    expect(result.current.current?.conversationId).toBe("c");
  });
});
