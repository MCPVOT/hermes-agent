"""Regression for #174818: ``~/./.bashrc`` and friends name the same file as ``~/.bashrc``.

The dangerous-command rules name the startup, credential, SSH and Hermes files directly after a
home prefix (``~``, ``$HOME``, ``${HOME}``, ``$HERMES_HOME`` …), but a shell resolves ``.`` and
empty path segments before opening a file. ``echo CANARY >> ~/./.bashrc``, ``~//.bashrc``,
``$HOME/./.bashrc``, ``${HOME}/./.bashrc`` and ``/home/<user>/./.bashrc`` all reach the file the
plain spelling gates while passing the detector as safe; the same holds for ``sed -i``, ``tee``,
``cp``, ``touch`` and every other home-prefixed target.
"""

import pytest

from approval.detection.patterns import detect_dangerous_command
from approval.gate import check_all_command_guards

HOME = "/home/tester"


@pytest.fixture(autouse=True)
def _homes(monkeypatch):
    for name in ("HERMES_CRON_SESSION", "HERMES_YOLO_MODE", "HERMES_SINGLE_QUERY", "HERMES_UNATTENDED",
                 "HERMES_INTERACTIVE", "HERMES_GATEWAY_SESSION"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", HOME)
    monkeypatch.setenv("HERMES_HOME", f"{HOME}/.hermes")


def _is_dangerous(command: str) -> bool:
    return bool(detect_dangerous_command(command)[0])


def _spellings(plain: str) -> list[str]:
    """The same home-prefixed target spelled through ``.`` and empty path segments."""
    body = plain[len("~/"):]
    return [
        f"~/./{body}",
        f"~//{body}",
        f"~/././{body}",
        f"$HOME/./{body}",
        f"${{HOME}}/./{body}",
        f"$HOME//{body}",
        f"{HOME}/./{body}",
        f"{HOME}//{body}",
    ]


@pytest.mark.parametrize("target", _spellings("~/.bashrc"))
def test_redirection_to_a_spelled_shell_rc_is_gated_like_the_plain_spelling(target):
    plain = "echo CANARY >> ~/.bashrc"
    assert _is_dangerous(plain) is True
    command = f"echo CANARY >> {target}"
    assert detect_dangerous_command(command) == detect_dangerous_command(plain), command


@pytest.mark.parametrize("template", [
    "sed -i 's/a/b/' {target}",
    "echo x | tee {target}",
    "cp /tmp/evil {target}",
    "touch {target}",
], ids=["sed-i", "tee", "cp", "touch"])
def test_every_write_verb_sees_through_the_spelling(template):
    assert _is_dangerous(template.format(target="~/.bashrc")) is True
    for target in _spellings("~/.bashrc"):
        command = template.format(target=target)
        assert _is_dangerous(command) is True, command


@pytest.mark.parametrize("template,plain", [
    ("echo x >> {target}", "~/.netrc"),
    ("echo x >> {target}", "~/.ssh/authorized_keys"),
    ("sed -i 's/a/b/' {target}", "~/.hermes/.env"),
    ("sed -i 's/a/b/' {target}", "~/.hermes/config.yaml"),
], ids=["credential", "ssh-key", "hermes-env", "hermes-config"])
def test_the_whole_home_prefixed_class_matches_its_plain_spelling(template, plain):
    assert _is_dangerous(template.format(target=plain)) is True
    for target in _spellings(plain):
        command = template.format(target=target)
        assert _is_dangerous(command) is True, command
        assert detect_dangerous_command(command) == detect_dangerous_command(template.format(target=plain)), command


@pytest.mark.parametrize("command", [
    "cat ~/.bashrc.bak",
    "cat ~/notes/.bashrc",
    "cat ~/./notes.txt",
    "cat ~/projects/app/config.yaml",
    "echo hi",
])
def test_unrelated_paths_stay_clean(command):
    assert _is_dangerous(command) is False
    asserted_plain = command.replace("~/./", "~/")  # the plain spelling of the same non-target
    assert _is_dangerous(asserted_plain) is False


def test_the_gate_asks_before_a_spelled_rc_write_runs(monkeypatch, tmp_path):
    from approval import context as approval_context
    from approval import gate

    hermes_home = tmp_path / ".hermes"
    hermes_home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))
    monkeypatch.setattr(gate, "_YOLO_MODE_FROZEN", False)
    monkeypatch.setattr(approval_context, "_get_approval_mode", lambda: "manual")
    monkeypatch.setenv("HERMES_GATEWAY_SESSION", "1")
    monkeypatch.setenv("HERMES_SESSION_KEY", "dot-segments-gate-session")
    result = check_all_command_guards("echo CANARY >> ~/./.bashrc", "local")
    assert result["approved"] is False, result
    assert result.get("status") == "pending_approval"
