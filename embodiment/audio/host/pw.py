"""The pipewire node lookups of the host endpoint (pure functions over a ``pw-dump``).

Moved out of :mod:`embodiment.audio.host` (which re-exports every name here) to keep that
module under the line cap; the parts of its design record
that describe this code follow.

Round 7 (BLOCKER) — a pipewire target must be a NODE NAME, verified, never trusted
----------------------------------------------------------------------------------
An operator listening in the room found Gwen's reply coming out of the HDMI
MONITOR, not the reSpeaker — the array's hardware AEC never saw the far-end
reference, her own voice re-entered the mic as speech, and the daemon's
barge-in cut her off mid-sentence. Cause: the pipewire backend was passing
the ALSA CARD INDEX (e.g. ``"1"``) as ``pw-play --target 1``/``pw-record
--target 1``. Pipewire's ``--target`` takes a node name or id, never an ALSA
index; an unresolvable target silently falls back to the DEFAULT sink/source
rather than erroring — on the affected box the default sink was the HDMI, not
the array. This module now:

1. **Resolves BOTH the sink and the source by NAME**, never a card index —
   :meth:`HostEndpoint._resolve_pipewire_targets` parses ``pw-dump`` (JSON;
   :func:`_pw_find_device_node` matches a node's ``node.name`` /
   ``node.description`` / ``device.serial`` / ``alsa.card`` against a needle
   — the fixed default ``"XVF3800"``, or the operator's own configured
   substring/serial when ``device`` is given EXPLICITLY). An auto-detected
   ALSA card number is NEVER used as that needle even though ``device`` is
   also used for the alsa backend's ``plughw:<card>,0`` — a bare digit like
   ``"1"`` is a dangerously loose pipewire name substring (measured: it
   matched ``...pci-0000_00_01.0-hdmi...`` by accident in this task's own
   tests). The same-device rule from earlier rounds stays: a sink and source
   that resolve to different pipewire ``device.id``s is
   :data:`DEGRADED_DEVICE_UNRESOLVED`, exactly like an ambiguous name match.
2. **Verifies, does not trust.** After a capture/playback subprocess starts,
   :meth:`HostEndpoint._verify_pipewire_link` re-reads ``pw-dump`` (bounded
   retries, :data:`_PW_VERIFY_TOTAL_S`, since pipewire's own routing takes a
   moment), finds the Stream node OUR child created
   (:func:`_pw_find_stream_node` — see the round 9 section below for how
   this actually identifies OUR child, not just any pw-play/pw-record), and
   follows the Link (:func:`_pw_link_target_id`) to confirm it landed on the
   resolved node — never assumed from the ``--target`` argument alone. A
   mismatch is :data:`DEGRADED_DEVICE_MISMATCH` (a NAMED, COUNTED degradation
   — the node name itself is never put in a reason string), exposed as
   ``status()['playback_target_verified']``/``['capture_target_verified']``.
   A playback mismatch is NOT left running:
   :meth:`HostEndpoint._handle_playback_mismatch` SIGKILLs the wrongly-routed
   stream at once, the same discipline as a barge-in — audio must never keep
   flowing to a device this module could not confirm.
3. **``pw-dump`` missing or unparsable degrades to the ``alsa`` backend**
   (``plughw:`` is unambiguous — no name resolution needed) when ``arecord``/
   ``aplay`` are available, recorded as one event
   (:data:`DEGRADED_PIPEWIRE_UNAVAILABLE`); with no alsa fallback either,
   that becomes a construction-time fault. This module never guesses at an
   unverifiable pipewire target.

Round 9 — identifying OUR child's stream node, not just A pw-play's
--------------------------------------------------------------------------
Round 7's own fallback for "which Stream node is OUR subprocess" matched by
``application.name in {"pw-play", "pw-record"}`` whenever ``pw-dump`` set no
``application.process.id`` on the node itself — which the third review
measured as the PRODUCTION path on this box, not a rare fallback: a bare
``pw-play`` here sets neither pid field on its own Stream node. That name
match returns the FIRST such node, so with two ``pw-play`` processes running
at once (this project's OWN acoustic self-test plays a clip through a second
``pw-play`` on the HDMI sink while a reply is live on the array) it could
silently confirm the WRONG stream and report ``verified=True`` either way —
the hazard round 7 exists to catch, reintroduced by round 7's own fallback.

The pid is one hop further, not absent: measured live, the Stream node's
``client.id`` names a ``PipeWire:Interface:Client`` object, and THAT object
carries ``pipewire.sec.pid``/``application.process.id`` — pipewire's own
connection-layer pid, not client-declared metadata. :func:`_pw_client_pids`
reads it; :func:`_pw_find_stream_node` now resolves, in order: (1) the
node's own ``application.process.id`` when a pipewire build does set it, (2)
the node's ``client.id`` through :func:`_pw_client_pids` — the path actually
exercised on this box — and only then (3) a name match, and ONLY when it
yields EXACTLY ONE un-pid-resolved candidate. More than one is
``ambiguous=True``: :meth:`HostEndpoint._verify_pipewire_link` counts it
(``playback_target_ambiguous_count``/``capture_target_ambiguous_count``,
direction-tagged) and treats it exactly like "not yet found" — it can expire
into an honest ``verified=False``, never a ``True`` built on a guess.

Round 10 — a name match must never fire on an UNSETTLED dump
--------------------------------------------------------------------------
The coordinator's own live probe broke round 9's fix, non-deterministically
— worse than round 7's bug, since it only failed 1 run in 3. Scenario: a
foreign ``pw-play`` (targeting the HDMI sink) already running when OUR
player spawns. Round 9's name match built its candidate pool from ALL
pw-play/pw-record nodes, including ones whose pid HAD resolved to something
other than ours — so on the very FIRST poll, before our own Stream node has
even appeared in ``pw-dump``'s output, the foreign node (already settled,
its own Client pid resolved and rejected) was the lone remaining "name
match" and was returned as ours; its link pointed at the HDMI sink, the
verifier returned a confident ``False`` (no retry — a definite answer), and
:meth:`HostEndpoint._handle_playback_mismatch` killed OUR player over a
stream that was never ours to begin with.

Two changes, both required, in :func:`_pw_find_stream_node` (see its own
docstring for the full resolution order): a node whose pid resolved — by
EITHER path — to something other than the pid being searched for is now
excluded from the name-match pool entirely, never merely de-prioritized; and
if the dump reports a resolvable pid on ANY ``PipeWire:Interface:Client``
object at all, a name match is refused outright in favour of "not yet
found" — a build/config that DOES attach Client pids will attach one to OUR
node too, once it appears, so an unsettled dump must never be read as "the
only remaining candidate must be ours." The name-match fallback is now only
for a build that reports NO pid anywhere in the dump, never for a race
against one that does.

"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# pipewire node resolution + link verification (round 7)
# ---------------------------------------------------------------------------

#: pipewire media.class values this module cares about.
_PW_SINK_CLASS = "Audio/Sink"


_PW_SOURCE_CLASS = "Audio/Source"


_PW_STREAM_OUTPUT_CLASS = "Stream/Output/Audio"  # a pw-play process


_PW_STREAM_INPUT_CLASS = "Stream/Input/Audio"  # a pw-record process


def _pw_nodes_by_class(dump: list[object], media_class: str) -> list[dict[str, object]]:
    """Every ``PipeWire:Interface:Node`` object in *dump* with the given ``media.class``."""
    found: list[dict[str, object]] = []
    for obj in dump:
        if not isinstance(obj, dict) or obj.get("type") != "PipeWire:Interface:Node":
            continue
        info = obj.get("info")
        props = info.get("props") if isinstance(info, dict) else None
        if not isinstance(props, dict):
            continue
        if props.get("media.class") == media_class:
            found.append({"id": obj.get("id"), "props": props})
    return found


def _pw_find_device_node(
    dump: list[object], needle: str, media_class: str
) -> dict[str, object] | None:
    """The Sink/Source node whose name/description/serial/alsa.card matches *needle*.

    Matched against ``node.name``, ``node.description``, ``device.serial``
    and ``alsa.card`` — the same broad match the round 3b addendum used for
    ALSA device names, now applied to pipewire's own node properties. The
    FIRST match wins; a needle that matches more than one node is a config
    problem the operator resolves by narrowing it, not something this
    function tries to disambiguate further.
    """
    needle_lower = needle.lower()
    for node in _pw_nodes_by_class(dump, media_class):
        props = node["props"]
        assert isinstance(props, dict)
        haystacks = (
            props.get("node.name"),
            props.get("node.description"),
            props.get("device.serial"),
            props.get("alsa.card"),
        )
        if any(needle_lower in str(h).lower() for h in haystacks if h):
            return {
                "id": node["id"],
                "name": props.get("node.name"),
                "device_id": props.get("device.id"),
            }
    return None


def _pw_client_pids(dump: list[object]) -> dict[object, int]:
    """``PipeWire:Interface:Client`` object id -> its OS pid (round 9 finding 1).

    Prefers ``pipewire.sec.pid`` — the value pipewire's OWN security layer
    attached to the connection, not client-declared metadata — falling back
    to ``application.process.id`` on the Client object when the former is
    absent. This is the pid a Stream Node's ``client.id`` resolves through:
    measured live on this box, a bare ``pw-play`` sets NEITHER pid field on
    its own Stream node, only on the Client object that owns it.
    """
    pids: dict[object, int] = {}
    for obj in dump:
        if not isinstance(obj, dict) or obj.get("type") != "PipeWire:Interface:Client":
            continue
        info = obj.get("info")
        props = info.get("props") if isinstance(info, dict) else None
        if not isinstance(props, dict):
            continue
        raw = props.get("pipewire.sec.pid")
        if raw is None:
            raw = props.get("application.process.id")
        try:
            if raw is not None:
                pids[obj.get("id")] = int(raw)
        except (TypeError, ValueError):
            continue
    return pids


def _pw_find_stream_node(
    dump: list[object], media_class: str, pid: int
) -> "tuple[dict[str, object] | None, bool]":
    """The Stream node OUR subprocess created — ``(node, ambiguous)``.

    Round 9 finding 1 (BLOCKER, superseding round 7's own fallback): a bare
    ``pw-play`` on this box sets NEITHER ``application.process.id`` NOR any
    other pid field on its own Stream node — round 7's fallback matched by
    ``application.name`` alone, and with two ``pw-play`` processes running at
    once (this project's own acoustic self-test plays a clip through a
    second ``pw-play`` on the HDMI sink while a reply is live on the array)
    that fallback could silently confirm the WRONG stream and report
    ``verified=True``. The pid IS discoverable, just one hop further: the
    Stream node's ``client.id`` names a ``PipeWire:Interface:Client`` object,
    and THAT object carries ``pipewire.sec.pid``/``application.process.id``
    (see :func:`_pw_client_pids`) — measured live and now the primary path.

    Round 10 (BLOCKER on round 9's own fix, found by the coordinator's live
    probe — non-deterministic, worse than round 9's own bug): the FIRST poll
    inside :meth:`HostEndpoint._verify_pipewire_link` can catch a dump where
    OUR node has not appeared yet but a FOREIGN pw-play's Client pid already
    has (measured: ours -> node 75 -> sink 48 arriving ~13 ms after spawn,
    alongside a foreign stream that was already settled). Round 9's own name
    match built its candidate list from ALL pw-play/pw-record nodes,
    including ones whose pid resolved to something OTHER than *pid* — so
    with our node absent, the foreign node became the lone "candidate" and
    was returned as ours. Two fixes, both required:

    1. A node whose pid resolved (either path) to a DIFFERENT pid is
       excluded from the name-match candidate pool entirely — it is a KNOWN
       stream that is definitively not ours, never a "maybe."
    2. If the dump reports a resolvable pid on ANY
       ``PipeWire:Interface:Client`` object at all, a name match is refused
       outright and this returns "not yet found" — on a build/config that
       DOES attach Client pids, OUR node will carry one too once it appears,
       so an unsettled dump (ours simply not up yet) must never be read as
       "the only candidate is the foreign one." The name-match fallback is
       for a build that reports NO pid anywhere, not for a race against one
       that does.

    Resolution order: (1) the node's own ``application.process.id``, when a
    pipewire build/config DOES set it; (2) the node's ``client.id`` resolved
    through :func:`_pw_client_pids`; (3) a name match, ONLY when the dump
    carries no resolvable Client pid anywhere AND it yields EXACTLY ONE
    candidate among nodes neither pid path resolved to a DIFFERENT pid —
    more than one is reported ``ambiguous=True`` with ``node=None``, never a
    guess. The caller must treat both ``ambiguous`` and a plain "not found"
    the same as "not yet found": neither is ever allowed to become
    ``verified=True``.
    """
    candidates = _pw_nodes_by_class(dump, media_class)
    client_pids = _pw_client_pids(dump)
    name_eligible: list[dict[str, object]] = []
    for node in candidates:
        props = node["props"]
        assert isinstance(props, dict)
        resolved_pid = _pw_stream_node_pid(props, client_pids)
        if resolved_pid == pid:
            return node, False
        if resolved_pid is not None:
            # Resolved to a DIFFERENT pid by either path: a KNOWN stream
            # that is definitively not ours — never eligible for a
            # name-match guess (round 10 finding).
            continue
        name_eligible.append(node)

    if client_pids:
        # Round 10: this dump reports a resolvable Client pid somewhere —
        # OUR node will carry one too once it shows up. An unsettled dump
        # (ours simply hasn't appeared yet) must read as "not yet found",
        # never as "the only remaining candidate must be ours."
        return None, False
    return _pw_lone_name_match(name_eligible)


def _pw_stream_node_pid(props: dict[str, object], client_pids: dict[object, int]) -> "int | None":
    """Resolution steps (1) and (2) of :func:`_pw_find_stream_node`: the node's
    own ``application.process.id`` when parseable, else its ``client.id``
    resolved through *client_pids*; ``None`` when neither path yields a pid."""
    raw_pid = props.get("application.process.id")
    if raw_pid is not None:
        try:
            return int(raw_pid)
        except (TypeError, ValueError):
            pass
    return client_pids.get(props.get("client.id"))


def _pw_lone_name_match(
    name_eligible: list[dict[str, object]],
) -> "tuple[dict[str, object] | None, bool]":
    """Resolution step (3) of :func:`_pw_find_stream_node`: EXACTLY ONE
    pw-play/pw-record among *name_eligible* is it; more than one is
    ``(None, ambiguous=True)``, never a guess; none is ``(None, False)``."""
    name_matches = [
        node
        for node in name_eligible
        if str(node["props"].get("application.name") or "") in ("pw-play", "pw-record")
    ]
    if len(name_matches) == 1:
        return name_matches[0], False
    if len(name_matches) > 1:
        return None, True
    return None, False


def _pw_link_target_id(dump: list[object], stream_node_id: object, *, as_output: bool) -> object:
    """What *stream_node_id* is linked to, via a ``PipeWire:Interface:Link`` object.

    ``as_output=True`` (playback): the stream is the link's OUTPUT side —
    returns what it feeds (the sink's node id). ``as_output=False``
    (capture): the stream is the link's INPUT side — returns what feeds it
    (the source's node id). ``None`` if no matching link exists (yet, or at
    all — a caller retries with a bounded budget rather than treating a
    single miss as final, since pipewire's own routing takes a moment).
    """
    for obj in dump:
        if not isinstance(obj, dict) or obj.get("type") != "PipeWire:Interface:Link":
            continue
        info = obj.get("info")
        if not isinstance(info, dict):
            continue
        out_id = info.get("output-node-id")
        in_id = info.get("input-node-id")
        if as_output and out_id == stream_node_id:
            return in_id
        if not as_output and in_id == stream_node_id:
            return out_id
    return None
