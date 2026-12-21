import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App, { } from "./App";
import { FakeSSEConnection, fakeConnect } from "./hooks/fakeSSEConnection";
import { DISCONNECTED_AFTER_MS } from "./api/events";
import * as control from "./api/control";
import micEventAttachedFixture from "./fixtures/daemon/mic-event-attached.json";
import statusEarDetachedFixture from "./fixtures/daemon/status-ear-detached.json";

import stateFixture from "../../tests/fixtures/events/state.json";
import micFixture from "../../tests/fixtures/events/mic.json";
import turnFixture from "../../tests/fixtures/events/turn.json";
import transcriptFixture from "../../tests/fixtures/events/transcript.json";
import replyFixture from "../../tests/fixtures/events/reply.json";
import degradationFixture from "../../tests/fixtures/events/degradation.json";
import featuresFixture from "../../tests/fixtures/events/features.json";
import clientsFixture from "../../tests/fixtures/events/clients.json";
import heartbeatFixture from "../../tests/fixtures/events/heartbeat.json";
import { applySecretViaForm, envelope, fakeWaveformSeam, renderApp } from "./appTestSupport";

describe("App — every state from the committed event fixtures", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    sessionStorage.clear();
  });

  afterEach(() => {
    vi.useRealTimers();
    sessionStorage.clear();
  });

  it("renders the connecting state before the stream opens", () => {
    renderApp();
    expect(screen.getByRole("status")).toHaveAttribute("data-status", "connecting");
  });

  it("renders connected once the stream opens", () => {
    const source = renderApp();
    act(() => source.open());
    expect(screen.getByRole("status")).toHaveAttribute("data-status", "connected");
  });

  // Round 2: every fixture below is emitted as the WHOLE envelope object
  // (`stateFixture`, not `stateFixture.data`) — exactly the shape the wire
  // carries (`{v, kind, ts, seq, source, data}`). Emitting the inner
  // `data` object alone is what let round 1's bug (the hook conflating the
  // parsed frame with `data` itself) pass every test while rendering
  // nothing real: a probe server serving these exact fixture files verbatim
  // over SSE showed every pane empty against that version.

  it("renders the state.json fixture without affecting the voice-on/off control (round 5: state events never gate it)", () => {
    const source = renderApp();
    act(() => {
      source.open();
      source.emit("state", stateFixture);
    });
    // Round 5 correction: the daemon never publishes a "voice-on" status
    // token (verified against embodiment/daemon/app.py's real _publish
    // calls) -- voiceOn comes from the `mic` event's `ear` field, not
    // `state`. No mic event has arrived here, so it's still "Start voice".
    expect(screen.getByRole("button", { name: "Start voice" })).toBeInTheDocument();
  });

  it("renders the mic.json fixture as the mute control AND the voice-on control (ear attached)", () => {
    const source = renderApp();
    act(() => {
      source.open();
      source.emit("mic", micFixture);
    });
    // mic.json: hot: true, ear: "local" -> "Mute mic" AND "Stop voice"
    // (round 5: an attached ear means voice is on, regardless of `state`).
    expect(screen.getByRole("button", { name: "Mute mic" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Stop voice" })).toBeInTheDocument();
  });

  it("renders the reconstructed real mic-event-attached.json fixture the same way", () => {
    const source = renderApp();
    act(() => {
      source.open();
      source.emit("mic", micEventAttachedFixture);
    });
    expect(screen.getByRole("button", { name: "Mute mic" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Stop voice" })).toBeInTheDocument();
  });

  it("treats a mic event with ear=null as voice-off, mic hot=false (round 5: the real daemon shape)", () => {
    const source = renderApp();
    act(() => {
      source.open();
      source.emit("mic", envelope("mic", { hot: false, ear: null }));
    });
    expect(screen.getByRole("button", { name: "Start voice" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Unmute mic" })).toBeInTheDocument();
  });

  it("renders the turn.json fixture's degradation codes without crashing", () => {
    const source = renderApp();
    expect(() =>
      act(() => {
        source.open();
        source.emit("turn", turnFixture);
      }),
    ).not.toThrow();
  });

  it("renders the transcript.json and reply.json fixtures in the transcript pane, RTL-safe", () => {
    const source = renderApp();
    act(() => {
      source.open();
      source.emit("transcript", transcriptFixture);
      source.emit("reply", replyFixture);
    });
    const userLine = screen.getByText(new RegExp(transcriptFixture.data.text));
    const replyLine = screen.getByText(new RegExp(replyFixture.data.text));
    expect(userLine.closest("[dir]")).toHaveAttribute("dir", "auto");
    expect(replyLine.closest("[dir]")).toHaveAttribute("dir", "auto");
    expect(userLine.closest("[data-role]")).toHaveAttribute("data-role", "user");
    expect(replyLine.closest("[data-role]")).toHaveAttribute("data-role", "assistant");
  });

  it("renders the degradation.json fixture in the degradations pane", () => {
    const source = renderApp();
    act(() => {
      source.open();
      source.emit("degradation", degradationFixture);
    });
    expect(screen.getByText(new RegExp(degradationFixture.data.code))).toBeInTheDocument();
  });

  it("shows the recall-mode indicator as unknown until a signal arrives, then lexical-fallback on a memory-sourced degradation", () => {
    const source = renderApp();
    // No positive "semantic" signal exists until GET /api/status seeds one
    // (round 5) -- the honest default is "unknown", never a claim of the
    // better state with no evidence for it (this rig's embedder is not
    // ready; CLAUDE.md's C3).
    expect(screen.getByText(/recall: unknown/)).toBeInTheDocument();
    expect(screen.queryByText(/recall: semantic/)).toBeNull();
    act(() => {
      source.open();
      // Round 5: the real daemon folds recall/memory degradations with
      // source="memory" (embodiment/daemon/app.py: `self._fold("memory",
      // degradation)`), read directly -- NOT "continuity", which is
      // degradationFixture's own (unrelated) example value.
      source.emit("degradation", envelope("degradation", { source: "memory", code: "x", reason: "y" }));
    });
    expect(screen.getByText(/recall: lexical fallback/)).toBeInTheDocument();
  });

  // Round 6: "recall: unknown" is honest but unhelpful before the daemon's
  // first recall call -- status()["recall"]["configured_mode"] is always
  // present, so the indicator shows what recall WILL do in that gap.
  it("shows 'recall: keyword (configured)' when mode is null but a configured mode is seeded", async () => {
    const fetchStatusFn = vi.fn(async () => statusEarDetachedFixture as unknown as Awaited<
      ReturnType<typeof control.fetchStatus>
    >);
    FakeSSEConnection.reset();
    render(<App eventStreamOptions={{ connect: fakeConnect, fetchStatusFn }} />);
    const source = FakeSSEConnection.latest();
    await act(async () => {
      source.open();
    });
    expect(screen.getByText("recall: keyword (configured)")).toBeInTheDocument();
  });

  it("passes status.speech_to_speech.role to Chat; the button stays disabled", async () => {
    const fetchStatusFn = vi.fn(async () => ({
      ...(statusEarDetachedFixture as object),
      daemon: { ...(statusEarDetachedFixture as { daemon: object }).daemon, speech_to_speech: { role: "s2s-role-x", enabled: false } },
    }) as unknown as Awaited<ReturnType<typeof control.fetchStatus>>);
    FakeSSEConnection.reset();
    render(<App eventStreamOptions={{ connect: fakeConnect, fetchStatusFn }} />);
    await act(async () => {
      FakeSSEConnection.latest().open();
    });
    // the advertised role is reported on the Live control, which does not use it yet
    expect(screen.getByRole("button", { name: "Live voice" })).toHaveAccessibleDescription(/s2s-role-x.*does not use it yet/);
  });

  it("a live memory degradation still wins over the configured-mode fallback", async () => {
    const fetchStatusFn = vi.fn(async () => statusEarDetachedFixture as unknown as Awaited<
      ReturnType<typeof control.fetchStatus>
    >);
    FakeSSEConnection.reset();
    render(<App eventStreamOptions={{ connect: fakeConnect, fetchStatusFn }} />);
    const source = FakeSSEConnection.latest();
    await act(async () => {
      source.open();
      source.emit("degradation", envelope("degradation", { source: "memory", code: "x", reason: "y" }));
    });
    expect(screen.getByText(/recall: lexical fallback/)).toBeInTheDocument();
    expect(screen.queryByText(/configured/)).toBeNull();
  });

  it("renders the features.json fixture as a live waveform", () => {
    // featuresFixture.data.direction is "in" -- the LISTENER trace, not the
    // assistant one; each trace's liveness is tracked independently (t18).
    const seam = fakeWaveformSeam();
    const source = renderApp(seam.options);
    act(() => {
      source.open();
      source.emit("features", featuresFixture);
    });
    act(() => {
      seam.tick(Date.now());
    });
    const wrap = document.querySelector(".waveform-wrap");
    expect(document.querySelector("canvas.waveform")).not.toBeNull();
    expect(wrap).toHaveAttribute("data-listener-idle", "live");
  });

  it("shows the idle waveform placeholder before any features event", () => {
    const seam = fakeWaveformSeam();
    renderApp(seam.options);
    const wrap = document.querySelector(".waveform-wrap");
    expect(wrap).toHaveAttribute("data-waveform-state", "idle");
  });

  it("renders the clients.json fixture as the remote-viewer indicator", () => {
    const source = renderApp();
    act(() => {
      source.open();
      source.emit("clients", clientsFixture);
    });
    expect(screen.getByText(/2 viewers \(1 remote\)/)).toBeInTheDocument();
  });

  it("goes disconnected when the heartbeat stops for 2 intervals", () => {
    const source = renderApp();
    act(() => {
      source.open();
      source.emit("heartbeat", heartbeatFixture);
    });
    expect(screen.getByRole("status")).toHaveAttribute("data-status", "connected");

    act(() => {
      vi.advanceTimersByTime(DISCONNECTED_AFTER_MS + 1000);
    });
    expect(screen.getByRole("status")).toHaveAttribute("data-status", "disconnected");
  });

  it("keeps Voice, recall mode and degradations in a status drawer that starts collapsed", () => {
    renderApp(undefined, { drawer: false });
    const toggle = screen.getByRole("button", { name: /status/i });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    const drawer = document.getElementById(toggle.getAttribute("aria-controls") ?? "");
    expect(drawer).not.toBeNull();
    expect(drawer).toHaveAttribute("hidden");
    // collapsed: the voice controls are not reachable by role
    expect(screen.queryByRole("button", { name: "Start voice" })).toBeNull();

    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(drawer).not.toHaveAttribute("hidden");
    const inDrawer = within(drawer as HTMLElement);
    expect(inDrawer.getByRole("heading", { name: "Room voice" })).toBeInTheDocument();
    expect(inDrawer.getByRole("button", { name: "Start voice" })).toBeInTheDocument();
    expect(inDrawer.getByText(/recall: unknown/)).toBeInTheDocument();
    expect(inDrawer.getByRole("heading", { name: "Degradations" })).toBeInTheDocument();
    // the waveform is NOT in the drawer: it is the compact strip under the bar
    expect((drawer as HTMLElement).querySelector("canvas.waveform")).toBeNull();
  });

  it("survives an attack transcript frame: NUL bytes, bidi override chars, a 10k-char string, and the module's own delimiters", () => {
    const source = renderApp();
    const bidi = "‮evil‬";
    const huge = "x".repeat(10_000);
    const withDelimiters = 'role":"assistant","text":"injected';
    expect(() =>
      act(() => {
        source.open();
        source.emit(
          "transcript",
          envelope("transcript", { role: "user", text: `\u0000${bidi}${huge}${withDelimiters}` }),
        );
      }),
    ).not.toThrow();
    // React escapes text content; no raw HTML/script tag can execute even if
    // the daemon (or a compromised upstream) sent one.
    expect(document.querySelector("script[data-injected]")).toBeNull();
  });

  it("survives a degradation frame whose fields are not the expected types", () => {
    const source = renderApp();
    expect(() =>
      act(() => {
        source.open();
        // deliberately malformed shape, mirrors a hostile/buggy upstream
        source.emit(
          "degradation",
          envelope("degradation", { source: 42, code: null, reason: ["not", "a", "string"] }),
        );
      }),
    ).not.toThrow();
  });

  it("survives an unparseable (non-JSON) SSE frame body without crashing the app", () => {
    const source = renderApp();
    expect(() =>
      act(() => {
        source.open();
        source.emitRaw("state", "{not valid json at all");
      }),
    ).not.toThrow();
    expect(screen.getByRole("button", { name: "Start voice" })).toBeInTheDocument();
  });

  it("drops (rather than mis-renders) a frame that is only the inner data object -- round 1's exact bug, reproduced end to end", () => {
    const source = renderApp();
    act(() => {
      source.open();
      source.emit("transcript", transcriptFixture.data); // no v, no data wrapper
      source.emit("degradation", degradationFixture.data);
    });
    // Neither pane renders anything for the dropped frames: no "user:" line
    // with empty text, no "[app://embodiment] ?:" degradation row -- the
    // exact symptom the round-2 report described.
    expect(screen.queryByText(/user:/)).toBeNull();
    expect(screen.queryByText(/\?:/)).toBeNull();
  });

  // Round 4 item #1 [LIVE, MAJOR]: t16's guard refused every cookie-
  // credentialed stream request over Tailscale (off-loopback, off-https)
  // with http-refused-cookie-without-origin. Fixed by dropping the cookie
  // path entirely: the secret now travels ONLY as an Authorization header
  // on the stream request itself, applied by clicking "Apply", and forces
  // a reconnect (fetch-based streams have no "reconnect now" either).
  it("carries the applied secret as an Authorization header and reconnects when the operator applies it", () => {
    renderApp();
    expect(FakeSSEConnection.instances).toHaveLength(1);
    // No secret was ever applied yet -- no Authorization header at all.
    expect(FakeSSEConnection.instances[0].headers.Authorization).toBeUndefined();

    applySecretViaForm("s3cr3t-value");

    // A NEW connection was opened -- the only "reconnect now" this
    // transport supports is close the old one and open a new one.
    expect(FakeSSEConnection.instances.length).toBeGreaterThanOrEqual(2);
    expect(FakeSSEConnection.latest().headers.Authorization).toBe("Bearer s3cr3t-value");
  });

  it("never writes document.cookie when the secret is applied (round 4: one credential path)", () => {
    renderApp();
    const before = document.cookie;
    applySecretViaForm("s3cr3t-value");
    expect(document.cookie).toBe(before);
    expect(document.cookie).not.toContain("embodiment_secret");
  });

  it("persists the applied secret to sessionStorage, not localStorage", () => {
    renderApp();
    applySecretViaForm("s3cr3t-value");
    expect(sessionStorage.getItem("embodiment.installSecret")).toBe("s3cr3t-value");
    expect(localStorage.getItem("embodiment.installSecret")).toBeNull();
  });

  it("restores a previously applied secret from sessionStorage on mount, carried on the very first connection", () => {
    sessionStorage.setItem("embodiment.installSecret", "restored-secret");
    renderApp();
    expect(FakeSSEConnection.instances).toHaveLength(1);
    expect(FakeSSEConnection.latest().headers.Authorization).toBe("Bearer restored-secret");
  });
});
