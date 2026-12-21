// Test support: the helpers of browserEar.test.ts, moved out of it unchanged (the 400-line cap).
import {
  type AnalyserLike,
  type BrowserEarDeps,
  type SocketLike,
} from "./browserEar";


/** `WebSocket.OPEN`/`CLOSED` numeric ready-states, mirrored here rather than
 *  imported (this test double is not a real `WebSocket`). */
export const READY_STATE_OPEN = 1;
export const READY_STATE_CLOSED = 3;

export function fakeSocket(): SocketLike & {
  sent: string[];
  open(): void;
  forceClosed(): void;
} {
  const sent: string[] = [];
  let readyState = 0; // CONNECTING, like a real WebSocket before onopen.
  const socket: SocketLike & { sent: string[]; open(): void; forceClosed(): void } = {
    get readyState() {
      return readyState;
    },
    sent,
    send(data: string) {
      sent.push(data);
    },
    close() {},
    onopen: null,
    onclose: null,
    onerror: null,
    onmessage: null,
    open() {
      readyState = READY_STATE_OPEN;
      socket.onopen?.();
    },
    /** Round 3, finding 2: simulate the socket closing out from under an
     *  otherwise-"live" `BrowserEar` -- a real race between the socket's
     *  own close and this module's `onclose` handler noticing it. */
    forceClosed() {
      readyState = READY_STATE_CLOSED;
    },
  };
  return socket;
}

export function fakeAnalyser(fill: number): AnalyserLike {
  return {
    frequencyBinCount: 32,
    getByteTimeDomainData(out: Uint8Array) {
      out.fill(fill);
    },
    connect: () => undefined,
    disconnect: () => {},
  };
}

export function fakeContext() {
  return {
    sampleRate: 24000,
    state: "running",
    currentTime: 0,
    destination: { connect: () => undefined, disconnect: () => {} },
    audioWorklet: { addModule: async () => {} },
    resume: async () => {},
    close: async () => {},
    createMediaStreamSource: () => ({ connect: () => undefined, disconnect: () => {} }),
    createBuffer: () => ({ duration: 0, getChannelData: () => new Float32Array(0) }),
    createBufferSource: () => ({
      buffer: null,
      onended: null,
      connect: () => undefined,
      disconnect: () => {},
      start: () => {},
      stop: () => {},
    }),
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
  } as any;
}

export function makeDeps(overrides: Partial<BrowserEarDeps> = {}): {
  deps: BrowserEarDeps;
  socket: ReturnType<typeof fakeSocket>;
  enqueued: string[];
} {
  const socket = fakeSocket();
  const enqueued: string[] = [];
  const deps: BrowserEarDeps = {
    createSocket: () => socket,
    createMicCapture: () => {
      throw new Error("not used in this test");
    },
    createPlayer: () =>
      ({
        enqueueDelta: (b64: string) => enqueued.push(b64),
      }) as unknown as ReturnType<BrowserEarDeps["createPlayer"]>,
    createAnalyser: () => fakeAnalyser(200),
    ...overrides,
  };
  return { deps, socket, enqueued };
}
