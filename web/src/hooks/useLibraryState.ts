// hooks/useLibraryState.ts
//
// The library list (asked again while empty), and the header search, moved out of App.tsx unchanged (the 400-line cap).

import { useEffect, useState } from "react";
import { fetchLibrary, searchLibrary, type LibraryItem, type SearchHit } from "../api/library";

/** Milliseconds before asking for an empty or failed library again. */
const LIBRARY_RETRY_MS = 10_000;

export function useLibraryState(appliedSecret: string, reconnectVersion: number) {
  // The library, shared by the list, the shelf, the cards and Stats. Asked again
  // while it comes back empty or fails (review of PR #98: after a daemon restart
  // the first answer can be empty, and a page that asked once stayed empty).
  const [items, setItems] = useState<LibraryItem[]>([]);
  const [libraryError, setLibraryError] = useState<string | null>(null);
  const [libraryTry, setLibraryTry] = useState(0);
  useEffect(() => {
    let live = true;
    void fetchLibrary(appliedSecret).then((r) => {
      if (!live) return;
      if (r.ok) {
        setItems(r.value);
        setLibraryError(null);
      } else setLibraryError(r.code);
    });
    return () => {
      live = false;
    };
  }, [appliedSecret, reconnectVersion, libraryTry]);
  useEffect(() => {
    if (items.length > 0 && !libraryError) return;
    const timer = setTimeout(() => setLibraryTry((n) => n + 1), LIBRARY_RETRY_MS);
    return () => clearTimeout(timer);
  }, [items.length, libraryError, libraryTry]);

  // Header search: titles filter as you type; Enter searches passages by meaning.
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<SearchHit[] | null>(null);
  const [searching, setSearching] = useState(false);
  const runSearch = async () => {
    const q = query.trim();
    if (!q) return;
    setSearching(true);
    const r = await searchLibrary(q, appliedSecret);
    setHits(r.ok ? r.value : []);
    setSearching(false);
  };
  return { items, libraryError, query, setQuery, hits, setHits, searching, runSearch };
}
