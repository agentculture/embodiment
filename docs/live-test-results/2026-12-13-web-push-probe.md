# Live probe: web push and a service worker on the operator's phone (2026-12-13)

Task `t2` of the D5 plan (culture-agents, `docs/plans/2026-12-12-d5-embodiment-integration.md`).
One run, n = 1 for each observation. It closes the two parked unknowns of the D5 spec about web
push (`v2`) and the worker behind the zone's proxy (`v3`), with the limits listed at the end.

**Result: a push reached the phone from a page added to the home screen, and a changed worker
replaced the old one when the page asked for an update.**

## What ran

- A throwaway page, worker and sender: `2026-12-13-web-push-probe-raw/` (`probe.py`, a standard
  library server; `index.html`; `sw.js`; `manifest.webmanifest`). It was its own process on
  loopback, not the always-on unit and not embodiment's daemon.
- `pywebpush` for the command only (`uv run --with pywebpush`), with a throwaway VAPID key made
  on first start and kept outside the repository, mode 0600. The key is not Gwen's and is not
  kept for her.
- The public side: an existing tunnel of the same zone, behind Cloudflare Access, borrowed with
  the operator's go. The example site that normally answers there was stopped for 25 minutes and
  started again afterwards. It was not Gwen's own hostname.
- The phone: an iPhone. The page reported iOS 18.7 in its user agent once it ran from the home
  screen.
- The payload of every push was a level, a count and the worker's version. No content.

## What was observed

| Step | Result |
| --- | --- |
| Page opened in the browser through Access, added to the home screen | Done by the operator; the server saw the page and the manifest fetched at 00:32:40, then again at 00:33:16 from the home screen copy |
| Permission asked from a tap, in the home screen copy | `granted` at 00:33:21 |
| Subscription | Made at 00:33:21; the endpoint is Apple's web push service |
| Push sent (twice, 00:33:26 and 00:33:45) | The push service answered 201 both times |
| Notification on the phone | **Seen by the operator:** "Gwen probe", "from Gwen probe", "1 waiting" |
| Worker changed on the server to version 2 (00:37:02) | The page, opened again at 00:43:41, came from the server as version 2 while the active worker was still version 1 |
| Update asked from the page (`registration.update()`, 00:44:01) | The phone fetched `sw.js` from the server at once; two seconds later the page read "worker version 2, page version 2" |

The server's own log of the run is `2026-12-13-web-push-probe-raw/log.ndjson` (user agents
shortened).

## What this says for the build (task `t12`)

- **Web push works for a page added to the home screen**, behind Access, with a VAPID subject
  that is the page's own origin. The subscription must be made from a tap, inside the home screen
  copy.
- **Updating the worker.** The worker was served with `Cache-Control: no-store`, registered with
  `updateViaCache: 'none'`, and it calls `skipWaiting` on install and `clients.claim` on
  activate. With those four, one `registration.update()` replaced the worker in two seconds.
  Every fetch of `sw.js` and of the page reached the server during the run: none was answered
  from the zone's cache.
- **The cache rule.** Gwen's own hostname already has a never-cache rule (since 2026-10-24,
  recorded in `CLAUDE.md`); the worker's file must stay under it. Whether the borrowed hostname
  has such a rule was not checked, so this run does not say what happens to a worker file on a
  hostname without one. The build should keep the worker under the never-cache rule and send
  `no-store` itself.
- **The page did not update the worker by opening.** The probe page registers the worker only
  when Allow is tapped, so opening it did not check for a new worker. Gwen's page should register
  on every load and ask for an update when it becomes visible.

## Not verified

- A push while the phone is locked for a long time, in a focus mode, or after a restart of the
  phone. A subscription that has expired or was removed (the 404 and 410 answers).
- Any phone or browser other than this one iPhone.
- Gwen's own hostname and her Access setup; the push sent by the daemon itself.
- A tap on the notification opening the right conversation.
- How long the push took to arrive: seen "within seconds" by the operator, not timed.
- The zone's cache behaviour on a hostname without a never-cache rule.
