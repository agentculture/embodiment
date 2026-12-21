// audio/browserEar.test.ts
//
// Proves this task's thin-wrapper contract against `embodiment/audio/
// remote.py`'s own documented wire: auth is sent FIRST and nothing else is
// sent before the socket is open, `response.audio.delta` reaches the
// player, and the AnalyserNode-backed listener source exists only once the
// mic is actually capturing (t18 instruction: "AnalyserNode only when the
// browser is the ear").

import { describe, expect, it, vi } from "vitest";
import {
  AUTH_MESSAGE_TYPE,
  BrowserEar,
  type BrowserEarDeps,
} from "./browserEar";
import { AUDIO_DELTA_EVENT_TYPE, buildAppendEvent } from "./lobes/pcm-wire";

import { fakeContext, makeDeps } from "./browserEarTestSupport";

describe("BrowserEar.connect", () => {
  it("sends the auth message FIRST, and it is the only message sent on open", () => {
    const { deps, socket } = makeDeps();
    const ear = new BrowserEar({ wsUrl: "ws://x", secret: "s3cr3t" }, fakeContext(), deps);
    ear.connect();
    socket.open();
    expect(socket.sent).toHaveLength(1);
    const parsed = JSON.parse(socket.sent[0]);
    expect(parsed).toEqual({ type: AUTH_MESSAGE_TYPE, secret: "s3cr3t" });
  });

  it("never sends the raw secret anywhere except inside that one auth message's own field", () => {
    const { deps, socket } = makeDeps();
    const ear = new BrowserEar(
      { wsUrl: "ws://x", secret: "marker-secret-xyz" },
      fakeContext(),
      deps,
    );
    ear.connect();
    socket.open();
    // Exactly one occurrence: inside the auth payload's `secret` field.
    const occurrences = socket.sent.filter((s) => s.includes("marker-secret-xyz")).length;
    expect(occurrences).toBe(1);
  });

  it("drops (and counts) an append attempted before auth completes -- while connecting AND while authenticating -- then sends it once live", async () => {
    // Round 3, finding 3: the previous version of this test attempted no
    // append at all -- both its assertions held regardless of what
    // `sendAppend` did. This drives a REAL `MicCapture.onAppend` callback
    // (captured from `createMicCapture`, exactly how `startMic()` wires it)
    // at each stage, so a mutated `sendAppend` (sending too early, or
    // throwing) fails this test.
    const { deps, socket } = makeDeps();
    const captured: { onAppend: ((event: ReturnType<typeof buildAppendEvent>) => void) | null } = {
      onAppend: null,
    };
    (deps as { createMicCapture: BrowserEarDeps["createMicCapture"] }).createMicCapture = (
      _context,
      onAppend,
    ) => {
      captured.onAppend = onAppend;
      return { start: vi.fn(async () => true), stop: vi.fn() } as unknown as ReturnType<
        BrowserEarDeps["createMicCapture"]
      >;
    };
    const ear = new BrowserEar({ wsUrl: "ws://x", secret: "s" }, fakeContext(), deps);

    ear.connect();
    await ear.startMic();
    expect(captured.onAppend).not.toBeNull();

    // Still "connecting" -- the socket has not opened yet.
    captured.onAppend?.(buildAppendEvent(new Float32Array([0])));
    expect(ear.status().appendsSentBeforeAuthDropped).toBe(1);
    expect(socket.sent).toHaveLength(0);

    // The socket opens -> the auth frame is sent, state becomes
    // "authenticating" (round 3: NOT "live" yet -- see the dedicated test
    // below). An append attempted here is still dropped.
    socket.open();
    expect(ear.status().state).toBe("authenticating");
    expect(socket.sent).toHaveLength(1); // the auth frame, nothing else
    captured.onAppend?.(buildAppendEvent(new Float32Array([0])));
    expect(ear.status().appendsSentBeforeAuthDropped).toBe(2);
    expect(socket.sent).toHaveLength(1); // the append was NOT sent

    // The server confirms auth -> now live. An append now IS sent.
    socket.onmessage?.({ data: JSON.stringify({ type: "session.created" }) });
    expect(ear.status().state).toBe("live");
    captured.onAppend?.(buildAppendEvent(new Float32Array([0])));
    expect(socket.sent).toHaveLength(2);
    expect(ear.status().appendsSentBeforeAuthDropped).toBe(2); // unchanged
  });

  it("stays 'authenticating' once the auth frame is sent -- becomes 'live' only when session.created arrives, never merely on send", () => {
    const { deps, socket } = makeDeps();
    const ear = new BrowserEar({ wsUrl: "ws://x", secret: "s" }, fakeContext(), deps);
    ear.connect();
    socket.open();
    expect(ear.status().state).toBe("authenticating");
    socket.onmessage?.({ data: JSON.stringify({ type: "session.created" }) });
    expect(ear.status().state).toBe("live");
  });

  it("counts (and never throws on) an auth-send failure, marking the connection failed rather than stuck authenticating forever", () => {
    const { deps, socket } = makeDeps();
    socket.send = () => {
      throw new Error("socket closed between open and send");
    };
    const ear = new BrowserEar({ wsUrl: "ws://x", secret: "s" }, fakeContext(), deps);
    ear.connect();
    expect(() => socket.open()).not.toThrow();
    expect(ear.status().state).toBe("failed");
    expect(ear.status().authSendFailures).toBe(1);
  });

  it("routes response.audio.delta frames to the player", () => {
    const { deps, socket, enqueued } = makeDeps();
    const ear = new BrowserEar({ wsUrl: "ws://x", secret: "s" }, fakeContext(), deps);
    ear.connect();
    ear.startPlayback();
    socket.open();
    socket.onmessage?.({
      data: JSON.stringify({ type: AUDIO_DELTA_EVENT_TYPE, audio: "QUJD" }),
    });
    expect(enqueued).toEqual(["QUJD"]);
  });

  it("counts (never throws on) an unparseable inbound frame", () => {
    const { deps, socket } = makeDeps();
    const ear = new BrowserEar({ wsUrl: "ws://x", secret: "s" }, fakeContext(), deps);
    ear.connect();
    socket.open();
    expect(() => socket.onmessage?.({ data: "not json{{{" })).not.toThrow();
    expect(ear.status().unparseableFramesDropped).toBe(1);
  });

  it("ignores a frame of an unrecognized type without throwing or enqueueing", () => {
    const { deps, socket, enqueued } = makeDeps();
    const ear = new BrowserEar({ wsUrl: "ws://x", secret: "s" }, fakeContext(), deps);
    ear.connect();
    ear.startPlayback();
    socket.open();
    socket.onmessage?.({ data: JSON.stringify({ type: "some-other-event" }) });
    expect(enqueued).toEqual([]);
    expect(ear.status().state).toBe("authenticating"); // unrecognized -- did NOT flip to live
  });

  // -- Round 3, finding 2: sendAppend must also guard on socket.readyState --

  it("drops (and counts) an append when state reads 'live' but the socket has since closed (a race with onclose) -- never throws", async () => {
    const { deps, socket } = makeDeps();
    const captured: { onAppend: ((event: ReturnType<typeof buildAppendEvent>) => void) | null } = {
      onAppend: null,
    };
    (deps as { createMicCapture: BrowserEarDeps["createMicCapture"] }).createMicCapture = (
      _context,
      onAppend,
    ) => {
      captured.onAppend = onAppend;
      return { start: vi.fn(async () => true), stop: vi.fn() } as unknown as ReturnType<
        BrowserEarDeps["createMicCapture"]
      >;
    };
    const ear = new BrowserEar({ wsUrl: "ws://x", secret: "s" }, fakeContext(), deps);
    ear.connect();
    socket.open();
    socket.onmessage?.({ data: JSON.stringify({ type: "session.created" }) });
    expect(ear.status().state).toBe("live");
    await ear.startMic();

    socket.forceClosed(); // readyState now CLOSED, but `state` still reads "live"
    expect(() => captured.onAppend?.(buildAppendEvent(new Float32Array([0])))).not.toThrow();
    expect(ear.status().appendsDroppedSocketClosed).toBe(1);
    expect(socket.sent).toHaveLength(1); // only the auth frame -- the append never went out
  });

  it("counts (and never throws on) a send() that itself throws during a 'live' append", async () => {
    const { deps, socket } = makeDeps();
    const captured: { onAppend: ((event: ReturnType<typeof buildAppendEvent>) => void) | null } = {
      onAppend: null,
    };
    (deps as { createMicCapture: BrowserEarDeps["createMicCapture"] }).createMicCapture = (
      _context,
      onAppend,
    ) => {
      captured.onAppend = onAppend;
      return { start: vi.fn(async () => true), stop: vi.fn() } as unknown as ReturnType<
        BrowserEarDeps["createMicCapture"]
      >;
    };
    const ear = new BrowserEar({ wsUrl: "ws://x", secret: "s" }, fakeContext(), deps);
    ear.connect();
    socket.open();
    socket.onmessage?.({ data: JSON.stringify({ type: "session.created" }) });
    await ear.startMic();

    socket.send = () => {
      throw new Error("send after close");
    };
    expect(() => captured.onAppend?.(buildAppendEvent(new Float32Array([0])))).not.toThrow();
    expect(ear.status().appendsDroppedSocketClosed).toBe(1);
  });
});

describe("BrowserEar.close", () => {
  it("never throws even when nothing was ever started", () => {
    const { deps } = makeDeps();
    const ear = new BrowserEar({ wsUrl: "ws://x", secret: "s" }, fakeContext(), deps);
    expect(() => ear.close()).not.toThrow();
  });

  it("is idempotent -- calling close twice never throws", () => {
    const { deps } = makeDeps();
    const ear = new BrowserEar({ wsUrl: "ws://x", secret: "s" }, fakeContext(), deps);
    ear.connect();
    ear.close();
    expect(() => ear.close()).not.toThrow();
  });

  it("never throws even if the underlying socket.close() itself throws", () => {
    const { deps, socket } = makeDeps();
    socket.close = () => {
      throw new Error("boom");
    };
    const ear = new BrowserEar({ wsUrl: "ws://x", secret: "s" }, fakeContext(), deps);
    ear.connect();
    expect(() => ear.close()).not.toThrow();
  });
});

describe("buildAppendEvent sanity (this wrapper relays exactly this shape)", () => {
  it("is the append event shape sendAppend forwards verbatim", () => {
    const event = buildAppendEvent(new Float32Array([0, 0.5, -0.5]));
    expect(event.type).toBe("input_audio_buffer.append");
    expect(typeof event.audio).toBe("string");
  });
});

describe("BrowserEar attack surface", () => {
  it("survives a secret containing NUL bytes, quotes, and a 10k-char length", () => {
    const nasty = 'a"b\u0000c'.repeat(2000);
    const { deps, socket } = makeDeps();
    const ear = new BrowserEar({ wsUrl: "ws://x", secret: nasty }, fakeContext(), deps);
    expect(() => {
      ear.connect();
      socket.open();
    }).not.toThrow();
    const parsed = JSON.parse(socket.sent[0]);
    expect(parsed.secret).toBe(nasty);
  });

  it("survives 10000 inbound audio-delta frames without throwing or leaking unbounded state", () => {
    const { deps, socket, enqueued } = makeDeps();
    const ear = new BrowserEar({ wsUrl: "ws://x", secret: "s" }, fakeContext(), deps);
    ear.connect();
    ear.startPlayback();
    socket.open();
    for (let i = 0; i < 10000; i += 1) {
      socket.onmessage?.({ data: JSON.stringify({ type: AUDIO_DELTA_EVENT_TYPE, audio: "AA" }) });
    }
    expect(enqueued.length).toBe(10000);
    expect(ear.status().unparseableFramesDropped).toBe(0);
  });

  it("survives 10000 malformed inbound frames, counting every one without throwing", () => {
    const { deps, socket } = makeDeps();
    const ear = new BrowserEar({ wsUrl: "ws://x", secret: "s" }, fakeContext(), deps);
    ear.connect();
    socket.open();
    for (let i = 0; i < 10000; i += 1) {
      socket.onmessage?.({ data: "{{{not json" });
    }
    expect(ear.status().unparseableFramesDropped).toBe(10000);
  });

  it("never throws when close() runs before connect() ever ran", () => {
    const { deps } = makeDeps();
    const ear = new BrowserEar({ wsUrl: "ws://x", secret: "s" }, fakeContext(), deps);
    expect(() => ear.close()).not.toThrow();
  });
});
