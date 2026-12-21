// hooks/useLibraryReader.ts
//
// The Library tab's own reader, read aloud and saved positions, moved out of App.tsx unchanged (the 400-line cap).

import { useEffect, useState } from "react";
import { fetchPositions, type SavedPosition } from "../api/reading";
import type { Setter, View } from "../appShared";

export function useLibraryReader({
  appliedSecret,
  reconnectVersion,
  view,
  setView,
}: {
  appliedSecret: string;
  reconnectVersion: number;
  view: View;
  setView: Setter<View>;
}) {
  // The Library tab's own reader (culture-library's reader view).
  const [libOpen, setLibOpen] = useState<string | null>(null);
  // Read aloud (embodiment#107): the item to start reading when its reader opens,
  // and the saved positions behind the cards' Continue listening (asked again
  // whenever the library view opens or a reader closes).
  const [listenFor, setListenFor] = useState<string | null>(null);
  const [positions, setPositions] = useState<SavedPosition[]>([]);
  useEffect(() => {
    if (view !== "library") return;
    let live = true;
    void fetchPositions(appliedSecret).then((r) => {
      if (live && r.ok) setPositions(r.value);
    });
    return () => {
      live = false;
    };
  }, [appliedSecret, reconnectVersion, view, libOpen]);
  const listenInLibrary = (id: string) => {
    setListenFor(id);
    openInLibrary(id);
  };
  const openInLibrary = (id: string) => {
    setLibOpen(id);
    window.location.hash = "#library";
    setView("library");
  };

  return { libOpen, setLibOpen, listenFor, setListenFor, positions, listenInLibrary, openInLibrary };
}
