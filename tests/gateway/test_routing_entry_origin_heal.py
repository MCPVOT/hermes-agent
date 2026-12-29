"""A routing entry persisted without an origin gets one back (#146696)."""
import json

import pytest

from tests.fixtures.storage_holder import raw_holder


def _store(tmp_path, **config):
    from gateway.config import GatewayConfig
    from gateway.session import SessionStore
    return SessionStore(config=GatewayConfig(**config), sessions_dir=tmp_path / 'sessions')


def _strip(db, store, key, row_sql=None):
    """Persist *key*'s entry as the reporter's sessions had it: ``origin`` null, no platform."""
    data = store._entries[key].to_dict()
    data['origin'] = None
    data.pop('platform')
    store._routing_persistence.routing.upsert_routing_entry(key, json.dumps(data), routing_scope=store._routing_scope())
    if row_sql:
        raw_holder(db)._execute_write(lambda conn: conn.execute('UPDATE sessions SET ' + row_sql))


@pytest.fixture
def topic(tmp_path):
    from gateway.config import Platform
    from gateway.session import SessionSource
    source = SessionSource(platform=Platform.TELEGRAM, chat_id='-1001234567890', chat_type='group',
                           thread_id='600', user_id='111', chat_name='Forum')
    store = _store(tmp_path)
    db = store.persistence
    entry = store.get_or_create_session(source)
    yield db, source, entry
    store.close_all_db_handles()


@pytest.mark.parametrize('row_origin', [True, False], ids=['row-origin', 'row-columns'])
def test_load_restores_a_missing_origin_from_the_conversation_row(tmp_path, topic, row_origin):
    db, source, entry = topic
    store = _store(tmp_path)
    store._ensure_loaded()
    _strip(db, store, entry.session_key, None if row_origin else 'origin_json=NULL')

    reloaded = _store(tmp_path)
    origin = reloaded.lookup_by_session_key(entry.session_key).origin
    assert origin is not None
    assert (origin.platform, origin.chat_id, origin.thread_id, origin.user_id) == (
        source.platform, source.chat_id, source.thread_id, source.user_id)
    assert reloaded._generate_session_key(origin) == entry.session_key


def test_next_inbound_turn_fills_an_origin_nothing_else_can_restore(tmp_path, topic):
    db, source, entry = topic
    store = _store(tmp_path)
    store._ensure_loaded()
    _strip(db, store, entry.session_key, 'origin_json=NULL, chat_id=NULL')

    restored = _store(tmp_path)
    assert restored.lookup_by_session_key(entry.session_key).origin is None
    assert restored.get_or_create_session(source).session_id == entry.session_id

    persisted = _store(tmp_path).lookup_by_session_key(entry.session_key)
    assert persisted.origin is not None and persisted.origin.to_dict() == source.to_dict()


def _cron_thread_sources():
    """A continuable cron delivery's DM-thread seed source and the owner's in-thread reply source."""
    from gateway.config import Platform
    from gateway.session import SessionSource
    seed = SessionSource(platform=Platform.TELEGRAM, chat_id='555', chat_type='dm', thread_id='777',
                         user_id='system:cron', user_name='Cron')
    owner = SessionSource(platform=Platform.TELEGRAM, chat_id='555', chat_type='dm', thread_id='777',
                          user_id='owner-1', user_name='Owner')
    return seed, owner


def _bare_runner():
    from gateway.run import GatewayRunner
    runner = object.__new__(GatewayRunner)
    runner.pairing_store = None
    return runner


def test_the_owners_reply_replaces_the_cron_stand_in_origin(tmp_path):
    """#160241: a cron-opened DM thread seeds its route with the stand-in sender ("system:cron");
    the owner's first real reply on that same DM-thread key becomes the stored origin."""
    store = _store(tmp_path)
    seed, owner = _cron_thread_sources()
    entry = store.get_or_create_session(seed)
    assert store._generate_session_key(owner) == entry.session_key
    assert entry.origin.user_id == 'system:cron'

    replied = store.get_or_create_session(owner)

    assert replied.origin is not None and replied.origin.user_id == 'owner-1'
    persisted = _store(tmp_path).lookup_by_session_key(entry.session_key)
    assert persisted.origin.user_id == 'owner-1'
    store.close_all_db_handles()


def test_the_replied_cron_thread_authorizes_its_restored_origin(tmp_path, monkeypatch):
    """After the reply, every revival path that reads entry.origin through _restored_source
    (plugin injection, auto-resume, heartbeat restore) authorizes the allowlisted owner."""
    monkeypatch.setenv('TELEGRAM_ALLOWED_USERS', 'owner-1')
    store = _store(tmp_path)
    seed, owner = _cron_thread_sources()
    entry = store.get_or_create_session(seed)
    store.get_or_create_session(owner)
    restored = _store(tmp_path).lookup_by_session_key(entry.session_key)

    runner = _bare_runner()
    assert runner._is_user_authorized(runner._restored_source(restored)) is True
    store.close_all_db_handles()


def test_a_cron_stand_in_origin_no_human_answered_is_still_refused(tmp_path, monkeypatch):
    """The fix adopts the reply, it never admits the stand-in: a cron-opened thread nobody has
    replied on keeps the stand-in origin and stays unauthorized."""
    monkeypatch.setenv('TELEGRAM_ALLOWED_USERS', 'owner-1')
    store = _store(tmp_path)
    seed, owner = _cron_thread_sources()
    entry = store.get_or_create_session(seed)

    runner = _bare_runner()
    assert runner._is_user_authorized(runner._restored_source(entry)) is False
    assert runner._is_user_authorized(owner) is True
    store.close_all_db_handles()


def test_an_internal_turn_does_not_replace_the_cron_stand_in_origin(tmp_path):
    """touch_activity=False is an internal/system event, not a human reply: origin unchanged."""
    from datetime import datetime
    store = _store(tmp_path)
    seed, owner = _cron_thread_sources()
    entry = store.get_or_create_session(seed)

    decision = store._apply_route_checks(entry.session_key, checks=None, force_new=False,
                                         touch_activity=False, now=datetime.now(), source=owner)

    assert decision.entry.origin.user_id == 'system:cron'
    store.close_all_db_handles()


def test_named_profile_route_heals_from_row_columns_under_multiplex(tmp_path):
    from gateway.config import Platform
    from gateway.session import SessionSource
    from hermes_constants import get_hermes_home
    work = get_hermes_home() / 'profiles' / 'work'
    work.mkdir(parents=True)
    (work / 'config.yaml').write_text('{}\n')  # identity marker: a bare dir is not a profile
    store = _store(tmp_path, multiplex_profiles=True)
    source = SessionSource(platform=Platform.TELEGRAM, chat_id='-1001', chat_type='group',
                           thread_id='600', user_id='111', profile='work')
    entry = store.get_or_create_session(source)
    db = store._persistence_for_key(entry.session_key)
    assert entry.session_key.startswith('agent:work:')
    _strip(db, store, entry.session_key, 'origin_json=NULL')

    reloaded = _store(tmp_path, multiplex_profiles=True)
    origin = reloaded.lookup_by_session_key(entry.session_key).origin
    assert origin is not None and origin.profile == 'work' and origin.thread_id == '600'
    store.close_all_db_handles()


def test_boot_heal_never_lets_a_stale_mirror_overwrite_newer_routing_state(tmp_path, topic, monkeypatch):
    """Routing read fails at boot, sessions.json holds an older null-origin copy, then the DB comes
    back: the newer DB entry (``suspended``) must survive recovery and the next full save, healed."""
    db, _source, entry = topic
    key = entry.session_key
    stale = entry.to_dict()
    stale['origin'] = None
    (tmp_path / 'sessions' / 'sessions.json').write_text(json.dumps({key: stale}))
    durable = dict(entry.to_dict(), suspended=True, origin=None)  # the DB copy needs the heal too
    db.routing.upsert_routing_entry(key, json.dumps(durable), routing_scope=_store(tmp_path)._routing_scope())

    store = _store(tmp_path)
    routing = store._routing_persistence.routing
    real_load = routing.load_routing_entries
    calls = []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError('database is locked')
        return real_load(*args, **kwargs)

    monkeypatch.setattr(routing, 'load_routing_entries', flaky)
    store.lookup_by_session_key(key)  # boot: routing read fails, the mirror is imported
    recovered = store.lookup_by_session_key(key)  # DB is back: recovery merges its rows
    assert len(calls) == 2
    assert recovered.suspended is True and recovered.origin is not None
    with store._lock:
        store._save()
    assert json.loads(real_load(routing_scope=store._routing_scope())[key])['suspended'] is True
