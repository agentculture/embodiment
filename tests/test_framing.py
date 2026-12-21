"""Tests for :mod:`embodiment.framing` — role-framed prompt composition (task t12).

Five properties, and the first one is the whole point:

1. **Absent identity cannot diverge.** Not "does not diverge today" — *cannot*.
   Every framer returns the caller's own object when no identity is configured
   (``is``, not ``==``), and the module is read by AST to prove there is exactly
   one gate and exactly one pass-through, with no prose reachable past them.
2. **The golden is taken against the real seams**, not against this file: a real
   :func:`embodiment.loop.run`, a real :class:`embodiment.muse.MuseLoop` and a
   real :class:`embodiment.presence_engine.PresenceEngine` are driven with the
   unconfigured composition and byte-compared to the same drive with no framing
   argument at all.
3. **Framing renames the speaker, never the authority.** Two full loop drives —
   identity off and on — with the same hooks, the same executor and the same
   scripted model produce identical tool routing, identical hook decisions
   (including a ``deny`` and a ``rewrite``) and identical results; the only
   difference anywhere is message 0, and removing the framing block from it
   yields the unframed prompt byte for byte.
4. **Role-specific authority.** Cortex framing reaches the top-level acting loop
   and nothing else — a typed subagent composed inside a running drive never
   carries it. The muse always receives the authority boundary, reused from
   :data:`embodiment.muse.MUSE_AUTHORITY` rather than restated.
5. **A museless run claims no second mind, and nothing here ever claims a
   senses lobe** (confirmed claim ``c30``: embodiment ships one actor loop).
"""

from __future__ import annotations

import ast
from typing import Any, Optional

import pytest

from embodiment import framing as framing_mod
from embodiment import loop as loop_mod
from embodiment.contract import ContextPacket, ModelResponse
from embodiment.framing import (
    CORTEX_MARKER,
    DEFAULT_SPEAKER,
    ROLE_CORTEX,
    ROLE_MUSE,
    ROLE_SUBAGENT,
    ROLES,
    Framing,
    block_for,
    frame_cortex,
    frame_muse,
    frame_subagent,
    is_configured,
    speaker_label,
    unframe,
)
from embodiment.loop import DECISION_DENY, DECISION_REWRITE, run
from embodiment.presence_engine import (
    SOURCE_CORTEX,
    SOURCE_MUSE,
    SOURCE_OPERATOR,
    SOURCE_PACKET,
    MuseComment,
    PresenceEngine,
    PresenceIO,
)
from tests._framing_support import (
    _BASE,
    _BASES,
    _IDENTITY,
    _SUB_BASE,
    Recorder,
    SpawningExecutor,
    _body_without_docstring,
    _call,
    _docstring_nodes,
    _drive,
    _functions,
    _identifiers,
    _module_ast,
    _presence_lines,
    _task,
    _timeless,
)

# ── 1. the absent-identity path cannot diverge ────────────────────────────────


class TestAbsentIdentityIsPassThroughByConstruction:
    """No configured identity ⇒ the caller's own object comes back, untouched."""

    @pytest.mark.parametrize("base", _BASES)
    @pytest.mark.parametrize("muse", [False, True])
    def test_cortex_returns_the_same_object(self, base: Optional[str], muse: bool) -> None:
        assert frame_cortex(base, identity=None, muse=muse) is base

    @pytest.mark.parametrize("base", _BASES)
    def test_subagent_returns_the_same_object(self, base: Optional[str]) -> None:
        assert frame_subagent(base, identity=None) is base

    @pytest.mark.parametrize("base", _BASES)
    def test_muse_returns_the_same_object(self, base: Optional[str]) -> None:
        assert frame_muse(base, identity=None) is base

    @pytest.mark.parametrize("role", ROLES)
    @pytest.mark.parametrize("base", _BASES)
    def test_unframe_returns_the_same_object(self, role: str, base: Optional[str]) -> None:
        assert unframe(base, role=role, identity=None) is base

    @pytest.mark.parametrize("blank", [None, "", "   ", "\n\t "])
    @pytest.mark.parametrize("role", ROLES)
    def test_a_blank_identity_is_no_identity(self, blank: Optional[str], role: str) -> None:
        assert block_for(role, identity=blank) is None
        assert is_configured(blank) is False

    def test_the_speaker_label_is_the_engine_default_object(self) -> None:
        # Not merely equal: the SAME object the pump already defaults to, so the
        # unconfigured label cannot drift away from the engine's own.
        assert speaker_label(None) is DEFAULT_SPEAKER
        assert DEFAULT_SPEAKER is framing_mod.DEFAULT_SPEAKER

    @pytest.mark.parametrize("role", ROLES)
    def test_no_block_is_composed_without_an_identity(self, role: str) -> None:
        assert block_for(role, identity=None) is None
        assert block_for(role, identity=None, muse=True) is None

    def test_an_empty_base_is_never_replaced_by_a_block(self) -> None:
        # Framing composes what the host supplies; it never fabricates a base and
        # never silently supersedes a downstream default (the loop's own system
        # prompt applies exactly when the host passes nothing).
        assert frame_cortex(None, identity=_IDENTITY) is None
        assert frame_cortex("", identity=_IDENTITY) == ""
        assert frame_subagent(None, identity=_IDENTITY) is None
        assert frame_muse(None, identity=_IDENTITY) is None


class TestPassThroughIsStructural:
    """The AST read: there is one gate, one pass-through, and no prose past them."""

    def test_the_identity_gate_is_the_first_thing_the_composer_does(self) -> None:
        fn = _functions(_module_ast())["_block_for"]
        body = _body_without_docstring(fn)
        assign, guard = body[0], body[1]
        assert isinstance(assign, ast.Assign), "the identity must be normalized first"
        assert isinstance(assign.targets[0], ast.Name)
        assert isinstance(guard, ast.If), "the normalized identity must be gated next"
        assert len(guard.body) == 1
        assert isinstance(guard.body[0], ast.Return)
        returned = guard.body[0].value
        assert isinstance(returned, ast.Constant)
        assert returned.value is None

    def test_the_composer_hands_the_base_back_by_name(self) -> None:
        fn = _functions(_module_ast())["_compose"]
        body = _body_without_docstring(fn)
        guards = [s for s in body if isinstance(s, ast.If)]
        assert guards, "_compose must guard before it composes"
        for guard in guards:
            assert len(guard.body) == 1
            ret = guard.body[0]
            assert isinstance(ret, ast.Return)
            # A bare Name — not a call, not an f-string, not a concatenation.
            assert isinstance(ret.value, ast.Name)
            assert ret.value.id == "base"

    def test_every_public_framer_is_a_single_delegating_return(self) -> None:
        tree = _module_ast()
        functions = _functions(tree)
        known = set(functions)
        for name in ("frame_cortex", "frame_subagent", "frame_muse", "unframe", "block_for"):
            body = _body_without_docstring(functions[name])
            assert len(body) == 1, f"{name} must do nothing but delegate"
            stmt = body[0]
            assert isinstance(stmt, ast.Return)
            assert isinstance(stmt.value, ast.Call)
            callee = stmt.value.func
            assert isinstance(callee, ast.Name)
            assert callee.id in known

    def test_no_function_can_build_prose(self) -> None:
        # Every word of framing text is a module-level constant, so no code path
        # — gated or not — can assemble a different one.
        tree = _module_ast()
        skip = _docstring_nodes(tree)
        for name, fn in _functions(tree).items():
            for node in ast.walk(fn):
                assert not isinstance(node, ast.JoinedStr), f"{name} builds an f-string"
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    if id(node) in skip:
                        continue
                    assert len(node.value) <= 8, f"{name} carries prose: {node.value!r}"


# ── 2. the golden, taken against the real seams ───────────────────────────────


class TestGoldenAgainstTheRealSeams:
    """Byte-equality with the pre-identity output, measured on the actual seams."""

    def test_the_loop_transcript_is_byte_identical(self) -> None:
        plain = _drive(None)[0]
        framed = _drive(frame_cortex(None, identity=None))[0]
        assert framed.transcripts == plain.transcripts

    def test_the_loops_own_default_system_prompt_survives(self) -> None:
        complete = _drive(frame_cortex(None, identity=None))[0]
        assert complete.first_system == loop_mod._DEFAULT_SYSTEM

    def test_a_host_supplied_prompt_reaches_the_wire_unchanged(self) -> None:
        plain = _drive(_BASE)[0]
        framed = _drive(frame_cortex(_BASE, identity=None))[0]
        assert framed.first_system == _BASE
        assert framed.transcripts == plain.transcripts

    def test_the_presence_lines_are_byte_identical(self) -> None:
        assert _presence_lines(speaker=speaker_label(None)) == _presence_lines()


class TestResolutionIsTheSharedIdentitySeam:
    """Rule 1: reuse the resolved identity; never grow a parallel persona system."""

    def test_resolve_reads_culture_yaml_through_the_identity_module(self, tmp_path) -> None:
        (tmp_path / "culture.yaml").write_text("nick: Gwen\n", encoding="utf-8")
        resolved = Framing.resolve(tmp_path, user_home=tmp_path)
        assert resolved.identity == "Gwen"
        assert resolved.configured is True

    def test_an_unconfigured_repo_resolves_to_the_pass_through(self, tmp_path) -> None:
        resolved = Framing.resolve(tmp_path, user_home=tmp_path)
        assert resolved.identity is None
        assert resolved.cortex(_BASE) is _BASE

    def test_a_model_name_is_never_an_identity(self, tmp_path) -> None:
        (tmp_path / "culture.yaml").write_text(
            "agents:\n- backend: colleague\n  model: Qwen3.6-27B\n", encoding="utf-8"
        )
        resolved = Framing.resolve(tmp_path, user_home=tmp_path)
        assert resolved.identity is None
        assert resolved.cortex(_BASE) is _BASE

    def test_the_module_never_names_a_model_family(self) -> None:
        # The reference rig's model names appear nowhere in the CODE (docstrings
        # are documentation, not behaviour) — identity is configured, not parsed.
        tree = _module_ast()
        skip = _docstring_nodes(tree)
        literals = [
            node.value.lower()
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in skip
        ]
        haystack = " ".join(literals) + " " + " ".join(_identifiers(tree)).lower()
        for banned in ("gwen", "qwen", "gemma", "nvfp4", "27b", "31b", "12b", "model"):
            assert banned not in haystack, f"framing code mentions {banned!r}"


# ── 3. framing renames the speaker, never the authority ───────────────────────


class TestCompositionDiffLeavesAuthorityUntouched:
    """Identity on vs off: only message 0 differs, and only by an added block."""

    @staticmethod
    def _both() -> tuple[Any, Any]:
        return _drive(_BASE), _drive(frame_cortex(_BASE, identity=_IDENTITY))

    def test_tool_routing_is_identical(self) -> None:
        (_, off_exec, _, _), (_, on_exec, _, _) = self._both()
        assert on_exec.routed == off_exec.routed

    def test_hook_events_and_approval_decisions_are_identical(self) -> None:
        (_, _, off_hooks, off_out), (_, _, on_hooks, on_out) = self._both()
        assert on_hooks.seen == off_hooks.seen
        assert [f.to_dict() for f in on_out.hook_firings] == [
            f.to_dict() for f in off_out.hook_firings
        ]
        decisions = {f.decision for f in on_out.hook_firings}
        assert DECISION_DENY in decisions
        assert DECISION_REWRITE in decisions

    def test_the_result_is_identical(self) -> None:
        (_, _, _, off_out), (_, _, _, on_out) = self._both()
        assert on_out.exit_reason == off_out.exit_reason
        assert _timeless(on_out.result.to_dict()) == _timeless(off_out.result.to_dict())
        assert on_out.degradations == off_out.degradations

    def test_only_message_zero_differs_and_only_by_the_added_block(self) -> None:
        (off_complete, _, _, _), (on_complete, _, _, _) = self._both()
        assert len(on_complete.transcripts) == len(off_complete.transcripts)
        for on_turn, off_turn in zip(on_complete.transcripts, off_complete.transcripts):
            assert len(on_turn) == len(off_turn)
            assert on_turn[1:] == off_turn[1:], "framing touched a message it does not own"
            assert on_turn[0] != off_turn[0]
        block = block_for(ROLE_CORTEX, identity=_IDENTITY)
        assert on_complete.first_system.endswith(off_complete.first_system)
        assert on_complete.first_system == f"{block}\n\n{off_complete.first_system}"

    @pytest.mark.parametrize("base", [b for b in _BASES if b])
    @pytest.mark.parametrize("muse", [False, True])
    def test_unframing_recovers_the_base_byte_for_byte(self, base: str, muse: bool) -> None:
        framed = frame_cortex(base, identity=_IDENTITY, muse=muse)
        assert framed != base
        assert unframe(framed, role=ROLE_CORTEX, identity=_IDENTITY, muse=muse) == base

    @pytest.mark.parametrize("role", ROLES)
    def test_unframing_text_that_was_never_framed_changes_nothing(self, role: str) -> None:
        assert unframe(_BASE, role=role, identity=_IDENTITY) is _BASE

    @pytest.mark.parametrize("role", ROLES)
    @pytest.mark.parametrize("empty", [None, ""])
    def test_unframing_nothing_returns_nothing(self, role: str, empty: Optional[str]) -> None:
        # A configured identity does not conjure a base out of an empty input.
        assert unframe(empty, role=role, identity=_IDENTITY) is empty

    @pytest.mark.parametrize("muse", [False, True])
    def test_the_framing_object_unframes_what_it_framed(self, muse: bool) -> None:
        framing = Framing(identity=_IDENTITY, muse=muse)
        assert framing.unframe(framing.cortex(_BASE), ROLE_CORTEX) == _BASE
        assert framing.unframe(framing.subagent(_SUB_BASE), ROLE_SUBAGENT) == _SUB_BASE
        assert Framing().unframe(_BASE, ROLE_CORTEX) is _BASE

    def test_framing_never_touches_the_tool_surface_in_code(self) -> None:
        tree = _module_ast()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                module = getattr(node, "module", "") or ""
                names = [a.name for a in node.names]
                assert "loop" not in module.split("."), "framing must not import the loop"
                assert not any(n.startswith("colleague") for n in names)
                assert not module.startswith("colleague")
        used = _identifiers(tree)
        for banned in ("execute", "ToolCall", "ToolOutcome", "HookDecision", "run"):
            assert banned not in used, f"framing code references {banned!r}"

    def test_traces_still_name_the_contributing_role_not_the_identity(self) -> None:
        # Renaming the speaker must not rename the role a line actually came from.
        engine = PresenceEngine(
            io=PresenceIO(render=lambda line: None),
            speaker=speaker_label(_IDENTITY),
            muse=lambda boundary: MuseComment(text="a thought", guidance="try that"),
        )
        turns = engine.acknowledge(ContextPacket(original="go", ack="on it"))
        sources = {turn.source for turn in turns}
        assert sources <= {SOURCE_PACKET, SOURCE_MUSE, SOURCE_CORTEX, SOURCE_OPERATOR}
        assert _IDENTITY not in sources


# ── 4. role-specific authority ────────────────────────────────────────────────


class TestCortexFramingStaysOnTheTopLevelLoop:
    """Typed subagents are not "cortex" — structurally and in a running drive."""

    def test_the_subagent_block_carries_no_cortex_framing(self) -> None:
        cortex = block_for(ROLE_CORTEX, identity=_IDENTITY)
        subagent = block_for(ROLE_SUBAGENT, identity=_IDENTITY)
        assert CORTEX_MARKER in cortex
        assert CORTEX_MARKER not in subagent
        assert cortex not in subagent
        assert subagent not in cortex

    def test_the_muse_block_carries_no_cortex_framing(self) -> None:
        assert CORTEX_MARKER not in block_for(ROLE_MUSE, identity=_IDENTITY)

    def test_the_subagent_is_told_it_is_not_the_teammate(self) -> None:
        subagent = block_for(ROLE_SUBAGENT, identity=_IDENTITY)
        assert f"not {_IDENTITY}" in subagent
        assert "subagent" in subagent

    def test_a_spawned_subagent_never_receives_the_cortex_prompt(self) -> None:
        framing = Framing(identity=_IDENTITY)
        complete = Recorder(
            ModelResponse(content="", tool_calls=[_call("spawn", job="summarise")]),
            ModelResponse(content="", tool_calls=[_call("finish")]),
        )
        executor = SpawningExecutor(framing)
        run(
            complete,
            _task(),
            executor=executor,
            max_steps=6,
            system_prompt=framing.cortex(_BASE),
        )
        assert CORTEX_MARKER in complete.first_system
        assert executor.subagent_prompts, "the drive never delegated"
        for prompt in executor.subagent_prompts:
            assert CORTEX_MARKER not in prompt
            assert prompt.endswith(_SUB_BASE)

    def test_an_unconfigured_host_spawns_an_unframed_subagent(self) -> None:
        assert Framing().subagent(_SUB_BASE) is _SUB_BASE
