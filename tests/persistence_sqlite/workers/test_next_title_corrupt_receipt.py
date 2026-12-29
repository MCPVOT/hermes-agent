"""A corrupt ``worker_receipts.result_json`` is no ``title_candidate``, not a malformed-JSON error:
``session.next_title`` reads the running execution's receipts to authorize dedupe, and one unreadable
receipt must leave the title operation working (or refusing) instead of raising raw SQLite."""
import pytest

from persistence.core.errors import AuthorityRefusal
from persistence.sqlite.authority._runtime_ends import begin_runtime_epoch
from persistence.sqlite.conversation._store.sessions import create_session
from persistence.sqlite.conversation._store.titles import set_session_title
from persistence.sqlite.workers._executions import register_worker_execution
from persistence.sqlite.workers._lifecycle import worker_next_title


@pytest.fixture
def store(backend, scope_a):
    holder = backend.open(scope_a).holder()
    create_session(holder, 'owned', 'cli')
    set_session_title(holder, 'owned', 'Base')
    epoch = begin_runtime_epoch(holder, instance_id='fixture')
    register_worker_execution(holder, epoch=epoch, execution_id='worker', session_id='owned', generation=0,
                              kind='compute', adoption_secret='private')
    holder._execute_write(lambda conn: (
        conn.execute("UPDATE worker_executions SET status='running' WHERE execution_id='worker'"),
        conn.execute("INSERT INTO worker_receipts (execution_id, sequence, payload_digest, result_json) "
                     "VALUES ('worker', 1, 'digest', '{bad')")))
    return holder


def test_a_corrupt_receipt_does_not_break_a_title_the_session_already_has(store):
    with store._read_ctx() as conn:
        assert worker_next_title(store, conn, 'owned', {'base_title': 'Base'}) == {'value': 'Base #2'}


def test_a_corrupt_receipt_never_authorizes_another_candidate(store):
    with store._read_ctx() as conn, pytest.raises(AuthorityRefusal, match='permission_denied'):
        worker_next_title(store, conn, 'owned', {'base_title': 'Other'})
