"""Web push to the operator's phone (D5, claims c50 and c85, obligation o11).

When the operator is away, an arrival that is not quiet causes one push to each subscribed
browser. The push carries **no content**: only the level and a count of what is waiting. The
page reads the arrival from Gwen after it opens, through the guard.

* :mod:`embodiment.push.keys` holds the VAPID signing key (one 0600 file);
* :mod:`embodiment.push.subscriptions` holds the subscriptions (one 0600 file);
* :mod:`embodiment.push.service` is the module's front: ``PushService.notify(level, count)``;
* :mod:`embodiment.push.sender` is the real sender (pywebpush, imported lazily).

Nothing here raises for a failure and nothing logs an endpoint, a key or a payload.
"""
