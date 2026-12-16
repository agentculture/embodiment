// Provenance: ported from pocketsync/web/static/index.html (#thread, #composer) and
// pocketsync/web/static/app.js:336-432 (ask, renderAnswer, sourceList, [n] cite markers,
// revealWords at :189-212) and :790-808 (composer: Enter sends, Shift+Enter newline).
// The composer is the voice dock of UI option C (2026-10-24): the mic is its one loud
// control. Citation markers go through api/citations.ts, so "[2, 3]" is two links and
// speech never reads a marker. All text is JSX text nodes; there is no HTML sink.
import { useEffect, useRef, useState, type ReactNode } from "react";
import type { EventEnvelope } from "../api/events";
import {
  CHAT_TIMEOUT_CODE,
  CHAT_PENDING_CODE,
  fetchChatResult,
  formatMmSs,
  newRequestId,
  parseSources,
  sendChat,
  type ChatClientOptions,
  type ChatOutcome,
  type ChatSource,
} from "../api/chat";
import { addPending, loadPending, removePending, type PendingChat } from "../api/pendingChats";
import { liveReasoning, type LiveMap, type LiveView } from "../api/liveText";
import type { ConversationSettings } from "../api/models";
import { stripCitations, splitCitations } from "../api/citations";
import { inlineDir, inlineStrongDir, listDir, parseBlocks, textDir, type Inline, type ListBlock } from "./markdown";
import { kindInfo } from "../api/kinds";
import { AudioControls, SpeakButton, type ClipReply } from "./AudioControls";
import { CorrectionLine } from "./CorrectionLine";
import { typedCorrections } from "../api/corrections";
import { deviceKind } from "./ReadAloud";

export interface ChatProps {
  /** Install secret the page already holds; sent whenever present (Access replaces it on the public Host). */
  secret?: string;
  /** Reply events from the event stream (kind "reply"). */
  replyEvents?: EventEnvelope<"transcript" | "reply">[];
  clientOptions?: ChatClientOptions;
  /** Speech-to-speech role the gateway advertises, if any; the page's Live control reports it. */
  s2sRole?: string;
  /** Called with a library citation's item id and anchor; never called for a source without item_id. */
  onOpenCitation?: (itemId: string, anchor: unknown) => void;
  /** Shown while the thread is empty; `ask` sends a question as if typed. */
  emptyState?: (ask: (question: string) => void) => ReactNode;
  /** The realtime voice control, drawn beside the dock (not inside the input box). */
  live?: ReactNode;
  /** The text box's placeholder; a phone passes a shorter one. */
  placeholder?: string;
  /** The earlier conversation this chat continues (d5); questions go into it. */
  conversation?: string;
  /** That conversation's earlier turns, shown first (their sources were not kept). A turn
   *  marked `correction` is drawn as a line under the reply its `corrects` names by `turnRef`
   *  (D5, run-claim check). */
  initialTurns?: { role: "user" | "assistant"; text: string; correction?: string | null; turnRef?: string | null; corrects?: string | null }[];
  /** Speech events that may hold run-claim corrections (D5): each is drawn under the reply of
   *  this chat it names by reference (only this conversation's, when `conversation` is set). */
  corrections?: EventEnvelope<"transcript" | "reply">[];
  /** Called once per answer with the question it answered and its sources. */
  onAnswer?: (question: string, sources: ChatSource[]) => void;
  /** Start reading a cited library item aloud on this device (embodiment#107). */
  onReadAloud?: (itemId: string) => void;
  /** Persona, model (a role name) and language chosen for this conversation; sent with every turn. */
  settings?: ConversationSettings;
  /** The settings row under the dock. `unavailable` names the role that could not answer, else null. */
  meta?: (state: ChatMetaState) => ReactNode;
  /** How often a still-running answer is asked for (GET /api/chat/{id}). */
  pollMs?: number;
  /** Streamed text by request id (d5): shown while a question of this chat is answered. */
  liveText?: LiveMap;
  /**
   * The arrival entries of this conversation (D5 t21): list items drawn in the thread after
   * the turns and before the "answering" row, so one shows while a reply streams. They are
   * not Chat's own state: an arrival never takes the conversation or waits for a turn.
   */
  entries?: { count: number; list: ReactNode };
}

export interface ChatMetaState {
  unavailable: string | null;
  /** Ask the last question again (with the settings as they are now). */
  retry: () => void;
}

/** The chat code the daemon answers with when the chosen reply model is not ready. */
export const MODEL_UNAVAILABLE = "app-text-model-unavailable";

/** The library item an answer can offer to read aloud: its first cited library source. */
export function readableSource(sources: ChatSource[]): ChatSource | null {
  return sources.find((s) => s.source === "library" && !!s.item_id && s.kind !== "todo") ?? null;
}

/** The card under an answer that starts reading its cited item aloud here (mockup107, board 2). */
function ReadCard({ source, onRead }: { source: ChatSource; onRead: (itemId: string) => void }) {
  const kind = sourceKind(source);
  const device = deviceKind();
  return (
    <div className="read-card" role="group" aria-label="Read aloud">
      <span className="cover" aria-hidden="true" style={{ ["--kind" as string]: kind.color }} />
      <b dir="auto">{source.title || "This item"}</b>
      <span dir="auto">{source.section || kind.label}</span>
      <button type="button" className="pill-btn pill-btn--go" onClick={() => onRead(source.item_id as string)}>
        Read aloud on this {device}
      </button>
    </div>
  );
}

interface Message {
  key: string;
  role: "user" | "assistant";
  text: string;
  sources: ChatSource[];
  followUp?: boolean;
  /** The code of the fixed text that stood in for the model's answer, if any. */
  fallback?: string | null;
  /** Reveal word by word (a fresh answer, motion allowed). */
  reveal?: boolean;
  /** Still running past the request's own clock: the request id it is fetched by. */
  waiting?: string;
  /** A note in place of an answer (the turn refused, or the answer was lost). */
  note?: string;
  /** The reasoning that streamed while it was answered (d5), shown folded. */
  reasoning?: string;
  /** The turn ended in chosen silence: a quiet mark stands where the reply would be. */
  silent?: boolean;
  /** The turn's reference, by which a run-claim correction names this reply (D5). */
  turnRef?: string;
  /** The run-claim check's correction, drawn as a quiet line under the reply (D5). */
  correction?: string;
}

/** Earlier turns as messages; a correction row becomes a line under the reply it names by
 *  reference (D5), wherever its row stands; one naming no reply here is not drawn. */
function historyMessages(turns: NonNullable<ChatProps["initialTurns"]>): Message[] {
  const out: Message[] = [];
  turns.forEach((t, i) => {
    if (t.correction) return;
    out.push({ key: `h-${i}`, role: t.role, text: t.text, sources: [], turnRef: t.turnRef ?? undefined });
  });
  for (const t of turns) {
    if (!t.correction || !t.corrects) continue;
    const at = out.findIndex((m) => m.role === "assistant" && m.turnRef === t.corrects);
    if (at >= 0) out[at] = { ...out[at], correction: t.text };
  }
  return out;
}

/** The reasoning that streamed while a turn was answered, folded. */
function Reasoning({ text }: { text?: string }) {
  if (!text) return null;
  return (
    <details className="answer-reasoning">
      <summary>Reasoning</summary>
      <p dir="auto">{text}</p>
    </details>
  );
}

/** What has streamed so far for one request: reasoning muted, then the answer. Text only. */
function LivePanel({ view }: { view: LiveView | undefined }) {
  const reasoning = liveReasoning(view);
  if (!reasoning && !view?.content) return null;
  return (
    <div className="livetext" aria-live="off">
      {reasoning && (
        <p className="livetext__reasoning" dir="auto">
          {reasoning}
        </p>
      )}
      {view?.content && (
        <p className="livetext__answer" dir="auto">
          {view.content}
        </p>
      )}
    </div>
  );
}

/** The chat this pending question belongs to: its conversation, or the live one. */
const sameConversation = (p: PendingChat, conversation: string | undefined) =>
  p.conversation === (conversation ?? null);

/** True when the history already holds *question* followed by an answer. */
function answeredIn(turns: { role: string; text: string }[], question: string): boolean {
  return turns.some((t, i) => t.role === "user" && t.text === question && turns[i + 1]?.role === "assistant");
}

/**
 * Provenance as plain text, branching on the daemon's `source` (never on the
 * shape of `start`): "pocket" is a recording, "newspaper" an issue, "room"
 * Gwen's own memory, "library" an item of the library; anything else gets a
 * neutral label.
 */
function provenance(s: ChatSource): string {
  const parts: string[] = [];
  switch (s.source) {
    case "pocket": {
      if (s.title) parts.push(s.title);
      if (s.date) parts.push(s.date);
      const range = [formatMmSs(s.start), formatMmSs(s.end)].filter(Boolean).join("-");
      if (range) parts.push(range);
      break;
    }
    case "newspaper":
      if (s.date) parts.push(s.date);
      if (s.section) parts.push(s.section);
      if (s.link) parts.push(s.link);
      if (parts.length === 0 && s.title) parts.push(s.title);
      break;
    case "library":
    case "conversation":
      // The kind badge and the date sit beside it; mixing a date into a Hebrew title garbles the bidi.
      parts.push(s.title || "library");
      break;
    case "web":
      // A page an item links to, read by fetch_source: its title, then where it is.
      parts.push(s.title || "web page");
      if (webLink(s)) parts.push(hostOf(webLink(s) as string));
      break;
    case "room":
      parts.push("Gwen's memory");
      if (s.date) parts.push(s.date);
      break;
    default:
      parts.push("source");
      if (s.title) parts.push(s.title);
      if (s.date) parts.push(s.date);
  }
  return parts.join(" | ");
}

function sourceKind(s: ChatSource): { label: string; color: string } {
  if (s.kind) {
    const k = kindInfo(s.kind);
    return { label: k.one, color: k.color };
  }
  if (s.source === "room") return { label: "Memory", color: "var(--k-diary)" };
  if (s.source === "newspaper") return { label: "Newspaper", color: "var(--k-newspaper)" };
  if (s.source === "pocket") return { label: "Recording", color: "var(--k-transcript)" };
  return { label: "Source", color: "var(--k-other)" };
}

type OpenCitation = (itemId: string, anchor: unknown) => void;

/** A URL's host, or "" when it does not parse -- never a throw during render. */
function hostOf(url: string): string {
  try {
    return new URL(url).host;
  } catch {
    return "";
  }
}

/** A fetched source's own address (http/https only, and parseable), or null. */
function webLink(s: ChatSource): string | null {
  return s.source === "web" && /^https?:\/\//i.test(s.link || "") && hostOf(s.link) ? s.link : null;
}

function openSource(s: ChatSource, onOpen?: OpenCitation) {
  const link = webLink(s);
  if (link) {
    window.open(link, "_blank", "noopener,noreferrer");
    return;
  }
  if (s.item_id && onOpen) onOpen(s.item_id, s.anchor);
}

function Sources({ sources, onOpen }: { sources: ChatSource[]; onOpen?: OpenCitation }) {
  if (sources.length === 0) return null;
  return (
    <ol className="sources" aria-label="sources (untrusted)">
      {sources.map((s, i) => {
        const kind = sourceKind(s);
        const body = (
          <>
            <span className="source-n" aria-hidden="true">
              {i + 1}
            </span>
            <span className="source-head">
              <span className="kind-badge" style={{ ["--kind" as string]: kind.color }}>
                {kind.label}
              </span>
              <span className="sr-only">[untrusted source] </span>
              <span className="source-label" dir="auto">
                {provenance(s)}
              </span>
            </span>
            <blockquote className="source-quote" dir="auto">
              {s.text}
            </blockquote>
          </>
        );
        return (
          <li key={i} className="source" data-untrusted="true">
            {webLink(s) ? (
              <a className="source-open" href={webLink(s) as string} target="_blank" rel="noopener noreferrer">
                {body}
              </a>
            ) : s.item_id ? (
              <button type="button" className="source-open" onClick={() => openSource(s, onOpen)}>
                {body}
              </button>
            ) : (
              <div className="source-open">{body}</div>
            )}
          </li>
        );
      })}
    </ol>
  );
}

function calmMotion(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return true;
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

/** Words as spans with a staggered delay (pocketchat revealWords); whitespace stays plain text. */
function Words({ text, base }: { text: string; base: number }) {
  const step = Math.min(28, 1400 / Math.max(1, text.split(/\s+/).length));
  let n = base;
  return (
    <>
      {text.split(/(\s+)/).map((part, i) => {
        if (!part) return null;
        if (/^\s+$/.test(part)) return part;
        const delay = Math.round(n * step);
        n += 1;
        return (
          <span key={i} className="chat__word" style={{ animationDelay: `${delay}ms` }}>
            {part}
          </span>
        );
      })}
    </>
  );
}

/** Text with its citation markers as cite buttons; a marker naming no source stays text. */
function CitedText({ text, sources, reveal, onOpen, counter }: {
  text: string;
  sources: ChatSource[];
  reveal: boolean;
  onOpen?: OpenCitation;
  counter: { words: number };
}) {
  return (
    <>
      {splitCitations(text, sources.length).map((part, i) => {
        if (part.kind === "cite") {
          const src = sources[part.n - 1];
          if (!src) return `[${part.n}]`;
          return (
            <button
              key={i}
              type="button"
              className="cite"
              aria-label={`Open source ${part.n}: ${src.title || "source"}`}
              onClick={() => openSource(src, onOpen)}
            >
              {part.n}
            </button>
          );
        }
        if (!reveal) return part.text;
        const node = <Words key={i} text={part.text} base={counter.words} />;
        counter.words += part.text.split(/\s+/).filter(Boolean).length;
        return node;
      })}
    </>
  );
}

interface AnswerCtx {
  sources: ChatSource[];
  reveal: boolean;
  onOpen?: OpenCitation;
  counter: { words: number };
}

function Inlines({ nodes, ctx }: { nodes: Inline[]; ctx: AnswerCtx }) {
  return (
    <>
      {nodes.map((n, i) => {
        switch (n.k) {
          case "br":
            return <br key={i} />;
          case "code":
            return <code key={i}>{n.text}</code>;
          case "strong":
            return <strong key={i}><Inlines nodes={n.c} ctx={ctx} /></strong>;
          case "em":
            return <em key={i}><Inlines nodes={n.c} ctx={ctx} /></em>;
          default:
            return <CitedText key={i} text={n.text} {...ctx} />;
        }
      })}
    </>
  );
}

function MdList({ list, ctx }: { list: ListBlock; ctx: AnswerCtx }) {
  const Tag = list.ordered ? "ol" : "ul";
  const dir = listDir(list);
  return (
    <Tag className="answer__list" dir={dir}>
      {list.items.map((it, i) => (
        <li key={i} dir={inlineStrongDir(it.inline) ?? dir}>
          <Inlines nodes={it.inline} ctx={ctx} />
          {it.children ? <MdList list={it.children} ctx={ctx} /> : null}
        </li>
      ))}
    </Tag>
  );
}

/**
 * An answer rendered from safe Markdown: every node is a React element with text children
 * (never HTML, never a link), citation markers are cite buttons anywhere in it.
 */
function Answer({
  text,
  sources,
  reveal,
  onOpen,
}: {
  text: string;
  sources: ChatSource[];
  reveal: boolean;
  onOpen?: OpenCitation;
}) {
  const ctx: AnswerCtx = { sources, reveal, onOpen, counter: { words: 0 } };
  return (
    <>
      {parseBlocks(text).map((b, i) => {
        switch (b.type) {
          case "list":
            return <MdList key={i} list={b} ctx={ctx} />;
          case "code":
            return <pre key={i} className="answer__pre" dir="auto"><code>{b.text}</code></pre>;
          case "h":
            return (
              <div key={i} role="heading" aria-level={b.level + 2} className={`answer__h answer__h--${b.level}`} dir={inlineDir(b.inline)}>
                <Inlines nodes={b.inline} ctx={ctx} />
              </div>
            );
          default:
            return <p key={i} className="answer__p" dir={inlineDir(b.inline)}><Inlines nodes={b.inline} ctx={ctx} /></p>;
        }
      })}
    </>
  );
}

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
        {messages.map((m) =>
          m.role === "user" ? (
            <li key={m.key} className="turn turn--q" data-role="user">
              <span className="sr-only">user: </span>
              <p className="question" dir={textDir(m.text)}>
                {m.text}
              </p>
            </li>
          ) : (
            <li
              key={m.key}
              className="turn turn--a"
              data-role="assistant"
              data-follow-up={m.followUp ? "true" : undefined}
            >
              <span className="sr-only">assistant: </span>
              {m.waiting ? (
                <>
                  <p className="answer answer--pending answer--waiting" role="status">
                    Still working on this. The answer will appear here, even if you leave and come back.
                  </p>
                  <LivePanel view={liveText[m.waiting]} />
                </>
              ) : m.note ? (
                <p className="answer-fallback" role="note">
                  {m.note}
                </p>
              ) : m.silent ? (
                <>
                  <Reasoning text={m.reasoning} />
                  <p className="answer-silent">
                    <span className="answer-silent__dot" aria-hidden="true" />
                    Silent
                  </p>
                </>
              ) : (
              <>
              <Reasoning text={m.reasoning} />
              <div className="answer" dir="auto">
                <Answer text={m.text} sources={m.sources} reveal={!!m.reveal} onOpen={onOpenCitation} />
              </div>
              {m.fallback && (
                <p className="answer-fallback" role="note">
                  Fixed reply: the model&apos;s answer was not used (<code>{m.fallback}</code>).
                </p>
              )}
              {m.correction && <CorrectionLine text={m.correction} />}
              <div className="answer-tools">
                <SpeakButton text={stripCitations(m.text, m.sources.length)} secret={secret} clientOptions={clientOptions} />
                {m.sources.length > 0 && (
                  <span className="answer-count">
                    {m.sources.length === 1 ? "1 source" : `${m.sources.length} sources`}
                  </span>
                )}
              </div>
              <Sources sources={m.sources} onOpen={onOpenCitation} />
              {onReadAloud && readableSource(m.sources) && (
                <ReadCard source={readableSource(m.sources) as ChatSource} onRead={onReadAloud} />
              )}
              </>
              )}
            </li>
          ),
        )}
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
