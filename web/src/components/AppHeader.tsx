// components/AppHeader.tsx
//
// The top bar: brand, view tabs, library search, status and theme buttons, moved out of App.tsx unchanged (the 400-line cap).

import type { SearchHit } from "../api/library";
import type { EventStreamSnapshot } from "../hooks/useEventStream";
import type { RunsView as RunsViewData } from "../hooks/useRuns";
import { Icon, VIEWS, type Setter, type View } from "../appShared";
import type { SideTab } from "./SourcesPane";
import { ConnectionStatus } from "./ConnectionStatus";
import { StateDot } from "./StateDot";

export function AppHeader({
  view,
  go,
  runs,
  query,
  setQuery,
  setHits,
  setSideTab,
  setRightOpen,
  runSearch,
  stream,
  drawerOpen,
  setDrawerOpen,
  micHot,
  toggleTheme,
}: {
  view: View;
  go: (v: View) => void;
  runs: RunsViewData;
  query: string;
  setQuery: Setter<string>;
  setHits: Setter<SearchHit[] | null>;
  setSideTab: Setter<SideTab>;
  setRightOpen: Setter<boolean>;
  runSearch: () => Promise<void>;
  stream: EventStreamSnapshot;
  drawerOpen: boolean;
  setDrawerOpen: Setter<boolean>;
  micHot: boolean | null;
  toggleTheme: () => void;
}) {
  return (
    <header className="top">
      <a className="brand" href="#ask" onClick={() => go("ask")} aria-label="Gwen home">
        <svg width="28" height="28" viewBox="0 0 28 28" aria-hidden="true" className="brand-mark">
          <rect x="3" y="7" width="5" height="17" rx="2" fill="var(--k-transcript)" />
          <rect x="10" y="3" width="5" height="21" rx="2" fill="var(--accent)" />
          <rect x="17" y="9" width="5" height="15" rx="2" fill="var(--k-newspaper)" transform="rotate(-8 19.5 16)" />
        </svg>
        <span>Gwen</span>
      </a>
      <nav className="tabs" aria-label="Views">
        {VIEWS.map((v) => (
          <a
            key={v.id}
            href={`#${v.id}`}
            aria-current={view === v.id ? "page" : undefined}
            onClick={(e) => {
              // A modified or middle click opens a new tab: leave this one where it is.
              if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey || e.button !== 0) return;
              go(v.id);
            }}
          >
            {v.label}
            {v.id === "runs" && runs.waiting > 0 && (
              <>
                <StateDot state="waiting" />
                <span className="sr-only">{runs.waiting} waiting</span>
              </>
            )}
          </a>
        ))}
      </nav>
      <form
        className="search"
        role="search"
        onSubmit={(e) => {
          e.preventDefault();
          go("ask");
          window.location.hash = "#ask";
          setSideTab("library");
          setRightOpen(true);
          void runSearch();
        }}
      >
        <Icon d="M10.5 17a6.5 6.5 0 1 1 0-13 6.5 6.5 0 0 1 0 13zM15.5 15.5 20 20" size={16} />
        <label className="sr-only" htmlFor="lib-search">
          Search your library
        </label>
        <input
          id="lib-search"
          type="search"
          dir="auto"
          autoComplete="off"
          placeholder="Search your library: titles, or press Enter to search passages"
          value={query}
          onChange={(e) => {
            setQuery(e.target.value);
            setHits(null);
            if (e.target.value && view === "ask") {
              setSideTab("library");
              setRightOpen(true);
            }
          }}
        />
      </form>
      <div className="actions">
        <span className="health">
          <ConnectionStatus status={stream.status} />
        </span>
        <button
          type="button"
          className="pill-btn drawer-toggle"
          aria-label="Status"
          aria-expanded={drawerOpen}
          aria-controls="status-drawer"
          onClick={() => setDrawerOpen((o) => !o)}
        >
          <span className="mic-state" data-hot={micHot ? "true" : undefined} aria-hidden="true" />
          <span className="lbl">Status</span>
        </button>
        <button type="button" className="icon-btn" aria-label="Switch colour theme" onClick={toggleTheme}>
          <Icon d="M12 3a9 9 0 1 0 9 9 7 7 0 0 1-9-9z" />
        </button>
      </div>
    </header>
  );
}
