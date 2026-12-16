import json
import os
import stat
import subprocess
import sys
import textwrap

import pytest

from embodiment.runs import book as rb

CONV = "conv-1"
RUN_ID = "run-abc"
# Built at run time: nothing credential-shaped in the file.
TOKEN = "tok" + "-" + "x" * 12


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        self.t += 1
        return self.t


def make(tmp_path):
    return rb.RunBook(tmp_path / rb.RUNS_NAME, Clock())


def active(book, conv=CONV, run_id=RUN_ID, token=TOKEN):
    key = book.plan(conv).run.key
    book.record_submitted(key, run_id, token)
    return key


def test_file_is_0600_atomic_and_versioned(tmp_path):
    book = make(tmp_path)
    book.plan(CONV)
    path = tmp_path / rb.RUNS_NAME
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert json.loads(path.read_text())["version"] == rb.FORMAT_VERSION
    assert [p.name for p in tmp_path.iterdir()] == [rb.RUNS_NAME]


def test_save_fsyncs_the_file_before_the_replace_and_the_directory_after(tmp_path, monkeypatch):
    calls = []
    real_fsync, real_replace = os.fsync, os.replace
    monkeypatch.setattr(rb.os, "fsync", lambda fd: calls.append("fsync") or real_fsync(fd))
    monkeypatch.setattr(
        rb.os, "replace", lambda a, b: calls.append("replace") or real_replace(a, b)
    )
    assert make(tmp_path).plan(CONV).ok
    assert calls == ["fsync", "replace", "fsync"]


def test_key_is_on_disk_before_the_submit(tmp_path):
    result = make(tmp_path).plan(CONV)
    assert result.ok
    on_disk = json.loads((tmp_path / rb.RUNS_NAME).read_text())["runs"]
    assert on_disk[result.run.key]["state"] == rb.PLANNED


def test_a_run_keeps_every_field_across_restart(tmp_path):
    book = make(tmp_path)
    key = active(book)
    book.record_cursor(RUN_ID, "cur-7")
    again = make(tmp_path)
    run = again.get(RUN_ID)
    assert run.key == key
    assert run.conversation_id == CONV
    assert run.cursor == "cur-7"
    assert run.state == rb.ACTIVE
    assert again.token(RUN_ID) == TOKEN
    assert [r.run_id for r in again.unfinished()] == [RUN_ID]


KILL_SCRIPT = textwrap.dedent("""
    import json, os, sys
    from embodiment.runs.book import RunBook
    book_path, core_path = sys.argv[1:3]
    book = RunBook(book_path)
    planned = book.plan("conv-1")
    # the "core": one run per key; it records the run, then the daemon dies unanswered
    with open(core_path, "w") as fh:
        json.dump({planned.run.key: "run-1"}, fh)
    os._exit(0)
    """)


def fake_submit(core_path, key):
    """The core's idempotency: the same key gives the same run."""
    core = json.loads(core_path.read_text()) if core_path.exists() else {}
    core.setdefault(key, f"run-{len(core) + 1}")
    core_path.write_text(json.dumps(core))
    return core[key]


def test_kill_between_write_and_answer_leaves_one_run(tmp_path):
    core = tmp_path / "core.json"
    path = tmp_path / rb.RUNS_NAME
    subprocess.run([sys.executable, "-c", KILL_SCRIPT, str(path), str(core)], check=True)
    book = rb.RunBook(path)
    pending = book.pending_submits()
    assert len(pending) == 1
    assert book.unfinished() == []
    run_id = fake_submit(core, pending[0].key)  # the same key again
    book.record_submitted(pending[0].key, run_id, TOKEN)
    assert len(json.loads(core.read_text())) == 1
    assert [r.run_id for r in book.unfinished()] == ["run-1"]
    assert book.pending_submits() == []


def test_refused_plan_when_the_file_cannot_be_written(tmp_path):
    blocked = tmp_path / "blocked"
    blocked.write_text("a file, not a directory")
    book = rb.RunBook(blocked / rb.RUNS_NAME)
    result = book.plan(CONV)
    assert not result.ok
    assert result.refusal == rb.REFUSE_SAVE
    assert book.all() == []
    assert book.save_failures == 1


def test_failed_save_restores_the_record(tmp_path):
    book = make(tmp_path)
    key = book.plan(CONV).run.key
    book._save = lambda runs: False
    result = book.record_submitted(key, RUN_ID, TOKEN)
    assert result.refusal == rb.REFUSE_SAVE
    assert book.by_key(key).state == rb.PLANNED
    assert book.token(RUN_ID) is None


def test_repeated_answer_is_harmless_and_keeps_the_token(tmp_path):
    book = make(tmp_path)
    key = active(book)
    again = book.record_submitted(key, RUN_ID, None)
    assert again.ok
    assert book.token(RUN_ID) == TOKEN


def test_a_key_is_planned_once(tmp_path):
    book = make(tmp_path)
    key = book.plan(CONV, key="k-1").run.key
    assert key == "k-1"
    assert book.plan(CONV, key="k-1").refusal == rb.REFUSE_DUPLICATE


def test_bad_values_are_refused(tmp_path):
    book = make(tmp_path)
    assert book.plan("").refusal == rb.REFUSE_VALUE
    assert book.record_submitted("nope", RUN_ID).refusal == rb.REFUSE_UNKNOWN
    assert book.record_cursor(RUN_ID, "c").refusal == rb.REFUSE_UNKNOWN
    assert book.set_state(RUN_ID, rb.ACTIVE).refusal == rb.REFUSE_UNKNOWN
    assert book.set_state(RUN_ID, "weird").refusal == rb.REFUSE_STATE
    assert book.abandon("nope").refusal == rb.REFUSE_UNKNOWN


def test_run_id_cannot_change_on_a_second_answer(tmp_path):
    book = make(tmp_path)
    key = active(book)
    assert book.record_submitted(key, "other").refusal == rb.REFUSE_STATE


def test_terminal_state_drops_the_token_and_is_final(tmp_path):
    book = make(tmp_path)
    active(book)
    assert book.set_state(RUN_ID, rb.SUCCEEDED).ok
    assert book.token(RUN_ID) is None
    assert book.unfinished() == []
    assert book.set_state(RUN_ID, rb.FAILED).refusal == rb.REFUSE_STATE
    assert make(tmp_path).get(RUN_ID).state == rb.SUCCEEDED


def test_abandon_closes_a_planned_run_only(tmp_path):
    book = make(tmp_path)
    key = book.plan(CONV).run.key
    assert book.abandon(key).ok
    assert book.pending_submits() == []
    assert book.abandon(key).refusal == rb.REFUSE_STATE


def test_finished_runs_are_capped_and_unfinished_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(rb, "MAX_KEPT_RUNS", 2)
    book = make(tmp_path)
    for i in range(4):
        active(book, run_id=f"r{i}")
        book.set_state(f"r{i}", rb.SUCCEEDED)
    active(book, run_id="open")
    assert sorted(r.run_id for r in book.all()) == ["open", "r2", "r3"]


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        json.dumps({"version": 99, "runs": {}}),
        json.dumps({"k": {"state": "planned"}}),
        json.dumps([1, 2]),
    ],
)
def test_unreadable_or_other_version_is_set_aside(tmp_path, content):
    path = tmp_path / rb.RUNS_NAME
    path.write_text(content)
    book = rb.RunBook(path)
    assert book.all() == []
    assert book.unreadable == 1
    assert (tmp_path / f"{rb.RUNS_NAME}.unreadable").read_text() == content
    assert book.plan(CONV).ok


def test_invalid_records_are_skipped(tmp_path):
    good = {
        "conversation_id": CONV,
        "state": rb.PLANNED,
        "created_at": 1,
        "updated_at": 1,
    }
    bad = {**good, "state": rb.ACTIVE}  # active without a run id
    body = {"version": rb.FORMAT_VERSION, "runs": {"good": good, "bad": bad}}
    (tmp_path / rb.RUNS_NAME).write_text(json.dumps(body))
    assert [r.key for r in make(tmp_path).all()] == ["good"]


def test_token_stays_out_of_repr_view_and_refusals(tmp_path):
    book = make(tmp_path)
    key = active(book)
    run = book.get(RUN_ID)
    assert TOKEN not in repr(run)
    assert TOKEN not in str(run.view())
    assert run.view()["has_token"] is True
    assert TOKEN not in repr(book.all())
    book.record_submitted(key, "other", TOKEN)
    book.record_cursor("missing", "c")
    assert TOKEN not in json.dumps(book.refusals)


def test_token_is_not_logged(tmp_path, caplog):
    caplog.set_level("DEBUG")
    book = make(tmp_path)
    active(book)
    book.set_state(RUN_ID, rb.FAILED)
    assert TOKEN not in caplog.text


REQUEST = {"task": "fix the tests", "repo": "/srv/repos/demo", "harness": "opencode"}


def test_a_planned_run_keeps_its_request_for_a_resend(tmp_path):
    book = make(tmp_path)
    key = book.plan(CONV, request=REQUEST).run.key
    (pending,) = make(tmp_path).pending_submits()  # a new book: read back from disk
    assert pending.key == key
    assert pending.request == REQUEST


def test_the_request_is_in_no_view_and_no_repr(tmp_path):
    run = make(tmp_path).plan(CONV, request=REQUEST).run
    assert "request" not in run.view()
    assert "fix the tests" not in repr(run)


def test_the_request_is_dropped_once_the_core_answered(tmp_path):
    book = make(tmp_path)
    key = book.plan(CONV, request=REQUEST).run.key
    book.record_submitted(key, RUN_ID, TOKEN)
    on_disk = json.loads((tmp_path / rb.RUNS_NAME).read_text())["runs"][key]
    assert "request" not in on_disk


def test_the_request_is_dropped_when_the_plan_is_abandoned(tmp_path):
    book = make(tmp_path)
    key = book.plan(CONV, request=REQUEST).run.key
    book.abandon(key)
    assert book.by_key(key).request is None


@pytest.mark.parametrize(
    "request_",
    [
        {"task": 3},
        {"": "x"},
        {"task": "x" * (rb.MAX_REQUEST_CHARS + 1)},
        {f"k{i}": "v" for i in range(rb.MAX_REQUEST_FIELDS + 1)},
        ["task"],
    ],
)
def test_a_bad_request_is_refused_and_nothing_is_written(tmp_path, request_):
    result = make(tmp_path).plan(CONV, request=request_)
    assert result.refusal == rb.REFUSE_VALUE
    assert not (tmp_path / rb.RUNS_NAME).exists()


def test_a_record_with_a_bad_request_on_disk_is_not_read(tmp_path):
    book = make(tmp_path)
    key = book.plan(CONV, request=REQUEST).run.key
    path = tmp_path / rb.RUNS_NAME
    data = json.loads(path.read_text())
    data["runs"][key]["request"] = {"task": 7}
    path.write_text(json.dumps(data))
    assert make(tmp_path).all() == []


def test_a_run_the_core_no_longer_has_is_gone_terminal_and_drops_its_token(tmp_path):
    book = make(tmp_path)
    active(book)
    assert book.set_state(RUN_ID, rb.GONE).ok
    assert rb.GONE in rb.TERMINAL_STATES
    assert book.token(RUN_ID) is None
    assert make(tmp_path).unfinished() == []
    assert make(tmp_path).get(RUN_ID).state == rb.GONE


# -- what the arrivals store asks before it prunes (review of t18, finding 5) -----------


def test_an_active_run_is_unfinished(tmp_path):
    book = make(tmp_path)
    active(book)
    assert book.is_unfinished(RUN_ID) is True


def test_a_run_that_ended_is_finished(tmp_path):
    book = make(tmp_path)
    active(book)
    book.set_state(RUN_ID, rb.SUCCEEDED)
    assert book.is_unfinished(RUN_ID) is False


def test_a_run_the_book_does_not_hold_is_finished(tmp_path):
    assert make(tmp_path).is_unfinished("nobody") is False


def test_the_daemon_gives_the_arrivals_store_the_books_answer(tmp_path):
    from embodiment.daemon import app as app_module

    _, _, arrivals = app_module._runs_lane_from_env({}, tmp_path, [])
    assert arrivals._run_active.__self__.__class__ is rb.RunBook
    assert arrivals._run_active("nobody") is False
