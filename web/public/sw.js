// Gwen's service worker (D5 t24): it shows a push as a level word and a count, nothing else,
// and it opens or focuses the page when the notification is tapped.
//
// A push carries only {"level", "count"} (embodiment/push/service.py: payload_for); the
// worker never fetches anything, from this origin or another: what a push is about is read
// by the page, through the guard, after it opens.
//
// VERSION is stamped by the build (web/scripts/worker-version.mjs): "<schema>.<8 hex of the
// sha256 of this file as written>". A release that changes this file changes the version, and
// the page asks for an update on every load and whenever it becomes visible. install calls
// skipWaiting and activate claims the open pages, so a new worker replaces the old one at
// once (the 2026-12-13 probe: one registration.update() replaced it in two seconds). The
// server sends this file with Cache-Control: no-store and the page registers it with
// updateViaCache "none".
"use strict";

const VERSION = "__WORKER_VERSION__";
const TITLE = "Gwen";
const TAG = "gwen-arrivals";
const ICON = "/icon-192.png";
const OPEN_PATH = "/";
const MAX_COUNT = 9999;
const LEVEL_WORDS = { normal: "Normal", urgent: "Urgent" };
const NOTHING_SPECIFIC = "Something is waiting";

/** The `{level, count}` a push carries, or null when it is not that shape. Never throws. */
function parsePush(text) {
  let value;
  try {
    value = JSON.parse(text);
  } catch (err) {
    return null;
  }
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const { level, count } = value;
  if (typeof level !== "string" || !Object.prototype.hasOwnProperty.call(LEVEL_WORDS, level)) return null;
  if (!Number.isInteger(count) || count < 1) return null;
  return { level, count: Math.min(count, MAX_COUNT) };
}

/** What to show for a push's text: the level word and the count, and never anything else.
 *  A push that is not that shape still shows one notification (a browser withdraws the
 *  subscription of a worker that shows none), saying only that something waits. */
function notificationFor(text) {
  const push = parsePush(text);
  const body = push ? `${LEVEL_WORDS[push.level]} · ${push.count} waiting` : NOTHING_SPECIFIC;
  return {
    title: TITLE,
    options: {
      body,
      tag: TAG,
      renotify: true,
      icon: ICON,
      data: { version: VERSION, path: OPEN_PATH },
    },
  };
}

/** Focus a window of this origin that is open, else open the page. */
async function focusOrOpen(clientsApi, origin, path) {
  const open = await clientsApi.matchAll({ type: "window", includeUncontrolled: true });
  const mine = open.find((c) => typeof c.url === "string" && c.url.startsWith(origin));
  if (mine && typeof mine.focus === "function") return mine.focus();
  return clientsApi.openWindow(path);
}

function onPush(event, scope) {
  let text = "";
  try {
    text = event.data ? event.data.text() : "";
  } catch (err) {
    text = "";
  }
  const { title, options } = notificationFor(text);
  event.waitUntil(scope.registration.showNotification(title, options));
}

function onClick(event, scope) {
  event.notification.close();
  event.waitUntil(focusOrOpen(scope.clients, scope.location.origin, OPEN_PATH));
}

function onMessage(event) {
  if (event.data && event.data.type === "version" && event.source) {
    event.source.postMessage({ type: "version", version: VERSION });
  }
}

function register(scope) {
  scope.addEventListener("install", (event) => event.waitUntil(scope.skipWaiting()));
  scope.addEventListener("activate", (event) => event.waitUntil(scope.clients.claim()));
  scope.addEventListener("push", (event) => onPush(event, scope));
  scope.addEventListener("notificationclick", (event) => onClick(event, scope));
  scope.addEventListener("message", onMessage);
}

if (typeof module !== "undefined" && module.exports) {
  // A test loads this file as plain text and calls these; a browser has no `module`.
  module.exports = { VERSION, parsePush, notificationFor, focusOrOpen, register };
} else {
  register(self);
}
