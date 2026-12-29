"""Regression for #178946: a corrupt ``messages.display_metadata`` row does not abort the dedupe.

Both detached-result appends look for an earlier copy through ``json_extract(m.display_metadata, ...)``.
One row whose metadata is not JSON (``{bad``) made the whole query raise
``sqlite3.OperationalError: malformed JSON``, so neither a delegation delivery nor a completion note
could ever be persisted for that conversation. A non-JSON row is now "no match": the lookup
completes and the append writes normally, while a valid matching row still dedupes.
"""

from persistence.sqlite._holder import StoreHolder
from persistence.sqlite.conversation._store.detached_results import append_completion_note, append_delegation_delivery
from persistence.sqlite.conversation._store.messages import append_messages_batch
from persistence.sqlite.conversation._store.sessions import create_session, end_session


def _corrupt_row(db, session_id, display_kind="async_delegation_complete", raw="{bad"):
    """Write a detached-result-shaped row whose display_metadata is not JSON (a raw handle)."""
    db._execute_write(lambda conn: conn.execute(
        "UPDATE messages SET display_kind = ?, display_metadata = ? WHERE session_id = ?",
        (display_kind, raw, session_id)))


def _message_count(db, session_id):
    return db._conn.execute("SELECT count(*) FROM messages WHERE session_id = ?", (session_id,)).fetchone()[0]


def test_a_corrupt_row_does_not_abort_delegation_delivery(tmp_path):
    db = StoreHolder(tmp_path / "state.db")
    create_session(db, "s1", "cli")
    append_messages_batch(db, "s1", [{"role": "assistant", "content": "prior", "timestamp": 1_000}])
    _corrupt_row(db, "s1")

    first = append_delegation_delivery(db, "s1", "delegate done", {"delegation_id": "d-1"})

    assert isinstance(first, int)
    assert append_delegation_delivery(db, "s1", "delegate done", {"delegation_id": "d-1"}) == first
    assert _message_count(db, "s1") == 2  # the corrupt row plus the one written delivery
    db.close()


def test_a_corrupt_row_does_not_abort_completion_note(tmp_path):
    db = StoreHolder(tmp_path / "state.db")
    create_session(db, "s1", "cli")
    append_messages_batch(db, "s1", [{"role": "assistant", "content": "prior", "timestamp": 1_000}])
    _corrupt_row(db, "s1", display_kind="completion_note")

    first = append_completion_note(db, "s1", "adm-1", "job finished", "completion_note", {})

    assert isinstance(first, int)
    assert append_completion_note(db, "s1", "adm-1", "job finished", "completion_note", {}) == first
    assert _message_count(db, "s1") == 2
    db.close()


def test_a_corrupt_row_in_the_compression_parent_is_ignored(tmp_path):
    db = StoreHolder(tmp_path / "state.db")
    create_session(db, "parent", "cli")
    append_messages_batch(db, "parent", [{"role": "assistant", "content": "prior", "timestamp": 1_000}])
    _corrupt_row(db, "parent")
    end_session(db, "parent", "compression")
    create_session(db, "child", "cli", parent_session_id="parent")

    first = append_completion_note(db, "child", "adm-1", "job finished", "completion_note", {})

    assert isinstance(first, int)
    assert append_completion_note(db, "child", "adm-1", "job finished", "completion_note", {}) == first
    assert _message_count(db, "parent") == 1
    assert _message_count(db, "child") == 1
    db.close()


def test_valid_matching_rows_still_dedupe(tmp_path):
    db = StoreHolder(tmp_path / "state.db")
    create_session(db, "s1", "cli")
    append_messages_batch(db, "s1", [
        {"role": "user", "content": "earlier delivery", "timestamp": 1_000, "display_kind": "async_delegation_complete",
         "display_metadata": {"delegation_id": "d-1", "delivery_notice": ""}},
        {"role": "user", "content": "earlier note", "timestamp": 2_000, "display_kind": "completion_note",
         "display_metadata": {"completion_admission": "adm-1"}},
        {"role": "user", "content": "other delivery", "timestamp": 3_000, "display_kind": "async_delegation_complete",
         "display_metadata": {"delegation_id": "d-2", "delivery_notice": ""}},
    ])
    ids = [row[0] for row in db._conn.execute("SELECT id FROM messages WHERE session_id = 's1' ORDER BY id")]

    assert append_delegation_delivery(db, "s1", "delegate done", {"delegation_id": "d-1"}) == ids[0]
    assert append_completion_note(db, "s1", "adm-1", "job finished", "completion_note", {}) == ids[1]
    assert _message_count(db, "s1") == 3
    db.close()
