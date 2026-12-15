// components/RunControls.tsx
//
// The controls of one run (D5 t22; design: docs/d5/design/Runs.dc.html and Main.dc.html): its
// question with the choices and an answer field, a steer field, and Stop behind one extra
// step in the page itself (no browser dialog). They are the operator's own clicks, so they go
// through the guarded routes of api/runs.ts, not through Gwen's tools.
//
// Like TodosView, a control never shows as done before the daemon answered: while a request
// is out its buttons are disabled; a refusal or a failure leaves the control as it was (the
// typed text stays, the choices stay) and says so in one short line.
//
// UNTRUSTED TEXT: a question, its choices and their labels come from a run. They are JSX text
// nodes in a blockquote or a button with dir="auto", never markup, never a link.
import { useCallback, useEffect, useId, useRef, useState } from "react";
import {
  answerRun,
  refusalLine,
  steerRun,
  stopRun,
  type Run,
  type RunAnswer,
  type RunQuestion,
  type RunsClientOptions,
  type RunsOutcome,
} from "../api/runs";
import type { RunNote } from "../hooks/useRuns";

export interface RunControlProps {
  run: Run;
  secret?: string;
  clientOptions?: RunsClientOptions;
  /** A control reached the daemon and was accepted: read the runs again. */
  onChanged?: () => void;
  /** What the operator did, for the run's History in this tab. */
  onNote?: (kind: RunNote["kind"], text: string) => void;
}

/** One idempotency key per attempt, kept while a retry may follow (a refused or failed send). */
function newKey(verb: string): string {
  const id = typeof crypto !== "undefined" && "randomUUID" in crypto ? crypto.randomUUID() : String(Math.random()).slice(2);
  return `${verb}-${id}`;
}

/**
 * The key of the send in hand: kept only for an identical retry (the same payload after a
 * failed or unconfirmed send), new whenever the payload differs from the one the key was minted
 * for, because the control plane answers one key with two bodies as a conflict for good.
 */
function useSendKey(verb: string): { keyFor: (payload: string) => string; clear: () => void } {
  const held = useRef<{ payload: string; key: string } | null>(null);
  const keyFor = useCallback(
    (payload: string) => {
      if (held.current?.payload !== payload) held.current = { payload, key: newKey(verb) };
      return held.current.key;
    },
    [verb],
  );
  const clear = useCallback(() => {
    held.current = null;
  }, []);
  return { keyFor, clear };
}

interface Action {
  busy: boolean;
  /** The one short line under the control: a refusal, or the word for what was sent. */
  line: { kind: "error" | "ok"; text: string } | null;
  /** Run one request; true when the daemon accepted it. A failure leaves the control as it was. */
  go: (send: () => Promise<RunsOutcome<null>>, okText: string) => Promise<boolean>;
}

function useAction(): Action {
  const [busy, setBusy] = useState(false);
  const [line, setLine] = useState<Action["line"]>(null);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const go = useCallback(async (send: () => Promise<RunsOutcome<null>>, okText: string) => {
    setBusy(true);
    setLine(null);
    const out = await send();
    if (!alive.current) return out.ok;
    setBusy(false);
    setLine(out.ok ? { kind: "ok", text: okText } : { kind: "error", text: refusalLine(out.code) });
    return out.ok;
  }, []);
  return { busy, line, go };
}

function Line({ line }: { line: Action["line"] }) {
  if (!line) return null;
  return line.kind === "error" ? (
    <p className="run-line run-line--error" role="alert">
      {line.text}
    </p>
  ) : (
    <p className="run-line" role="status">
      {line.text}
    </p>
  );
}

function QuestionBlock({ run, question, secret = "", clientOptions, onChanged, onNote }: RunControlProps & { question: RunQuestion }) {
  const { busy, line, go } = useAction();
  const sendKey = useSendKey("answer");
  const [text, setText] = useState("");
  const [picked, setPicked] = useState<string[]>([]);
  const field = useId();
  const approval = question.kind === "approval";

  async function send(said: RunAnswer, what: string) {
    const key = sendKey.keyFor(JSON.stringify([question.id, said]));
    const ok = await go(() => answerRun(run.runId, question.id, said, key, secret, clientOptions), "Sent");
    if (!ok) return;
    // The key is kept after a success (review of PR 133, S8): the buttons come back before the
    // answered question leaves the list, and a second press of the same answer must replay it,
    // not send a second answer under a new key. A different answer still gets its own key.
    setText("");
    setPicked([]);
    onNote?.("Answered", what);
    onChanged?.();
  }
  const sendForm = () => {
    const said: RunAnswer = {};
    if (text.trim()) said.answer = text.trim();
    if (picked.length) said.choiceIds = picked;
    void send(said, text.trim() || question.choices.filter((c) => picked.includes(c.id)).map((c) => c.label).join(", "));
  };
  const showText = !approval && (question.freeText || question.choices.length === 0);
  const showSend = showText || (question.multiple && question.choices.length > 0);
  const toggle = (id: string) => setPicked((cur) => (cur.includes(id) ? cur.filter((c) => c !== id) : [...cur, id]));

  return (
    <section className="run-question" aria-label="Question" data-kind={question.kind}>
      <div className="run-question__head">
        <b>{approval ? "Approval" : "Question"}</b>
      </div>
      <blockquote dir="auto">{question.text}</blockquote>
      <div className="run-row">
        {approval && (
          <>
            <button type="button" className="run-btn" disabled={busy} onClick={() => void send({ decision: "approve" }, "approve")}>
              Approve
            </button>
            <button type="button" className="run-btn" disabled={busy} onClick={() => void send({ decision: "deny" }, "deny")}>
              Deny
            </button>
          </>
        )}
        {!approval &&
          question.choices.map((c) =>
            question.multiple ? (
              <label key={c.id} className="run-btn run-check">
                <input type="checkbox" checked={picked.includes(c.id)} disabled={busy} onChange={() => toggle(c.id)} />
                <span dir="auto">{c.label}</span>
              </label>
            ) : (
              <button key={c.id} type="button" className="run-btn" disabled={busy} onClick={() => void send({ choiceIds: [c.id] }, c.label)}>
                <span dir="auto">{c.label}</span>
              </button>
            ),
          )}
      </div>
      {showSend && (
        <form
          className="run-row"
          onSubmit={(e) => {
            e.preventDefault();
            if (!busy) sendForm();
          }}
        >
          {showText && (
            <>
              <label htmlFor={field} className="sr-only">
                Answer
              </label>
              <input id={field} className="run-input" type="text" dir="auto" placeholder="Answer" value={text} disabled={busy} onChange={(e) => setText(e.target.value)} />
            </>
          )}
          <button type="submit" className="run-btn run-btn--ink" aria-label="Send answer" disabled={busy || (!text.trim() && picked.length === 0)}>
            Send
          </button>
        </form>
      )}
      <Line line={line} />
    </section>
  );
}

/** The question of a waiting run, with its choices and an answer field; nothing when none waits. */
export function RunQuestions(props: RunControlProps) {
  return (
    <>
      {props.run.questions.map((q) => (
        <QuestionBlock key={q.id} {...props} question={q} />
      ))}
    </>
  );
}

/** The steer field: an instruction that lands in the running turn (it is not preemption). */
export function SteerForm({ run, secret = "", clientOptions, onChanged, onNote }: RunControlProps) {
  const { busy, line, go } = useAction();
  const sendKey = useSendKey("steer");
  const [text, setText] = useState("");
  const field = useId();
  async function submit() {
    const message = text.trim();
    if (!message) return;
    const key = sendKey.keyFor(message);
    const ok = await go(() => steerRun(run.runId, message, key, secret, clientOptions), "Sent");
    if (!ok) return;
    sendKey.clear();
    setText("");
    onNote?.("Steered", message);
    onChanged?.();
  }
  return (
    <div className="run-steer">
      <form
        className="run-row"
        onSubmit={(e) => {
          e.preventDefault();
          if (!busy) void submit();
        }}
      >
        <label htmlFor={field} className="sr-only">
          Steer
        </label>
        <input id={field} className="run-input" type="text" dir="auto" placeholder="Steer" value={text} disabled={busy} onChange={(e) => setText(e.target.value)} />
        <button type="submit" className="run-btn" aria-label="Send steer" disabled={busy || !text.trim()}>
          Send
        </button>
      </form>
      <Line line={line} />
    </div>
  );
}

/** Stop, in two steps in the page itself: Stop asks, Confirm stop cancels the run. */
export function StopControl({ run, secret = "", clientOptions, onChanged, onNote }: RunControlProps) {
  const { busy, line, go } = useAction();
  const [asking, setAsking] = useState(false);
  async function confirm() {
    const ok = await go(() => stopRun(run.runId, secret, clientOptions), "Stopping");
    setAsking(false);
    if (!ok) return;
    onNote?.("Stopping", "");
    onChanged?.();
  }
  return (
    <div className="run-stop">
      {asking ? (
        <div className="run-row" role="group" aria-label="Stop this run?">
          <span className="run-stop__ask">Stop this run?</span>
          <button type="button" className="run-btn run-btn--ink" disabled={busy} onClick={() => void confirm()}>
            Confirm stop
          </button>
          <button type="button" className="run-btn" disabled={busy} onClick={() => setAsking(false)}>
            Keep running
          </button>
        </div>
      ) : (
        <button type="button" className="run-btn" disabled={busy} onClick={() => setAsking(true)}>
          Stop
        </button>
      )}
      <Line line={line} />
    </div>
  );
}
