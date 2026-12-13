// scripts/worker-version.mjs
//
// Stamps the service worker's version into the built dist/sw.js (D5 t24). The worker source
// in public/sw.js holds the placeholder below; the build replaces it with
// "<schema>.<8 hex of the sha256 of the source as written>", so a release that changes the
// worker changes its version and the browser installs it. The schema number is bumped by hand
// when what a push means to the worker changes (the payload's shape), whatever the bytes.
//
// The functions are exported so web/src/push/worker.test.ts can test them without a build.
import { createHash } from "node:crypto";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

export const PLACEHOLDER = "__WORKER_VERSION__";
export const SCHEMA = 1;
export const VERSION_RE = /^\d+\.[0-9a-f]{8}$/;

/** The version of a worker source (the placeholder form). Pure. */
export function versionOf(source) {
  const digest = createHash("sha256").update(source).digest("hex").slice(0, 8);
  return `${SCHEMA}.${digest}`;
}

/** The source with its version stamped, and the version. Throws when it holds no placeholder. */
export function stamp(source) {
  if (!source.includes(PLACEHOLDER)) throw new Error("the worker source has no version placeholder");
  const version = versionOf(source);
  return { source: source.split(PLACEHOLDER).join(version), version };
}

/** Stamp dist/sw.js in place. Returns the version, or null when the build has no worker. */
export function stampDist(distDir) {
  const file = join(distDir, "sw.js");
  if (!existsSync(file)) return null;
  const { source, version } = stamp(readFileSync(file, "utf8"));
  writeFileSync(file, source);
  return version;
}
