// HistoryPane.tsx
//
// The left pane (operator, 2026-10-24: "chat history should be on the left
// pane"): the conversations Gwen's session logs hold, newest first, grouped by
// day, the live one first as "Now". Picking a past one shows it read-only in the
// middle; the live conversation is where questions go.
//
// The default conversation for events (owner decision, 2026-12-15): its row carries one word
// with a neutral ink dot, "Events" (no state colour: it is not a state). Each other row, and
// "Now", has one control, "Events here" (never a conversation another agent holds), only beside
// the conversation that is open (the live one,
// listed or not, or the past one in the middle) and only when it is not the default; on "Now" it
// asks the daemon for the live conversation, so it needs no id; to move the default, open
// the conversation and press it. The list has "New for events". The mark moves only on the daemon's answer (`eventsDefault` comes from
// useArrivalsDefault); while a change is out the controls are disabled, and a refusal is one line.

import { useEffect, useId, useState } from "react";
import { fetchConversations, type ConversationSummary, type HistoryClientOptions } from "../api/history";
import { dayLabel } from "../api/kinds";
import { StateDot } from "./StateDot";

export interface HistoryPaneProps {
  secret?: string;
  clientOptions?: HistoryClientOptions;
  /** The past conversation shown in the middle, or null for the live one. */
  openId: string | null;
  /** Bumped by the page after each answer, so the list refreshes. */
  refreshKey?: number;
  onOpen: (conversation: ConversationSummary | null) => void;
  onClose?: () => void;
  /** End the live conversation and start a new one. */
  onNew?: () => void;
  /** Why the last New conversation was refused, shown under the button. */
  newError?: string | null;
  /** Unseen arrivals per conversation id (`unreadByConversation`; null: none named). A
   *  conversation with one has the Unread dot; "Now" counts the live one's and the unnamed. */
  unread?: ReadonlyMap<string | null, number>;
  /** Called with each list the pane loads, so the page knows which conversation is live. */
  onItems?: (items: ConversationSummary[]) => void;
  /** The default conversation for events, as the daemon last answered (null: not known yet). */
  eventsDefault?: EventsDefaultProps | null;
}

export interface EventsDefaultProps {
  /** The default's id (null: none yet). */
  conversationId: string | null;
  /** The default is the live conversation ("Now"), whatever its id (the daemon says so). */
  live: boolean;
  /** A change is out: the controls wait for the daemon's answer. */
  busy: boolean;
  /** The declared code of the last refused change, or null. */
  error: string | null;
  /** Make this conversation the default. */
  onMove: (conversationId: string) => void;
  /** Make the live conversation the default (the daemon names it; "Now" may be unlisted). */
  onMoveLive: () => void;
  /** Open a new conversation for events. */
  onCreate: () => void;
}

/** The default's mark: one word with a neutral ink dot (not a state, so not StateDot). */
function EventsMark() {
  return (
    <span className="events-mark">
      <span className="events-mark__dot" aria-hidden="true" />
      Events
    </span>
  );
}

interface EventsHereProps {
  conversationId?: string | null;
  titleId: string;
  events: EventsDefaultProps | null | undefined;
}

/** "Events here" beside the open row when it is not the default (none while the default is unknown). */
function EventsHere({ conversationId, titleId, events, open }: EventsHereProps & { open: boolean }) {
  if (!open || !events || !conversationId || conversationId === events.conversationId) return null;
  return (
    <button
      type="button"
      className="conv-events"
      aria-describedby={titleId}
      disabled={events.busy}
      onClick={() => events.onMove(conversationId)}
    >
      Events here
    </button>
  );
}

/** "Events here" on "Now": the live conversation needs no id from the list. */
function EventsHereLive({ titleId, events, open, liveId }: EventsHereProps & { open: boolean; liveId: string | null }) {
  if (!open || !events || events.live || (liveId !== null && liveId === events.conversationId)) return null;
  return (
    <button type="button" className="conv-events" aria-describedby={titleId} disabled={events.busy} onClick={events.onMoveLive}>
      Events here
    </button>
  );
}

function timeOf(ts: number | null): string {
  if (ts === null) return "";
  return new Date(ts * 1000).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
}

function dayOf(ts: number | null): string {
  return ts === null ? "" : new Date(ts * 1000).toISOString().slice(0, 10);
}

export function HistoryPane({
  secret = "",
  clientOptions,
  openId,
  refreshKey = 0,
  onOpen,
  onClose,
  onNew,
  newError,
  unread,
  onItems,
  eventsDefault,
}: HistoryPaneProps) {
  const [items, setItems] = useState<ConversationSummary[]>([]);
  const ids = useId();
  const nowTitleId = `${ids}-now`;
  const isDefault = (id: string | null) => id !== null && eventsDefault?.conversationId === id;
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    void fetchConversations(secret, clientOptions).then((r) => {
      if (!live) return;
      if (r.ok) {
        setItems(r.value);
        onItems?.(r.value);
        setError(null);
      } else setError(r.code);
    });
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [secret, refreshKey]);

  const past = items.filter((c) => !c.current);
  const liveId = items.find((c) => c.current)?.id ?? null;
  const nowUnread = (unread?.get(null) ?? 0) + (liveId === null ? 0 : (unread?.get(liveId) ?? 0));
  const days = new Map<string, ConversationSummary[]>();
  for (const c of past) days.set(dayOf(c.last), [...(days.get(dayOf(c.last)) ?? []), c]);

  return (
    <nav className="pane history" aria-label="Conversations">
      <div className="pane-head">
        <h2>Conversations</h2>
        {onClose && (
          <button type="button" className="icon-btn" aria-label="Hide conversations" onClick={onClose}>
            <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true">
              <path d="M15 5l-7 7 7 7" />
            </svg>
          </button>
        )}
      </div>
      <div className="rows">
        {onNew && (
          <button type="button" className="pill-btn conv-new" onClick={onNew}>
            <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true">
              <path d="M12 5v14M5 12h14" />
            </svg>
            New conversation
          </button>
        )}
        {onNew && newError && (
          <p className="library-error" role="alert">
            A new conversation could not be started ({newError}). Try again.
          </p>
        )}
        {eventsDefault && (
          <button type="button" className="pill-btn conv-new-events" disabled={eventsDefault.busy} onClick={eventsDefault.onCreate}>
            New for events
          </button>
        )}
        {eventsDefault?.error && (
          <p className="library-error" role="alert">
            The events conversation was not changed ({eventsDefault.error}).
          </p>
        )}
        <div className="conv-line">
          <button
            type="button"
            className="row conv conv--now"
            aria-current={openId === null ? "true" : undefined}
            onClick={() => onOpen(null)}
          >
            <span className="conv-dot" aria-hidden="true" />
            <span className="row-title" id={nowTitleId}>
              Now
            </span>
            <span className="row-side row-side--dot">
              {(eventsDefault?.live || isDefault(liveId)) && <EventsMark />}
              {nowUnread > 0 && <StateDot state="unread" />}
              current
            </span>
          </button>
          <EventsHereLive liveId={liveId} titleId={nowTitleId} events={eventsDefault} open={openId === null} />
        </div>
        {error && (
          <p className="library-error" role="alert">
            Past conversations could not be loaded ({error}).
          </p>
        )}
        {!error && past.length === 0 && <p className="rows-note">Earlier conversations appear here.</p>}
        {[...days.entries()].map(([day, group]) => (
          <section key={day || "undated"} aria-label={dayLabel(day) || "Undated"}>
            <h3 className="day">{dayLabel(day) || "Undated"}</h3>
            {group.map((c) => (
              <div className="conv-line" key={c.id}>
                <button
                  type="button"
                  className={c.agent ? "row conv conv--agent" : "row conv"}
                  aria-current={openId === c.id ? "true" : undefined}
                  onClick={() => onOpen(c)}
                >
                  {c.agent && <span className="nick">{c.agent}</span>}
                  <span className="row-title" dir="auto" id={`${ids}-${c.id}`}>
                    {c.title || "Untitled"}
                  </span>
                  <span className="row-side row-side--dot">
                    {isDefault(c.id) && <EventsMark />}
                    {(unread?.get(c.id) ?? 0) > 0 && <StateDot state="unread" />}
                    {timeOf(c.last)}
                  </span>
                </button>
                {/* Never on a conversation another agent holds over the mesh: the daemon refuses
                    it (`arrivals-default-agent`). */}
                {!c.agent && <EventsHere conversationId={c.id} titleId={`${ids}-${c.id}`} events={eventsDefault} open={openId === c.id} />}
              </div>
            ))}
          </section>
        ))}
      </div>
    </nav>
  );
}
