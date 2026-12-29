"""Agent cron must enter the owner before importing any agent-side storage."""
import asyncio
from contextlib import asynccontextmanager

import pytest

from cron import scheduler
from tests.gateway.fixtures.storage_handles import close_storage_handles, storage_handle


def test_agent_cron_is_transport_only_and_refuses_without_owner(monkeypatch):
    from hermes_cli import gateway_client
    calls = []

    @asynccontextmanager
    async def unavailable():
        calls.append('connect')
        raise gateway_client.GatewayClientError('owner_unavailable')
        yield

    monkeypatch.setattr(gateway_client, 'connect_gateway', unavailable)
    monkeypatch.setattr(scheduler, '_prepare_job_prompt', lambda *a: (_ for _ in ()).throw(
        AssertionError('agent prompt preparation belongs to the owner')))
    result = scheduler.run_job({'id': 'job', 'prompt': 'test'}, execution_id='fire')
    assert calls == ['connect']
    assert result[0] is False and 'owner_unavailable' in result[3]


def test_owner_ticker_uses_direct_admission_without_loopback(monkeypatch):
    from gateway import session_cron
    from types import SimpleNamespace
    from hermes_constants import get_hermes_home
    import threading

    async def probe():
        authority = SimpleNamespace(db=SimpleNamespace(db_path=str(get_hermes_home() / 'state.db')),
                                    persistence=storage_handle(get_hermes_home()))
        session_cron.bind_owner(authority)
        calls = []

        async def request(owner, operation, params, actor=None):
            assert owner is authority
            calls.append((operation, threading.get_ident()))
            if operation == 'submit':
                return {'session_id': 'cron-fire', 'admission_id': 'admit'}
            return {'status': 'terminal', 'result': [True, 'document', 'answer', None]}

        monkeypatch.setattr(session_cron, 'operation', request)
        # A nested job must not inherit its parent's execution authorization.
        token = session_cron._execution.set((authority, 'parent-session', 'parent-job', 'parent-fire'))
        try:
            result = await asyncio.to_thread(scheduler.run_job, {'id': 'job'}, execution_id='fire')
        finally:
            session_cron._execution.reset(token)
        assert result == (True, 'document', 'answer', None)
        assert [op for op, _ in calls] == ['submit', 'status']
        assert all(tid == threading.get_ident() for _, tid in calls)
        session_cron.unbind_owner(authority)

    asyncio.run(probe())


def test_lost_cron_ack_retains_identity_instead_of_reporting_failure(tmp_path, monkeypatch):
    from cron.scheduler_authority import run_canonical_job, CronExecutionUnknown
    from hermes_cli import gateway_client
    from hermes_constants import get_hermes_home
    import json
    import pytest

    class Peer:
        async def rpc(self, method, **params):
            raise gateway_client.GatewayClientError('Gateway disconnected')

    @asynccontextmanager
    async def connected():
        yield Peer()

    monkeypatch.setattr(gateway_client, 'connect_gateway', connected)
    with pytest.raises(CronExecutionUnknown):
        run_canonical_job({'id': 'job'}, execution_id='fire')
    records = list((get_hermes_home() / 'cron' / 'admissions').glob('*.json'))
    assert len(records) == 1
    assert json.loads(records[0].read_text())['params']['request_id'] == 'fire'


@pytest.mark.parametrize('raw', [
    b'{bad',
    b'[]',
    b'{}',
    b'\xff\xfe\x00',
    b'{"params": []}',
    b'{"params": {"job_id": "job"}}',
], ids=['truncated', 'list', 'empty-object', 'not-utf8', 'params-list', 'params-missing-request'])
def test_corrupt_admission_journal_refuses_with_cron_execution_unknown(tmp_path, raw):
    """Unreadable fire evidence is CronExecutionUnknown, never a raw JSONDecodeError/TypeError/KeyError."""
    from cron.scheduler_authority import CronExecutionUnknown, journal_path, run_canonical_job
    journal = journal_path('job', 'fire')
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_bytes(raw)
    with pytest.raises(CronExecutionUnknown, match='cron admission journal corrupt'):
        run_canonical_job({'id': 'job'}, execution_id='fire')


def test_unknown_admission_pause_survives_a_corrupt_journal(tmp_path, monkeypatch):
    """A corrupt journal must not turn the unknown-admission pause path into a raw parse error:
    the job still pauses and its attempt is booked unknown, never failed or re-fired."""
    from cron import executions, jobs, scheduler, scheduler_authority
    with jobs.use_cron_store(tmp_path / 'cron-store'):
        job = jobs.create_job(prompt='report', schedule='every 1h', deliver='local')
        fire = executions.create_execution(job['id'], source='test')['id']
        journal = scheduler_authority.journal_path(job['id'], fire)

        def run_job(job, **kwargs):
            journal.parent.mkdir(parents=True, exist_ok=True)
            journal.write_bytes(b'{bad')
            raise scheduler_authority.CronExecutionUnknown('Cron execution unverified: owner lost')

        monkeypatch.setattr(scheduler, 'run_job', run_job)
        assert scheduler._run_one_job_body(dict(jobs.get_job(job['id']), execution_id=fire)) is False
        assert jobs.get_job(job['id'])['state'] == 'paused'
        assert executions.get_execution(fire)['status'] == 'unknown'
