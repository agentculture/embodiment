// components/ContextStrip.tsx
//
// The still strip on top of the chat (D5 t23; docs/d5/design Main and PhoneChat): a band of
// dots, one per chunk of the live conversation's context, drawn by the released viewer's still
// form (embeddings-tumbler `mountStrip`). It shows no text and no control but its one collapse
// button; it does not move (the still form asks for no animation frame and sets no timer); it
// takes no focus and no pointer (the band is `pointer-events: none` and holds nothing
// focusable). Dots are coloured old (cool) to new (warm) by each point's order.
//
// The collapsed state is a per-viewer convenience kept in the browser's local storage, read and
// written inside try/catch: the strip works the same without it.
import { useEffect, useRef, useState } from "react";
import { STATE_UPDATING, STRIP_SEED, toStripSet, toneOf, type StripPoints } from "../strip/stripSet";
import { loadViewer as loadReleasedViewer, type StripHandle, type TumblerApi } from "../strip/viewer";

/** The local-storage key of the remembered collapse. */
export const STRIP_COLLAPSED_KEY = "gwen-strip-collapsed";

/** The media query whose change means the system's colour scheme changed. */
const COLOUR_SCHEME_QUERY = "(prefers-color-scheme: dark)";

function readCollapsed(): boolean {
  try {
    return window.localStorage.getItem(STRIP_COLLAPSED_KEY) === "1";
  } catch {
    return false; // a blocked store: the strip starts open
  }
}

function writeCollapsed(collapsed: boolean): void {
  try {
    window.localStorage.setItem(STRIP_COLLAPSED_KEY, collapsed ? "1" : "0");
  } catch {
    // a blocked store only loses the remembered state
  }
}

export interface ContextStripProps {
  points: StripPoints | null;
  /** Changes when the colour theme does, so the dots are drawn again in its colours. */
  themeKey?: string;
  /** The viewer's loader; the released file by default (tests pass a stand-in). */
  loadViewer?: () => Promise<TumblerApi | null>;
}

/** The answer worth drawing: anything but a refresh in progress (which keeps the picture). */
function drawable(points: StripPoints | null): points is StripPoints {
  return points !== null && points.state !== STATE_UPDATING;
}

export function ContextStrip({ points, themeKey, loadViewer = loadReleasedViewer }: ContextStripProps) {
  const [collapsed, setCollapsed] = useState(readCollapsed);
  const host = useRef<HTMLDivElement>(null);
  const [handle, setHandle] = useState<StripHandle | null>(null);
  const drawn = useRef<string | null>(null);

  useEffect(() => {
    let live = true;
    let mounted: StripHandle | null = null;
    void loadViewer().then((api) => {
      if (!live || !api || !host.current) return;
      mounted = api.mountStrip(host.current, { seed: STRIP_SEED, provenance: false });
      setHandle(mounted);
    });
    return () => {
      live = false;
      mounted?.destroy();
      drawn.current = null;
    };
  }, [loadViewer]);

  useEffect(() => {
    if (!handle || !drawable(points)) return;
    // The count is part of the key: a context still partly embedded keeps its state and
    // version while more of its points arrive.
    const key = `${points.state}#${points.version}#${points.vectors.length}`;
    if (drawn.current === key) return;
    if (handle.update(toStripSet(points)).ok) {
      handle.tone(toneOf(points));
      drawn.current = key;
    }
  }, [handle, points]);

  useEffect(() => {
    handle?.redraw();
  }, [handle, themeKey, collapsed]);

  // With the theme on "system" the page's theme key does not change when the system's colour
  // scheme does, so the strip listens for it itself.
  useEffect(() => {
    if (!handle || typeof window.matchMedia !== "function") return;
    const scheme = window.matchMedia(COLOUR_SCHEME_QUERY);
    const redraw = () => handle.redraw();
    scheme.addEventListener?.("change", redraw);
    return () => scheme.removeEventListener?.("change", redraw);
  }, [handle]);

  const toggle = () => {
    setCollapsed((c) => {
      writeCollapsed(!c);
      return !c;
    });
  };

  return (
    <section className="context-strip" aria-label="Context" data-collapsed={collapsed ? "true" : undefined}>
      <div className="context-strip__band">
        <div className="context-strip__dots" ref={host} hidden={collapsed} />
        <button
          type="button"
          className="context-strip__fold"
          aria-expanded={!collapsed}
          aria-label={collapsed ? "Expand" : "Collapse"}
          onClick={toggle}
        >
          <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
            strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
            <path d={collapsed ? "m6 9 6 6 6-6" : "m6 15 6-6 6 6"} />
          </svg>
        </button>
      </div>
    </section>
  );
}
