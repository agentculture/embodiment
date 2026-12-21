// components/PageViews.tsx
//
// The To-dos, Stats and Personas views, moved out of App.tsx unchanged (the 400-line cap).

import type { LibraryItem } from "../api/library";
import type { ConversationSettings, ModelsInfo } from "../api/models";
import type { EventStreamSnapshot } from "../hooks/useEventStream";
import type { Setter, View } from "../appShared";
import { PersonasView } from "./PersonasView";
import { StatsView } from "./StatsView";
import { TodosView } from "./TodosView";

export function PageViews({
  view,
  appliedSecret,
  stream,
  items,
  models,
  setPersonasKey,
  setSettings,
  go,
}: {
  view: View;
  appliedSecret: string;
  stream: EventStreamSnapshot;
  items: LibraryItem[];
  models: ModelsInfo | null;
  setPersonasKey: Setter<number>;
  setSettings: Setter<ConversationSettings>;
  go: (v: View) => void;
}) {
  return (
    <>
      {view === "todos" && (
        <section className="view view--page" data-view="todos">
          <h1 className="view__title">To-dos</h1>
          <p className="view__lede">Action items Gwen found in your recordings.</p>
          <TodosView secret={appliedSecret} refreshKey={stream.todo?.seq ?? 0} />
        </section>
      )}
      {view === "stats" && (
        <section className="view view--page" data-view="stats">
          <StatsView items={items} secret={appliedSecret} />
        </section>
      )}
      {view === "personas" && (
        <section className="view view--page" data-view="personas">
          <h1 className="view__title">Personas</h1>
          <p className="view__lede">
            How Gwen talks, in your words. A persona sets style, language and a default model. It never changes
            what she may do.
          </p>
          <PersonasView
            secret={appliedSecret}
            models={models}
            onChanged={() => setPersonasKey((k) => k + 1)}
            onUse={(id) => {
              setSettings((cur) => ({ ...cur, persona: id }));
              window.location.hash = "#ask";
              go("ask");
            }}
          />
        </section>
      )}
    </>
  );
}
