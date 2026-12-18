/// <reference types="vitest/config" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { stampDist } from "./scripts/worker-version.mjs";
import { shipViewer } from "./scripts/viewer-file.mjs";

// The service worker is copied from public/ as it is; once the bundle is written, its version
// is stamped in (scripts/worker-version.mjs), so a changed worker is a new version.
const stampWorkerVersion = {
  name: "stamp-worker-version",
  apply: "build" as const,
  closeBundle() {
    stampDist("dist");
  },
};

// The control-plane API t16 serves (POST /api/voice/start|stop,
// POST /api/mic/mute, GET /api/status, GET /api/events for the SSE
// projection of embodiment/bus.py). Same-origin in production once t16
// serves `dist/` itself; proxied in dev so the browser never needs CORS.
const API_TARGET = process.env.EMBODIMENT_API ?? "http://127.0.0.1:8787";

export default defineConfig({
  // shipViewer: the still strip's viewer, the released embeddings-tumbler file copied into
  // dist/vendor/ unchanged (D5 t23); the page loads it only when the strip is on.
  plugins: [react(), stampWorkerVersion, shipViewer()],
  server: {
    proxy: {
      "/api": {
        target: API_TARGET,
        changeOrigin: true,
      },
    },
    // Component tests import the committed bus-event fixtures directly
    // from ../tests/fixtures/events (outside web/) so the dashboard and
    // embodiment/bus.py validate against the identical files (t13's
    // contract) rather than a duplicated copy that could drift.
    fs: { allow: [".."] },
  },
  preview: {
    host: "127.0.0.1",
    port: 4173,
    strictPort: true,
  },
  build: {
    outDir: "dist",
    // No external origin may appear in the build output (acceptance #3):
    // sourcemaps embed absolute source paths, never a remote URL, but keep
    // them off in the shipped build to keep dist/ minimal and self-contained.
    sourcemap: false,
  },
  test: {
    globals: true,
    environment: "jsdom",
    setupFiles: ["./vitest.setup.ts"],
    css: false,
    include: ["src/**/*.test.{ts,tsx}"],
  },
});
