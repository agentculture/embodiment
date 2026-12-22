"""embodiment.daemon.app.dx.tools — a mixin of :class:`~embodiment.daemon.app.DaemonApp`.

The typed turn's tools and its translation. Split out of :mod:`embodiment.daemon.app` to keep
each file under 400 lines: the methods moved here unchanged and reach the rest of the app
through ``self``.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Callable, Optional

from embodiment import silence as silence_module
from embodiment.contract import ModelResponse
from embodiment.daemon import arrival_turns as arrival_turns_module
from embodiment.daemon import todos as todos_module
from embodiment.daemon.app.codes import APP_BOOTSTRAP_DEGRADED, _is_timeout
from embodiment.daemon.app.http import _reasoning_only
from embodiment.daemon.app.models import TRANSLATION_CACHES_KEPT, TRANSLATION_LANGUAGES
from embodiment.daemon.app.prompts import previous_sources_line
from embodiment.daemon.app.sources import _RecordedRetrieve
from embodiment.daemon.app.turn_helpers import _tool_prompts, _with_original
from embodiment.daemon.app.turns import _ChatTarget, _TextTurn, _Translation
from embodiment.library import conversations as conversations_module
from embodiment.library import reading as reading_module
from embodiment.library import tools as library_tools
from embodiment.persona_prompt import tool_prompt_language
from embodiment.personas import Persona, builtin_persona
from embodiment.runs import replies as runs_replies
from embodiment.tools import BOUND_REGISTRY_ATTR, ToolRegistry, ToolSpec, bind_tools
from embodiment.translate import OriginalText, TranslationCache, translated_complete


class _ToolsMixin:
    """DaemonApp: the typed turn's tools and its translation."""

    # ── the library lane (t13): typed-turn tools, the write guard, the routes ──

    def _turn_tool_prompt(self, collector: Optional[Any], persona: Optional[Persona] = None) -> str:
        """:meth:`_turn_tool_prompt_base`, plus the fixed ask_culture line when it is
        offered (t15) — never with the mesh switched off."""
        silent = silence_module.prompt_line(
            tool_prompt_language(persona if persona is not None else builtin_persona())
        )
        if self._arrival_turn_here() is not None:
            return silent  # a daemon-started turn is offered stay_silent only (c73)
        base = self._turn_tool_prompt_base(collector, persona)
        mesh = self._mesh_prompt_line(persona)
        runs = runs_replies.prompt_line(
            self._runs,
            self._arrivals,
            self._run_control,
            self._runs_turn(),
            tool_prompt_language(persona if persona is not None else builtin_persona()),
        )
        return "\n".join(line for line in (base, mesh, runs, silent) if line)

    def _turn_tool_prompt_base(
        self, collector: Optional[Any], persona: Optional[Persona] = None
    ) -> str:
        """The fixed tool lines for ONE completion: remember/forget, plus the library
        line only when this turn carries a library collector (d1).

        In the persona's prompt language (t11): the Hebrew constants here for
        ``"he"`` (the built-in's, byte for byte), else :func:`english_tool_prompts`.
        """
        prompts = _tool_prompts(persona if persona is not None else builtin_persona())
        base = prompts["REMEMBER"] if self._config.remember_tool else ""
        if collector is not None and self._conversations is not None and self._seam is not None:
            conv = prompts["CONVERSATIONS"]
            base = f"{base}\n{conv}" if base else conv
        if collector is not None and self._todos_available() and self._seam is not None:
            todos = prompts["TODOS"]
            base = f"{base}\n{todos}" if base else todos
        if collector is None or self._library is None or self._seam is None:
            return base
        library = prompts["LIBRARY"]
        turn = self._text_turn_here()
        previous = previous_sources_line(turn.previous_sources) if turn is not None else ""
        if previous:
            library = f"{library}\n{previous}"
        return f"{base}\n{library}" if base else library

    def _arm_library_guard(self, turn: _TextTurn) -> None:
        """Mark *turn*'s collector when library-derived text reaches its prompt
        without a citation (review of PR #98, 2026-10-24).

        Two ways: the previous answer's sources are named to it
        (:func:`previous_sources_line`), or its window carries one of Gwen's
        replies built from library text — a clip turn's, say, whose sources the
        page never showed. Either way a remember/forget the operator's own words
        do not ask for is refused, as in the turn that read the library.
        """
        collector = turn.collector
        if collector is None:
            return
        with self._lock:
            derived = set(self._library_replies)
        in_window = any(
            m.get("role") == "assistant" and m.get("content") in derived for m in turn.window
        )
        if turn.previous_sources or in_window:
            collector.mark_library_text()

    def _counted(self, spec: Any) -> Any:
        """*spec* with its fn counting calls by tool name (d1: a counter that moves)."""
        inner = spec.fn

        def counted(*args: Any, **kwargs: Any) -> Any:
            with self._lock:
                self._library_tool_calls[spec.name] = self._library_tool_calls.get(spec.name, 0) + 1
            return inner(*args, **kwargs)

        return replace(spec, fn=counted)

    def _turn_tools(
        self,
        collector: Optional[Any],
        translation: Optional[_Translation] = None,
        target: Optional[_ChatTarget] = None,
    ) -> tuple[Callable[..., Any], ToolRegistry]:
        """The completion seam and registry for ONE completion.

        No collector (every voice turn, c39; every turn with no library) and no
        translation: the shared registry, exactly as before the library. With one, a
        registry built for this turn — the memory tools plus ``search_library``/
        ``read_passage`` closed over the turn's own collector — bound to the raw seam
        so the schemas reach the wire.

        A translated turn (t13) binds the same tools to the translated seam
        (:meth:`_translated_seam`), each executor named in :data:`ORIGINAL_ARGUMENTS`
        wrapped with :func:`bind_original` so it receives the operator's own words.
        """
        if self._seam is None:
            return self._complete, self._tools
        mesh = self._mesh_turn_specs()
        runs = self._runs_turn_specs()
        started = self._arrival_turn_here() is not None  # read-only tools only (c73)
        plain = translation is None and not (mesh or runs or started)
        if plain and not self._has_typed_tools(collector):
            return self._complete, self._tools
        registry = ToolRegistry()
        pinned = translation.pinned if translation is not None else None

        def add(spec: ToolSpec) -> None:
            if started and spec.name not in arrival_turns_module.ARRIVAL_TURN_TOOLS:
                return
            registry.add(spec if pinned is None else _with_original(spec, pinned))

        for spec in (*self._tools.specs.values(), *mesh, *runs):
            add(spec)
        if collector is not None:
            self._add_library_tools(add, collector)
        seam = (
            self._seam
            if translation is None
            else self._translated_seam(self._seam, translation, target or self._default_target())
        )
        return bind_tools(seam, registry), registry

    def _has_typed_tools(self, collector: Optional[Any]) -> bool:
        """A turn with a collector has tools of its own when there is a library, the past
        conversations or the to-dos to offer."""
        if collector is None:
            return False
        return (
            self._library is not None
            or self._conversations is not None
            or bool(self._todos_available())
        )

    def _add_library_tools(self, add: Callable[[ToolSpec], Any], collector: Any) -> None:
        """A typed turn's library, to-do and past-conversation tools, counted."""
        lane, past = self._library, self._conversations
        if lane is not None:
            for spec in library_tools.build_retrieve_tools(
                _RecordedRetrieve(self, lane.retrieve),
                lane.catalog.metas,
                self._recorded_documents,
                collector,
                chunks=lane.chunks,
            ):
                add(self._counted(spec))
            for spec in reading_module.build_document_reading_tools(
                self._recorded_documents, collector, fetch=self._arrival_guarded_fetch(lane.fetch)
            ):
                add(self._counted(spec))
        if self._todos_available():
            for spec in todos_module.build_todo_tools(
                list_items=self._todo_items,
                set_done=lambda todo_id, done: self._set_todo(todo_id, done, todos_module.BY_GWEN),
                asked=self._operator_asks_to_mark,
                render=self._render_todos,
            ):
                add(self._counted(spec))
        if past is not None:
            add(
                self._counted(
                    conversations_module.build_conversation_tool(
                        past.index,
                        past.embed_query,
                        collector,
                        exclude=self._conversations_in_play,
                        threshold=past.threshold,
                    )
                )
            )

    def _timed_spoken(
        self,
        complete: Callable[..., Any],
        target: _ChatTarget,
        translation: Any,
        thinking: Callable[[], bool] = lambda: False,
    ) -> Callable[..., Any]:
        """*complete*, each call timed into the voice-latency store for *target*'s role.

        A call cut off by its deadline is kept as a censored sample AT the deadline; a
        refusal or any other failure is no sample (it measured nothing about speed). A step
        that *thinking* says runs with thinking on (the think tool) is no sample either: the
        spoken deadline is derived for answers without thinking."""
        store = self._voice_latency
        via = getattr(translation, "via", None)

        def timed(messages: Any, *args: Any, **kwargs: Any) -> Any:
            if thinking():
                return complete(messages, *args, **kwargs)
            start = self._clock()
            try:
                reply = complete(messages, *args, **kwargs)
            except BaseException as exc:
                if _is_timeout(exc):
                    store.add_sample(target.role, target.deadline, via, censored=True)
                raise
            store.add_sample(target.role, self._clock() - start, via)
            return reply

        registry = getattr(complete, BOUND_REGISTRY_ATTR, None)
        if registry is not None:
            setattr(timed, BOUND_REGISTRY_ATTR, registry)
        return timed

    def _translation_cache(self, conversation: str, via: str, language: str) -> TranslationCache:
        """The one cache of *conversation*'s translations by *via* into *language*."""
        key = (conversation, via, language)
        with self._lock:
            cache = self._translation_caches.get(key)
            if cache is None:
                cache = self._translation_caches[key] = TranslationCache()
            self._translation_caches.move_to_end(key)
            while len(self._translation_caches) > TRANSLATION_CACHES_KEPT:
                self._translation_caches.popitem(last=False)
            return cache

    def _turn_translation(self, persona: Persona, query: str) -> Optional[_Translation]:
        """The running turn's translation when *persona* has ``translate_via`` set (t13).

        One per turn: a turn's later completions (remainder, tool rounds) reuse it, so
        its latencies add up on the turn's record. ``None`` without ``translate_via``;
        also ``None``, recorded, when the daemon was handed a prebound seam (the
        translator cannot be put in front of it).
        """
        via = persona.translate_via
        if not via:
            return None
        if self._seam is None:
            self._record(
                APP_BOOTSTRAP_DEGRADED,
                "translation: the seam is prebound; translate_via was not applied",
                once=True,
            )
            return None
        turn: Any = self._text_turn_here() or self._voice_turn_here()
        existing = getattr(turn, "translation", None)
        if isinstance(existing, _Translation) and existing.via == via:
            return existing
        pinned = OriginalText()
        pinned.original = query  # the operator's words, never a loop-composed message
        language = TRANSLATION_LANGUAGES.get(persona.language, "Hebrew")
        conversation = str(getattr(turn, "mesh_conversation", "") or "")
        translation = _Translation(
            via=via,
            language=language,
            pinned=pinned,
            cache=self._translation_cache(conversation, via, language),
        )
        if turn is not None:
            turn.translation = translation
        return translation

    def _translated_seam(
        self, raw: Callable[..., Any], translation: _Translation, target: _ChatTarget
    ) -> Callable[..., ModelResponse]:
        """:func:`translated_complete` over the daemon's seam: the chosen role answers in
        English under its own bound, ``translate_via`` translates under the text
        completion deadline (one completion each), and both latencies land on the turn.
        """
        holder = self._role_holder
        # Live text (d5): the translator's calls carry the operator's words and recall
        # into English and the reply back -- none of it is Gwen's answer -- and the
        # chosen role's English draft is not the answer the operator gets. So only the
        # chosen role's REASONING reaches the page; both still stream when the turn
        # does, so their clocks bound silence (review of #117, finding 1).
        # Read at call time: the seam may be built before the turn's block opens.

        def chosen(messages: list[dict[str, Any]], tools: Any = None) -> ModelResponse:
            page = holder.sink()
            only = _reasoning_only(page) if page is not None else None
            kwargs = holder.template_kwargs()  # spoken thinking off reaches both calls
            with (
                holder.using(
                    target.role,
                    target.deadline,
                    stream=holder.streams(),
                    template_kwargs=kwargs,
                ),
                holder.streaming(only),
            ):
                return raw(messages, tools)

        def senses(messages: list[dict[str, Any]], tools: Any = None) -> ModelResponse:
            with (
                holder.using(
                    translation.via,
                    self._config.completion_deadline,
                    stream=holder.streams(),
                    template_kwargs=holder.template_kwargs(),
                ),
                holder.streaming(None),
            ):
                return raw(messages)  # no tool schema reaches the translator

        inner = translated_complete(
            chosen,
            senses,
            chosen_role=target.role,
            senses_role=translation.via,
            language=translation.language,
            clock=self._clock,
            cache=translation.cache,
        )

        def seam(messages: list[dict[str, Any]], tools: Any = None) -> ModelResponse:
            reply = inner(messages, tools)
            translation.chat_latency += reply.chosen_latency
            translation.translate_latency += reply.translate_latency
            return reply

        return seam
