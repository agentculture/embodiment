// Tests only: the released viewer's file, read from the installed package and evaluated as the
// classic script the page loads, so the tests run the real code, not a stand-in.
import { readFileSync } from "node:fs";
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

/** The real API, defined on this test's window as the page's script tag would. */
export function realViewer(): RealApi {
  const win = window as unknown as { EmbeddingsTumbler?: RealApi };
  delete win.EmbeddingsTumbler;
  // eslint-disable-next-line @typescript-eslint/no-implied-eval
  new Function(readFileSync(VIEWER_FILE, "utf8"))();
  const api = win.EmbeddingsTumbler;
  if (!api) throw new Error("the viewer's file defined no EmbeddingsTumbler");
  return api;
}
