"""embodiment.daemon.app — the daemon: ears → perception → memory → turn → voice.

Task ``t15`` of the ``realtime-embodiment-app`` plan. Everything the earlier
waves built exists in isolation; this module is the wiring, and nothing else.
It owns no transport, no audio device, no model client and no HTTP handler —
each of those is a *seam* it is handed, so every one of them can be faked
(which is how this module is tested; the live rig is ``t21``'s job).

What runs, and on which thread
------------------------------
* **The ears thread.** One daemon thread with its own asyncio loop, running
  :meth:`connect` and then the event stream of an ears-only realtime client
  (:mod:`embodiment.realtime.client`). Measured against the real array:
  ``session.created`` at 30 ms, end-of-speech to transcript median 161 ms and
  p90 209 ms, 0 dropped frames over 1971 frames. It never sends ``response.create`` —
  this daemon runs the turn itself, because memory (and later vision and
  tools) must reach the prompt. The thread does no work beyond classifying an
  event: a transcription is *queued*, never answered inline, so a slow turn
  cannot make the ear deaf.
* **The turn thread.** One daemon thread draining that bounded queue and
  running :meth:`DaemonApp.run_turn` — perception, recall, the model, the
  voice — one turn at a time.
* **The caller's thread.** :meth:`DaemonApp.run` blocks on the host's
  ``stop_event`` and, every ``poll_interval_s``, calls :meth:`DaemonApp.pump`:
  the bus's heartbeat/broker clock plus the drain of the played-audio feature
  frames the voice has traced since the last tick.
* **The endpoint's own capture thread** calls the frame callback this module
  installs. That callback is bound to the *generation* of the ear that was
  attached when capture started, so a displaced ear's late frame is dropped
  and counted rather than mixed into the live session (see "one ear").

What t16 (gwen-remembers-recordings) added
-------------------------------------------
* **Recall is off the voice turn's critical path.** The turn thread no longer
  waits on memory: :class:`~embodiment.daemon.recall_events.BackgroundRecall`
  starts the recall on its own job and asks for the reply at once. A memory
  that lands before the first sentence regenerates the reply with it; one that
  lands mid-reply regenerates only the unspoken remainder; one that lands after
  is at most one follow-up — OFF until t18 measures the window and threshold.
  The voice is handed ONE sentence at a time, so the dashboard's ``reply``
  events now arrive per sentence.
* **Typed turns** (the chat page, a transcribed clip) run the same
  orchestration with no speaker: :class:`~embodiment.daemon.text_turns.TextTurns`
  joins the same session; a late memory becomes one later ``reply`` event
  carrying the typed turn's ``turn_serial`` — never audio.
* **The drain worker thread.** :meth:`DaemonApp.pump` only kicks it; it runs
  one bounded :meth:`~embodiment.daemon.drain.Drain.drain_once` per kick and
  forwards the embedder's, the vector cache's and memory's own degradation
  lists to the ledger. Closed with a share BEFORE memory, after the summary.
* **Access.** :func:`main` reads the Access env (team domain, audience, email
  allow-list) and injects the verifier into the guard; status says only
  ``off`` / ``on`` / ``incomplete``.

One ear, and the handover is said out loud
------------------------------------------
Exactly one :class:`~embodiment.audio.endpoint.AudioEndpoint` is attached at
any moment — lobes has not validated concurrent realtime sessions, so two ears
would not merely be untidy, they would be two sessions. A second
:meth:`DaemonApp.attach_ear` either **pre-empts** (detach the first, attach the
second) or is **refused**, chosen by :attr:`AppConfig.preempt_ear`, and either
way it publishes exactly ONE ``state`` event naming both ears and appends one
ledger record (:data:`APP_EAR_PREEMPTED` / :data:`APP_EAR_REFUSED`). The whole
attach runs under one lock and the previous ear is fully torn down — capture
stopped, voice closed, endpoint detached and closed — before the new one is
installed, so there is never a moment with two live capture callbacks.

Hot mic on attach, mute in the capture path
-------------------------------------------
Attaching an ear starts capture immediately (``CLAUDE.md``: "Hot mic on
``start``, always visible, always mutable") and publishes a ``mic`` event
saying so. :meth:`DaemonApp.set_mute` calls the endpoint's own ``mute``, which
each endpoint enforces *before encode* in its capture path — never in a UI —
and publishes the new state.

Reaching the dashboard from another device
-------------------------------------------
:data:`ENV_HTTP_BIND`, :data:`ENV_BIND_PUBLIC` and :data:`ENV_ALLOWED_HOSTS`
(and the ``--http-bind`` / ``--bind-public`` / ``--allowed-host`` flags that
set them) move the dashboard off loopback. One thing to know before doing it,
measured on the tailnet: **plain http on a non-localhost address cannot vouch
for the dashboard's cookie.** The event stream authenticates by cookie; the
guard vouches for a cookie only with an allow-listed ``Origin`` or
``Sec-Fetch-Site: same-origin``; a same-origin ``EventSource`` GET sends no
``Origin`` at all, and browsers send ``Sec-Fetch-*`` only to *secure contexts*
(https, or localhost). So over plain http to a tailnet address every stream
request is refused ``http-refused-cookie-without-origin`` — ten of them, in
the run that found this — and the dashboard works only on localhost or behind
TLS. Put TLS in front (``tailscale serve`` pointing at ``127.0.0.1:8823`` is
the cheapest way, and makes the page a secure context);
:meth:`DaemonApp.status` reports ``http.secure_context_required`` so a host
can see when this applies rather than discovering it as ten refusals.

Clients are information, never input
------------------------------------
:meth:`DaemonApp.attach_client` / :meth:`DaemonApp.detach_client` maintain a
count that is published as a ``clients`` event and reported by
:meth:`DaemonApp.status`. Nothing on the turn or voice path reads it: the
daemon answers whether anyone is watching or not, and attaching a client
writes nothing to disk, touches no session, and leaves ``status()`` — minus
its own ``clients`` block — byte-identical.

Degrade, never raise; and never silently
----------------------------------------
No public method here raises for an environment problem. Every fault goes
through the ONE recording path, :meth:`DaemonApp._record`: it counts the code,
appends one ledger record (crash-durable, t4) and publishes one ``degradation``
bus event. A sub-module's own fault keeps that sub-module's own code
(``voice-tts-failed``, ``recall-deadline-exceeded``, ``turn-budget-exhausted``)
because that is the name a host would look for; codes this module invents for
its own faults are prefixed ``app-``. Exception text never becomes a reason:
:func:`embodiment.safe_reason.describe_exception` is the only renderer, so no
record, log line, event or status field can carry what was said, what the model
replied, a key, or an attacker's own string.

What is NOT here
----------------
No reconnect. A dropped realtime session is recorded and the daemon keeps
running deaf until it is restarted — reconnection is a policy with its own
clocks and is not in this task. No session rotation: one
:class:`~embodiment.session.Session` per daemon run, closed at shutdown. No
live dial: :func:`http_complete`'s wire shape is this module's best reading of
an OpenAI-compatible ``/v1/chat/completions`` on the lobes gateway and is
unverified against a running one (plan task ``t21``).
"""

from __future__ import annotations

# Re-exported: importers and tests reach these names through this module; the
# imports live in the app_reexports* modules (each lists what it binds in __all__).
from embodiment.daemon.app_all import APP_ALL
from embodiment.daemon.app_dx_arrivals import _ArrivalsMixin
from embodiment.daemon.app_dx_barge import _BargeMixin
from embodiment.daemon.app_dx_capture import _CaptureMixin
from embodiment.daemon.app_dx_chat import _ChatMixin
from embodiment.daemon.app_dx_dashboard import _DashboardMixin
from embodiment.daemon.app_dx_drain import _DrainMixin
from embodiment.daemon.app_dx_ears import _EarsMixin
from embodiment.daemon.app_dx_init import _InitMixin
from embodiment.daemon.app_dx_library import _LibraryMixin
from embodiment.daemon.app_dx_lifecycle import _LifecycleMixin
from embodiment.daemon.app_dx_memory_tools import _MemoryToolsMixin
from embodiment.daemon.app_dx_mesh import _MeshMixin
from embodiment.daemon.app_dx_mesh_reply import _MeshReplyMixin
from embodiment.daemon.app_dx_mesh_turn import _MeshTurnMixin
from embodiment.daemon.app_dx_models import _ModelsMixin
from embodiment.daemon.app_dx_personas import _PersonasMixin
from embodiment.daemon.app_dx_recall import _RecallMixin
from embodiment.daemon.app_dx_record import _RecordMixin
from embodiment.daemon.app_dx_roles import _RolesMixin
from embodiment.daemon.app_dx_routes import _RoutesMixin
from embodiment.daemon.app_dx_runs import _RunsMixin
from embodiment.daemon.app_dx_seams import _SeamsMixin
from embodiment.daemon.app_dx_settle import _SettleMixin
from embodiment.daemon.app_dx_setup import _SetupMixin
from embodiment.daemon.app_dx_status import _StatusMixin
from embodiment.daemon.app_dx_threads import _ThreadsMixin
from embodiment.daemon.app_dx_todos import _TodosMixin
from embodiment.daemon.app_dx_tools import _ToolsMixin
from embodiment.daemon.app_dx_turn import _TurnMixin
from embodiment.daemon.app_dx_typed import _TypedMixin
from embodiment.daemon.app_reexports import *  # noqa: F401,F403
from embodiment.daemon.app_reexports_app import *  # noqa: F401,F403
from embodiment.daemon.app_reexports_rest import *  # noqa: F401,F403

__all__ = list(APP_ALL)


class DaemonApp(
    _InitMixin,
    _SetupMixin,
    _RunsMixin,
    _ArrivalsMixin,
    _RecordMixin,
    _LifecycleMixin,
    _EarsMixin,
    _CaptureMixin,
    _TurnMixin,
    _SeamsMixin,
    _TypedMixin,
    _ChatMixin,
    _PersonasMixin,
    _RolesMixin,
    _ModelsMixin,
    _RoutesMixin,
    _ToolsMixin,
    _LibraryMixin,
    _SettleMixin,
    _MeshMixin,
    _MeshReplyMixin,
    _MeshTurnMixin,
    _TodosMixin,
    _DrainMixin,
    _MemoryToolsMixin,
    _RecallMixin,
    _ThreadsMixin,
    _BargeMixin,
    _DashboardMixin,
    _StatusMixin,
):
    """The wiring: one ear, one turn at a time, everything published."""
