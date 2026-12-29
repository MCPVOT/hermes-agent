"""Corrupt persisted worker JSON is a typed refusal, never the decoder's own error.

Regression for #174797: the worker delegation/receipt paths decoded stored ``result_json`` /
``event_json`` rows (and the local-policy lineage row) with a bare ``json.loads``, so a damaged row
leaked ``json.decoder.JSONDecodeError`` out of the worker RPC instead of the family's
``AuthorityRefusal`` (``storage_unavailable``, naming the unreadable field). The annotation page
cache is not truth: a damaged cache row is only a miss, rebuilt from the stored receipt.
"""

from __future__ import annotations

import os

import pytest

from persistence import AuthorityRefusal
from persistence.workers.delegations import WorkerDelegationChild, WorkerDelegationCompletion, WorkerDelegationDispatch
from tests.fixtures.storage_seed import seed_session
from tests.persistence_sqlite.workers._support import (
    EXECUTION, NOW, SESSION, frozen, ident, owner_started_at, seed_store, worker_birth,
)

DELEGATION = "deleg-1"
MESSAGES = [{"role": "user", "content": "x", "timestamp": NOW - 1}]


def _dispatch_payload() -> dict:
    return {"delegation_id": DELEGATION, "task": {"goal": "g", "toolsets": ["web"]}, "dispatched_at": NOW - 10,
            "session_key": "", "parent_session_id": SESSION, "origin_ui_session_id": "", "origin_session_id": ""}


def _event() -> dict:
    return {"type": "async_delegation", "delegation_id": DELEGATION, "status": "completed", "completed_at": NOW - 1,
            "session_key": "", "parent_session_id": SESSION, "origin_ui_session_id": "", "origin_session_id": ""}


def _dispatch(store, idn) -> None:
    store.worker_executions.dispatch_delegation(
        dispatch=WorkerDelegationDispatch(**_dispatch_payload()), **idn,
        worker_pid=os.getpid(), worker_birth=worker_birth(), owner_started_at=owner_started_at())


def _dispatched(store, epoch) -> None:
    _dispatch(store, ident(epoch, 1))


def _completed(store, epoch) -> None:
    _dispatched(store, epoch)
    store.worker_executions.complete_delegation(
        completion=WorkerDelegationCompletion(event=_event(), result={"summary": "s"}), **ident(epoch, 2),
        worker_pid=os.getpid(), worker_birth=worker_birth())


def _corrupt(store, sql: str, params: tuple = ()) -> None:
    store.holder()._execute_write(lambda conn: conn.execute(sql, params))


def _refused(caught, field: str) -> None:
    assert caught.value.reason == "storage_unavailable", caught.value
    assert caught.value.field == field


def test_a_corrupt_saved_result_is_refused_when_the_delegation_is_read(backend, scope_a, frozen):
    store = backend.open(scope_a)
    epoch = seed_store(store, extra=_dispatched)
    _corrupt(store, "UPDATE async_delegations SET result_json='{bad' WHERE delegation_id=?", (DELEGATION,))
    with pytest.raises(AuthorityRefusal) as caught:
        store.worker_executions.read_delegation(delegation_id=DELEGATION, **ident(epoch, 2),
                                                 worker_pid=os.getpid(), worker_birth=worker_birth())
    _refused(caught, "async_delegations.result_json")


def test_a_corrupt_saved_result_is_refused_when_a_child_merges(backend, scope_a, frozen):
    store = backend.open(scope_a)
    epoch = seed_store(store, extra=_dispatched)
    _corrupt(store, "UPDATE async_delegations SET result_json='{bad' WHERE delegation_id=?", (DELEGATION,))
    with pytest.raises(AuthorityRefusal) as caught:
        store.worker_executions.record_delegation_child(
            child=WorkerDelegationChild(delegation_id=DELEGATION, entry={"task_index": 0, "status": "ok"}),
            **ident(epoch, 2), worker_pid=os.getpid(), worker_birth=worker_birth())
    _refused(caught, "async_delegations.result_json")


def test_a_corrupt_pending_event_is_refused(backend, scope_a, frozen):
    store = backend.open(scope_a)
    epoch = seed_store(store, extra=_completed)
    _corrupt(store, "UPDATE async_delegations SET event_json='{bad' WHERE delegation_id=?", (DELEGATION,))
    with pytest.raises(AuthorityRefusal) as caught:
        store.worker_executions.pending_delegation_event(
            execution_id=EXECUTION, session_id=SESSION, delegation_id=DELEGATION)
    _refused(caught, "async_delegations.event_json")


def test_a_corrupt_stored_receipt_is_refused_on_an_exact_replay(backend, scope_a, frozen):
    store = backend.open(scope_a)
    epoch = seed_store(store)
    _dispatch(store, ident(epoch, 1))
    _corrupt(store, "UPDATE worker_receipts SET result_json='{bad' WHERE execution_id=? AND sequence=1", (EXECUTION,))
    with pytest.raises(AuthorityRefusal) as caught:
        _dispatch(store, ident(epoch, 1))
    _refused(caught, "worker_receipts.result_json")


def test_a_corrupt_stored_receipt_is_refused_by_a_page_read(backend, scope_a, frozen):
    store = backend.open(scope_a)
    epoch = seed_store(store)
    store.worker_executions.append_transcript(**ident(epoch, 1), messages=MESSAGES)
    _corrupt(store, "UPDATE worker_receipts SET result_json='{bad' WHERE execution_id=? AND sequence=1", (EXECUTION,))
    with pytest.raises(AuthorityRefusal) as caught:
        store.worker_executions.persist_operation(**ident(epoch, 2), operation="receipt.annotations",
                                                  payload={"sequence": 1, "page": 0})
    _refused(caught, "worker_receipts.result_json")


def test_a_corrupt_annotation_page_cache_is_rebuilt_from_the_stored_receipt(backend, scope_a, frozen):
    store = backend.open(scope_a)
    epoch = seed_store(store)
    store.worker_executions.append_transcript(**ident(epoch, 1), messages=MESSAGES)
    page = {"sequence": 1, "page": 0}
    first = store.worker_executions.persist_operation(**ident(epoch, 2), operation="receipt.annotations", payload=page)
    _corrupt(store, "UPDATE state_meta SET value='{bad' WHERE key=?", (f"worker-annotations:{EXECUTION}:1:0",))
    rebuilt = store.worker_executions.persist_operation(**ident(epoch, 3), operation="receipt.annotations", payload=page)
    assert rebuilt == first and isinstance(rebuilt["annotations"], list)


def test_a_corrupt_local_policy_row_is_refused_by_worker_registration(backend, scope_a, frozen):
    from persistence.sqlite._schema_ddl import POLICY_PREFIX
    store = backend.open(scope_a)
    seed_session(store, SESSION, "cli", chat_id="chat-1")
    epoch = store.runtime.begin_epoch(instance_id="owner")
    _corrupt(store, "INSERT INTO state_meta(key,value) VALUES(?,?)", (POLICY_PREFIX + "chat-1", "{bad"))
    with pytest.raises(AuthorityRefusal) as caught:
        store.worker_executions.register(epoch=epoch, execution_id=EXECUTION, session_id=SESSION, generation=0,
                                         kind="compute", adoption_secret="adoption-secret-0123456789abcdef")
    _refused(caught, "gateway.local_policy.v1")
