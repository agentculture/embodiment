import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RUNS_POLL_MS, useRuns } from "./useRuns";

const row = (over: Record<string, unknown> = {}) => ({ run_id: "r1", state: "active", core_state: "running", pending_questions: [], ...over });
const answer = (body: unknown, status = 200) => async (): Promise<Response> => new Response(JSON.stringify(body), { status });

describe("useRuns", () => {
  beforeEach(() => vi.useFakeTimers({ shouldAdvanceTime: true }));
  afterEach(() => vi.useRealTimers());

  it("reads on connect, again every poll, and when the key changes", async () => {
    const fetchFn = vi.fn<typeof fetch>(answer({ ok: true, core: "ok", runs: [row()] }));
    const { result, rerender } = renderHook((p: { key: number }) => useRuns({ connected: true, refreshKey: p.key, clientOptions: { fetchFn } }), { initialProps: { key: 0 } });
    await waitFor(() => expect(result.current.status).toBe("ok"));
    expect(fetchFn).toHaveBeenCalledTimes(1);
    rerender({ key: 1 });
    await waitFor(() => expect(fetchFn).toHaveBeenCalledTimes(2));
    await act(async () => { await vi.advanceTimersByTimeAsync(RUNS_POLL_MS); });
    expect(fetchFn.mock.calls.length).toBeGreaterThanOrEqual(3);
  });
  it("counts the runs with a question waiting", async () => {
    const q = { id: "q1", text: "?" };
    const fetchFn = vi.fn<typeof fetch>(answer({ ok: true, core: "ok", runs: [row({ pending_questions: [q] }), row({ run_id: "r2" })] }));
    const { result } = renderHook(() => useRuns({ connected: true, clientOptions: { fetchFn } }));
    await waitFor(() => expect(result.current.waiting).toBe(1));
  });
  it("says unavailable when the core did not answer, and does not read while disconnected", async () => {
    const fetchFn = vi.fn<typeof fetch>(answer({ ok: true, core: "unavailable", runs: [] }));
    const idle = renderHook(() => useRuns({ connected: false, clientOptions: { fetchFn } }));
    expect(fetchFn).not.toHaveBeenCalled();
    idle.unmount();
    const { result } = renderHook(() => useRuns({ connected: true, clientOptions: { fetchFn } }));
    await waitFor(() => expect(result.current.status).toBe("unavailable"));
  });
  it("is off, and stops asking, when runs are not configured", async () => {
    const fetchFn = vi.fn<typeof fetch>(answer({ ok: false, code: "runs-not-configured" }, 503));
    const { result } = renderHook(() => useRuns({ connected: true, clientOptions: { fetchFn } }));
    await waitFor(() => expect(result.current.status).toBe("off"));
    await act(async () => { await vi.advanceTimersByTimeAsync(RUNS_POLL_MS * 2); });
    expect(fetchFn).toHaveBeenCalledTimes(1);
  });
  it("asks again on a new connection after runs were not configured, and not every poll", async () => {
    let configured = false;
    const fetchFn = vi.fn<typeof fetch>(async () =>
      configured
        ? new Response(JSON.stringify({ ok: true, core: "ok", runs: [row()] }), { status: 200 })
        : new Response(JSON.stringify({ ok: false, code: "runs-not-configured" }), { status: 503 }),
    );
    const { result, rerender } = renderHook((p: { connected: boolean }) => useRuns({ connected: p.connected, clientOptions: { fetchFn } }), {
      initialProps: { connected: true },
    });
    await waitFor(() => expect(result.current.status).toBe("off"));
    await act(async () => { await vi.advanceTimersByTimeAsync(RUNS_POLL_MS * 2); });
    expect(fetchFn).toHaveBeenCalledTimes(1);
    configured = true; // the daemon restarted with the lane on
    rerender({ connected: false });
    rerender({ connected: true });
    await waitFor(() => expect(result.current.status).toBe("ok"));
  });
  it("reads again when a string key changes", async () => {
    const fetchFn = vi.fn<typeof fetch>(answer({ ok: true, core: "ok", runs: [] }));
    const { rerender } = renderHook((p: { key: string }) => useRuns({ connected: true, refreshKey: p.key, clientOptions: { fetchFn } }), { initialProps: { key: "a1" } });
    await waitFor(() => expect(fetchFn).toHaveBeenCalledTimes(1));
    rerender({ key: "a2" });
    await waitFor(() => expect(fetchFn).toHaveBeenCalledTimes(2));
  });
  it("keeps what the operator did, per run", async () => {
    const fetchFn = vi.fn<typeof fetch>(answer({ ok: true, core: "ok", runs: [] }));
    const { result } = renderHook(() => useRuns({ connected: true, clientOptions: { fetchFn } }));
    act(() => result.current.addNote("r1", "Steered", "left"));
    expect(result.current.notes.r1).toMatchObject([{ kind: "Steered", text: "left" }]);
  });
});
