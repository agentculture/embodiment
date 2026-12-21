"""A tool step is always answered; forgetting by the fact's own words."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from embodiment import turn as turn_module
from embodiment.contract import ModelResponse, ToolCall
from embodiment.daemon import app as app_module
from embodiment.memory import RoomMemory, SemanticRecall
from tests import _daemon_app_support as _support
from tests._daemon_app_support_fakes import REPLY, SPEECH, FakeEndpoint

harness = _support.harness


class TestAToolStepIsAlwaysAnswered:
    """The turn that follows a tool call is never silent — d7's own promise.

    Found live during ``t21`` step 2: every ask was stored
    (``remember_tool_calls`` 5 of 5) and the operator heard **nothing**. The
    session record says why — after a tool step the model answered with two
    Latin letters ("ok"), which :func:`embodiment.turn.is_speakable` passes
    (they are letters) and the Hebrew synthesiser renders as zero bytes. No
    degradation anywhere: the daemon believed it had spoken, and
    ``spoken_done_at`` sat 0.1 ms after ``first_audio_at``.

    So the guard is not "is the text empty" — it is "is this text speakable
    **by this voice**". The rig speaks Hebrew; a reply after a successful
    tool step with no Hebrew letter in it is a reply the room will never
    hear, and the daemon says the one sentence the tool result licenses
    instead, counted and recorded.
    """

    FACT = "המפתח נמצא במגירה הכחולה"

    @staticmethod
    def _remember_call(fact: object) -> ModelResponse:
        return ModelResponse(
            content="",
            tool_calls=[ToolCall(id="call-1", name="remember", arguments={"fact": fact})],
        )

    @staticmethod
    def _forget_call(record_id: object) -> ModelResponse:
        return ModelResponse(
            content="",
            tool_calls=[ToolCall(id="call-1", name="forget", arguments={"record_id": record_id})],
        )

    def _senses(self, first: ModelResponse, reply: str) -> Any:
        rounds: list[int] = []

        def senses(messages: list[dict[str, Any]], tools: Any = None) -> ModelResponse:
            rounds.append(1)
            if len(rounds) == 1:
                return first
            return ModelResponse(content=reply)

        return senses

    def _store(self, tmp_path: Path) -> RoomMemory:
        return RoomMemory(
            tmp_path / "store",
            scope="gwen",
            added_by="gwen",
            semantic=SemanticRecall(embed_probe=lambda: False),
        )

    @staticmethod
    def _spoken_sentences(sentences: list[str]) -> str:
        return " ".join(sentences)

    def test_a_latin_reply_after_a_remember_speaks_the_hebrew_confirmation(
        self, harness: Any, tmp_path: Path
    ) -> None:
        sentences: list[str] = []
        h = harness(
            memory=self._store(tmp_path),
            complete=self._senses(self._remember_call(self.FACT), "ok"),
            synthesize=lambda sentence, config: sentences.append(sentence) or b"\x00\x00",
        )
        h.app.attach_ear("host", FakeEndpoint())
        h.clear()

        result = h.app.run_turn("תזכרי את כל זה")

        assert result.spoken == app_module.TOOL_CONFIRMATION[app_module.REMEMBER_TOOL_NAME]
        assert self._spoken_sentences(sentences).strip() == result.spoken
        assert h.app.status()["memory"]["remember_tool_written"] == 1
        assert h.app.status()["memory"]["tool_replies_answered"] == 1
        assert app_module.APP_TOOL_REPLY_UNSPOKEN in h.ledger_codes()

    def test_a_latin_reply_after_a_forget_speaks_the_hebrew_confirmation(
        self, harness: Any, tmp_path: Path
    ) -> None:
        memory = self._store(tmp_path)
        written = memory.remember(
            self.FACT, visibility="private", record_type="explicit-ask", deadline=5.0
        )
        assert written.ok
        assert written.record_id
        h = harness(
            memory=memory,
            complete=self._senses(self._forget_call(written.record_id), "done"),
        )
        h.app.attach_ear("host", FakeEndpoint())
        h.clear()

        result = h.app.run_turn("תשכחי את זה")

        assert result.spoken == app_module.TOOL_CONFIRMATION[app_module.FORGET_TOOL_NAME]
        assert h.app.status()["memory"]["tool_replies_answered"] == 1

    def test_a_hebrew_reply_after_a_tool_step_is_left_exactly_as_the_model_wrote_it(
        self, harness: Any, tmp_path: Path
    ) -> None:
        h = harness(
            memory=self._store(tmp_path),
            complete=self._senses(self._remember_call(self.FACT), REPLY),
        )
        h.app.attach_ear("host", FakeEndpoint())
        h.clear()

        result = h.app.run_turn("תזכרי את כל זה")

        assert result.spoken == REPLY
        assert h.app.status()["memory"]["tool_replies_answered"] == 0
        assert app_module.APP_TOOL_REPLY_UNSPOKEN not in h.ledger_codes()

    def test_a_turn_with_no_tool_step_is_never_rewritten(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """The guard is scoped to the tool round. An ordinary turn is the
        model's to answer, in whatever language it answered — rewriting that
        would put words in Gwen's mouth for a defect that is not this one."""
        h = harness(
            memory=self._store(tmp_path),
            complete=lambda messages, tools=None: ModelResponse(content="ok"),
        )
        h.app.attach_ear("host", FakeEndpoint())
        h.clear()

        assert h.app.run_turn(SPEECH).spoken == "ok"
        assert h.app.status()["memory"]["tool_replies_answered"] == 0

    def test_a_refused_tool_never_confirms_something_that_did_not_happen(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """A refused store with an unspeakable reply is still not silent —
        but what it says is the generic apology, never "I saved it"."""
        h = harness(
            memory=self._store(tmp_path),
            complete=self._senses(self._remember_call(""), "ok"),
        )
        h.app.attach_ear("host", FakeEndpoint())
        h.clear()

        result = h.app.run_turn("תזכרי את כל זה")

        assert h.app.status()["memory"]["remember_tool_refused"] == 1
        assert h.app.status()["memory"]["remember_tool_written"] == 0
        assert result.spoken == turn_module.FALLBACK_TEXT
        assert result.spoken not in app_module.TOOL_CONFIRMATION.values()
        assert h.app.status()["memory"]["tool_replies_answered"] == 1

    def test_the_record_names_the_tool_and_a_count_never_the_reply(
        self, harness: Any, tmp_path: Path
    ) -> None:
        marker = "QQZZmarker"
        h = harness(
            memory=self._store(tmp_path),
            complete=self._senses(self._remember_call(self.FACT), marker),
        )
        h.app.attach_ear("host", FakeEndpoint())
        h.clear()

        h.app.run_turn("תזכרי את כל זה")

        records = [
            r for r in h.state.ledger.read_all() if r.code == app_module.APP_TOOL_REPLY_UNSPOKEN
        ]
        assert records
        assert app_module.REMEMBER_TOOL_NAME in records[-1].detail
        assert marker not in json.dumps([r.to_dict() for r in h.state.ledger.read_all()])
        non_speech = [e.to_dict() for e in h.events() if e.kind not in ("transcript", "reply")]
        assert marker not in json.dumps(non_speech, ensure_ascii=False)

    def test_the_prompt_asks_for_one_spoken_hebrew_sentence_after_the_tool(self) -> None:
        """The guard is the floor, not the plan: the prompt is what normally
        makes the model answer in Hebrew at all (d7 measured that a bland
        sentence buys nothing — the obligation has to name the case)."""
        assert "עברית" in app_module.REMEMBER_TOOL_PROMPT
        assert app_module.REMEMBER_TOOL_PROMPT.count("ok") >= 1


class TestForgetByTheFactsOwnWords:
    """d10: the model gets an id only when something was recalled.

    Live, a one-sentence "forget that" called the tool and was refused
    ``unknown-id``, because nothing had been recalled into the prompt and
    there was no id to pass. The daemon now resolves the text itself — and it
    is the daemon that resolves it, so a hostile recalled record cannot talk
    the model into archiving a different one.
    """

    FACT = "המפתח נמצא במגירה הכחולה"
    OTHER = "החתול אוכל בשבע בבוקר"

    def _memory(self, tmp_path: Path) -> RoomMemory:
        return RoomMemory(
            tmp_path / "store",
            scope="gwen",
            added_by="gwen",
            semantic=SemanticRecall(embed_probe=lambda: False),
        )

    def _store(self, memory: RoomMemory, *facts: str) -> None:
        for fact in facts:
            written = memory.remember(
                fact, visibility="private", record_type="explicit-ask", deadline=5.0
            )
            assert written.ok

    @staticmethod
    def _lifecycle(tmp_path: Path, text: str) -> Optional[str]:
        for path in (tmp_path / "store").rglob("*.jsonl"):
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    row = json.loads(line)
                    if row.get("content") == text:
                        return (row.get("metadata") or {}).get("lifecycle")
        return None

    def test_the_fact_alone_archives_the_one_record_that_matches(
        self, harness: Any, tmp_path: Path
    ) -> None:
        memory = self._memory(tmp_path)
        self._store(memory, self.FACT, self.OTHER)
        h = harness(memory=memory)

        assert h.app._forget_tool(fact=self.FACT).startswith("ok:")

        assert self._lifecycle(tmp_path, self.FACT) == "archived"
        assert self._lifecycle(tmp_path, self.OTHER) == "active"
        assert h.app.status()["memory"]["forget_tool_written"] == 1

    def test_whitespace_and_composition_do_not_make_it_a_different_fact(
        self, harness: Any, tmp_path: Path
    ) -> None:
        memory = self._memory(tmp_path)
        self._store(memory, self.FACT)
        h = harness(memory=memory)

        spoken_back = "  " + self.FACT.replace(" ", "  ") + " "
        assert h.app._forget_tool(fact=spoken_back).startswith("ok:")
        assert self._lifecycle(tmp_path, self.FACT) == "archived"

    def test_a_fact_that_is_not_stored_is_not_found_not_invented(
        self, harness: Any, tmp_path: Path
    ) -> None:
        memory = self._memory(tmp_path)
        self._store(memory, self.FACT)
        h = harness(memory=memory)

        assert h.app._forget_tool(fact="משהו שמעולם לא נאמר") == "refused: not-found"
        assert self._lifecycle(tmp_path, self.FACT) == "active"
        assert h.app.status()["memory"]["forget_tool_written"] == 0

    def test_a_partial_match_is_never_treated_as_the_fact(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """ "forget the key" must not archive the whole sentence about it."""
        memory = self._memory(tmp_path)
        self._store(memory, self.FACT)
        h = harness(memory=memory)

        assert h.app._forget_tool(fact="המפתח") == "refused: not-found"
        assert self._lifecycle(tmp_path, self.FACT) == "active"

    ENGLISH = "The key is in the blue drawer"

    def _store_translated(self, memory: RoomMemory) -> None:
        """A translated turn's record: the model's English, the operator's words beside it."""
        written = memory.remember(
            self.ENGLISH,
            visibility="private",
            record_type="explicit-ask",
            metadata={"original": self.FACT},
            deadline=5.0,
        )
        assert written.ok

    def test_forget_finds_a_translated_record_by_its_english_fact(
        self, harness: Any, tmp_path: Path
    ) -> None:
        memory = self._memory(tmp_path)
        self._store_translated(memory)
        h = harness(memory=memory)

        assert h.app._forget_tool(fact=self.ENGLISH).startswith("ok:")
        assert self._lifecycle(tmp_path, self.ENGLISH) == "archived"

    def test_forget_finds_a_translated_record_by_the_operators_original(
        self, harness: Any, tmp_path: Path
    ) -> None:
        """Operator, 2026-10-31 (review of #117, #5): forget searches both fields."""
        memory = self._memory(tmp_path)
        self._store_translated(memory)
        self._store(memory, self.OTHER)
        h = harness(memory=memory)

        assert h.app._forget_tool(fact="  " + self.FACT + " ").startswith("ok:")
        assert self._lifecycle(tmp_path, self.ENGLISH) == "archived"
        assert self._lifecycle(tmp_path, self.OTHER) == "active"

    def test_a_partial_original_is_never_treated_as_the_fact(
        self, harness: Any, tmp_path: Path
    ) -> None:
        memory = self._memory(tmp_path)
        self._store_translated(memory)
        h = harness(memory=memory)

        assert h.app._forget_tool(fact="המפתח") == "refused: not-found"
        assert self._lifecycle(tmp_path, self.ENGLISH) == "active"

    def test_an_id_still_wins_when_the_model_has_one(self, harness: Any, tmp_path: Path) -> None:
        memory = self._memory(tmp_path)
        written = memory.remember(
            self.FACT, visibility="private", record_type="explicit-ask", deadline=5.0
        )
        assert written.record_id
        h = harness(memory=memory)

        assert h.app._forget_tool(record_id=written.record_id, fact="anything").startswith("ok:")
        assert self._lifecycle(tmp_path, self.FACT) == "archived"

    def test_the_tool_schema_requires_neither_and_the_prompt_says_so(
        self, harness: Any, tmp_path: Path
    ) -> None:
        h = harness(memory=self._memory(tmp_path))
        schema = h.app._tools.specs[app_module.FORGET_TOOL_NAME].parameters
        assert set(schema["properties"]) == {"record_id", "fact"}
        assert schema["required"] == []
        assert "fact" in app_module.REMEMBER_TOOL_PROMPT
