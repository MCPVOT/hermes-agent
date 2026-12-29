"""#175942: an unreadable ancestor link degrades the worker identity chain instead of refusing the worker.

On unrooted Android/Termux (and in hardened containers) psutil cannot read an ancestor's start time
(``/proc/stat`` is unreadable → ``AccessDenied``). ``psutil.Process.parents()`` builds the whole chain
and discards what it found when any link raises, which aborted the managed-worker handshake: ``hello()``
never reached the owner, and the owner's own ``verify_worker_identity`` refused a live worker as
``worker_not_live``. The chain is walked one ``ppid`` link at a time instead.
"""
import subprocess
import sys

import pytest

# These tests spawn and reap their own ``sleep`` children while ``psutil.Process.parents`` is
# patched to raise AccessDenied; the guard's own ancestry walk would misread that as a foreign pid.
pytestmark = pytest.mark.live_system_guard_bypass


@pytest.fixture
def live_child():
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        yield proc
    finally:
        proc.kill()
        proc.wait()


def _deny_parents(monkeypatch):
    import psutil

    def denied(self):
        raise psutil.AccessDenied(self.pid)

    monkeypatch.setattr(psutil.Process, "parents", denied)


def _walker():
    from hermes_cli import process_identity
    walker = getattr(process_identity, "ancestor_pids", None)
    assert callable(walker), "hermes_cli.process_identity.ancestor_pids is missing"
    return walker


def test_hello_keeps_an_int_identity_when_psutil_parents_is_denied(monkeypatch):
    from agent import managed_worker
    _deny_parents(monkeypatch)

    frame = managed_worker.hello()

    assert type(frame["pid"]) is int and frame["pid"] > 0
    assert isinstance(frame["birth"], (int, float))
    assert isinstance(frame["ancestors"], list)
    assert all(type(p) is int for p in frame["ancestors"])


def test_verify_worker_identity_accepts_the_worker_when_psutil_parents_is_denied(live_child, monkeypatch):
    import psutil
    from gateway.session_worker_reservation import verify_worker_identity
    from hermes_cli.process_identity import worker_birth

    hello = {"type": "hello", "pid": live_child.pid,
             "birth": worker_birth(psutil.Process(live_child.pid)), "ancestors": []}
    _deny_parents(monkeypatch)

    assert verify_worker_identity(live_child, hello) == (live_child.pid, hello["birth"])


def test_a_worker_that_is_not_under_the_reserved_handle_is_still_permission_denied(live_child, monkeypatch):
    """Degrading the ancestor read is not fail-open: a chain without the owner still refuses."""
    import psutil
    from gateway.session_worker_reservation import verify_worker_identity
    from hermes_cli.process_identity import worker_birth
    from persistence.core.errors import AuthorityRefusal

    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        hello = {"type": "hello", "pid": other.pid,
                 "birth": worker_birth(psutil.Process(other.pid)), "ancestors": []}
        _deny_parents(monkeypatch)
        with pytest.raises(AuthorityRefusal) as refused:
            verify_worker_identity(live_child, hello)
        assert refused.value.reason == "permission_denied"
    finally:
        other.kill()
        other.wait()


def test_ancestor_pids_matches_psutil_parents_on_a_healthy_host():
    import psutil
    walker = _walker()
    me = psutil.Process()

    assert walker(me, 0) == []
    assert walker(me, 3) == [p.pid for p in me.parents()[:3]]
    assert walker(me, 25) == [p.pid for p in me.parents()[:25]]


def test_ancestor_pids_keeps_the_chain_collected_before_an_unreadable_link(monkeypatch):
    import psutil
    walker = _walker()
    me = psutil.Process()
    parent = me.parent()
    assert parent is not None
    real_ppid = psutil.Process.ppid

    def ppid(self):
        if self.pid == parent.pid:
            raise psutil.AccessDenied(parent.pid)
        return real_ppid(self)

    monkeypatch.setattr(psutil.Process, "ppid", ppid)
    assert walker(me, 3) == [parent.pid]


def test_ancestor_pids_stops_at_a_reused_ppid(monkeypatch):
    """The recycled-pid fence stays: a parent born after its child ends the chain."""
    import psutil
    from hermes_cli import process_identity

    walker = _walker()
    me = psutil.Process()
    parent = psutil.Process(me.ppid())
    real_birth = process_identity.worker_birth
    monkeypatch.setattr(process_identity, "worker_birth",
                        lambda p: real_birth(p) + (1000.0 if p.pid == parent.pid else 0.0))

    assert walker(me, 3) == []
