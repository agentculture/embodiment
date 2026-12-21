// components/Welcome.tsx
//
// The empty-thread welcome with suggestions and the shelf, moved out of App.tsx unchanged (the 400-line cap).

import { itemDay, shortTitle } from "../api/kinds";
import type { LibraryItem } from "../api/library";
import { Shelf } from "./Shelf";

export function Welcome({
  ask,
  items,
  openCitation,
}: {
  ask: (q: string) => void;
  items: LibraryItem[];
  openCitation: (itemId: string, rawAnchor: unknown) => void;
}) {
  const recentTranscripts = [...items]
    .filter((i) => i.kind === "transcript")
    .sort((a, b) => (itemDay(a.createdAt, a.title) < itemDay(b.createdAt, b.title) ? 1 : -1))
    .slice(0, 3);

  return (
  <div className="welcome">
    <h1>What would you like to know?</h1>
    <p>
      Gwen answers from your recordings, the daily paper and your documents, and shows the passage behind every
      claim.
    </p>
    <div className="suggestions">
      {[
        "What did I commit to this week?",
        "What was in today's newspaper?",
        ...recentTranscripts.slice(0, 2).map((t) => `Summarize the ${shortTitle(t.title)} recording`),
      ].map((q) => (
        <button key={q} type="button" className="suggestion" dir="auto" onClick={() => ask(q)}>
          {q}
        </button>
      ))}
    </div>
    {items.length > 0 && <Shelf items={items} onOpen={(id) => openCitation(id, undefined)} max={60} />}
  </div>
  );
}
