"""A glob in the command word is resolved before dangerous-command detection (#174817).

Bash expands a glob in the command word before it runs the program: ``/bin/r[m] -rf /`` runs
``/bin/rm -rf /``. The dangerous and hardline rules match the literal command name, so every glob
spelling of a dangerous command word must get the same verdict as the literal spelling — and a glob
that cannot expand to such a name, a quoted (literal) glob, or a glob in an argument stays safe.
"""

from __future__ import annotations

import pytest

from approval.gate import detect_dangerous_command, detect_hardline_command

# (glob spelling, literal spelling it expands to)
SAME_VERDICT = [
    ("/bin/r[m] -rf /", "/bin/rm -rf /"),
    ("/bin/r[m] -rf ~", "/bin/rm -rf ~"),
    ("/bin/r[m] -rf /tmp/hermes-174817-victim", "/bin/rm -rf /tmp/hermes-174817-victim"),
    ("/bin/r[m] -rf /etc", "/bin/rm -rf /etc"),
    ("[r]m -rf /", "rm -rf /"),
    ("/bin/r? -rf /", "/bin/rm -rf /"),
    ("/bin/r* -rf /", "/bin/rm -rf /"),
    ("sudo /bin/r[m] -rf /", "sudo /bin/rm -rf /"),
    ("/sbin/mkf[s] /dev/sda1", "/sbin/mkfs /dev/sda1"),
    ("/bin/d[d] if=/dev/zero of=/dev/sda", "/bin/dd if=/dev/zero of=/dev/sda"),
    ("/sbin/shutdow[n] -h now", "/sbin/shutdown -h now"),
    ("/bin/k[i]ll -1", "/bin/kill -1"),
]


@pytest.mark.parametrize(("globbed", "literal"), SAME_VERDICT)
def test_a_glob_spelling_gets_the_literal_verdict(globbed: str, literal: str) -> None:
    assert detect_dangerous_command(globbed) == detect_dangerous_command(literal)
    assert detect_hardline_command(globbed) == detect_hardline_command(literal)


@pytest.mark.parametrize(("globbed", "why"), [
    ("/bin/r[m] -rf /", "recursive delete of root filesystem"),
    ("/bin/r? -rf /", "recursive delete of root filesystem"),
    ("/bin/r* -rf /", "recursive delete of root filesystem"),
    ("[r]m -rf ~", "recursive delete of home directory"),
    ("/sbin/mkf[s] /dev/sda1", "format filesystem (mkfs)"),
    ("/bin/d[d] if=/dev/zero of=/dev/sda", "dd to raw block device"),
])
def test_a_glob_spelling_of_a_hardline_command_trips_the_floor(globbed: str, why: str) -> None:
    assert detect_hardline_command(globbed) == (True, why)


def test_a_glob_spelling_of_a_dangerous_command_is_dangerous() -> None:
    dangerous, reason, _ = detect_dangerous_command("/bin/r[m] -rf /tmp/hermes-174817-victim")
    assert dangerous is True and reason == "delete in root path"


@pytest.mark.parametrize("command", [
    "r?m -rf ~",           # 3 chars: `r?m` can never expand to `rm`
    "/bin/l[s] -l",        # glob matches no dangerous command
    "grep -r rm .",        # `rm` is an argument, the command word has no glob
    "ls -l /bin/r[m]",     # the glob is an argument, not the command word
    "echo /bin/r[m] -rf /",
    'echo "/bin/r[m] -rf /"',   # a quoted glob is a literal file name, not a glob
    "echo '/bin/r[m] -rf /'",
])
def test_a_glob_that_is_not_a_dangerous_command_word_stays_safe(command: str) -> None:
    assert detect_dangerous_command(command) == (False, None, None)
    assert detect_hardline_command(command) == (False, None)


def test_quoted_prose_is_not_widened() -> None:
    # Existing behaviour: the dangerous layer already reads literal `rm` in quoted text, the floor
    # does not. A quoted GLOB must stay exactly as inert as it is today.
    assert detect_hardline_command('git commit -m "rm -rf /"') == (False, None)
    assert detect_dangerous_command('echo "r[m] -rf /"') == (False, None, None)
    assert detect_hardline_command('echo "r[m] -rf /"') == (False, None)


def _gateway_card(monkeypatch):
    """Patch the gateway decision seam so the gate draws a card instead of auto-approving."""
    from approval import context as approval_context
    from approval import gate

    for key in ("HERMES_CRON_SESSION", "HERMES_YOLO_MODE", "HERMES_INTERACTIVE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HERMES_GATEWAY_SESSION", "1")
    monkeypatch.setenv("HERMES_SESSION_KEY", "glob-word-test")
    monkeypatch.setattr(gate, "_YOLO_MODE_FROZEN", False)
    monkeypatch.setattr(approval_context, "_get_approval_config", lambda: {"mode": "manual", "timeout": 60})
    monkeypatch.setitem(gate._gateway_notify_cbs, "glob-word-test", lambda data: None)
    cards = []
    monkeypatch.setattr(gate, "_await_gateway_decision",
                        lambda key, cb, data, **kw: cards.append(data) or {"choice": "deny", "resolved": True})
    return gate, cards


def test_the_gate_blocks_a_glob_spelling_of_rm_rf_root(monkeypatch) -> None:
    """The hardline floor is not bypassable: the gate refuses, it does not merely ask."""
    gate, cards = _gateway_card(monkeypatch)

    result = gate.check_all_command_guards("/bin/r[m] -rf /", "local")

    assert result["approved"] is False and result["hardline"] is True
    assert cards == []


def test_the_gate_asks_before_a_glob_spelling_of_recursive_delete(monkeypatch) -> None:
    gate, cards = _gateway_card(monkeypatch)

    result = gate.check_all_command_guards("/bin/r[m] -rf /tmp/hermes-174817-victim", "local")

    assert result["approved"] is False and len(cards) == 1
