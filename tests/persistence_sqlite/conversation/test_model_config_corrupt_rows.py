"""The SQLite listing reads carry the corrupt ``model_config`` flag of the stored cell, as ``get`` does."""

import sqlite3

from persistence.conversation.sessions import NewSession, SessionQuery, SessionWindow
from tests.persistence_sqlite.conftest import store_for


def test_listing_rows_flag_a_corrupt_cell(backend, scope_a):
    sessions = backend.open(scope_a).sessions
    sessions.create(NewSession("bad", "cli"))
    sessions.create(NewSession("good", "cli", model_config={"model": "m"}))
    with sqlite3.connect(store_for(scope_a)) as connection:
        connection.execute("UPDATE sessions SET model_config = '{oops' WHERE id = 'bad'")
    listed = {e.session.session_id: e.session for e in sessions.list_sessions(SessionQuery(), SessionWindow(limit=10))}
    assert listed["bad"].model_config_corrupt is True and dict(listed["bad"].model_config) == {}
    assert listed["good"].model_config_corrupt is False and dict(listed["good"].model_config) == {"model": "m"}
    assert sessions.summary("bad").session.model_config_corrupt is True
    assert [e.session.model_config_corrupt for e in sessions.search_sessions() if e.session.session_id == "bad"] == [True]


def _store_corrupt_config(scope, session_id, raw="{bad"):
    with sqlite3.connect(store_for(scope)) as connection:
        connection.execute("UPDATE sessions SET model_config = ? WHERE id = ?", (raw, session_id))


def test_the_keep_existing_upsert_does_not_abort_on_a_corrupt_old_config(backend, scope_a):
    """#178947: the upsert's CASE evaluated json_type/json_remove/json_extract on the stored value with
    no json_valid guard, so one corrupt row made every ``create_session`` for that id raise
    ``malformed JSON``. A corrupt old value is not a reset row and is not a config: the valid incoming
    config replaces it, and the session is readable (and repairable) again."""
    sessions = backend.open(scope_a).sessions
    sessions.create(NewSession("bad-upsert", "cli", model_config={"model": "m"}))
    _store_corrupt_config(scope_a, "bad-upsert")

    created = sessions.create(NewSession("bad-upsert", "cli", model_config={"model": "m2", "max_iterations": 90}))

    assert created == "bad-upsert"
    session = sessions.get("bad-upsert")
    assert session.model_config_corrupt is False
    assert dict(session.model_config) == {"model": "m2", "max_iterations": 90}


def test_a_corrupt_old_config_with_no_incoming_config_does_not_raise(backend, scope_a):
    """No incoming config: the guarded COALESCE drops the corrupt value instead of failing the upsert."""
    sessions = backend.open(scope_a).sessions
    sessions.create(NewSession("bad-null", "cli", model_config={"model": "m"}))
    _store_corrupt_config(scope_a, "bad-null")

    sessions.create(NewSession("bad-null", "cli"))

    session = sessions.get("bad-null")
    assert session.model_config_corrupt is False
    assert dict(session.model_config) == {}


def test_a_valid_old_config_still_wins_over_the_incoming_one(backend, scope_a):
    """The existing keep-existing contract for valid configs is unchanged (COALESCE keeps the old value)."""
    sessions = backend.open(scope_a).sessions
    sessions.create(NewSession("valid-old", "cli", model_config={"model": "m"}))
    with sqlite3.connect(store_for(scope_a)) as connection:
        connection.execute("UPDATE sessions SET model_config = '{\"model\": \"kept\"}' WHERE id = 'valid-old'")

    sessions.create(NewSession("valid-old", "cli", model_config={"model": "incoming"}))

    session = sessions.get("valid-old")
    assert session.model_config_corrupt is False
    assert dict(session.model_config) == {"model": "kept"}
