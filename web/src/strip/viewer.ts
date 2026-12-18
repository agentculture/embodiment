// strip/viewer.ts
//
// The viewer's file (embeddings-tumbler 0.15.0, the released package's
// `embeddings_tumbler/static/embeddings-tumbler.js`) is shipped UNCHANGED beside the page as
// `vendor/embeddings-tumbler.js` (vite.config.ts copies it; scripts/check-no-external-origin.mjs
// compares it byte for byte) and loaded here as one classic script, from Gwen's own origin,
// only when the strip is on. It defines one global, `EmbeddingsTumbler`.
//
// Only the members the page calls are typed; the package's own types are not imported.
import type { StripSet } from "./stripSet";

/** Where the build puts the viewer's file, relative to the page's root. */
export const VIEWER_PATH = "/vendor/embeddings-tumbler.js";

export interface StripResult {
  ok: boolean;
  code?: string;
}

export interface StripHandle {
  update(data: StripSet): StripResult;
  tone(values: Map<string, number> | null): number;
  redraw(): void;
  destroy(): boolean;
}

export interface StripOptions {
  seed: number;
  /** The package's option to leave the provenance block out; the strip shows none anyway. */
  provenance: false;
  onError?: (result: StripResult) => void;
}

export interface TumblerApi {
  mountStrip(el: HTMLElement, options: StripOptions): StripHandle;
}

declare global {
  interface Window {
    EmbeddingsTumbler?: TumblerApi;
  }
}

let loading: Promise<TumblerApi | null> | null = null;

/** Load the viewer's file once; resolves to its API, or null when it could not be loaded
 *  (then the page shows no strip). Never rejects. */
export function loadViewer(doc: Document = document): Promise<TumblerApi | null> {
  const win = doc.defaultView;
  if (win?.EmbeddingsTumbler) return Promise.resolve(win.EmbeddingsTumbler);
  if (loading) return loading;
  loading = new Promise<TumblerApi | null>((resolve) => {
    const script = doc.createElement("script");
    script.src = VIEWER_PATH;
    script.async = true;
    script.onload = () => {
      const api = win?.EmbeddingsTumbler ?? null;
      if (!api) {
        loading = null; // a file that defined nothing: a later connect may try again
        script.remove();
      }
      resolve(api);
    };
    script.onerror = () => {
      loading = null; // a later connect may try again
      script.remove();
      resolve(null);
    };
    doc.head.appendChild(script);
  });
  return loading;
}

/** Tests only: forget a load in flight. */
export function resetViewerLoad(): void {
  loading = null;
}
