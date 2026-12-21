// hooks/useCitations.ts
//
// The conversation's sources, the reader a citation opened, and how a citation opens, moved out of App.tsx unchanged (the 400-line cap).

import { useCallback, useMemo, useRef, useState } from "react";
import type { ChatSource } from "../api/chat";
import type { ConversationSummary } from "../api/history";
import { anchorString, wide, type Citation, type Setter } from "../appShared";
import type { ReaderHandle } from "../components/Reader";
import type { AnswerSources, SideTab } from "../components/SourcesPane";

export function useCitations({
  setPast,
  setHistoryKey,
  setSideTab,
  setLeftOpen,
  setRightOpen,
}: {
  setPast: Setter<ConversationSummary | null>;
  setHistoryKey: Setter<number>;
  setSideTab: Setter<SideTab>;
  setLeftOpen: Setter<boolean>;
  setRightOpen: Setter<boolean>;
}) {
  // The conversation's sources (right pane) and the reader a citation opened.
  const [answers, setAnswers] = useState<AnswerSources[]>([]);
  const onAnswer = useCallback((question: string, sources: ChatSource[]) => {
    setAnswers((a) => [...a, { key: `s-${a.length}`, question, sources }]);
    setHistoryKey((k) => k + 1);
    if (sources.length > 0) {
      setSideTab("sources");
      if (wide(1100)) setRightOpen(true);
    }
  }, []);
  const citedIds = useMemo(
    () => new Set(answers.flatMap((a) => a.sources.map((s) => s.item_id ?? "")).filter(Boolean)),
    [answers],
  );

  const [citation, setCitation] = useState<Citation | null>(null);
  const readerRef = useRef<ReaderHandle>(null);
  const openCitation = useCallback(
    (itemId: string, rawAnchor: unknown) => {
      // A past conversation Gwen cited (d8) opens in the middle, where it can be
      // continued; everything else opens the library reader on the right.
      const cited = answers.flatMap((a) => a.sources).find((s) => s.item_id === itemId);
      if (cited?.source === "conversation") {
        setPast({ id: itemId, title: cited.title, started: null, last: null, turns: 0, current: false, agent: null });
        if (!wide(1280)) setRightOpen(false);
        return;
      }
      const anchor = anchorString(rawAnchor);
      if (citation && citation.itemId === itemId) {
        // The same item again: move to the passage, and fetch again in case the
        // first open failed (an item not yet re-indexed, live 2026-10-24).
        if (anchor) readerRef.current?.openAt(anchor);
        readerRef.current?.reload();
      }
      setCitation({ itemId, anchor });
      setRightOpen(true);
      if (!wide(1280)) setLeftOpen(false);
    },
    [citation, answers],
  );
  const closeRight = useCallback(() => {
    setRightOpen(false);
    setCitation(null);
  }, []);

  return { answers, setAnswers, onAnswer, citedIds, citation, setCitation, readerRef, openCitation, closeRight };
}
