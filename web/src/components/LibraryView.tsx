// components/LibraryView.tsx
//
// The Library view: the card home, or an item's reader beside the list, moved out of App.tsx unchanged (the 400-line cap).

import { kindInfo } from "../api/kinds";
import type { LibraryItem } from "../api/library";
import type { SavedPosition } from "../api/reading";
import { Icon, type Setter, type View } from "../appShared";
import { LibraryHome } from "./LibraryHome";
import { LibraryPane } from "./LibraryPane";
import { Reader } from "./Reader";

export function LibraryView({
  items,
  libraryError,
  libOpen,
  setLibOpen,
  listenFor,
  setListenFor,
  appliedSecret,
  positions,
  openInLibrary,
  listenInLibrary,
  go,
}: {
  items: LibraryItem[];
  libraryError: string | null;
  libOpen: string | null;
  setLibOpen: Setter<string | null>;
  listenFor: string | null;
  setListenFor: Setter<string | null>;
  appliedSecret: string;
  positions: SavedPosition[];
  openInLibrary: (id: string) => void;
  listenInLibrary: (id: string) => void;
  go: (v: View) => void;
}) {
  return (
    (libOpen ? (
      <section className="view view--read" data-view="library" aria-label="Library">
        <div className="read-split">
          <div className="read-pane">
            <LibraryPane items={items} error={libraryError} openId={libOpen} onOpen={(id) => { setListenFor(null); setLibOpen(id); }} />
          </div>
          <div className="read-main">
            <div className="read-tools">
              <button type="button" className="pill-btn" onClick={() => setLibOpen(null)}>
                <Icon d="M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z" size={16} />
                All cards
              </button>
              <span className="ws-sp" />
              <span className="read-kind">
                {kindInfo(items.find((i) => i.id === libOpen)?.kind ?? "").one}
              </span>
            </div>
            <Reader
              key={libOpen}
              id={libOpen}
              secret={appliedSecret}
              variant="page"
              listen={listenFor === libOpen}
              savedPosition={positions.find((p) => p.itemId === libOpen) ?? null}
              onClose={() => {
                setListenFor(null);
                setLibOpen(null);
              }}
            />
          </div>
        </div>
      </section>
    ) : (
      <section className="view view--home" data-view="library" aria-label="Library">
        <LibraryHome
          items={items}
          error={libraryError}
          onOpen={openInLibrary}
          positions={positions}
          onListen={listenInLibrary}
          onAsk={() => {
            window.location.hash = "#ask";
            go("ask");
          }}
        />
      </section>
    ))
  );
}
