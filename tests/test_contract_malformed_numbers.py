"""Part of the contract tests (split from test_contract.py)."""

from __future__ import annotations

import pytest

from embodiment import contract


def test_senses_record_from_dict_tolerates_malformed_numbers() -> None:
    record = contract.SensesRecord.from_dict({"point": "p", "latency": "slow", "tokens": "many"})
    assert record.point == "p"
    assert record.latency is None
    assert record.tokens is None


def test_senses_block_from_dict_drops_malformed_entries() -> None:
    block = contract.SensesBlock.from_dict(
        {
            "mode": "split",
            "packet": "not-a-dict",
            "records": [{"point": "p"}, "junk", 3],
            "injections": [{"text": "t"}, None],
            "chat": [{"message": "m"}, []],
        }
    )
    assert block.packet is None
    assert [r.point for r in block.records] == ["p"]
    assert block.injections == [{"text": "t"}]
    assert block.chat == [{"message": "m"}]


def test_incompletion_record_from_dict_tolerates_junk() -> None:
    assert contract.IncompletionRecord.from_dict("junk") == contract.IncompletionRecord("", "", "")
    assert contract.IncompletionRecord.from_dict({"reason": None}).reason == ""


def test_task_from_dict_degrades_malformed_optional_payloads() -> None:
    task = contract.Task.from_dict(
        {
            "id": "i",
            "repo_path": "/r",
            "instruction": "do it",
            "acceptance": "bare string",
            "attachments": "bare string",
            "context_packet": "bare string",
        }
    )
    assert task.acceptance is None
    assert task.attachments is None
    assert task.context_packet is None


def test_task_result_from_dict_degrades_malformed_optional_payloads() -> None:
    result = contract.TaskResult.from_dict(
        {
            "task_id": "t",
            "status": contract.OK,
            "acceptance_outcomes": 7,
            "memory": "bare string",
            "media": "bare string",
            "senses": "bare string",
            "incompletion": "bare string",
        }
    )
    assert result.acceptance_outcomes is None
    assert result.memory is None
    assert result.media is None
    assert result.senses is None
    assert result.incompletion is None


def test_task_result_from_dict_drops_malformed_acceptance_entries() -> None:
    result = contract.TaskResult.from_dict(
        {
            "task_id": "t",
            "status": contract.OK,
            "acceptance_outcomes": [{"criterion": "c", "met": True}, "junk"],
        }
    )
    assert result.acceptance_outcomes == [{"criterion": "c", "met": True, "evidence": ""}]


def test_model_response_from_dict_tolerates_malformed_payload() -> None:
    response = contract.ModelResponse.from_dict(
        {"content": "x", "tool_calls": [{"id": "a", "name": "n"}, "junk"], "prompt_tokens": "n/a"}
    )
    assert response.prompt_tokens == 0
    assert [c.id for c in response.tool_calls] == ["a"]


def test_tool_call_from_dict_tolerates_malformed_arguments() -> None:
    call = contract.ToolCall.from_dict({"id": "a", "name": "n", "arguments": "not-a-dict"})
    assert call.arguments == {}


# --- Task.new -------------------------------------------------------------


def test_task_new_mints_a_short_unique_id() -> None:
    first = contract.Task.new("/repo", "do it")
    second = contract.Task.new("/repo", "do it")
    assert len(first.id) == 12
    assert int(first.id, 16) >= 0  # hex
    assert first.id != second.id
    assert first.engine == "mock"


def test_task_new_copies_mutable_inputs() -> None:
    constraints = ["one"]
    attachments = [{"path": "a.png", "media_type": "image/png"}]
    acceptance = ["tests pass"]
    task = contract.Task.new(
        "/repo",
        "do it",
        constraints=constraints,
        acceptance=acceptance,
        attachments=attachments,
    )
    constraints.append("two")
    acceptance.append("more")
    attachments[0]["path"] = "mutated.png"
    assert task.constraints == ["one"]
    assert task.acceptance == ["tests pass"]
    assert task.attachments == [{"path": "a.png", "media_type": "image/png"}]


# --- WorkAborted ----------------------------------------------------------


def test_work_aborted_carries_the_partial_result() -> None:
    partial = contract.TaskResult(task_id="t", status=contract.ERROR, error="engine exploded")
    exc = contract.WorkAborted(partial)
    assert isinstance(exc, Exception)
    assert exc.result is partial
    assert str(exc) == "engine exploded"


def test_work_aborted_falls_back_to_a_default_message() -> None:
    partial = contract.TaskResult(task_id="t", status=contract.ERROR)
    assert str(contract.WorkAborted(partial)) == "drive aborted"


def test_work_aborted_is_raisable_and_catchable() -> None:
    partial = contract.TaskResult(task_id="t", status=contract.ERROR, error="boom")
    with pytest.raises(contract.WorkAborted) as caught:
        raise contract.WorkAborted(partial)
    assert caught.value.result.task_id == "t"
