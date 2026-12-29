"""Corrupt kanban ``task_events.payload`` rows are no evidence, not ``JSONDecodeError`` (#175637).

``admit_claim``, ``bind_worker_context``, ``_bound_worker_matches`` and ``worker_result`` used to
call bare ``json.loads`` on the payload column: a row damaged by a crash or a bad manual write
crashed the worker gate instead of degrading to "no evidence", unlike ``kanban_db._json_or`` which
the rest of the Kanban readers already use.
"""
import json
import os

import pytest

from gateway import session_kanban
from hermes_cli import kanban_db as kb
from hermes_cli.kanban_db_connect import connect_closing


def _bound_claim(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    kb.init_db()
    path = kb.kanban_db_path()
    with connect_closing(path) as conn:
        task_id = kb.create_task(conn, title="corrupt payload fixture", assignee="default")
        task = kb.claim_task(conn, task_id, claimer="private-host:owner")
        assert task is not None
        context = {"db": str(path), "task_id": task_id,
                   "run_id": task.current_run_id, "claim_lock": task.claim_lock}
        with kb.write_txn(conn):
            kb._append_event(conn, task_id, "worker_bound",
                             {"pid": os.getpid(), "claim_lock": task.claim_lock},
                             run_id=task.current_run_id)
    return path, context


def _append_raw_event(path, context, kind, payload):
    with connect_closing(path) as conn, kb.write_txn(conn):
        conn.execute(
            "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
            "VALUES (?, ?, ?, ?, strftime('%s','now'))",
            (context["task_id"], context["run_id"], kind, payload),
        )


def test_worker_result_treats_a_corrupt_payload_row_as_no_result(tmp_path, monkeypatch):
    path, context = _bound_claim(tmp_path, monkeypatch)
    _append_raw_event(path, context, "worker_result", "{bad")

    assert session_kanban.worker_result(path, context) == {}


def test_bound_worker_matches_treats_a_corrupt_bound_row_as_unbound(tmp_path, monkeypatch):
    path, context = _bound_claim(tmp_path, monkeypatch)
    _append_raw_event(path, context, "worker_bound", "{bad")

    with connect_closing(path) as conn:
        assert session_kanban._bound_worker_matches(conn, context) is False


@pytest.mark.parametrize("payload", ["{bad", "[]", '"text"', "null", ""])
def test_event_payload_decodes_only_dicts(tmp_path, monkeypatch, payload):
    _bound_claim(tmp_path, monkeypatch)
    assert session_kanban._event_payload(payload) == {}


def test_event_payload_keeps_a_valid_object():
    assert session_kanban._event_payload(json.dumps({"claim_lock": "c1"})) == {"claim_lock": "c1"}
