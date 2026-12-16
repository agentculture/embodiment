// scripts/viewer-file.mjs
//
// The still strip's viewer (D5 t23): the released embeddings-tumbler file, shipped UNCHANGED
// beside the page (h51). vite.config.ts copies it into dist/ at VIEWER_DIST_PATH, the page
// loads it from there (src/strip/viewer.ts), and check-no-external-origin.mjs compares the
// shipped copy byte for byte with this source and scans it.
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const WEB_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

/** The released file, as npm installed it from the lockfile (exact pin in package.json). */
export const VIEWER_SOURCE = path.join(
  WEB_ROOT,
  "node_modules",
  "@culture.dev",
  "embeddings-tumbler",
  "embeddings_tumbler",
  "static",
  "embeddings-tumbler.js",
);

/** Where the copy lands inside dist/ (the page asks for `/${VIEWER_DIST_PATH}`). */
export const VIEWER_DIST_PATH = "vendor/embeddings-tumbler.js";

/** A Vite plugin that emits the released file into the build as it is: no transform. */
export function shipViewer() {
  return {
    name: "ship-embeddings-tumbler",
    apply: "build",
    generateBundle() {
      this.emitFile({ type: "asset", fileName: VIEWER_DIST_PATH, source: readFileSync(VIEWER_SOURCE) });
    },
  };
}
