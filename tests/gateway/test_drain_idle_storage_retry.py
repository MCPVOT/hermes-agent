"""An idle exit that meets a transient storage error waits it out instead of ending the drain.

Regression for #178417: the idle-exit close work (``end_idle_acp_session``'s receipt read, then
``settle_viewer_close``) ran outside the claim's storage retry. A ``StoreContention`` there ended
the drain task, and input admitted during the wait had only set ``rescan`` on that dead drain, so
nothing claimed it.
"""
import asyncio
import threading
from types import SimpleNamespace

import pytest

from gateway.session_authority import LiveSession
from gateway.session_contract import SessionActor, SessionRef, Submission
from persistence.core.errors import StoreContention
from tests.fixtures.storage_seed import seed_session
from tests.waiting import async_wait_until

@pytest.mark.asyncio
async def test_a_storage_error_at_the_idle_exit_is_waited_out_and_new_input_is_claimed(owner, monkeypatch):
    from gateway import session_authority

    monkeypatch.setattr(session_authority, '_CLAIM_RETRY_MIN_S', 0.0)
    persistence = owner.persistence
    seed_session(persistence, 's', 'test')
    owner.sessions['s'] = LiveSession(SimpleNamespace(platform=None, user_id='human', chat_id='s'), 'route')
    ref = SessionRef(owner.profile_id, 's')
    actor = SessionActor('human', owner.profile_id, frozenset({'session:submit', 'session:control'}), 'cli')

    executed = []

    async def execute(authority, ref, row):
        executed.append(row['request_id'])
        return 'done'
    monkeypatch.setattr('gateway.session_finite.execute_finite_admission', execute)

    receipt, at_idle, release = persistence.bindings.receipt, threading.Event(), threading.Event()
    calls = []

    def locked_once(session_id):
        calls.append(session_id)
        if len(calls) == 1:
            at_idle.set()
            release.wait(5)  # the test admits a message while the idle read waits on the writer
            raise StoreContention('database is locked')
        return receipt(session_id)
    monkeypatch.setattr(persistence.bindings, 'receipt', locked_once)

    owner._schedule(ref)  # the session's own drain, as ingress schedules it
    draining = owner.sessions['s'].task
    await async_wait_until(at_idle.is_set, timeout=5, what='the drain reached the idle exit')
    admitted = await owner.submit(actor, Submission(request_id='during-wait', ref=ref,
                                                    payload={'text': 'during-wait'}, intent='queue'))
    release.set()
    await asyncio.wait_for(draining, 10)

    assert calls[0] == 's' and len(calls) >= 2, 'the idle read was retried, not abandoned'
    assert executed == ['during-wait']
    assert persistence.admissions.get(admission_id=admitted.admission_id).status == 'terminal'
