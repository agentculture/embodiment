// The page, redesigned 2026-10-24 on the operator's word ("the library
// experience plus the chat experience, closer to option C, within the library
// experience"; wide and phone; a toggleable left pane and a toggleable right
// pane of sources; a speech button and a realtime speech button).
//
// Shell: culture-library's top bar (brand, pill tabs, search, actions;
// culture_library/web/static/index.html:19-45). Ask: a three-pane workspace,
// the library list (left, toggleable), pocketchat's thread with option C's
// voice dock (centre; pocketsync/web/static/index.html:36-108), and the
// conversation's sources with the reader in place (right, toggleable;
// index.html:110-145). On phones both panes are drawers over the thread.
// Library: culture-library's home (intro + shelf + cards) and its reader view.
// Stats: culture-library's "Site state". The status drawer keeps the room
// voice controls, recall mode and degradations; the install-secret form shows
// only while the stream is refused (on the public Host, Access carries it).
import { useCallback, useEffect, useMemo, useState } from "react";
import { ArrivalEntries } from "./components/ArrivalEntry";
import { arrivalsFor, newestArrivalId, unreadByConversation } from "./api/arrivals";
import { useArrivals } from "./hooks/useArrivals";
import { useArrivalsDefault } from "./hooks/useArrivalsDefault";
import { useRuns } from "./hooks/useRuns";
import { useContextStrip } from "./hooks/useContextStrip";
import type { ConversationSummary } from "./api/history";
import { useEventStream, type UseEventStreamOptions } from "./hooks/useEventStream";
import { parseControlOutcome } from "./api/control";
import { loadInstallSecretFromSession, saveInstallSecretToSession } from "./api/secret";
import { useVisualViewport } from "./hooks/useVisualViewport";
import { useTheme } from "./hooks/useTheme";
import { usePersonasModels } from "./hooks/usePersonasModels";
import { useLibraryState } from "./hooks/useLibraryState";
import { RunsView } from "./components/RunsView";
import type { SideTab } from "./components/SourcesPane";
import { AppHeader } from "./components/AppHeader";
import { AskWorkspace } from "./components/AskWorkspace";
import { LibraryView } from "./components/LibraryView";
import { LiveControl, type WaveformOptions } from "./components/LiveControl";
import { useDeviceEar } from "./hooks/useDeviceEar";
import { StatusDrawer } from "./components/StatusDrawer";
import { Welcome } from "./components/Welcome";
import { PageViews } from "./components/PageViews";
import { SecretForm } from "./components/SecretForm";
import { useCitations } from "./hooks/useCitations";
import { useLibraryReader } from "./hooks/useLibraryReader";
import { useNarrow } from "./hooks/useNarrow";
import {
  currentHash,
  viewFromHash,
  wide,
  type ControlAction,
  type View,
} from "./appShared";

export interface AppProps {
  /** Test seam: override the SSE endpoint's URL and connector. */
  eventsUrl?: string;
  eventStreamOptions?: UseEventStreamOptions;
  /** Test seam (task t18): override the oscilloscope's canvas context
   *  factory / animation-frame scheduler / clock / listener-analyser
   *  source -- jsdom has no canvas. Left undefined in production. */
  waveformOptions?: WaveformOptions;
}

const DEFAULT_EVENTS_URL = "/api/events";

export default function App({
  eventsUrl = DEFAULT_EVENTS_URL,
  eventStreamOptions,
  waveformOptions,
}: AppProps) {
  // `secret` is the live-typed value; only `applySecret` makes it the
  // credential (`appliedSecret`), so typing never reconnects the stream.
  const [secret, setSecret] = useState(() => loadInstallSecretFromSession());
  const [appliedSecret, setAppliedSecret] = useState(() => loadInstallSecretFromSession());
  const [reconnectVersion, setReconnectVersion] = useState(0);
  // The most recent control POST's refusal CODE, cleared on the next success.
  const [controlRefusal, setControlRefusal] = useState<{ action: ControlAction; code: string } | null>(
    null,
  );

  const applySecret = useCallback((value: string) => {
    saveInstallSecretToSession(value);
    setAppliedSecret(value);
    setReconnectVersion((v) => v + 1);
  }, []);

  const stream = useEventStream(eventsUrl, appliedSecret, {
    ...eventStreamOptions,
    reconnectKey: reconnectVersion,
  });

  const runControl = useCallback(
    async (action: ControlAction, call: () => Promise<Response>): Promise<boolean> => {
      const response = await call();
      const outcome = await parseControlOutcome(response);
      if (outcome.ok) {
        setControlRefusal(null);
        await stream.refreshStatus();
      } else {
        setControlRefusal({ action, code: outcome.code });
      }
      return outcome.ok;
    },
    [stream],
  );

  // voiceOn/micHot come from the `mic` event ({hot, ear}); `ear` is a name
  // string when attached and JSON null when not.
  const voiceOn = stream.mic ? stream.mic.data.ear !== null : false;
  const micHot = stream.mic ? Boolean(stream.mic.data.hot) : null;
  // Device voice (d8): off the loopback origin, with the lane on, Live is this device.
  const device = useDeviceEar(stream.deviceEarPath);

  // Personas and the models lobes serves feed the settings row under the dock; what the
  // operator picks rides with every turn of this conversation (gwen-pm t16).
  const { personas, builtinId, models, settings, setSettings, setPersonasKey, restored } =
    usePersonasModels(appliedSecret);


  const [view, setView] = useState<View>(() => viewFromHash(currentHash()));
  useEffect(() => {
    const onHash = () => setView(viewFromHash(currentHash()));
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  // The app follows the visual viewport (hooks/useVisualViewport.ts: the keyboard, and d5's
  // refresh on a phone).
  useVisualViewport();

  // A phone gets the short placeholder, so it fits on one line.
  const narrow = useNarrow();

  const { theme, toggleTheme } = useTheme();


  const [drawerOpen, setDrawerOpen] = useState(false);
  const [leftOpen, setLeftOpen] = useState(() => wide(1280));
  const [rightOpen, setRightOpen] = useState(() => wide(1280));
  const [sideTab, setSideTab] = useState<SideTab>("library");
  // An earlier conversation shown read-only in the middle; null is the live one.
  const [past, setPast] = useState<ConversationSummary | null>(null);
  const [historyKey, setHistoryKey] = useState(0);
  // Arrivals (D5 t21): what reached Gwen without the operator speaking. Read from the daemon on
  // every connect and when the stream says one came; shown as entries in their conversation.
  const { arrivals, unseen: unseenArrivals, markSeen: markArrivalSeen } = useArrivals({
    events: stream.arrivals,
    connected: stream.status === "connected",
    secret: appliedSecret,
  });
  // Runs (D5 t22): read from the daemon; an arrival is the stream's word that a run changed.
  const runs = useRuns({ secret: appliedSecret, connected: stream.status === "connected", refreshKey: newestArrivalId(arrivals) });
  const [openRunId, setOpenRunId] = useState<string | null>(null);
  // The still strip (D5 t23): off unless the daemon's EMBODIMENT_CONTEXT_STRIP is on; asked once
  // per connect, and read again only while it is on.
  const strip = useContextStrip({ secret: appliedSecret, connected: stream.status === "connected" });
  const [liveId, setLiveId] = useState<string | null>(null);
  const unread = useMemo(() => unreadByConversation(arrivals), [arrivals]);
  const entriesFor = (conversationId: string | null) => {
    const list = arrivalsFor(arrivals, conversationId, liveId);
    return {
      count: list.length,
      list: <ArrivalEntries arrivals={list} onSeen={(id) => void markArrivalSeen([id])} onOpenRun={openRun} />,
    };
  };
  // An arrival may open a conversation: the list is read again when the count changes.
  const newestArrival = newestArrivalId(arrivals);
  useEffect(() => {
    if (newestArrival !== "") setHistoryKey((k) => k + 1);
  }, [newestArrival]);
  // The default conversation for events (owner decision, 2026-12-15): read on connect, after a
  // new arrival (which may have created it), whenever the conversation list is read again
  // (among them after "New conversation", which replaces a live default) and from the answer
  // to the page's own change.
  const eventsDefault = useArrivalsDefault({
    connected: stream.status === "connected",
    secret: appliedSecret,
    refreshKey: `${newestArrival}#${historyKey}`,
  });
  // "New conversation" (operator, 2026-10-24): a fresh thread, and the voice
  // transcript from this point on; the ended one is in the history pane.
  const [liveKey, setLiveKey] = useState(0);
  // The last voice-transcript entry before "New conversation", or null. An entry, not
  // an index: the log is capped and drops from the front, so a fixed index would point
  // past the end once it fills (review of PR #101). If the entry has been dropped, every
  // entry left came after it.
  const [transcriptMark, setTranscriptMark] = useState<object | null>(null);
  const transcriptNow = useMemo(() => {
    if (transcriptMark === null) return stream.transcript;
    const at = stream.transcript.indexOf(transcriptMark as (typeof stream.transcript)[number]);
    return at < 0 ? stream.transcript : stream.transcript.slice(at + 1);
  }, [stream.transcript, transcriptMark]);
  // On a phone the panes are drawers over the thread: opening one closes the other.
  useEffect(() => {
    if (leftOpen && rightOpen && !wide(861)) setRightOpen(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [leftOpen]);
  useEffect(() => {
    if (leftOpen && rightOpen && !wide(861)) setLeftOpen(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rightOpen]);

  const { items, libraryError, query, setQuery, hits, setHits, searching, runSearch } = useLibraryState(
    appliedSecret,
    reconnectVersion,
  );


  const { answers, setAnswers, onAnswer, citedIds, citation, setCitation, readerRef, openCitation, closeRight } =
    useCitations({ setPast, setHistoryKey, setSideTab, setLeftOpen, setRightOpen });

  const { libOpen, setLibOpen, listenFor, setListenFor, positions, listenInLibrary, openInLibrary } =
    useLibraryReader({ appliedSecret, reconnectVersion, view, setView });

  function openRun(runId: string) {
    setOpenRunId(runId);
    window.location.hash = "#runs";
    setView("runs");
  }

  const go = (v: View) => {
    setView(v);
    if (v !== "library") setLibOpen(null);
  };

  const unauthorized = stream.status === "unauthorized";
  const sourceCount = answers.reduce((n, a) => n + a.sources.length, 0);

  // Realtime voice sits beside the input box, not in it. The level strip stays
  // mounted (the waveform keeps its live/idle state) but is drawn as the Live
  // button's breathing ring, not as a trace in the box.
  const live = (
    <LiveControl
      voiceOn={voiceOn}
      micHot={micHot}
      runControl={runControl}
      appliedSecret={appliedSecret}
      stream={stream}
      waveformOptions={waveformOptions}
      device={device}
    />
  );

  const emptyState = (ask: (q: string) => void) => (
    <Welcome ask={ask} items={items} openCitation={openCitation} />
  );

  return (
    <div className="app" data-view={view}>
      <a className="skip" href="#main">
        Skip to content
      </a>
      <AppHeader
        view={view}
        go={go}
        runs={runs}
        query={query}
        setQuery={setQuery}
        setHits={setHits}
        setSideTab={setSideTab}
        setRightOpen={setRightOpen}
        runSearch={runSearch}
        stream={stream}
        drawerOpen={drawerOpen}
        setDrawerOpen={setDrawerOpen}
        micHot={micHot}
        toggleTheme={toggleTheme}
      />

      {unauthorized && <SecretForm secret={secret} setSecret={setSecret} applySecret={applySecret} />}

      <main id="main" className="main" tabIndex={-1}>
      <AskWorkspace
        view={view}
        leftOpen={leftOpen}
        rightOpen={rightOpen}
        setLeftOpen={setLeftOpen}
        setRightOpen={setRightOpen}
        unseenArrivals={unseenArrivals}
        appliedSecret={appliedSecret}
        past={past}
        setPast={setPast}
        historyKey={historyKey}
        setHistoryKey={setHistoryKey}
        unread={unread}
        setLiveId={setLiveId}
        eventsDefault={eventsDefault}
        controlRefusal={controlRefusal}
        runControl={runControl}
        restored={restored}
        setSettings={setSettings}
        settings={settings}
        setLiveKey={setLiveKey}
        liveKey={liveKey}
        setTranscriptMark={setTranscriptMark}
        transcriptNow={transcriptNow}
        stream={stream}
        setAnswers={setAnswers}
        answers={answers}
        closeRight={closeRight}
        strip={strip}
        theme={theme}
        sourceCount={sourceCount}
        openCitation={openCitation}
        onAnswer={onAnswer}
        narrow={narrow}
        entriesFor={entriesFor}
        listenInLibrary={listenInLibrary}
        emptyState={emptyState}
        live={live}
        personas={personas}
        builtinId={builtinId}
        models={models}
        citation={citation}
        setCitation={setCitation}
        sideTab={sideTab}
        setSideTab={setSideTab}
        readerRef={readerRef}
        runs={runs}
        openRun={openRun}
        items={items}
        libraryError={libraryError}
        citedIds={citedIds}
        query={query}
        hits={hits}
        searching={searching}
        setQuery={setQuery}
        setHits={setHits}
        runSearch={runSearch}
      />

        {view === "runs" && (
          <section className="view view--page" data-view="runs">
            <RunsView data={runs} arrivals={arrivals} secret={appliedSecret} selectedId={openRunId} onSelect={setOpenRunId} />
          </section>
        )}
        {view === "library" && (
          <LibraryView
            items={items}
            libraryError={libraryError}
            libOpen={libOpen}
            setLibOpen={setLibOpen}
            listenFor={listenFor}
            setListenFor={setListenFor}
            appliedSecret={appliedSecret}
            positions={positions}
            openInLibrary={openInLibrary}
            listenInLibrary={listenInLibrary}
            go={go}
          />
        )}
        <PageViews
          view={view}
          appliedSecret={appliedSecret}
          stream={stream}
          items={items}
          models={models}
          setPersonasKey={setPersonasKey}
          setSettings={setSettings}
          go={go}
        />
      </main>

      <StatusDrawer
        drawerOpen={drawerOpen}
        setDrawerOpen={setDrawerOpen}
        voiceOn={voiceOn}
        micHot={micHot}
        runControl={runControl}
        appliedSecret={appliedSecret}
        controlRefusal={controlRefusal}
        stream={stream}
      />
    </div>
  );
}
