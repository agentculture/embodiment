// The viewer's loader (D5 t23): one script from the page's own origin, loaded once, and tried
// again after a load that gave no viewer.
import { afterEach, describe, expect, it } from "vitest";
import { VIEWER_PATH, loadViewer, resetViewerLoad, type TumblerApi } from "./viewer";

const scripts = () => [...document.head.querySelectorAll<HTMLScriptElement>(`script[src="${VIEWER_PATH}"]`)];
const API = { mountStrip: () => ({}) } as unknown as TumblerApi;

describe("loadViewer", () => {
  afterEach(() => {
    scripts().forEach((s) => s.remove());
    delete window.EmbeddingsTumbler;
    resetViewerLoad();
  });

  it("adds one script for two callers and resolves both with the viewer", async () => {
    const first = loadViewer();
    const second = loadViewer();
    expect(scripts()).toHaveLength(1);
    window.EmbeddingsTumbler = API;
    scripts()[0].onload?.(new Event("load"));
    expect(await first).toBe(API);
    expect(await second).toBe(API);
  });

  it("tries again after a file that defined no viewer", async () => {
    const first = loadViewer();
    scripts()[0].onload?.(new Event("load"));
    expect(await first).toBeNull();
    expect(scripts()).toHaveLength(0);
    void loadViewer();
    expect(scripts()).toHaveLength(1);
  });

  it("tries again after a file that could not be loaded", async () => {
    const first = loadViewer();
    scripts()[0].onerror?.(new Event("error"));
    expect(await first).toBeNull();
    void loadViewer();
    expect(scripts()).toHaveLength(1);
  });
});
