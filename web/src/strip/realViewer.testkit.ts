// Tests only: the released viewer's file, loaded from the installed package (its own CommonJS
// branch), so the tests run the real code, not a stand-in.
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import type { StripSet } from "./stripSet";
import type { TumblerApi } from "./viewer";

export const VIEWER_FILE = join(
  dirname(fileURLToPath(import.meta.url)),
  "../../node_modules/@culture.dev/embeddings-tumbler/embeddings_tumbler/static/embeddings-tumbler.js",
);

export interface RealApi extends TumblerApi {
  version: string;
  _internal: { contract: { validate(data: StripSet, base: unknown): { ok: boolean; code?: string } } };
}

/** The real API of the file the build ships. */
export function realViewer(): RealApi {
  return createRequire(import.meta.url)(VIEWER_FILE) as RealApi;
}
