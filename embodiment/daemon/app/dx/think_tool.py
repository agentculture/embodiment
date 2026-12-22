"""embodiment.daemon.app.dx.think_tool — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The think tool as one spoken turn's completion chain sees it, and the two status entries
(:mod:`embodiment.daemon.spoken_fillers` says what each switch does). Split out of
:mod:`embodiment.daemon.app.dx.fillers` to keep each file under 400 lines. Off, every method
here leaves the completion and its tool list untouched.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from typing import Any, Callable, Optional

from embodiment.daemon import spoken_fillers as fillers_module
from embodiment.daemon.app.codes import APP_BOOTSTRAP_DEGRADED
from embodiment.daemon.app.roles import APP_SPOKEN_THINKING_REFUSED
from embodiment.daemon.app.turns import _VoiceTurn
from embodiment.tools import BOUND_REGISTRY_ATTR, ToolRegistry, bind_tools

#: At most this many think-tool reasons are kept on one turn's row (audit only).
_REASONS_KEPT = 4


@dataclass
class _Chain:
    """One completion chain of a spoken turn: whether it thinks from its next step on."""

    turn: _VoiceTurn
    state: fillers_module.TurnFillers
    offer_think: bool
    think: bool = False


class _ThinkToolMixin:
    """DaemonApp: the think tool's completion chain, and the fillers' status entries."""

    def _think_tool_effective(self) -> bool:
        """The think tool is offered only with spoken thinking off (it turns thinking ON), and
        not once the gateway refused the thinking field (every step already thinks)."""
        config = self._config
        return config.spoken_think_tool and config.spoken_thinking_off and not self._refused()

    def _refused(self) -> bool:
        """Whether the gateway refused ``chat_template_kwargs`` since the daemon started."""
        with self._lock:
            return bool(self._degradation_counts.get(APP_SPOKEN_THINKING_REFUSED))

    # ── the completion chain: the tool round and the think tool ────────────

    def _fillers_chain(self, path: str, translation: Optional[Any]) -> Optional[_Chain]:
        """This completion's chain, on a spoken turn's own thread with either switch on."""
        turn = self._voice_turn_here() if path == "voice" else None
        state = turn.fillers if turn is not None else None
        if state is None:
            return None
        offer = self._think_tool_effective() and translation is None
        if offer and self._seam is None:
            self._record(
                APP_BOOTSTRAP_DEGRADED,
                "the seam is prebound; the think tool is not offered",
                once=True,
            )
            offer = False
        return _Chain(turn=turn, state=state, offer_think=offer)

    def _think_tools(
        self, chain: Optional[_Chain], bound: Callable[..., Any], tools: ToolRegistry
    ) -> tuple[Callable[..., Any], ToolRegistry]:
        """*bound* and *tools*, with the think tool added when the chain offers it."""
        if chain is None or not chain.offer_think:
            return bound, tools
        registry = ToolRegistry()
        for spec in tools.specs.values():
            registry.add(spec)
        registry.register(
            fillers_module.THINK_TOOL,
            fillers_module.THINK_TOOL_PARAMETERS,
            lambda **arguments: self._think_called(chain, arguments),
            description=fillers_module.THINK_TOOL_DESCRIPTION,
        )
        return bind_tools(self._think_seam(chain), registry), registry

    def _think_seam(self, chain: _Chain) -> Callable[..., Any]:
        """The seam, with the think tool left out of the wire tools once *chain* thinks (it
        has nothing left to turn on); every other tool is sent exactly as it was."""
        seam = self._seam

        def ask(messages: Any, tools: Any = None) -> Any:
            if chain.think and tools:
                kept = [t for t in tools if _wire_name(t) != fillers_module.THINK_TOOL]
                tools = kept or None
            return seam(messages, tools=tools)

        return ask

    def _think_called(self, chain: _Chain, arguments: dict[str, Any]) -> str:
        """The think tool ran: the rest of this chain thinks. The reason is kept, never used."""
        state = chain.state
        after_words = state.real_at is not None  # with the stream on, those words were spoken
        state.words_before_think += int(after_words)
        self._fillers.count_think(not state.thought, after_words)
        chain.think = state.thought = True
        reason = arguments.get("reason")
        if isinstance(reason, str) and reason.strip() and len(state.think_reasons) < _REASONS_KEPT:
            clean = self._redacted(reason.strip())
            state.think_reasons.append(clean[: fillers_module.MAX_REASON_CHARS])
        return fillers_module.THINK_TOOL_RESULT

    def _filler_complete(
        self, chain: Optional[_Chain], complete: Callable[..., Any]
    ) -> Callable[..., Any]:
        """*complete*, each step run thinking when the chain thinks, and a step that calls a
        tool followed by a filler (fillers on)."""
        if chain is None:
            return complete

        def step(messages: Any, *args: Any, **kwargs: Any) -> Any:
            with self._thinking_block(chain):
                reply = complete(messages, *args, **kwargs)
            self._after_step(chain, reply)
            return reply

        registry = getattr(complete, BOUND_REGISTRY_ATTR, None)
        if registry is not None:
            setattr(step, BOUND_REGISTRY_ATTR, registry)
        return step

    @staticmethod
    def _chain_thinks(chain: Optional[_Chain]) -> Callable[[], bool]:
        """Whether *chain*'s next step runs with thinking on (always False without a chain)."""
        return lambda: chain is not None and chain.think

    def _thinking_block(self, chain: _Chain) -> Any:
        """A step after the think tool: no ``chat_template_kwargs`` (thinking on), the same
        role and streaming, bounded at least by the text completion deadline (the spoken bound
        was measured without thinking)."""
        if not chain.think:
            return contextlib.nullcontext()
        holder = self._role_holder
        role, deadline = holder.current()
        bound = max(deadline, self._config.completion_deadline)
        return holder.using(role, bound, stream=holder.streams(), template_kwargs=None)

    def _fillers_status(self) -> dict[str, Any]:
        """``status()["spoken_fillers"]`` and ``status()["spoken_think_tool"]``."""
        counts = self._fillers.snapshot()
        config = self._config
        return {
            "spoken_fillers": fillers_module.fillers_status(
                config.spoken_fillers, config.spoken_fillers_valid, counts
            ),
            "spoken_think_tool": fillers_module.think_tool_status(
                config.spoken_think_tool,
                config.spoken_think_tool_valid,
                config.spoken_thinking_off,
                self._refused(),
                counts,
            ),
        }


def _wire_name(tool: Any) -> str:
    """A wire tool's function name ("" for anything else)."""
    function = tool.get("function") if isinstance(tool, dict) else None
    return str(function.get("name", "")) if isinstance(function, dict) else ""
