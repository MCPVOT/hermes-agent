"""Regression for #175094: delegation notices cap the echoed ``context``.

A ``/review`` completion notice echoed the reviewer's whole briefing under ``Context you provided:``
— up to 10 messages x 12,000 characters of transcript the parent chat already holds. Every
delegation notice shares ``_preamble``; it now echoes a head of the context and says how much was
left out, while the worker still receives the full text.
"""

import time

from agent.completion_notices.rendering import format_process_notification
from agent.review_engine import build_review_task, snapshot_recent_messages

DEEP_TOKEN = "DEEP-EXCERPT-TOKEN-7c21"
TAIL_TOKEN = "EXCERPT-TAIL-TOKEN-9f3a"


def _review_event():
    messages = []
    for index in range(10):
        body = f"message {index} " + ("x" * 12_000)
        if index == 0:
            body = body[:6000] + f" {DEEP_TOKEN}" + body[6017:]
        messages.append({"role": "user" if index % 2 == 0 else "assistant", "content": body})
    snapshot = snapshot_recent_messages(messages)
    snapshot[-1]["text"] += f" {TAIL_TOKEN}"
    goal, context = build_review_task(snapshot, "check the pr")
    return {"type": "async_delegation", "delegation_id": "d-review", "goal": goal, "context": context,
            "role": "leaf", "status": "completed", "summary": "LGTM", "api_calls": 3,
            "duration_seconds": 12, "completed_at": time.time(), "model": "m"}, context


def test_a_review_notice_does_not_echo_the_whole_excerpt():
    evt, context = _review_event()
    assert DEEP_TOKEN in context and TAIL_TOKEN in context

    notice = format_process_notification(evt)

    assert len(notice) < 2_000, f"notice echoed the {len(context)}-char briefing"
    assert DEEP_TOKEN not in notice
    assert TAIL_TOKEN not in notice
    assert "characters omitted" in notice
    # The head of the briefing is still shown, so the reader can tell which context it was.
    assert "Context you provided: Act as an independent senior reviewer" in notice


def test_a_batch_delegation_notice_is_capped_too():
    evt, context = _review_event()
    evt = {**evt, "is_batch": True,
           "results": [{"task_index": 0, "status": "completed", "summary": "LGTM"}],
           "goals": [evt["goal"]]}

    notice = format_process_notification(evt)

    assert len(context) > 100_000
    assert len(notice) < 2_000, f"batch notice echoed the {len(context)}-char briefing"
    assert DEEP_TOKEN not in notice and "characters omitted" in notice


def test_a_short_context_is_still_echoed_verbatim():
    evt = {"type": "async_delegation", "delegation_id": "d-short", "goal": "g",
           "context": "run the test suite on branch fix/x", "role": "worker", "status": "completed",
           "summary": "done", "completed_at": time.time()}

    notice = format_process_notification(evt)

    assert "Context you provided: run the test suite on branch fix/x\n" in notice


def test_the_worker_briefing_is_not_capped():
    """The cap is the notice echo only: the reviewer still gets every message of the excerpt."""
    _, context = _review_event()
    assert DEEP_TOKEN in context and TAIL_TOKEN in context
    assert "--- End of conversation excerpt ---" in context
