// Provenance: ported from pocketsync/web/static/index.html (#thread, #composer) and
// pocketsync/web/static/app.js:336-432 (ask, renderAnswer, sourceList, [n] cite markers,
// revealWords at :189-212) and :790-808 (composer: Enter sends, Shift+Enter newline).
// The composer is the voice dock of UI option C (2026-10-24): the mic is its one loud
// control. Citation markers go through api/citations.ts, so "[2, 3]" is two links and
// speech never reads a marker. All text is JSX text nodes; there is no HTML sink.
import { useEffect, useRef, useState } from "react";
import type { EventEnvelope } from "../api/events";
import {
  CHAT_TIMEOUT_CODE,
  CHAT_PENDING_CODE,
  fetchChatResult,
  newRequestId,
  parseSources,
  sendChat,
  type ChatOutcome,
} from "../api/chat";
import { addPending, loadPending, removePending } from "../api/pendingChats";
import { liveReasoning } from "../api/liveText";
import { typedCorrections } from "../api/corrections";
import { AudioControls, type ClipReply } from "./AudioControls";
import { calmMotion } from "./chatAnswer";
import { LivePanel, answeredIn, historyMessages, sameConversation, type Message } from "./chatMessages";
import { readableSource } from "./chatSources";
import { ThreadTurn } from "./chatThread";
import { MODEL_UNAVAILABLE, type ChatMetaState, type ChatProps } from "./chatTypes";

export { MODEL_UNAVAILABLE };
export type { ChatMetaState, ChatProps };
export { readableSource };

export function Chat({
  secret = "",
  replyEvents = [],
  clientOptions,
  onOpenCitation,
  emptyState,
  live,
  onAnswer,
  placeholder = "Ask about your library",
  conversation,
  initialTurns,
  onReadAloud,
  settings,
  meta,
  pollMs = 3000,
  liveText = {},
  entries,
  corrections = [],
}: ChatProps) {
  const [draft, setDraft] = useState("");
  const [messages, setMessages] = useState<Message[]>(() => {
    const history: Message[] = historyMessages(initialTurns ?? []);
    // Questions asked here whose answers never reached the page (it was left, or the
    // route's clock ran out): shown again and fetched, unless the history holds them.
    const recovered: Message[] = [];
    for (const p of loadPending()) {
      if (!sameConversation(p, conversation)) continue;
      if (answeredIn(initialTurns ?? [], p.question)) {
        removePending(p.id);
        continue;
      }
      recovered.push(
        { key: `r-q-${p.id}`, role: "user", text: p.question, sources: [] },
        { key: `w-${p.id}`, role: "assistant", text: "", sources: [], waiting: p.id },
      );
    }
    return [...history, ...recovered];
  });
  const [degraded, setDegraded] = useState<string | null>(null);
  // The role a model-unavailable refusal named; the Model control is amber only while it is still chosen.
  const [unavailableRole, setUnavailableRole] = useState<string | null>(null);
  const lastQuestion = useRef("");
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState<string | null>(null);
  // The request now being answered in the open (d5): its live text is drawn under it.
  const [activeId, setActiveId] = useState<string | null>(null);
  const liveRef = useRef(liveText);
  liveRef.current = liveText;
  // The reply envelopes already on the page when the operator asked, and those shown since.
  // Envelopes, not sequence numbers: the daemon's sequence begins again at 1 when it restarts,
  // so a number kept across a reconnect would hide late replies until the next question.
  const baseline = useRef<WeakSet<EventEnvelope<"transcript" | "reply">> | null>(null);
  const typedSerials = useRef<Set<number>>(new Set());
  const seen = useRef(new WeakSet<EventEnvelope<"transcript" | "reply">>());
  const shownCount = useRef(0);
  const end = useRef<HTMLDivElement>(null);
  // Run-claim corrections already drawn (D5): envelopes, never sequence numbers, which begin
  // again when the daemon restarts.
  const corrected = useRef(new WeakSet<EventEnvelope<"transcript" | "reply">>());

  useEffect(() => {
    const found = new Map<string, string>();
    for (const c of typedCorrections(corrections, conversation)) {
      if (corrected.current.has(c.envelope) || !messages.some((m) => m.turnRef === c.corrects)) continue;
      corrected.current.add(c.envelope);
      found.set(c.corrects, c.text);
    }
    if (found.size === 0) return;
    setMessages((m) =>
      m.map((msg) => (msg.turnRef !== undefined && found.has(msg.turnRef) ? { ...msg, correction: found.get(msg.turnRef) } : msg)),
    );
  }, [corrections, conversation, messages]);

  useEffect(() => {
    const base = baseline.current;
    if (base === null) return;
    const fresh: Message[] = [];
    for (const ev of replyEvents) {
      if (ev.kind !== "reply" || seen.current.has(ev) || base.has(ev)) continue;
      const serial = ev.data.turn_serial;
      if (typeof serial !== "number") continue;
      if (typedSerials.current.size > 0 && !typedSerials.current.has(serial)) continue;
      seen.current.add(ev);
      shownCount.current += 1;
      fresh.push({
        key: `ev-${shownCount.current}`,
        role: "assistant",
        text: String(ev.data.text ?? ""),
        sources: parseSources(ev.data.sources),
        followUp: true,
      });
    }
    if (fresh.length) setMessages((m) => [...m, ...fresh]);
  }, [replyEvents]);

  useEffect(() => {
    end.current?.scrollIntoView?.({ block: "end", behavior: calmMotion() ? "auto" : "smooth" });
  }, [messages.length, pending]);

  // Read through refs: a parent re-rendering with a new options object must not restart polling.
  const access = useRef({ secret, clientOptions });
  access.current = { secret, clientOptions };
  const waitingIds = messages.flatMap((m) => (m.waiting ? [m.waiting] : [])).join(" ");
  useEffect(() => {
    if (!waitingIds) return;
    let stopped = false;
    const settle = (id: string, outcome: ChatOutcome | null) => {
      removePending(id);
      setMessages((m) =>
        m.map((msg): Message => {
          if (msg.waiting !== id) return msg;
          if (outcome === null) {
            return { ...msg, waiting: undefined, note: "Gwen has no answer for this question: it never arrived, or Gwen restarted. Ask again, or look in this conversation's history." };
          }
          if (!outcome.ok) return { ...msg, waiting: undefined, note: `Gwen could not answer (${outcome.code}).` };
          if (outcome.value.turnSerial !== null) typedSerials.current.add(outcome.value.turnSerial);
          return {
            ...msg,
            waiting: undefined,
            text: outcome.value.reply,
            sources: outcome.value.sources,
            fallback: outcome.value.fallback,
            silent: outcome.value.silent,
            turnRef: outcome.value.turnRef ?? undefined,
            reveal: !calmMotion(),
            reasoning: liveReasoning(liveRef.current[id]) || undefined,
          };
        }),
      );
    };
    const poll = async () => {
      for (const id of waitingIds.split(" ")) {
        const got = await fetchChatResult(id, access.current.secret, access.current.clientOptions);
        if (stopped) return;
        if (got.state === "done") settle(id, got.outcome);
        else if (got.state === "unknown") settle(id, null);
        // pending, or this poll failed: ask again next tick
      }
    };
    const timer = setInterval(() => void poll(), pollMs);
    void poll();
    return () => {
      stopped = true;
      clearInterval(timer);
    };
  }, [waitingIds, pollMs]);

  async function ask(raw: string) {
    const text = raw.trim();
    if (!text || busy) return;
    setDraft("");
    lastQuestion.current = text;
    setBusy(true);
    setPending(text);
    baseline.current = new WeakSet(replyEvents);
    setMessages((m) => [...m, { key: `u-${m.length}`, role: "user", text, sources: [] }]);
    const requestId = newRequestId();
    setActiveId(requestId);
    addPending({ id: requestId, question: text, conversation: conversation ?? null, at: Date.now() });
    const outcome = await sendChat(text, secret, clientOptions, conversation, settings, requestId);
    if (!outcome.ok && (outcome.code === CHAT_PENDING_CODE || outcome.code === CHAT_TIMEOUT_CODE)) {
      // The turn runs on past the route's clock: wait for its answer, never call it failed.
      setDegraded(null);
      setMessages((m) => [...m, { key: `w-${requestId}`, role: "assistant", text: "", sources: [], waiting: requestId }]);
      setPending(null);
      setActiveId(null);
      setBusy(false);
      return;
    }
    // A request cut off in flight (network-error: the page was left, or the daemon is
    // down) stays pending: the daemon may have the turn, and the next visit asks for it.
    if (outcome.ok || outcome.code !== "network-error") removePending(requestId);
    if (outcome.ok) {
      setDegraded(null);
      setUnavailableRole(null);
      if (outcome.value.turnSerial !== null) typedSerials.current.add(outcome.value.turnSerial);
      onAnswer?.(text, outcome.value.sources);
      setMessages((m) => [
        ...m,
        {
          key: `a-${m.length}`,
          role: "assistant",
          text: outcome.value.reply,
          sources: outcome.value.sources,
          fallback: outcome.value.fallback,
          silent: outcome.value.silent,
          turnRef: outcome.value.turnRef ?? undefined,
          reveal: !calmMotion(),
          reasoning: liveReasoning(liveRef.current[requestId]) || undefined,
        },
      ]);
    } else {
      // Recorded, visible degradation (C3): a fixed code, never the response body.
      setDegraded(outcome.code);
      setUnavailableRole(
        outcome.code === MODEL_UNAVAILABLE ? outcome.role || settings?.model || "" : null,
      );
    }
    setPending(null);
    setActiveId(null);
    setBusy(false);
  }

  function submit(event: React.FormEvent) {
    event.preventDefault();
    void ask(draft);
  }

  function onClipReply({ transcript, reply, turnSerial, turnRef, sources }: ClipReply) {
    setDegraded(null);
    setUnavailableRole(null);
    if (baseline.current === null) baseline.current = new WeakSet(replyEvents);
    if (turnSerial != null) typedSerials.current.add(turnSerial);
    onAnswer?.(transcript, sources ?? []);
    setMessages((m) => [
      ...m,
      { key: `u-${m.length}`, role: "user", text: transcript, sources: [] },
      { key: `a-${m.length + 1}`, role: "assistant", text: reply, sources: sources ?? [], turnRef: turnRef ?? undefined },
    ]);
  }

  // A conversation an event started is not empty: its entries are its first lines.
  const empty = messages.length === 0 && !entries?.count;
  // Unavailable only while the refused role is still the chosen one (a switch clears it at once).
  const unavailable =
    degraded === MODEL_UNAVAILABLE && unavailableRole !== null && (unavailableRole === (settings?.model ?? "") || !settings?.model)
      ? unavailableRole || "the reply model"
      : null;

  return (
    <div className="chat" data-empty={empty ? "true" : undefined}>
      {empty && emptyState ? <div className="chat__empty">{emptyState((q) => void ask(q))}</div> : null}
      <ol className="thread" aria-label="Conversation" aria-live="polite">
        {messages.map((m) => (
          <ThreadTurn
            key={m.key}
            m={m}
            liveText={liveText}
            secret={secret}
            clientOptions={clientOptions}
            onOpenCitation={onOpenCitation}
            onReadAloud={onReadAloud}
          />
        ))}
        {entries?.list}
        {pending && (
          <li className="turn turn--a turn--pending" aria-label="Gwen is answering">
            <p className="answer answer--pending">Reading your library</p>
            <LivePanel view={activeId ? liveText[activeId] : undefined} />
          </li>
        )}
      </ol>
      <div ref={end} />
      <div className="dock-wrap">
        {degraded && (
          <p className="chat__degraded" role="alert">
            {degraded === MODEL_UNAVAILABLE ? (
              <>
                <b dir="auto">{unavailableRole || "The reply model"}</b> isn't available right now. Nothing else
                answered. Pick another model below, or try again.
              </>
            ) : (
              <>Gwen could not answer ({degraded}). Try again in a moment.</>
            )}
          </p>
        )}
        <form className="dock-line" aria-label="composer" onSubmit={submit}>
          <AudioControls
            secret={secret}
            onReply={onClipReply}
            clientOptions={clientOptions}
            live={live}
            conversation={conversation}
            settings={settings}
          >
            <label className="sr-only" htmlFor="ask-box">
              Question
            </label>
            <textarea
              id="ask-box"
              className="dock__input"
              dir="auto"
              rows={1}
              aria-label="message"
              placeholder={placeholder}
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  e.currentTarget.form?.requestSubmit();
                }
              }}
            />
            <button type="submit" className="dock__send" disabled={busy || !draft.trim()} aria-label="Send">
              <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true">
                <path d="M5 12h13M13 6l6 6-6 6" />
              </svg>
            </button>
          </AudioControls>
        </form>
        {meta?.({
          unavailable,
          retry: () => {
            if (lastQuestion.current) void ask(lastQuestion.current);
          },
        })}
      </div>
    </div>
  );
}
