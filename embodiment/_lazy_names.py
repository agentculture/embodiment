"""Curated public name -> owning submodule, the data behind the package's lazy names."""

from __future__ import annotations

#: Curated public name → owning submodule. Deliberately a *curation*, not a
#: dump: the ~130 names these modules export between them stay reachable on the
#: modules themselves. ``PresenceSink`` resolves from ``presence_engine``, which
#: owns the presence contract; ``loop`` re-declares a structurally identical
#: protocol so the dependency runs one way (presence consumes the loop, never
#: the reverse), and structural typing makes the two interchangeable.
_LAZY_NAMES = {
    # ── the loop ──────────────────────────────────────────────────────────
    "run": "loop",
    "LoopOutcome": "loop",
    "LoopAborted": "loop",
    "LoopControls": "loop",
    "CompleteFn": "loop",
    "EXIT_FINISHED": "loop",
    "EXIT_STOPPED": "loop",
    "EXIT_BUDGET": "loop",
    # ── the tool seam (a host must supply one) ────────────────────────────
    "ToolExecutor": "loop",
    "ToolOutcome": "loop",
    "ToolError": "loop",
    "UnknownToolError": "loop",
    # ── hooks: only pre_tool is control-bearing ───────────────────────────
    "HookFn": "loop",
    "HookEvent": "loop",
    "HookDecision": "loop",
    "HookFiring": "loop",
    "HOOK_EVENTS": "loop",
    "CONTROL_BEARING_EVENTS": "loop",
    "DECISION_ALLOW": "loop",
    "DECISION_DENY": "loop",
    "DECISION_REWRITE": "loop",
    "DECISION_OBSERVE": "loop",
    # ── observability; every degradation is host-visible (C3) ─────────────
    "LoopEvent": "loop",
    "LoopDegradation": "loop",
    "ObserverFn": "loop",
    "ProgressFn": "loop",
    "OperatorInboxFn": "loop",
    # ── continuity seam (the adapter's own verbs stay on the module) ──────
    "ContinuityFn": "loop",
    "Boundary": "loop",
    "BOUNDARY_ACTION": "loop",
    "BOUNDARY_COMPLETION": "loop",
    "BOUNDARY_MEMORY": "loop",
    # ── presence ──────────────────────────────────────────────────────────
    "PresenceEngine": "presence_engine",
    "PresenceIO": "presence_engine",
    "PresenceSink": "presence_engine",
    "PresenceExecutor": "presence_engine",
    "PresenceTurn": "presence_engine",
    "build_presence_executor": "presence_engine",
    # The pump's advisory SEAM, which survives the muse's archival: it is a
    # structural protocol owned by `presence_engine`, satisfied by anything
    # with the drain shape, and it never imported `muse` in the first place.
    # The name is historical; the archived lane is `embodiment.muse`.
    "MuseSeam": "presence_engine",
    # t7's original synchronous callable. Still accepted and adapted onto the
    # drain shape internally, so a host written against it keeps working.
    "MusePullSeam": "presence_engine",
    "MuseComment": "presence_engine",
    "BoundaryContext": "presence_engine",
    "DEFAULT_SPEAKER": "presence_engine",
    # ── strategic scope: the strategist tier's protocol shapes ────────────
    # What the strategist and the worker exchange. Read the directive's field
    # list as an exclusion as much as an inclusion: no `tool`, no `arguments`,
    # no `command`, no `approve` — a directive can only ever carry scope, and
    # `FORBIDDEN_DIRECTIVE_KEYS` is the ban made checkable. The `DEGRADED_*` /
    # `DROPPED_*` codes stay on their modules, as every other lane's do: they
    # collide across lanes by design and `ledger.known_codes()` is the surface
    # for reading them.
    # The strategist's own THINKING tools, on the `MuseToolBench` precedent:
    # absent by default, wired explicitly by a host, never a default flip.
    # ── the governor: scope applied to one acting drive ───────────────────
    # `ScopeGovernor(strategist=None)` is byte-identical to `run()` — an
    # unarmed governor is the same composition an actor-only host gets by
    # never touching this lane at all.
    # ── the strategist's thread: the second place embodiment owns one ─────
    # Cited from the archived `muse_runner`, then owned outright (`d3`/`d4`).
    # ── the pad: a thinking lane's write-only working memory ──────────────
    # Built for the muse's bench (task t12) and still named for it, but the pad
    # itself is not archived: it reuses scratchpad's KINDS and schemas
    # unchanged, `finish` is the one declared omission, and it is a bench any
    # thinking lane can be handed. Not a memory: no recall surface reaches it
    # (claim c10). `MusePadCounts` carries the protocol-adherence counters the
    # pad validation reads. The BENCH TYPE it satisfies lives on the archived
    # `embodiment.muse`, which is why this module still imports it.
    # ── the muse's workspace: one command, in a container that reaches nothing ─
    # The second thing on that bench (task t13), and the first module here that
    # imports a sibling CLI's library surface at module scope (`headspace.api`,
    # the only supported one). No repo, no store, no network, and NO secrets
    # parameter at all — the leak path cannot be opened by configuration (c34).
    # NOTE — the muse lane used to be hoisted here (`ThreadedMuseRunner`,
    # `ThreadFactory`, `MuseDelivery` from `muse_runner`, and fifteen names
    # from `muse`). All eighteen were retired on 2026-08-03 with the archival:
    # see `ARCHIVED_SUBMODULES` above. They stay importable from
    # `embodiment.muse` / `embodiment.muse_runner` by name.
    # ── drones: authored once, then run on code plus tens of tokens ───────
    # The verbs (`create` / `evoke` / `catalog`) stay on the module — they read
    # far too generically at package level, the same reason continuity's
    # remember/recall are not hoisted. `from embodiment import drone` then
    # `drone.create(...)`. Only the SHAPES a host composes against are here.
    # `invoke` RETURNS a record for a failed run rather than raising, which is
    # the seam the evocation audit trail is built on.
    #
    # `DRONES_ENABLED_BY_DEFAULT` and `DroneOptIn` ARE hoisted, unlike the
    # verbs: drones ship opt-in and off (claim c25), and a governance guard has
    # to be able to assert that from the package surface without running one.
    # ── event emission (embodiment#4) — optional, absent by default ───────
    # embodiment produces; `events-cli` owns the envelope contract (c33).
    "EventEmitter": "events",
    "EventDegradation": "events",
    # ── one answer to "what went wrong?" ──────────────────────────────────
    # A reader over every lane's own degradation shape, not a replacement for
    # them: `read(loop=..., muse_runner=..., lifecycle=...)` folds six record
    # types into one stream and keeps each source record in `.original`.
    # ── the lived sequence: when to consider, remember, revisit ───────────
    # `ContinuityLifecycle` IS a `ContinuityFn` — inject it as `continuity=`.
    # The host names which tools are consequential; embodiment cannot know
    # that a kiosk's `send_message` matters and its `get_weather` does not.
    # ── Gwen framing: pure composition, absent identity ⇒ identical prompts ─
    "Framing": "framing",
    "frame_cortex": "framing",
    "frame_muse": "framing",
    "frame_subagent": "framing",
    "speaker_label": "framing",
    "unframe": "framing",
    "is_configured": "framing",
    "ROLE_CORTEX": "framing",
    "ROLE_MUSE": "framing",
    "ROLE_SUBAGENT": "framing",
    # ── host-composable senses prompt text (task t11, issue #63) ─────────
    # TEXT, never framing: no function here builds a prompt or reaches a
    # senses seat, so shipping this constant does not cross the
    # embodiment-frames-cortex-not-senses boundary (README, colleague#352,
    # claim c30) the way a `frame_senses()` function would. A host composes
    # `SENSES_GROUNDING` into its OWN senses prompt; embodiment never does.
    # REQUIRED, not advisory — measured 0/16 vs 16/16, see the module.
    "SENSES_GROUNDING": "senses_text",
    # UNMEASURED, and hoisted anyway because it is text a host has to be able
    # to find beside the clause it composes with — not a capability claim. The
    # knowledge SEAM (`embodiment.knowledge`) stays unhoisted per t3's rule.
    "KNOWLEDGE_ATTRIBUTION": "senses_text",
    # ── presence policy (pure; no IO, no clock) ───────────────────────────
    "UpdateCadence": "presence",
    "ClarifyPolicy": "presence",
    "should_update": "presence",
    "should_clarify": "presence",
    "cadence_from_env": "presence",
    "clarify_from_env": "presence",
    "is_go_word": "presence",
    # ── perception (the verbatim invariant) ───────────────────────────────
    "perceive": "perception",
    # ── the shapes every seam exchanges ───────────────────────────────────
    "Task": "contract",
    "TaskResult": "contract",
    "Step": "contract",
    "ContextPacket": "contract",
    "ModelResponse": "contract",
    "ToolCall": "contract",
    "WorkAborted": "contract",
    "OK": "contract",
    "ERROR": "contract",
    "INCOMPLETE": "contract",
    # ── identity (explicit configuration only, never inferred) ────────────
    "resolve_identity": "identity",
    # ── the recall bundle (raw memory material for the muse) ─────────────
    # ── the scratchpad (working memory a successor can resume from) ──────
    "PerceptionDegradation": "perception",
    # ── the subagent seam (delegation bounded by arithmetic) ──────────────
    "SubagentFn": "subagent",
    "SubagentCall": "subagent",
    "SubagentResult": "subagent",
    "SpawnRequest": "subagent",
    "SpawnRecord": "subagent",
    "NO_SPAWNS": "subagent",
    "SPAWN_GRANTED": "subagent",
    "SPAWN_REFUSED_ALLOWANCE": "subagent",
    "SPAWN_REFUSED_BUDGET": "subagent",
    "SPAWN_REFUSED_SEAM": "subagent",
    "SPAWN_FAILED": "subagent",
    "SPAWN_OUTCOMES": "subagent",
    "SPAWN_REFUSALS": "subagent",
}
