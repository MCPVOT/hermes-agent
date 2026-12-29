"""A corrupt stored active policy event is skipped, never a raw malformed-JSON error out of the
snapshot: the projection table is derived state, and one unreadable ``event_json`` cell must not
take the room policy read (``snapshot`` / ``events_for_task``) down with it."""
import json
import sqlite3

import pytest

from persistence.sqlite.gateway.hosted_room_policy import _discussion_events


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE hosted_room_policy_events (
            room_id TEXT NOT NULL, thread_id TEXT NOT NULL, discussion_event_id TEXT NOT NULL,
            seq INTEGER NOT NULL, event_json TEXT NOT NULL, PRIMARY KEY(room_id, seq));
        CREATE TABLE hosted_room_policy_transcript (
            room_id TEXT NOT NULL, thread_id TEXT NOT NULL, seq INTEGER NOT NULL, kind TEXT NOT NULL,
            settled_seq INTEGER, PRIMARY KEY(room_id, thread_id, seq));
        CREATE TABLE hosted_room_events (
            room_id TEXT NOT NULL, seq INTEGER NOT NULL, event_id TEXT, kind TEXT, actor_json TEXT,
            authority_epoch INTEGER, payload_json TEXT, created_at REAL, PRIMARY KEY(room_id, seq));
    """)
    return conn


def _event(seq: int) -> dict:
    return {"room_id": "r1", "seq": seq, "event_id": f"ev{seq}", "kind": "room.activity", "actor": {},
            "authority_epoch": 1, "payload": {}, "created_at": 1.0}


@pytest.mark.parametrize("corrupt", ["{bad", "", "5", "[]"])
def test_a_corrupt_active_policy_event_is_skipped_not_fatal(corrupt):
    conn = _conn()
    conn.execute("INSERT INTO hosted_room_policy_events VALUES (?,?,?,?,?)", ("r1", "t1", "e1", 1, corrupt))
    conn.execute("INSERT INTO hosted_room_policy_events VALUES (?,?,?,?,?)",
                 ("r1", "t1", "e1", 2, json.dumps(_event(2))))

    events = _discussion_events(conn, room_id="r1", thread_id="t1", discussion_event_id="e1",
                                bound_error="active room policy projection exceeded its bound",
                                max_active_events=64)

    assert [event["seq"] for event in events] == [2]
