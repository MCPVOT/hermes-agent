"""Regression for #176242: the approval prompt names the directory the command runs in.

``rm -rf build`` approved from a chat must say where it lands: the resolved directory an explicit
``workdir`` / earlier ``cd`` decides. The gateway card, the CLI panel and the smart approver text all
read the gate ``description``, so the directory rides there as a ``[runs in '<cwd>']`` prefix.
"""

import json
from types import SimpleNamespace

import pytest

from approval import context as approval_context
from approval import gate, smart
from tools import terminal_tool

_SESSION = "cwd-prompt-session"


@pytest.fixture
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / ".hermes"))
    return tmp_path


def _manual(monkeypatch, *, gateway=False, mode="manual"):
    """A manual (or smart) approval context: interactive CLI, or a gateway card with a notifier."""
    for name in ("HERMES_CRON_SESSION", "HERMES_YOLO_MODE", "HERMES_SINGLE_QUERY", "HERMES_UNATTENDED",
                 "HERMES_INTERACTIVE", "HERMES_GATEWAY_SESSION"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HERMES_GATEWAY_SESSION" if gateway else "HERMES_INTERACTIVE", "1")
    monkeypatch.setenv("HERMES_SESSION_KEY", _SESSION)
    monkeypatch.setattr(gate, "_YOLO_MODE_FROZEN", False)
    monkeypatch.setattr(approval_context, "_get_approval_config", lambda: {"mode": mode, "timeout": 60})


def _gateway_cards(monkeypatch):
    """Capture the gateway approval card payloads for the next guarded command."""
    cards = []
    monkeypatch.setitem(gate._gateway_notify_cbs, _SESSION, lambda data: None)
    monkeypatch.setattr(gate, "_await_gateway_decision",
                        lambda key, cb, data, **kw: cards.append(data) or {"choice": "deny", "resolved": True})
    return cards


def _capture_cli(monkeypatch):
    seen = {}
    terminal_tool.set_approval_callback(
        lambda command, description, **kw: seen.update(command=command, description=description) or "deny")
    return seen


def test_the_gateway_card_description_names_the_workdir(monkeypatch, isolated_home, tmp_path):
    _manual(monkeypatch, gateway=True)
    cards = _gateway_cards(monkeypatch)
    project = tmp_path / "projB"
    project.mkdir()

    result = json.loads(terminal_tool.terminal_tool(
        "rm -rf build", workdir=str(project), task_id="t-cwd-approval-1"))

    assert result.get("status") == "blocked"
    [card] = cards
    assert card["description"].startswith(f"[runs in '{project}'] ")
    assert card["runs_on"] == "local"


def test_the_cli_callback_description_names_the_workdir(monkeypatch, isolated_home, tmp_path):
    _manual(monkeypatch)
    seen = _capture_cli(monkeypatch)
    project = tmp_path / "projB"
    project.mkdir()
    try:
        result = json.loads(terminal_tool.terminal_tool(
            "rm -rf build", workdir=str(project), task_id="t-cwd-approval-2"))
    finally:
        terminal_tool.set_approval_callback(None)

    assert result.get("status") == "blocked"
    assert seen["description"].startswith(f"[runs in '{project}'] ")


def test_the_smart_approver_prompt_carries_the_directory(monkeypatch, isolated_home, tmp_path):
    _manual(monkeypatch, mode="smart")
    monkeypatch.setattr(smart, "_get_smart_policy", lambda: "")
    prompts = []

    def fake_call_llm(**kwargs):
        prompts.append(kwargs["messages"][1]["content"])
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content="ESCALATE"), finish_reason="stop")])

    monkeypatch.setattr("agent.auxiliary_client.call_llm", fake_call_llm)
    monkeypatch.setattr("agent.auxiliary_client._get_task_timeout", lambda task: 5)
    project = tmp_path / "projB"
    project.mkdir()
    terminal_tool.set_approval_callback(lambda *a, **k: "deny")
    try:
        result = json.loads(terminal_tool.terminal_tool(
            "rm -rf build", workdir=str(project), task_id="t-cwd-approval-3"))
    finally:
        terminal_tool.set_approval_callback(None)

    assert result.get("status") == "blocked"
    assert prompts and f"[runs in '{project}']" in prompts[0]


def test_a_path_with_spaces_and_a_quote_stays_inside_the_quoted_span(monkeypatch):
    _manual(monkeypatch, gateway=True)
    cards = _gateway_cards(monkeypatch)

    gate.check_dangerous_command("rm -rf build", "local", cwd="/tmp/my proj's build")

    [card] = cards
    assert card["description"].startswith("[runs in '/tmp/my proj\\'s build'] ")


def test_without_a_directory_the_description_is_unchanged(monkeypatch):
    """Callers that know no directory (plugin guards) keep the historical description."""
    _manual(monkeypatch, gateway=True)
    cards = _gateway_cards(monkeypatch)

    gate.check_all_command_guards("rm -rf build", "local")

    [card] = cards
    assert "[runs in" not in card["description"]


def test_an_unflagged_command_never_prompts(monkeypatch):
    _manual(monkeypatch)
    asked = []
    terminal_tool.set_approval_callback(lambda *a, **k: asked.append(a) or "deny")
    try:
        result = gate.check_all_command_guards("echo hi", "local")
    finally:
        terminal_tool.set_approval_callback(None)

    assert result["approved"] is True and asked == []


def test_terminal_tool_uses_the_session_recorded_cwd_when_no_workdir_is_given(monkeypatch, isolated_home, tmp_path):
    _manual(monkeypatch)
    project = tmp_path / "projB"
    project.mkdir()
    first = json.loads(terminal_tool.terminal_tool(f"cd {project}", task_id="t-cwd-approval-5"))
    recorded = first.get("cwd") or str(project)
    seen = _capture_cli(monkeypatch)
    try:
        result = json.loads(terminal_tool.terminal_tool("rm -rf build", task_id="t-cwd-approval-5"))
    finally:
        terminal_tool.set_approval_callback(None)

    assert result.get("status") == "blocked"
    assert f"[runs in '{recorded}']" in seen["description"]
