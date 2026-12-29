"""Regression for #49225 — codex app-server turns must reach the session DB
exactly once.

The codex app-server runtime (``run_codex_app_server_turn``) is an early-return
path that bypasses ``conversation_loop`` and therefore never runs the loop's
per-step ``_persist_session()`` flushes. Before the fix, the projected
assistant/tool messages were persisted *nowhere* (state.db got only
session_meta rows), leaving ``session_search`` (FTS) and conversation-distill
blind to real gateway conversations.

The fix has the codex runtime flush its own projected messages via
``_flush_messages_to_session_db()`` (idempotent through the intrinsic
``_DB_PERSISTED_MARKER``) and return ``agent_persisted=True`` so the gateway
skips its own ``append_to_transcript`` DB write. This is critical: the inbound
user turn is already flushed at turn start (``turn_context._persist_session``),
and ``append_message`` is a raw INSERT with no dedup — a gateway re-write would
duplicate the user turn (#860 / #42039). This test locks in:

1. ``run_codex_app_server_turn`` flushes projected messages and returns
   ``agent_persisted=True``.
2. Exactly-once persistence: the already-flushed user turn is NOT re-written,
   and the new projected assistant message lands once.
3. The gateway resolution expression preserves standard-runtime behaviour.
"""

import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from agent.codex_runtime import run_codex_app_server_turn
from persistence.conversation.messages import TranscriptRead, TranscriptView
from persistence_assembly import open_persistence, profile_scope
from run_agent import AIAgent
from tests.fixtures.storage_read import transcript_rows
from tests.fixtures.storage_seed import seed_session

def _make_turn():
    return SimpleNamespace(
        interrupted=False,
        error=None,
        thread_id="thread-1",
        turn_id="turn-1",
        projected_messages=[{"role": "assistant", "content": "CODEX_ASSISTANT"}],
        tool_iterations=0,
        final_text="CODEX_ASSISTANT",
        should_retire=False,
    )

def _make_agent(session_db=None, session_id="sess-codex"):
    agent = MagicMock()
    # Pre-seed the session so run_codex_app_server_turn skips the spawn block.
    agent._codex_session = MagicMock()
    agent._codex_session.run_turn.return_value = _make_turn()
    agent._codex_session_prompt = None  # seeded session: no recorded composition to compare
    agent.tool_progress_callback = None
    agent._iters_since_skill = 0
    agent._skill_nudge_interval = 0
    agent.valid_tool_names = set()
    agent._session_db = session_db
    agent._session_db_created = True
    agent.session_id = session_id
    return agent

def test_codex_success_flushes_and_reports_persisted():
    """Codex success turn must self-persist and return agent_persisted=True."""
    agent = _make_agent(session_db=None)  # no DB -> flush is a no-op, still True
    result = run_codex_app_server_turn(
        agent,
        user_message="hello",
        original_user_message="hello",
        messages=[{"role": "user", "content": "hello"}],
        effective_task_id="task-1",
    )
    assert result["completed"] is True
    assert isinstance(result["messages"][-1]["timestamp"], float)
    # With the agent as sole persister, the gateway must SKIP its DB write.
    assert result["agent_persisted"] is True

def test_codex_user_interrupt_is_reported_and_cleared():
    agent = _make_agent(session_db=None)
    turn = _make_turn()
    turn.interrupted = True
    turn.final_text = ""
    agent._codex_session.run_turn.return_value = turn
    agent._interrupt_requested = True
    agent._interrupt_message = "new correction"

    def clear_interrupt():
        agent._interrupt_requested = False
        agent._interrupt_message = None

    agent.clear_interrupt.side_effect = clear_interrupt
    result = run_codex_app_server_turn(
        agent,
        user_message="hello",
        original_user_message="hello",
        messages=[{"role": "user", "content": "hello"}],
        effective_task_id="task-1",
    )

    assert result["interrupted"] is True
    assert result["interrupt_message"] == "new correction"
    agent.clear_interrupt.assert_called_once_with()
    assert agent._interrupt_requested is False

def _codex_agent(tmp_path, sid):
    """A real AIAgent bound to a fresh store, pre-bound to a caller-supplied codex session."""
    db = open_persistence(profile_scope(home=tmp_path))
    seed_session(db, sid, "telegram", model="codex")
    agent = AIAgent(
        api_key="test-key",
        base_url="https://openrouter.ai/api/v1",
        quiet_mode=True,
        skip_context_files=True,
        skip_memory=True,
        persistence=db,
        session_id=sid,
    )
    agent._session_db_created = True
    agent._codex_session_prompt = None  # seeded session: no recorded composition to compare
    agent.tool_progress_callback = None
    agent.valid_tool_names = set()
    agent._iters_since_skill = 0
    agent._skill_nudge_interval = 0
    return db, agent


def _queue_partial_answer(client):
    """An agentMessage streaming deltas that never reaches item/completed."""
    client.queue_notification("item/started", threadId="t", turnId="tu1",
                              item={"type": "agentMessage", "id": "m1", "text": ""})
    client.queue_notification("item/agentMessage/delta", threadId="t", turnId="tu1",
                              itemId="m1", delta="PARTIAL_ANSWER")


def test_interrupted_codex_turn_persists_streamed_text_instead_of_the_placeholder(tmp_path):
    """#171232 Case A: deltas then cancel — the streamed text is the persisted assistant row and the
    run output, not the generic failed_turn placeholder."""
    from agent.conversation_loop import _close_durable_failed_turn
    from session_rules.turns import FAILED_TURN_DISPLAY_KIND
    from tests.agent.transports.test_codex_app_server_session import FakeClient, make_session

    db, agent = _codex_agent(tmp_path, "sess-codex-partial")
    try:
        client = FakeClient()
        _queue_partial_answer(client)
        client.queue_notification("turn/completed", threadId="t",
                                  turn={"id": "tu1", "status": "interrupted", "error": None})
        agent._codex_session = make_session(client)
        messages = [{"role": "user", "content": "USER_TURN"}]
        agent._flush_messages_to_session_db(messages)
        result = run_codex_app_server_turn(agent, user_message="USER_TURN", original_user_message="USER_TURN",
                                           messages=messages, effective_task_id="task-1")
        _close_durable_failed_turn(agent, result)

        assert result["final_response"] == "PARTIAL_ANSWER"
        assert result["partial"] is True
        rows = transcript_rows(db, "sess-codex-partial", TranscriptRead(view=TranscriptView.ALL))
        assert [r["content"] for r in rows].count("PARTIAL_ANSWER") == 1
        assert not any(r.get("display_kind") == FAILED_TURN_DISPLAY_KIND for r in rows)
    finally:
        db.close()


def test_dead_app_server_after_deltas_persists_the_streamed_text(tmp_path):
    """#171232 Case B: the child dies mid-stream after deltas — same settle."""
    from agent.conversation_loop import _close_durable_failed_turn
    from tests.agent.transports.test_codex_app_server_session import DyingClient, make_session

    class _DyingWithDeltas(DyingClient):
        def __init__(self):
            super().__init__()
            _queue_partial_answer(self)

    db, agent = _codex_agent(tmp_path, "sess-codex-died")
    try:
        agent._codex_session = make_session(_DyingWithDeltas())
        messages = [{"role": "user", "content": "USER_TURN"}]
        agent._flush_messages_to_session_db(messages)
        result = run_codex_app_server_turn(agent, user_message="USER_TURN", original_user_message="USER_TURN",
                                           messages=messages, effective_task_id="task-1")
        _close_durable_failed_turn(agent, result)

        assert result["final_response"] == "PARTIAL_ANSWER"
        assert "exited unexpectedly" in (result["error"] or "")
        rows = transcript_rows(db, "sess-codex-died", TranscriptRead(view=TranscriptView.ALL))
        assert [r["content"] for r in rows].count("PARTIAL_ANSWER") == 1
    finally:
        db.close()


def test_codex_crash_before_any_delta_still_writes_the_failed_turn_placeholder(tmp_path):
    """Nothing streamed: the honest failed_turn placeholder is still the row."""
    from agent.conversation_loop import _close_durable_failed_turn
    from agent.turn_failure_copy import FAILED_TURN_NOTICE
    from session_rules.turns import FAILED_TURN_DISPLAY_KIND
    from tests.agent.transports.test_codex_app_server_session import DyingClient, make_session

    db, agent = _codex_agent(tmp_path, "sess-codex-nodelta")
    try:
        agent._codex_session = make_session(DyingClient())
        messages = [{"role": "user", "content": "USER_TURN"}]
        agent._flush_messages_to_session_db(messages)
        result = run_codex_app_server_turn(agent, user_message="USER_TURN", original_user_message="USER_TURN",
                                           messages=messages, effective_task_id="task-1")
        _close_durable_failed_turn(agent, result)

        assert result["final_response"] == ""
        rows = transcript_rows(db, "sess-codex-nodelta", TranscriptRead(view=TranscriptView.ALL))
        placeholders = [r for r in rows if r.get("display_kind") == FAILED_TURN_DISPLAY_KIND]
        assert [r["content"] for r in placeholders] == [FAILED_TURN_NOTICE]
    finally:
        db.close()


def test_codex_turn_persists_each_message_exactly_once():
    """The user turn (flushed at turn start) must not be duplicated; the
    projected assistant message must land once.  Uses a real store and the
    real AIAgent._flush_messages_to_session_db to prove no #860/#42039
    duplicate-write regression on the codex path."""
    tmp = tempfile.mkdtemp(prefix="codex_persist_")
    db = None
    try:
        db = open_persistence(profile_scope(home=Path(tmp)))
        sid = "sess-codex-once"
        seed_session(db, sid, "telegram", model="codex")

        # Real agent bound to this DB/session, minimal construction.
        agent = AIAgent(
            api_key="test-key",
            base_url="https://openrouter.ai/api/v1",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
            persistence=db,
            session_id=sid,
        )
        agent._session_db_created = True
        agent._codex_session = MagicMock()
        agent._codex_session.run_turn.return_value = _make_turn()
        agent.tool_progress_callback = None

        # Model the real flow: the inbound user turn is flushed at turn start
        # (turn_context._persist_session) on the SAME `messages` list the codex
        # path later reuses. That flush stamps _DB_PERSISTED_MARKER on the user
        # dict, so the codex-path flush skips it — no duplicate.
        user_msg = {"role": "user", "content": "USER_TURN"}
        messages = [user_msg]
        agent._flush_messages_to_session_db(messages)  # turn-start flush

        result = run_codex_app_server_turn(
            agent,
            user_message="USER_TURN",
            original_user_message="USER_TURN",
            messages=messages,
            effective_task_id="task-1",
        )
        assert result["agent_persisted"] is True

        rows = transcript_rows(db, sid, TranscriptRead(view=TranscriptView.ALL))
        contents = [r["content"] for r in rows]
        # Exactly one user turn, exactly one assistant turn — no duplicates.
        assert contents.count("USER_TURN") == 1, contents
        assert contents.count("CODEX_ASSISTANT") == 1, contents
        assistant_row = next(
            row for row in rows if row["content"] == "CODEX_ASSISTANT"
        )
        assert isinstance(assistant_row["timestamp"], float)
        # session_search can now see the codex conversation.
        hits = {hit.session_id for hit in db.search.search_messages("CODEX_ASSISTANT")}
        assert sid in hits
    finally:
        import shutil

        if db is not None:
            db.close()
        shutil.rmtree(tmp, ignore_errors=True)
