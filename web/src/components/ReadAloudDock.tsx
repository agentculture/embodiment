// ReadAloudDock.tsx
//
// The listening dock of ReadAloud.tsx, moved out of it unchanged (the 400-line
// cap). See ReadAloud.tsx's header for the dock's look.

import { useEffect, useRef, useState } from "react";
import { deviceKind, playedOf, progressOf, type ListenControls, type ListenState } from "./readAloudShared";

export interface SectionChoice {
  section: number;
  label: string;
}

export interface ReadAloudDockProps {
  state: ListenState;
  controls: ListenControls;
  device?: "phone" | "laptop";
  /** The item's sections, in order; with two or more the dock offers Choose section. */
  sections?: SectionChoice[];
}

const IconPrev = () => (
  <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true">
    <path d="M18 6 9 12l9 6zM6 6v12" />
  </svg>
);
const IconNext = () => (
  <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true">
    <path d="m6 6 9 6-9 6zM18 6v12" />
  </svg>
);

/** How long a load lasts before the play button shows its ring (d4: none on a cached replay). */
export const RING_DELAY_MS = 300;

/** The listening dock: sticky at the reader's bottom (styles/library.css .listen-dock). */
export function ReadAloudDock({ state, controls, device = deviceKind(), sections = [] }: ReadAloudDockProps) {
  const { status, unit } = state;
  // Choose section (the approved mockup's dock): a section's first paragraph is a seek (d1),
  // like a tap on a paragraph (d3), so it is reported heard on ended.
  const [choosing, setChoosing] = useState(false);
  const chooseRef = useRef<HTMLButtonElement | null>(null);
  const listRef = useRef<HTMLUListElement | null>(null);
  useEffect(() => {
    if (!choosing) return;
    const list = listRef.current;
    const current = list?.querySelector<HTMLButtonElement>('button[aria-current="true"]');
    (current ?? list?.querySelector<HTMLButtonElement>("button"))?.focus();
    current?.scrollIntoView?.({ block: "nearest" });
  }, [choosing]);
  const closeChoosing = () => {
    setChoosing(false);
    chooseRef.current?.focus();
  };
  const going = status === "playing" || status === "loading";
  const prog = unit ? progressOf(unit, playedOf(state)) : null;
  const where = (() => {
    if (status === "done") return "You reached the end of this item.";
    if (status === "gone") return "This item is no longer in the library.";
    if (!unit) return "";
    const para = `paragraph ${unit.paragraph + 1} of ${unit.paragraphCount}`;
    const part = unit.partCount > 1 ? ` Part ${unit.part + 1} of ${unit.partCount}.` : "";
    if (status === "paused" || status === "error" || status === "blocked") {
      return `Paused at ${para}. This paragraph plays again from its start.${part}`;
    }
    return `Paragraph ${unit.paragraph + 1} of ${unit.paragraphCount} in this section. Section ${unit.section + 1} of ${unit.sectionCount}.${part}`;
  })();
  // d4: the ring is for a wait you notice. A replay from the cache still asks the daemon for
  // the cursor (a short "loading"); the ring shows only once loading has lasted RING_DELAY_MS.
  const [ring, setRing] = useState(false);
  useEffect(() => {
    if (status !== "loading") {
      setRing(false);
      return;
    }
    const t = window.setTimeout(() => setRing(true), RING_DELAY_MS);
    return () => window.clearTimeout(t);
  }, [status]);
  const loading = status === "loading" && ring;
  // The ring is the only loading signal: no words, so nothing is announced between paragraphs.
  const playLabel = going ? "Pause" : status === "blocked" ? "Play" : "Continue";
  return (
    <div className="listen-dock" role="group" aria-label="Reading aloud" data-status={status}>
      <div className="transport">
        <button type="button" className="icon-btn" aria-label="Previous paragraph" disabled={!unit} onClick={() => controls.move(-1)}>
          <IconPrev />
        </button>
        <button
          type="button"
          className="play"
          aria-label={playLabel}
          aria-busy={loading ? true : undefined}
          disabled={status === "done" || status === "gone"}
          onClick={() => (going ? controls.pause() : controls.resume())}
        >
          {loading && (
            // d4 (live t9): a partial ring turns while the paragraph is being made, so a
            // jump's short wait reads as loading, not as nothing happening.
            <svg className="play-ring" viewBox="0 0 64 64" aria-hidden="true">
              <circle cx="32" cy="32" r="29" pathLength="100" />
            </svg>
          )}
          {going ? (
            <svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true">
              <rect x="6" y="5" width="4" height="14" rx="1" />
              <rect x="14" y="5" width="4" height="14" rx="1" />
            </svg>
          ) : (
            <svg viewBox="0 0 24 24" width="24" height="24" aria-hidden="true">
              <path d="M8 5v14l11-7z" />
            </svg>
          )}
        </button>
        <button type="button" className="icon-btn" aria-label="Next paragraph" disabled={!unit} onClick={() => controls.move(1)}>
          <IconNext />
        </button>
      </div>
      <div className="where">
        <div className="where-section" dir="auto">
          {unit ? unit.heading || `Section ${unit.section + 1}` : "Reading aloud"}
        </div>
        <div className="where-pos" dir="auto" aria-live="polite">
          {where}
        </div>
        {unit && prog && (
          <div className="where-bar" aria-hidden="true">
            {Array.from({ length: unit.paragraphCount }, (_, i) =>
              i < unit.paragraph || status === "done" ? (
                <span key={i} className="heard" data-played="1" />
              ) : i === unit.paragraph ? (
                <span key={i} className="now" data-played={String(prog.paragraph)} style={{ ["--played" as string]: prog.paragraph }} />
              ) : (
                <span key={i} />
              ),
            )}
          </div>
        )}
        {status === "error" && (
          <p className="listen-note" role="alert" dir="auto">
            Reading stopped: this paragraph could not be played ({state.code}). Nothing was marked heard.
          </p>
        )}
        {status === "blocked" && (
          <p className="listen-note" role="alert" dir="auto">
            This browser waits for a tap before it plays sound. Tap play to start.
          </p>
        )}
        {state.note && (
          <p className="listen-note" role="status" dir="auto">
            Where you are was not saved ({state.note}); it is saved again after the next paragraph.
          </p>
        )}
      </div>
      <div className="dock-end">
        <span className="device" dir="auto">
          {device === "phone" ? (
            <svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true">
              <rect x="7" y="2" width="10" height="20" rx="2" />
            </svg>
          ) : (
            <svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true">
              <rect x="3" y="5" width="18" height="12" rx="2" />
              <path d="M8 21h8" />
            </svg>
          )}
          {going ? `Playing on this ${device}` : `Plays on this ${device}`}
        </span>
        {sections.length > 1 && (
          <button
            type="button"
            className="pill-btn"
            ref={chooseRef}
            aria-expanded={choosing}
            onClick={() => setChoosing((v) => !v)}
          >
            Choose section
          </button>
        )}
        <button type="button" className="pill-btn" onClick={controls.stop}>
          Stop reading
        </button>
      </div>
      {choosing && sections.length > 1 && (
        <ul
          className="section-list"
          aria-label="Sections"
          ref={listRef}
          onKeyDown={(e) => {
            // Escape closes the list only, not the reader behind it.
            if (e.key !== "Escape") return;
            e.stopPropagation();
            closeChoosing();
          }}
        >
          {sections.map((s) => (
            <li key={s.section}>
              <button
                type="button"
                dir="auto"
                aria-current={unit?.section === s.section ? "true" : undefined}
                onClick={() => {
                  // The chosen button leaves the DOM: focus goes back to Choose section.
                  closeChoosing();
                  controls.start({ section: s.section, paragraph: 0 });
                }}
              >
                {s.label}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
