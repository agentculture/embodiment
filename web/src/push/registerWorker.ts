// push/registerWorker.ts
//
// Registers the service worker on every load and asks for an update whenever the page
// becomes visible (D5 t24). The 2026-12-13 probe found that a page which registers only when
// a button is tapped never checks for a new worker by being opened; and that the worker, sent
// with no-store and registered with updateViaCache "none", is replaced within seconds of one
// `registration.update()`.
export const WORKER_URL = "/sw.js";

export interface WorkerHost {
  serviceWorker?: Pick<ServiceWorkerContainer, "register">;
}

export type Registered =
  | { ok: true; registration: ServiceWorkerRegistration }
  | { ok: false; code: "no-service-worker" | "register-failed" };

/** Register the worker; wire the update on visibility. Never throws. */
export async function registerWorker(
  nav: WorkerHost = navigator,
  doc: Pick<Document, "addEventListener" | "removeEventListener" | "visibilityState"> = document,
): Promise<Registered & { stop: () => void }> {
  const noop = () => {};
  if (!nav.serviceWorker) return { ok: false, code: "no-service-worker", stop: noop };
  let registration: ServiceWorkerRegistration;
  try {
    registration = await nav.serviceWorker.register(WORKER_URL, { scope: "/", updateViaCache: "none" });
  } catch {
    return { ok: false, code: "register-failed", stop: noop };
  }
  const onVisible = () => {
    if (doc.visibilityState === "visible") registration.update().catch(() => {});
  };
  doc.addEventListener("visibilitychange", onVisible);
  return { ok: true, registration, stop: () => doc.removeEventListener("visibilitychange", onVisible) };
}
