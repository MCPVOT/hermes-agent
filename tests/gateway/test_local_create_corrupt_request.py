"""A corrupt saved local-create request is not the same request, never a raw decoder error (#179360).

The create-retry rules parsed the persisted receipt's ``request_json`` with bare ``json.loads`` in
three places, and the gateway's local create/stage path calls them without a guard: a truncated
receipt column raised ``JSONDecodeError`` out of ``create_local_session`` (and out of
``bind_launch_key`` when an owner key was being adopted) instead of its ``invalid_params`` refusal.
A column that is not a JSON object now reads as "not the same frozen request", with the existing
``changed: request`` fallback detail; valid requests compare exactly as before.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
import pytest_asyncio
from persistence_assembly import close_stores_under

from tests.fixtures.storage_holder import policy_key, raw_holder

CONFIG = (
    'platform_toolsets: {cli: []}\n'
    'model: {provider: custom, default: m, base_url: http://default.invalid/v1}\n')

RETRY = json.dumps({"text": "hi", "route": "r"})
MISSING = "a resumed request_id must carry the same frozen request; changed: request"


@pytest.mark.parametrize("corrupt", ["{bad", "", "[]", '"x"', "5", "null"])
def test_a_corrupt_saved_request_is_not_the_same_request(corrupt):
    from session_rules.local_create import refused_retry_detail, same_create_request, same_create_retry

    assert same_create_request(corrupt, RETRY) is False
    policy = {"request_json": corrupt, "client_env_json": None, "client_env_rules_json": None}
    assert same_create_retry(policy, RETRY, {}) is False
    assert refused_retry_detail(policy, RETRY, {}) == MISSING


def test_a_corrupt_retry_text_is_not_the_same_request():
    from session_rules.local_create import same_create_request

    assert same_create_request('{"a": 1}', "{bad") is False


@pytest.mark.parametrize(("stored_env", "rules"), [("{bad", None), ("[]", None), ('{"PATH": "/bin"}', "{bad")])
def test_a_corrupt_stored_client_env_is_not_a_match(stored_env, rules):
    from session_rules.local_create import retry_matches

    policy = {"client_env_json": stored_env, "client_env_rules_json": rules}
    assert retry_matches(policy, {"client_env": {"PATH": "/bin"}}) is False


def test_valid_requests_compare_as_before():
    from session_rules.local_create import refused_retry_detail, same_create_request, same_create_retry

    assert same_create_request('{"a": 1, "b": 2}', '{"b": 2, "a": 1}') is True
    assert same_create_request('{"a": 1}', '{"a": 2}') is False
    policy = {"request_json": '{"a": 1}', "client_env_json": None, "client_env_rules_json": None}
    assert same_create_retry(policy, '{"a": 1}', {}) is True
    assert refused_retry_detail(policy, '{"a": 2}', {}) == \
        "a resumed request_id must carry the same frozen request; changed: a"


def test_bind_launch_key_refuses_a_differing_key_when_the_held_request_is_corrupt():
    from gateway.session_policy import bind_launch_key
    from persistence.core.errors import AuthorityRefusal

    authority = SimpleNamespace(instance_id='inst', epoch=3, _local_launch_keys={'inst:3:sid': 'old-key'},
                                _local_owner_key_requests={'inst:3:sid': {
                                    'request_json': '{bad', 'client_env_json': None,
                                    'client_env_rules_json': None}})
    policy = SimpleNamespace(request_json='{"a": 1}', editor_mcp_json=None)

    with pytest.raises(AuthorityRefusal) as refused:
        bind_launch_key(authority, 'sid', policy, 'new-key', owner_key=True, client_request={})
    assert refused.value.reason == 'admission_conflict'


def _params(home, **fields):
    return {'request_id': 'retry', 'source': 'cli', 'cwd': str(home), 'toolsets': [], **fields}


@pytest_asyncio.fixture
async def owner(tmp_path, monkeypatch):
    from hermes_cli import model_switch
    monkeypatch.setattr(model_switch, 'DIRECT_ALIASES', {})
    home = tmp_path / 'home'
    home.mkdir()
    (home / 'config.yaml').write_text(CONFIG)
    from tests.gateway.test_local_create_env_refs import _owner
    running = [home, *await _owner(home, monkeypatch)]
    try:
        yield running
    finally:
        await running[2].close()
        close_stores_under(running[1].persistence.scope.profile_dir)


def _corrupt_request(authority, session_id, text):
    def write(conn):
        saved = json.loads(conn.execute('SELECT value FROM state_meta WHERE key=?',
                                        (policy_key(session_id),)).fetchone()[0])
        saved['policy']['request_json'] = text
        conn.execute('UPDATE state_meta SET value=? WHERE key=?', (json.dumps(saved), policy_key(session_id)))
    raw_holder(authority.persistence)._execute_write(write)


@pytest.mark.asyncio
async def test_a_corrupt_stored_request_refuses_the_local_create_retry(owner):
    """A corrupt receipt column never escapes as a decoder error: the gateway's local create retry
    refuses it (``restore_policy`` names the field) as an ``AuthorityRefusal``."""
    from gateway.session_local import create_local_session
    from persistence.core.errors import AuthorityRefusal

    home, authority, connection = owner
    params = _params(home)
    ref = create_local_session(authority, connection.actor, dict(params))
    _corrupt_request(authority, ref.session_id, '{"text": "trunc')

    with pytest.raises(AuthorityRefusal) as refused:
        create_local_session(authority, connection.actor, dict(params))
    assert refused.value.reason in ('invalid_params', 'storage_unavailable')


@pytest.mark.asyncio
async def test_a_corrupt_stored_request_refuses_the_stage_retry(owner):
    """The overlapping-attempt path (``stage_local_session``) refuses the same way, even for a
    stored column that is valid JSON but not an object."""
    from gateway.session_local import create_local_session, stage_local_session
    from persistence.core.errors import AuthorityRefusal

    home, authority, connection = owner
    params = _params(home)
    ref = create_local_session(authority, connection.actor, dict(params))
    _corrupt_request(authority, ref.session_id, '[]')

    with pytest.raises(AuthorityRefusal) as refused:
        stage_local_session(authority, connection.actor, dict(params))
    assert refused.value.reason in ('invalid_params', 'storage_unavailable')


@pytest.mark.asyncio
async def test_a_non_object_stored_request_does_not_escape_the_authority_reserve(owner):
    """The SQLite reserve path reads the saved receipt before ``restore_policy`` ever sees it: a
    ``request_json`` that is valid JSON but not an object raised ``AttributeError`` out of
    ``commit_local_session`` (its guard catches only ValueError/TypeError/KeyError)."""
    from gateway.session_local import create_local_session
    from persistence.core.errors import AuthorityRefusal
    from persistence.sqlite.authority._local import commit_local_session as commit_stored

    home, authority, connection = owner
    ref = create_local_session(authority, connection.actor, _params(home))
    holder = raw_holder(authority.persistence)
    with holder._read_ctx() as conn:
        stored = json.loads(conn.execute('SELECT value FROM state_meta WHERE key=?',
                                         (policy_key(ref.session_id),)).fetchone()[0])
    _corrupt_request(authority, ref.session_id, '[]')
    retry = {**stored, 'policy': {**stored['policy'], 'request_json': '{"source": "cli"}'}}

    with pytest.raises(AuthorityRefusal) as refused:
        commit_stored(holder, epoch=authority.epoch, receipt=retry, client_request={}, created_source='cli')
    assert refused.value.reason == 'invalid_params' and refused.value.field == 'request_id'
    assert refused.value.detail == MISSING
