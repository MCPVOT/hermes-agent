"""A sessions row with TEXT in an int-coerced column degrades to 0 and still lists.

Regression for #171373: one row whose INTEGER column held a non-numeric TEXT cell made
``session_record`` raise ``ValueError`` out of the listing, so ``GET /api/sessions`` answered 500 for
the whole store. A damaged cell now reads its unset default (0) and keeps the row addressable.
"""

import sqlite3

import pytest

from persistence import SessionId
from persistence.conversation.sessions import NewSession, SessionQuery, SessionWindow
from tests.persistence_sqlite.conftest import store_for

# The int-coerced columns ``session_record`` reads from a row.
INT_COLUMNS = (
    "git_metadata_generation", "compression_fallback_streak", "compression_ineffective_count",
    "compression_overload_streak", "rewind_count", "transcript_revision", "runtime_revision",
    "runtime_generation",
)


def _sql(scope, statement, params=()):
    with sqlite3.connect(store_for(scope)) as connection:
        connection.execute(statement, params)


@pytest.mark.parametrize("column", INT_COLUMNS)
def test_a_text_int_cell_reads_zero_and_keeps_the_store_listed(backend, scope_a, column):
    sessions = backend.open(scope_a).sessions
    for session_id in ("bad", "good", "numeric", "real"):
        sessions.create(NewSession(session_id, "cli"))
    _sql(scope_a, f"UPDATE sessions SET {column} = 'llm' WHERE id = 'bad'")
    _sql(scope_a, f"UPDATE sessions SET {column} = '3' WHERE id = 'numeric'")
    _sql(scope_a, f"UPDATE sessions SET {column} = 7 WHERE id = 'real'")
    for compact in (False, True):
        listed = {entry.session.session_id: entry.session for entry in
                  sessions.list_sessions(SessionQuery(include_pinned=True), SessionWindow(limit=500, offset=0),
                                         compact_rows=compact)}
        assert set(listed) == {"bad", "good", "numeric", "real"}
        assert getattr(listed["bad"], column) == 0
        assert getattr(listed["good"], column) == 0
        if not compact:  # a compact row omits some prompt/git columns, so they read 0 there
            assert getattr(listed["numeric"], column) == 3
            assert getattr(listed["real"], column) == 7
    assert getattr(sessions.summary("bad").session, column) == 0
    assert getattr(sessions.get(SessionId("bad")), column) == 0
    assert getattr(sessions.get(SessionId("real")), column) == 7


def test_a_text_int_cell_in_the_live_listing_reads_zero(backend, scope_a):
    store = backend.open(scope_a)
    store.sessions.create(NewSession("bad", "cli"))
    _sql(scope_a, "UPDATE sessions SET runtime_revision = 'llm', runtime_generation = 'llm' WHERE id = 'bad'")
    row = store.sessions.live_listing_facts([SessionId("bad")]).rows[SessionId("bad")]
    assert (row.runtime_revision, row.runtime_generation) == (0, 0)
    assert row.message_count == 0
