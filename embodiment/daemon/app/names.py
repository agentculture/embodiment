"""embodiment.daemon.app.names, split out of :mod:`embodiment.daemon.app`.

The daemon app's own names: its source and route, the close budget's shares and
the env names :func:`~embodiment.daemon.app.main` reads, the recall and Access modes.
"""

from __future__ import annotations

import math

from embodiment import memory as memory_module
from embodiment.daemon import push_relay as push_relay_module
from embodiment.daemon.lifecycle import DEFAULT_SHUTDOWN_DEADLINE

#: The ``source`` every degradation this module records for itself carries.
APP_SOURCE = "app"

#: The gateway route :func:`http_complete` posts to. Unverified against a live
#: lobes instance — see the module docstring's "What is NOT here".
CHAT_ROUTE = "/v1/chat/completions"

#: The header that introduces the conversation window inside the system prompt.
#: The window is the only way prior turns can reach the model:
#: :func:`embodiment.turn.turn` takes exactly one utterance, verbatim, and the
#: verbatim invariant forbids splicing anything into it.
WINDOW_HEADER = "השיחה עד כה:"

#: Cap on any reason string this module records. A **judgement call**, matched
#: to the cap the sibling modules already use for the same field.
MAX_REASON_CHARS = 300

#: How many DISTINCT degradation codes :meth:`DaemonApp.status` keeps a count
#: for. A **judgement call**: this module's own vocabulary is 20 codes and the
#: sibling vocabularies it folds are fixed too, so 128 is generous headroom
#: while still bounding memory against a sub-module that invents codes.
MAX_DEGRADATION_CODES = 128

#: The share of the ears' shutdown slice that may be spent waiting for the
#: ears thread to publish its event loop. A **judgement call**: the loop is
#: created on the thread's first statement, so this only ever covers thread
#: start-up, and a quarter of the slice leaves three quarters for the close
#: and the join themselves.
_EARS_LOOP_WAIT_SHARE = 0.25

#: The share of the ears' shutdown slice handed to the CLIENT's own ``close``
#: — and therefore the quantity this module's wait is derived from, never the
#: other way round. A **judgement call**: half, so the join afterwards still
#: has half a slice to see the thread finish.
_EARS_CLOSE_WAIT_SHARE = 0.5

#: How WIDE the ears step is, as a share of the shutdown budget. Named
#: because two places must agree on it: the step itself, and the bound the ear
#: is handed. It became a width rather than a position when the summary moved
#: to the front (``d9``) — the ear's own bound is derived from how much time
#: the step has, never from where in the close it happens to sit.
_EARS_STEP_FRACTION = 0.18

#: Where the ears step ENDS in the budget, after the summary and the endpoint.
_EARS_STEP_END = 0.81

#: The share of the close budget the end-of-session SUMMARY is allowed, and
#: it runs FIRST (decision 19 / ``d9``). At the new 4.0 s watchdog this is
#: 4.0 x 0.8 x 0.55 = 1.76 s for a step that used to be scheduled inside
#: ~0.24 s, and every step after it still gets more absolute time than it had
#: before, because the budget itself doubled. The summary is a model call and the
#: only step whose work cannot be resumed later — an ear, a voice, a server
#: and a bus all close again on the next stop, but the conversation that was
#: never summarised is gone. Running it last meant it ran with whatever the
#: other six steps left, which on a 2 s watchdog was ~0.24 s and a recorded
#: ``session-summary-timeout``. It is safe first because ``_stopping`` is set
#: before any step, so no new turn can start while it runs.
_SUMMARY_STEP_FRACTION = 0.55

#: The share of the RUNNER's watchdog bound that the app's whole close gets.
#: The watchdog (:data:`embodiment.daemon.lifecycle.DEFAULT_SHUTDOWN_DEADLINE`)
#: is the one clock; every step share in :meth:`DaemonApp.close` is a
#: fraction of the budget derived here, so the last step (the bus, at 1.0)
#: is scheduled strictly before the watchdog fires and the summary and the
#: memory close — the two that used to sit past it — land inside it. A
#: **judgement call**: a fifth left over covers the runner's own bookkeeping
#: after ``run`` returns (``shutdown``, the ledger, the pidfile) and the
#: ``_bounded`` join granularity, on this rig measured well under 50 ms.
APP_CLOSE_SHARE = 0.8


def close_budget_for(runner_deadline: object) -> float:
    """The app's close budget, derived from the runner's watchdog bound.

    Strictly below *runner_deadline* for any positive value; a value that is
    not a positive number degrades to the runner's default rather than to a
    budget nothing else agrees with. Never raises.
    """
    try:
        bound = float(runner_deadline)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        bound = float(DEFAULT_SHUTDOWN_DEADLINE)
    if not (math.isfinite(bound) and bound > 0):
        bound = float(DEFAULT_SHUTDOWN_DEADLINE)
    return max(0.05, bound * APP_CLOSE_SHARE)


#: How the ``start`` verb hands its HTTP flags to the daemon CHILD: ``start``
#: re-execs a fresh interpreter, so a flag parsed in the CLI reaches
#: :func:`main` only through the environment.
ENV_HTTP_BIND = "EMBODIMENT_HTTP_BIND"
ENV_BIND_PUBLIC = "EMBODIMENT_BIND_PUBLIC"
#: Comma-separated.
ENV_ALLOWED_HOSTS = "EMBODIMENT_ALLOWED_HOSTS"
#: The ONE hostname the guard treats as public: a request whose ``Host`` is
#: this name must carry a Cloudflare Access assertion, and the shipped
#: verifier refuses every one (``http-access-verifier-missing``). Unset, no
#: Host is public and nothing is asked — which is what a default install is.
#: This is how ``--public-hostname`` reaches :class:`GuardConfig`; before it
#: existed the documented refusal was unreachable (review finding 3).
ENV_PUBLIC_HOSTNAME = push_relay_module.ENV_PUBLIC_HOSTNAME
#: The recall mode, by name: ``semantic`` (the default — cached-vector recall
#: through the ``gemma2-embed`` role, t12) or ``keyword`` (the one-flag
#: rollback to keyword recall plus the d5 exact-substring fallback). Nothing
#: else is accepted: eidetic's own ``approximate``/``hybrid`` re-embed every
#: candidate per recall (s47) and are never asked for from here.
ENV_RECALL_MODE = "EMBODIMENT_RECALL_MODE"
#: The speech-to-speech role, by NAME, for the chat page's (disabled) button.
#: Never inferred from a model name; unset means no such role is configured.
#: Turning speech-to-speech on is not in this cycle — the name is reported only.
ENV_S2S_ROLE = "EMBODIMENT_S2S_ROLE"
#: The configured speaker's role, by NAME (owner decision, 0.28.1): the role a
#: built-in-persona conversation with no chosen role asks, typed and spoken, the one role
#: a spoken turn asks without a measured voice latency, and the session summary's role.
#: Unset or empty: :data:`DEFAULT_SPEAKER_ROLE`, byte for byte what ran before. A value
#: that is not a role name is not used: the speaker stays the default and
#: ``status()["models"]["speaker"]["valid"]`` reads false. Never checked against the
#: gateway at start: an unserved speaker fails its turns as an unserved role does.
ENV_SPEAKER_ROLE = "EMBODIMENT_SPEAKER_ROLE"
#: The configured speaker when :data:`ENV_SPEAKER_ROLE` is unset, empty or invalid.
DEFAULT_SPEAKER_ROLE = "senses"
#: ``1`` opens the room ear when the daemon starts (the old hot mic on start).
#: Unset or ``0``, the default: live voice is OFF until the page's Live button
#: (``POST /api/voice/start``) opts in; ``/api/voice/stop`` turns it off again
#: and it can be re-enabled any time (operator, 2026-10-24; deviation d6).
ENV_LISTEN_ON_START = "EMBODIMENT_LISTEN_ON_START"

#: The two recall modes this daemon will ask memory for.
RECALL_MODE_SEMANTIC = memory_module.SEMANTIC_MODE
RECALL_MODE_KEYWORD = memory_module.FAST_MODE
RECALL_MODES = (RECALL_MODE_SEMANTIC, RECALL_MODE_KEYWORD)

#: What ``status()["access"]["mode"]`` can say. ``off``: the Access env is
#: unset and the guard is byte-identical to before t7. ``on``: a verifier is
#: injected. ``incomplete``: the env is partial or malformed, and the injected
#: verifier refuses every assertion (recorded at start). Never the team
#: domain, the audience or an email.
ACCESS_MODE_OFF = "off"
ACCESS_MODE_ON = "on"
ACCESS_MODE_INCOMPLETE = "incomplete"
