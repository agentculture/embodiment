// components/AskWorkspace.tsx
//
// The Ask workspace: conversations, the thread and the library and sources pane, moved out of App.tsx unchanged (the 400-line cap).

import type { MutableRefObject, ReactNode, RefObject } from "react";
import type { ChatSource } from "../api/chat";
import { newConversation } from "../api/control";
import type { ConversationSummary } from "../api/history";
import type { LibraryItem, SearchHit } from "../api/library";
import type { ConversationSettings, ModelsInfo } from "../api/models";
import type { Persona } from "../api/personas";
import { openAskCount } from "../api/mesh";
import { unreadByConversation } from "../api/arrivals";
import type { EventStreamSnapshot } from "../hooks/useEventStream";
import type { ArrivalsDefaultView } from "../hooks/useArrivalsDefault";
import type { ContextStripState } from "../hooks/useContextStrip";
import type { RunsView as RunsViewData } from "../hooks/useRuns";
import { ICON_HISTORY, ICON_SIDE, Icon, wide, type Citation, type ControlAction, type RunControl, type Setter, type Theme, type View } from "../appShared";
import { Chat } from "./Chat";
import { ContextStrip } from "./ContextStrip";
import { DockMeta } from "./DockMeta";
import { HistoryPane } from "./HistoryPane";
import { LibraryPane } from "./LibraryPane";
import { MeshCards } from "./MeshCards";
import { PastConversation } from "./PastConversation";
import type { ReaderHandle } from "./Reader";
import { RunsPane } from "./RunsPane";
import { SourcesPane, type AnswerSources, type SideTab } from "./SourcesPane";
import { StateDot } from "./StateDot";
import { Transcript } from "./Transcript";

export function AskWorkspace({
  view,
  leftOpen,
  rightOpen,
  setLeftOpen,
  setRightOpen,
  unseenArrivals,
  appliedSecret,
  past,
  setPast,
  historyKey,
  setHistoryKey,
  unread,
  setLiveId,
  eventsDefault,
  controlRefusal,
  runControl,
  restored,
  setSettings,
  settings,
  setLiveKey,
  liveKey,
  setTranscriptMark,
  transcriptNow,
  stream,
  setAnswers,
  answers,
  closeRight,
  strip,
  theme,
  sourceCount,
  openCitation,
  onAnswer,
  narrow,
  entriesFor,
  listenInLibrary,
  emptyState,
  live,
  personas,
  builtinId,
  models,
  citation,
  setCitation,
  sideTab,
  setSideTab,
  readerRef,
  runs,
  openRun,
  items,
  libraryError,
  citedIds,
  query,
  hits,
  searching,
  setQuery,
  setHits,
  runSearch,
}: {
  view: View;
  leftOpen: boolean;
  rightOpen: boolean;
  setLeftOpen: Setter<boolean>;
  setRightOpen: Setter<boolean>;
  unseenArrivals: number;
  appliedSecret: string;
  past: ConversationSummary | null;
  setPast: Setter<ConversationSummary | null>;
  historyKey: number;
  setHistoryKey: Setter<number>;
  unread: ReturnType<typeof unreadByConversation>;
  setLiveId: Setter<string | null>;
  eventsDefault: ArrivalsDefaultView;
  controlRefusal: { action: ControlAction; code: string } | null;
  runControl: RunControl;
  restored: MutableRefObject<ConversationSettings | null>;
  setSettings: Setter<ConversationSettings>;
  settings: ConversationSettings;
  setLiveKey: Setter<number>;
  liveKey: number;
  setTranscriptMark: Setter<object | null>;
  transcriptNow: EventStreamSnapshot["transcript"];
  stream: EventStreamSnapshot;
  setAnswers: Setter<AnswerSources[]>;
  answers: AnswerSources[];
  closeRight: () => void;
  strip: ContextStripState;
  theme: Theme;
  sourceCount: number;
  openCitation: (itemId: string, rawAnchor: unknown) => void;
  onAnswer: (question: string, sources: ChatSource[]) => void;
  narrow: boolean;
  entriesFor: (conversationId: string | null) => { count: number; list: ReactNode };
  listenInLibrary: (id: string) => void;
  emptyState: (ask: (q: string) => void) => ReactNode;
  live: ReactNode;
  personas: Persona[];
  builtinId: string;
  models: ModelsInfo | null;
  citation: Citation | null;
  setCitation: Setter<Citation | null>;
  sideTab: SideTab;
  setSideTab: Setter<SideTab>;
  readerRef: RefObject<ReaderHandle>;
  runs: RunsViewData;
  openRun: (runId: string) => void;
  items: LibraryItem[];
  libraryError: string | null;
  citedIds: Set<string>;
  query: string;
  hits: SearchHit[] | null;
  searching: boolean;
  setQuery: Setter<string>;
  setHits: Setter<SearchHit[] | null>;
  runSearch: () => Promise<void>;
}) {
  return (
  <section
    className="view view--ask workspace"
    data-view="ask"
    aria-label="Ask"
    hidden={view !== "ask"}
    data-left={leftOpen ? "open" : undefined}
    data-right={rightOpen ? "open" : undefined}
  >
    {!leftOpen && (
      <button
        type="button"
        className="rail rail--left"
        aria-label="Show conversations"
        title="Show conversations"
        onClick={() => setLeftOpen(true)}
      >
        <Icon d={ICON_HISTORY} size={18} />
        {unseenArrivals > 0 && <StateDot state="unread" />}
        <span className="rail-label">Conversations</span>
      </button>
    )}
    <div className="ws-left" aria-hidden={!leftOpen || undefined}>
      <HistoryPane
        secret={appliedSecret}
        openId={past ? past.id : null}
        refreshKey={historyKey}
        unread={unread}
        onItems={(items) => setLiveId(items.find((c) => c.current)?.id ?? null)}
        eventsDefault={
          // No mark and no control until the daemon has named the default.
          eventsDefault.current && {
            conversationId: eventsDefault.current.conversationId,
            live: eventsDefault.current.live,
            busy: eventsDefault.busy,
            error: eventsDefault.error,
            onMove: (id) => void eventsDefault.move(id),
            onMoveLive: () => void eventsDefault.moveLive(),
            onCreate: () =>
              void eventsDefault.create().then((ok) => {
                if (ok) setHistoryKey((k) => k + 1);
              }),
          }
        }
        onOpen={(c) => {
          setPast(c && !c.current ? c : null);
          if (!wide(861)) setLeftOpen(false);
        }}
        onClose={() => setLeftOpen(false)}
        newError={controlRefusal?.action === "new" ? controlRefusal.code : null}
        onNew={() =>
          void runControl("new", () => newConversation(appliedSecret)).then((ok) => {
            if (!ok) return;
            const was = restored.current;
            restored.current = null;
            if (was) setSettings((cur) => (JSON.stringify(cur) === JSON.stringify(was) ? {} : cur));
            setLiveKey((k) => k + 1);
            setTranscriptMark(stream.transcript[stream.transcript.length - 1] ?? null);
            setAnswers([]);
            setPast(null);
            setHistoryKey((k) => k + 1);
          })
        }
      />
    </div>
    <button
      type="button"
      className="scrim"
      aria-label="Close panels"
      tabIndex={-1}
      onClick={() => {
        setLeftOpen(false);
        closeRight();
      }}
    />
    <div className="ws-center">
      {/* The bar and the still strip stay at the top while only the history scrolls; with
          the strip off this wrapper is `display: contents` and changes nothing. */}
      <div className="ws-head" data-strip={strip.on && past === null ? "on" : undefined}>
      <div className="ws-bar">
        <button
          type="button"
          className="pill-btn"
          aria-pressed={leftOpen}
          aria-label={leftOpen ? "Hide conversations" : "Show conversations"}
          onClick={() => setLeftOpen((o) => !o)}
        >
          <Icon d={ICON_HISTORY} size={16} />
          <span className="lbl">Conversations</span>
          {unseenArrivals > 0 && <StateDot state="unread" />}
        </button>
        <span className="ws-sp" />
        <button
          type="button"
          className="pill-btn"
          aria-pressed={rightOpen}
          aria-label={rightOpen ? "Hide library and sources" : "Show library and sources"}
          onClick={() => (rightOpen ? closeRight() : setRightOpen(true))}
        >
          <span className="lbl">Library and sources</span>
          {sourceCount > 0 && <span className="count">{sourceCount}</span>}
          <Icon d={ICON_SIDE} size={16} />
        </button>
      </div>
      {strip.on && past === null && <ContextStrip points={strip.points} themeKey={theme ?? "system"} />}
      </div>
      {past && (
        <>
        <MeshCards events={stream.mesh} conversationId={past.id} />
        <PastConversation
          conversation={past}
          secret={appliedSecret}
          onBack={() => setPast(null)}
          chat={{
            onOpenCitation: openCitation,
            onAnswer,
            liveText: stream.liveText,
            placeholder: narrow ? "Ask Gwen" : "Continue this conversation",
            entries: entriesFor(past.id),
            corrections: stream.transcript,
          }}
        />
        </>
      )}
      <div className="live-conversation" hidden={past !== null}>
      <section className="thread thread--voice" aria-labelledby="voice-thread-title">
        <h2 className="sr-only" id="voice-thread-title">
          Transcript
        </h2>
        <Transcript entries={transcriptNow} />
      </section>
      {/* Outside the voice section: CSS hides that section while it has no transcript,
          which hid every ask and answer card on a typed-only page (t19 live run). */}
      <div className="thread--mesh">
        <MeshCards events={stream.mesh} conversationId={null} />
      </div>
      <Chat
        key={liveKey}
        secret={appliedSecret}
        replyEvents={transcriptNow}
        corrections={transcriptNow}
        liveText={stream.liveText}
        entries={entriesFor(null)}
        s2sRole={stream.s2sRole ?? undefined}
        onOpenCitation={openCitation}
        onAnswer={onAnswer}
        onReadAloud={listenInLibrary}
        emptyState={emptyState}
        live={live}
        placeholder={narrow ? "Ask Gwen" : undefined}
        settings={settings}
        meta={({ unavailable, retry }) => (
          <DockMeta
            personas={personas}
            builtinId={builtinId}
            models={models}
            settings={settings}
            onChange={(patch) => setSettings((cur) => ({ ...cur, ...patch }))}
            unavailable={unavailable}
            onRetry={retry}
            openAsks={openAskCount(stream.mesh)}
          />
        )}
      />
      </div>
    </div>
    {!rightOpen && (
      <button
        type="button"
        className="rail rail--right"
        aria-label="Show library and sources"
        title="Show library and sources"
        onClick={() => setRightOpen(true)}
      >
        <Icon d={ICON_SIDE} size={18} />
        <span className="rail-label">Library and sources</span>
        {sourceCount > 0 && <span className="rail-count rail-count--on">{sourceCount}</span>}
      </button>
    )}
    <div className="ws-right" aria-hidden={!rightOpen || undefined}>
      {rightOpen && (
        <SourcesPane
          answers={answers}
          open={citation}
          tab={sideTab}
          onTab={setSideTab}
          secret={appliedSecret}
          readerRef={readerRef}
          onOpen={openCitation}
          onBack={() => setCitation(null)}
          onClose={closeRight}
          runsWaiting={runs.waiting}
          runs={<RunsPane data={runs} secret={appliedSecret} onOpen={openRun} />}
          library={
            <LibraryPane
              items={items}
              error={libraryError}
              openId={citation?.itemId ?? null}
              citedIds={citedIds}
              query={query}
              hits={hits}
              searching={searching}
              onOpen={(id, anchor) => openCitation(id, anchor)}
              onQuery={(q) => {
                setQuery(q);
                setHits(null);
              }}
              onSearch={() => void runSearch()}
            />
          }
        />
      )}
    </div>
  </section>
  );
}
